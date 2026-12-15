"""B1 (resumo no banco, >100 itens), I2 (limite de desconto) e I3 (estoque só admin + auditoria)."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.models.product import Product
from app.models.sale import Sale
from app.models.stock_adjustment import StockAdjustment
from app.services.summary_service import SummaryService, today_bounds_utc
from tests.conftest import product_payload

PRODUCTS = "/api/v1/products"
SALES = "/api/v1/sales"
SUMMARY = "/api/v1/summary"


def _product(db, *, sku: str, quantity: int = 10, price: str = "10.00", promo=None, active=True):
    p = Product(
        id=str(uuid.uuid4()),
        sku=sku,
        name=f"Produto {sku}",
        description="",
        category="outro",
        sizes=[],
        colors=[],
        price=Decimal(price),
        promo_price=Decimal(promo) if promo else None,
        cost_price=Decimal("1.00"),
        quantity=quantity,
        is_active=active,
    )
    db.add(p)
    return p


def _sale(db, *, product: Product, total: str, created_at: datetime, cancelled=False):
    db.add(
        Sale(
            id=str(uuid.uuid4()),
            product_id=product.id,
            product_name=product.name,
            product_sku=product.sku,
            quantity=1,
            unit_price=Decimal(total),
            discount=Decimal("0"),
            total=Decimal(total),
            payment_method="pix",
            created_at=created_at,
            cancelled_at=created_at if cancelled else None,
        )
    )


# ── B1: resumo calculado no banco ─────────────────────────────────────────────


def test_summary_counts_all_products_and_sales_beyond_first_page(client, db, operator_headers):
    first = None
    for i in range(130):
        p = _product(db, sku=f"LOTE-{i:03d}", quantity=0 if i < 7 else (3 if i < 12 else 20))
        first = first or p
    _product(db, sku="PROMO", promo="5.00")
    _product(db, sku="INATIVO", quantity=0, active=False)
    db.flush()
    long_ago = datetime.now(UTC) - timedelta(days=40)
    for _ in range(150):
        _sale(db, product=first, total="2.00", created_at=long_ago)
    _sale(db, product=first, total="99.00", created_at=long_ago, cancelled=True)
    db.commit()

    r = client.get(SUMMARY, headers=operator_headers)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["products"] == {"active": 131, "outOfStock": 7, "lowStock": 5, "onPromo": 1}
    assert data["sales"]["totalCount"] == 150
    assert data["sales"]["totalRevenue"] == 300.0
    assert data["sales"]["todayCount"] == 0
    assert data["lowStockThreshold"] == 5

    # A listagem continua paginada (limite 100), mas a página 2 existe.
    page2 = client.get(f"{PRODUCTS}?skip=100&limit=100").json()
    assert page2["meta"]["total"] == 131
    assert len(page2["data"]) == 31


def test_summary_today_uses_app_timezone(db, monkeypatch):
    monkeypatch.setenv("APP_TIMEZONE", "America/Sao_Paulo")
    get_settings.cache_clear()
    try:
        # 14/12 às 23:30 em São Paulo = 15/12 02:30 UTC: ainda é "hoje" (14/12) em SP.
        now = datetime(2026, 12, 15, 2, 45, tzinfo=UTC)
        start, end = today_bounds_utc(now)
        assert start == datetime(2026, 12, 14, 3, 0, tzinfo=UTC)
        assert end == datetime(2026, 12, 15, 3, 0, tzinfo=UTC)

        p = _product(db, sku="FUSO")
        db.flush()
        _sale(db, product=p, total="10.00", created_at=datetime(2026, 12, 15, 2, 30, tzinfo=UTC))
        _sale(db, product=p, total="7.00", created_at=datetime(2026, 12, 14, 2, 59, tzinfo=UTC))
        db.commit()
        sales = SummaryService(db).get_summary(now=now).sales
        assert sales.today_count == 1
        assert sales.today_revenue == Decimal("10.00")
        assert sales.total_count == 2
    finally:
        get_settings.cache_clear()


def test_summary_requires_auth(client):
    assert client.get(SUMMARY).status_code == 401


# ── I2: limite de desconto por papel ──────────────────────────────────────────


def _sale_payload(product_id: str, discount: float) -> dict:
    return {"productId": product_id, "quantity": 1, "paymentMethod": "pix", "discount": discount}


def test_operator_discount_above_limit_is_forbidden(client, created_product, operator_headers):
    r = client.post(SALES, json=_sale_payload(created_product["id"], 100), headers=operator_headers)
    assert r.status_code == 403
    assert "máximo 20%" in r.json()["message"]
    # Nada foi vendido nem debitado.
    p = client.get(f"{PRODUCTS}/{created_product['id']}").json()["data"]
    assert p["quantity"] == created_product["quantity"]


def test_operator_discount_at_limit_is_allowed(client, created_product, operator_headers):
    r = client.post(SALES, json=_sale_payload(created_product["id"], 20), headers=operator_headers)
    assert r.status_code == 201, r.text
    assert r.json()["data"]["total"] == pytest.approx(39.92)


def test_admin_has_no_discount_limit(client, created_product, admin_headers):
    r = client.post(SALES, json=_sale_payload(created_product["id"], 100), headers=admin_headers)
    assert r.status_code == 201
    assert r.json()["data"]["total"] == 0.0


def test_discount_limit_is_configurable(client, created_product, operator_headers, monkeypatch):
    monkeypatch.setenv("VOLUNTEER_MAX_DISCOUNT_PERCENT", "12.5")
    get_settings.cache_clear()
    try:
        r = client.post(
            SALES, json=_sale_payload(created_product["id"], 13), headers=operator_headers
        )
        assert r.status_code == 403
        assert "máximo 12,5%" in r.json()["message"]
        me = client.get("/api/v1/auth/me", headers=operator_headers).json()["data"]
        assert me["maxDiscountPercent"] == 12.5
    finally:
        get_settings.cache_clear()


def test_me_exposes_discount_limit_by_role(client, admin_headers, operator_headers):
    admin = client.get("/api/v1/auth/me", headers=admin_headers).json()["data"]
    op = client.get("/api/v1/auth/me", headers=operator_headers).json()["data"]
    assert admin["maxDiscountPercent"] == 100
    assert op["maxDiscountPercent"] == 20


# ── I3: estoque só admin + auditoria ──────────────────────────────────────────


def test_operator_stock_patch_forbidden_and_not_applied(
    client, db, created_product, operator_headers
):
    r = client.patch(
        f"{PRODUCTS}/{created_product['id']}/stock",
        json={"delta": 500},
        headers=operator_headers,
    )
    assert r.status_code == 403
    p = client.get(f"{PRODUCTS}/{created_product['id']}").json()["data"]
    assert p["quantity"] == created_product["quantity"]
    assert db.scalars(select(StockAdjustment)).all() == []


def test_admin_stock_patch_is_audited(client, db, created_product, admin_headers, admin_user):
    pid = created_product["id"]
    r = client.patch(
        f"{PRODUCTS}/{pid}/stock",
        json={"delta": 5, "reason": "  Doação de peças  "},
        headers=admin_headers,
    )
    assert r.status_code == 200
    r = client.patch(f"{PRODUCTS}/{pid}/stock", json={"delta": -2}, headers=admin_headers)
    assert r.status_code == 200
    assert r.json()["data"]["quantity"] == 13

    rows = client.get(f"{PRODUCTS}/{pid}/stock-adjustments", headers=admin_headers).json()["data"]
    assert {(a["delta"], a["quantityBefore"], a["quantityAfter"]) for a in rows} == {
        (-2, 15, 13),
        (5, 10, 15),
    }
    by_delta = {a["delta"]: a for a in rows}
    assert by_delta[5]["reason"] == "Doação de peças"
    assert by_delta[-2]["reason"] is None
    assert by_delta[5]["userEmail"] == admin_user.email
    assert by_delta[5]["userId"] == admin_user.id
    assert by_delta[5]["productName"] == created_product["name"]


def test_failed_stock_patch_is_not_audited(client, db, created_product, admin_headers):
    r = client.patch(
        f"{PRODUCTS}/{created_product['id']}/stock",
        json={"delta": -9999},
        headers=admin_headers,
    )
    assert r.status_code == 409
    assert db.scalars(select(StockAdjustment)).all() == []


def test_stock_adjustments_list_is_admin_only(client, created_product, operator_headers):
    r = client.get(
        f"{PRODUCTS}/{created_product['id']}/stock-adjustments", headers=operator_headers
    )
    assert r.status_code == 403


def test_sales_and_cancel_still_move_stock_without_audit(
    client, db, created_product, operator_headers, admin_headers
):
    pid = created_product["id"]
    sale = client.post(
        SALES, json=_sale_payload(pid, 0) | {"quantity": 3}, headers=operator_headers
    )
    assert sale.status_code == 201
    assert client.get(f"{PRODUCTS}/{pid}").json()["data"]["quantity"] == 7
    cancel = client.post(f"{SALES}/{sale.json()['data']['id']}/cancel", headers=admin_headers)
    assert cancel.status_code == 200
    assert client.get(f"{PRODUCTS}/{pid}").json()["data"]["quantity"] == 10
    assert db.scalars(select(StockAdjustment)).all() == []


def test_new_product_payload_helper_still_valid(client, admin_headers):
    r = client.post(PRODUCTS, json=product_payload(sku="X-1"), headers=admin_headers)
    assert r.status_code == 201
