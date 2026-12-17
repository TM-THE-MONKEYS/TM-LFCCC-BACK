"""Etiquetas: SKU automático, regra do código de barras e busca exata pelo leitor."""

from app.core.sku import is_valid_sku, next_sequence
from app.models.product import Product
from app.sku_tools import fix_invalid, invalid_products
from tests.conftest import product_payload

BASE = "/api/v1/products"


def _create(client, headers, **overrides):
    return client.post(BASE, json=product_payload(**overrides), headers=headers)


# ── Regra ─────────────────────────────────────────────────────────────────────


def test_sku_rule():
    assert is_valid_sku("CAM-0042")
    assert is_valid_sku("A1")
    assert not is_valid_sku("CAMISA AZUL")
    assert not is_valid_sku("CALÇA-01")
    assert not is_valid_sku("ABCDEFGHIJK")  # 11 caracteres
    assert not is_valid_sku("cam-1")  # minúsculas só depois de normalizar


def test_next_sequence_ignores_other_formats():
    assert next_sequence("CAM", ["CAM-001", "CAM-0041", "CAM-X", "CAL-0099"]) == 42
    assert next_sequence("CAM", []) == 1


# ── SKU automático ────────────────────────────────────────────────────────────


def test_create_without_sku_generates_by_category(client, admin_headers):
    payload = product_payload()
    payload.pop("sku")
    r1 = client.post(BASE, json=payload, headers=admin_headers)
    r2 = client.post(BASE, json=payload, headers=admin_headers)
    r3 = _create(client, admin_headers, sku="", category="calca")
    assert r1.status_code == r2.status_code == r3.status_code == 201
    assert r1.json()["data"]["sku"] == "CAM-0001"
    assert r2.json()["data"]["sku"] == "CAM-0002"
    assert r3.json()["data"]["sku"] == "CAL-0001"


def test_generated_sku_continues_after_manual_ones(client, admin_headers):
    assert _create(client, admin_headers, sku="cam-0041").status_code == 201
    r = _create(client, admin_headers, sku=None)
    assert r.json()["data"]["sku"] == "CAM-0042"


def test_create_with_invalid_sku_returns_422(client, admin_headers):
    for sku in ["CAMISA AZUL", "CALÇA-1", "ABCDEFGHIJK"]:
        assert _create(client, admin_headers, sku=sku).status_code == 422


def test_patch_keeps_legacy_sku_but_validates_new_one(client, admin_headers, db):
    created = _create(client, admin_headers, sku="LEG-1").json()["data"]
    db.query(Product).filter(Product.id == created["id"]).update({"sku": "CAMISA LEGADA"})
    db.commit()
    url = f"{BASE}/{created['id']}"
    # Reenviar o SKU legado (formulário inteiro) não pode quebrar a edição.
    r = client.patch(url, json={"sku": "CAMISA LEGADA", "name": "Novo nome"}, headers=admin_headers)
    assert r.status_code == 200
    # Trocar para um SKU fora da regra é bloqueado.
    r = client.patch(url, json={"sku": "OUTRO LEGADO"}, headers=admin_headers)
    assert r.status_code == 422
    r = client.patch(url, json={"sku": "cam-0100"}, headers=admin_headers)
    assert r.status_code == 200
    assert r.json()["data"]["sku"] == "CAM-0100"


# ── Busca exata (leitor) ──────────────────────────────────────────────────────


def test_by_sku_requires_auth(client):
    assert client.get(f"{BASE}/by-sku/CAM-0001").status_code == 401


def test_by_sku_finds_exact_and_normalizes(client, admin_headers, operator_headers):
    _create(client, admin_headers, sku="CAM-0007")
    _create(client, admin_headers, sku="CAM-00071")
    r = client.get(f"{BASE}/by-sku/%20cam-0007%20", headers=operator_headers)
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["sku"] == "CAM-0007"
    assert "costPrice" not in data


def test_by_sku_not_found(client, operator_headers):
    r = client.get(f"{BASE}/by-sku/NAO-EXISTE", headers=operator_headers)
    assert r.status_code == 404


def test_by_sku_returns_inactive_flagged(client, admin_headers, operator_headers):
    created = _create(client, admin_headers, sku="INA-1").json()["data"]
    client.delete(f"{BASE}/{created['id']}", headers=admin_headers)
    r = client.get(f"{BASE}/by-sku/INA-1", headers=operator_headers)
    assert r.status_code == 200
    assert r.json()["data"]["isActive"] is False


# ── Correção de SKUs antigos ──────────────────────────────────────────────────


def test_sku_tools_fix_renames_only_invalid(client, admin_headers, db):
    ok = _create(client, admin_headers, sku="CAM-0001").json()["data"]
    bad = _create(client, admin_headers, sku="BAD-1", category="vestido").json()["data"]
    db.query(Product).filter(Product.id == bad["id"]).update({"sku": "vestido longo"})
    db.commit()

    assert [p.id for p in invalid_products(db)] == [bad["id"]]
    changes = fix_invalid(db)
    db.commit()
    assert [(p.id, old, p.sku) for p, old in changes] == [(bad["id"], "vestido longo", "VES-0001")]
    assert invalid_products(db) == []
    assert db.get(Product, ok["id"]).sku == "CAM-0001"
