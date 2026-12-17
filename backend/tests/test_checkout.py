"""Tela Caixa: POST /api/v1/checkout (várias peças, venda ou doação)."""

from tests.conftest import product_payload

BASE = "/api/v1/checkout"


def _product(client, headers, **overrides):
    r = client.post("/api/v1/products", json=product_payload(**overrides), headers=headers)
    assert r.status_code == 201, r.text
    return r.json()["data"]


def _stock(client, headers, product_id):
    return client.get(f"/api/v1/products/{product_id}", headers=headers).json()["data"]["quantity"]


def _venda(items, **extra):
    body = {"mode": "venda", "items": items, "paymentMethod": "pix"}
    body.update(extra)
    return body


def test_checkout_requires_auth(client):
    assert client.post(BASE, json=_venda([])).status_code == 401


def test_venda_varias_pecas_com_promocao(client, admin_headers, operator_headers):
    cheia = _product(client, admin_headers, sku="CAM-0001", price=50.0, quantity=3)
    promo = _product(
        client, admin_headers, sku="CAL-0001", name="Calça", price=80.0, promoPrice=60.0
    )
    r = client.post(
        BASE,
        json=_venda(
            [
                {"productId": cheia["id"], "quantity": 1},
                {"productId": promo["id"], "quantity": 1},
                {"productId": cheia["id"], "quantity": 1},  # bipou de novo
            ]
        ),
        headers=operator_headers,
    )
    assert r.status_code == 201, r.text
    data = r.json()["data"]
    assert data["mode"] == "venda"
    assert data["itemsCount"] == 3
    assert data["subtotal"] == 160.0
    assert data["total"] == 160.0
    assert data["donation"] is None
    assert len(data["sales"]) == 2
    assert {s["checkoutId"] for s in data["sales"]} == {data["checkoutId"]}
    by_sku = {s["productSku"]: s for s in data["sales"]}
    assert by_sku["CAM-0001"]["quantity"] == 2
    assert by_sku["CAL-0001"]["unitPrice"] == 60.0
    assert _stock(client, admin_headers, cheia["id"]) == 1

    summary = client.get("/api/v1/summary", headers=admin_headers).json()["data"]
    assert summary["sales"]["todayRevenue"] == 160.0


def test_venda_desconto_geral_e_troco(client, admin_headers, operator_headers):
    p = _product(client, admin_headers, price=50.0)
    r = client.post(
        BASE,
        json=_venda(
            [{"productId": p["id"], "quantity": 2}],
            discount=10,
            paymentMethod="dinheiro",
            amountReceived=100,
        ),
        headers=operator_headers,
    )
    assert r.status_code == 201, r.text
    data = r.json()["data"]
    assert data["total"] == 90.0
    assert data["change"] == 10.0
    assert data["sales"][0]["discount"] == 10.0


def test_valor_recebido_menor_que_total(client, admin_headers, operator_headers):
    p = _product(client, admin_headers, price=50.0)
    r = client.post(
        BASE,
        json=_venda(
            [{"productId": p["id"], "quantity": 1}], paymentMethod="dinheiro", amountReceived=20
        ),
        headers=operator_headers,
    )
    assert r.status_code == 422
    assert _stock(client, admin_headers, p["id"]) == 10


def test_voluntaria_respeita_limite_de_desconto(client, admin_headers, operator_headers):
    p = _product(client, admin_headers)
    body = _venda([{"productId": p["id"], "quantity": 1}], discount=50)
    assert client.post(BASE, json=body, headers=operator_headers).status_code == 403
    assert client.post(BASE, json=body, headers=admin_headers).status_code == 201


def test_venda_exige_forma_de_pagamento(client, admin_headers, operator_headers):
    p = _product(client, admin_headers)
    body = {"mode": "venda", "items": [{"productId": p["id"], "quantity": 1}]}
    assert client.post(BASE, json=body, headers=operator_headers).status_code == 422


def test_estoque_insuficiente_nao_grava_nada(client, admin_headers, operator_headers):
    ok = _product(client, admin_headers, sku="CAM-0001", quantity=5)
    pouco = _product(client, admin_headers, sku="CAM-0002", quantity=1)
    r = client.post(
        BASE,
        json=_venda(
            [{"productId": ok["id"], "quantity": 1}, {"productId": pouco["id"], "quantity": 2}]
        ),
        headers=operator_headers,
    )
    assert r.status_code == 409, r.text
    assert "CAM-0002" in r.json()["message"]
    assert _stock(client, admin_headers, ok["id"]) == 5
    assert client.get("/api/v1/sales", headers=admin_headers).json()["meta"]["total"] == 0


def test_produto_inativo_recusado(client, db, admin_headers, operator_headers):
    from app.models.product import Product

    p = _product(client, admin_headers)
    db.get(Product, p["id"]).is_active = False
    db.commit()
    r = client.post(
        BASE, json=_venda([{"productId": p["id"], "quantity": 1}]), headers=operator_headers
    )
    assert r.status_code == 409


def test_doacao_baixa_estoque_e_nao_soma_no_caixa(client, admin_headers, operator_headers):
    p = _product(client, admin_headers, sku="CAM-0001", price=40.0, quantity=4)
    s = _product(
        client, admin_headers, sku="CAF-0001", name="Tênis", category="calcado", price=30.0
    )
    r = client.post(
        BASE,
        json={
            "mode": "doacao",
            "items": [{"productId": p["id"], "quantity": 2}, {"productId": s["id"], "quantity": 1}],
            "recipientName": "Abrigo Canoas",
        },
        headers=operator_headers,
    )
    assert r.status_code == 201, r.text
    data = r.json()["data"]
    assert data["mode"] == "doacao"
    assert data["total"] == 0.0
    assert data["subtotal"] == 110.0
    assert data["sales"] == []
    donation = data["donation"]
    assert donation["direction"] == "doada"
    assert donation["category"] == "roupas"
    assert donation["monetaryValue"] == 110.0
    assert donation["recipientName"] == "Abrigo Canoas"
    assert "2x Produto de Teste (CAM-0001)" in donation["description"]
    assert _stock(client, admin_headers, p["id"]) == 2

    summary = client.get("/api/v1/summary", headers=admin_headers).json()["data"]
    assert summary["sales"]["todayRevenue"] == 0.0
    assert summary["sales"]["todayCount"] == 0

    # A doação continua só visível para o admin na tela Doações.
    assert client.get("/api/v1/donations", headers=operator_headers).status_code == 403
    assert client.get("/api/v1/donations", headers=admin_headers).json()["meta"]["total"] == 1


def test_doacao_nao_aceita_desconto(client, admin_headers, operator_headers):
    p = _product(client, admin_headers)
    r = client.post(
        BASE,
        json={"mode": "doacao", "items": [{"productId": p["id"], "quantity": 1}], "discount": 10},
        headers=operator_headers,
    )
    assert r.status_code == 422


def test_cancelar_venda_inteira_devolve_estoque(client, admin_headers, operator_headers):
    a = _product(client, admin_headers, sku="CAM-0001", quantity=5)
    b = _product(client, admin_headers, sku="CAM-0002", quantity=5)
    data = client.post(
        BASE,
        json=_venda([{"productId": a["id"], "quantity": 2}, {"productId": b["id"], "quantity": 1}]),
        headers=operator_headers,
    ).json()["data"]
    url = f"/api/v1/sales/checkout/{data['checkoutId']}/cancel"

    assert client.post(url, headers=operator_headers).status_code == 403
    r = client.post(url, headers=admin_headers)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["cancelledCount"] == 2
    assert _stock(client, admin_headers, a["id"]) == 5
    assert _stock(client, admin_headers, b["id"]) == 5
    assert client.post(url, headers=admin_headers).status_code == 409


def test_cancelar_peca_avulsa_e_depois_a_venda(client, admin_headers, operator_headers):
    a = _product(client, admin_headers, sku="CAM-0001", quantity=5)
    b = _product(client, admin_headers, sku="CAM-0002", quantity=5)
    data = client.post(
        BASE,
        json=_venda([{"productId": a["id"], "quantity": 1}, {"productId": b["id"], "quantity": 1}]),
        headers=operator_headers,
    ).json()["data"]
    first = data["sales"][0]
    assert (
        client.post(f"/api/v1/sales/{first['id']}/cancel", headers=admin_headers).status_code == 200
    )
    r = client.post(f"/api/v1/sales/checkout/{data['checkoutId']}/cancel", headers=admin_headers)
    assert r.status_code == 200
    assert _stock(client, admin_headers, a["id"]) == 5
    assert _stock(client, admin_headers, b["id"]) == 5


def test_cancelar_venda_inexistente(client, admin_headers):
    r = client.post(
        "/api/v1/sales/checkout/00000000-0000-0000-0000-000000000000/cancel",
        headers=admin_headers,
    )
    assert r.status_code == 404


def test_promocao_zerada_nao_conta(client, admin_headers, operator_headers):
    p = _product(client, admin_headers, price=50.0, promoPrice=0)
    r = client.post(
        BASE, json=_venda([{"productId": p["id"], "quantity": 1}]), headers=operator_headers
    )
    assert r.status_code == 201, r.text
    assert r.json()["data"]["total"] == 50.0
