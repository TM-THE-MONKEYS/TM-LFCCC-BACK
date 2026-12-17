"""Fechamento da tela Caixa: várias peças de uma vez, como venda ou como doação.

Tudo acontece na mesma transação (UoW do request): se uma peça falhar (estoque,
inativa, desconto acima do limite), nada é gravado.
"""

import uuid
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy.orm import Session

from app.core.enums import DonationCategory, DonationDirection, ProductCategory
from app.core.money import quantize_money
from app.exceptions import (
    ConflictError,
    InsufficientStockError,
    NotFoundError,
    UnprocessableError,
)
from app.models.donation import Donation
from app.models.product import Product
from app.models.sale import Sale
from app.models.stock_adjustment import StockAdjustment
from app.models.user import User
from app.repositories.donation_repository import DonationRepository
from app.repositories.product_repository import ProductRepository
from app.repositories.sale_repository import SaleRepository
from app.schemas.checkout import CheckoutInput, CheckoutMode
from app.services.sale_service import SaleService

DONATION_DESCRIPTION_MAX = 2000

_DONATION_CATEGORY_BY_PRODUCT = {
    ProductCategory.calcado: DonationCategory.calcados,
    ProductCategory.acessorio: DonationCategory.acessorios,
    ProductCategory.outro: DonationCategory.outros,
}


def unit_price_for(product: Product) -> Decimal:
    """Preço que vale no caixa: promoção, se cadastrada; senão o preço cheio.

    Promoção zerada ou igual ao preço cheio não conta (mesma regra que a tela mostra).
    """
    promo = product.promo_price
    if promo is not None and Decimal("0") < promo < product.price:
        return quantize_money(promo)
    return quantize_money(product.price)


def donation_category_for(products: list[tuple[Product, int]]) -> DonationCategory:
    """Categoria da doação = a das peças em maior quantidade (roupas quando empata)."""
    counts: Counter[DonationCategory] = Counter()
    for product, qty in products:
        counts[_DONATION_CATEGORY_BY_PRODUCT.get(product.category, DonationCategory.roupas)] += qty
    top = counts.most_common()
    if len(top) > 1 and top[0][1] == top[1][1]:
        return DonationCategory.roupas
    return top[0][0]


class CheckoutResult:
    def __init__(
        self,
        *,
        checkout_id: str,
        mode: CheckoutMode,
        items_count: int,
        subtotal: Decimal,
        discount: Decimal,
        total: Decimal,
        amount_received: Decimal | None,
        change: Decimal | None,
        sales: list[Sale],
        donation: Donation | None,
    ) -> None:
        self.checkout_id = checkout_id
        self.mode = mode
        self.items_count = items_count
        self.subtotal = subtotal
        self.discount = discount
        self.total = total
        self.amount_received = amount_received
        self.change = change
        self.sales = sales
        self.donation = donation


class CheckoutService:
    def __init__(self, db: Session) -> None:
        self._db = db
        self._products = ProductRepository(db)
        self._sales = SaleRepository(db)
        self._donations = DonationRepository(db)

    def _load_items(self, data: CheckoutInput) -> list[tuple[Product, int]]:
        # Mesma peça bipada em linhas diferentes vira uma linha só.
        merged: dict[str, int] = {}
        for item in data.items:
            merged[item.product_id] = merged.get(item.product_id, 0) + item.quantity

        items: list[tuple[Product, int]] = []
        for product_id, qty in merged.items():
            product = self._products.get_by_id(product_id)
            if product is None:
                raise NotFoundError(f"Produto com id '{product_id}' não encontrado.")
            if not product.is_active:
                raise ConflictError(f"{product.name} ({product.sku}) está inativo.")
            if product.quantity < qty:
                raise InsufficientStockError(
                    f"Estoque insuficiente de {product.name} ({product.sku}). "
                    f"Disponível: {product.quantity}, solicitado: {qty}."
                )
            items.append((product, qty))
        return items

    def _take_stock(self, product: Product, qty: int) -> None:
        # Guarda atômica contra duas telas vendendo a última peça ao mesmo tempo.
        if not self._products.decrement_stock_atomic(product.id, qty):
            raise InsufficientStockError(
                f"Estoque insuficiente de {product.name} ({product.sku}). "
                "Outra venda levou a peça agora há pouco."
            )

    def close(self, data: CheckoutInput, *, actor: User) -> CheckoutResult:
        items = self._load_items(data)
        if data.mode == CheckoutMode.venda:
            return self._close_sale(data, items, actor)
        return self._close_donation(data, items, actor)

    def _close_sale(
        self, data: CheckoutInput, items: list[tuple[Product, int]], actor: User
    ) -> CheckoutResult:
        SaleService.check_discount(data.discount, actor.role)
        discount = quantize_money(data.discount)
        checkout_id = str(uuid.uuid4())
        now = datetime.now(UTC)

        sales: list[Sale] = []
        subtotal = Decimal("0.00")
        total = Decimal("0.00")
        for product, qty in items:
            unit = unit_price_for(product)
            line_total = SaleService.calculate_total(unit, qty, discount)
            subtotal += unit * qty
            total += line_total
            sale = Sale(
                id=str(uuid.uuid4()),
                product_id=product.id,
                product_name=product.name,
                product_sku=product.sku,
                quantity=qty,
                unit_price=unit,
                discount=discount,
                total=line_total,
                customer_name=data.customer_name,
                payment_method=data.payment_method,
                notes=data.notes,
                checkout_id=checkout_id,
                cancelled_at=None,
                created_at=now,
            )
            self._sales.create(sale)
            self._take_stock(product, qty)
            sales.append(sale)

        total = quantize_money(total)
        received: Decimal | None = None
        change: Decimal | None = None
        if data.amount_received is not None and data.payment_method == "dinheiro":
            received = quantize_money(data.amount_received)
            if received < total:
                raise UnprocessableError(
                    "O valor recebido é menor que o total da venda. Confira o troco."
                )
            change = quantize_money(received - total)

        return CheckoutResult(
            checkout_id=checkout_id,
            mode=CheckoutMode.venda,
            items_count=sum(qty for _, qty in items),
            subtotal=quantize_money(subtotal),
            discount=discount,
            total=total,
            amount_received=received,
            change=change,
            sales=sales,
            donation=None,
        )

    def _close_donation(
        self, data: CheckoutInput, items: list[tuple[Product, int]], actor: User
    ) -> CheckoutResult:
        checkout_id = str(uuid.uuid4())
        now = datetime.now(UTC)
        value = Decimal("0.00")
        lines: list[str] = []
        for product, qty in items:
            before = product.quantity
            self._take_stock(product, qty)
            value += unit_price_for(product) * qty
            lines.append(f"{qty}x {product.name} ({product.sku})")
            # Rastro de quem tirou a peça do estoque (a doação não tem vínculo com o produto).
            self._db.add(
                StockAdjustment(
                    id=str(uuid.uuid4()),
                    product_id=product.id,
                    product_name=product.name,
                    user_id=actor.id,
                    user_email=actor.email,
                    delta=-qty,
                    quantity_before=before,
                    quantity_after=before - qty,
                    reason="Doação pelo caixa",
                    created_at=now,
                )
            )

        description = "Doação pelo caixa: " + "; ".join(lines)
        if len(description) > DONATION_DESCRIPTION_MAX:
            description = description[: DONATION_DESCRIPTION_MAX - 1] + "…"

        donation = Donation(
            id=checkout_id,
            direction=DonationDirection.doada,
            donor_name=None,
            recipient_name=data.recipient_name,
            description=description,
            category=donation_category_for(items),
            product_type=None,
            # Valor das peças só como informação: aparece em "doações feitas", não no caixa.
            monetary_value=quantize_money(value),
            notes=data.notes or "",
            created_at=now,
        )
        self._donations.create(donation)

        return CheckoutResult(
            checkout_id=checkout_id,
            mode=CheckoutMode.doacao,
            items_count=sum(qty for _, qty in items),
            subtotal=quantize_money(value),
            discount=Decimal("0.00"),
            total=Decimal("0.00"),
            amount_received=None,
            change=None,
            sales=[],
            donation=donation,
        )
