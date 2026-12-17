from __future__ import annotations

from decimal import Decimal
from enum import StrEnum

from pydantic import Field, model_validator

from app.core.enums import PaymentMethod
from app.core.money import MoneyDecimal
from app.schemas.common import CamelModel
from app.schemas.donation import DonationResponse
from app.schemas.sale import SaleResponse

MAX_CHECKOUT_ITEMS = 100


class CheckoutMode(StrEnum):
    venda = "venda"
    doacao = "doacao"


class CheckoutItemInput(CamelModel):
    product_id: str = Field(min_length=1, max_length=36)
    quantity: int = Field(gt=0, le=1000)


class CheckoutInput(CamelModel):
    """Fechamento da tela Caixa: várias peças, como venda ou como doação.

    O preço de cada peça vem do produto (promoção, se houver). Na venda, `discount`
    é um % aplicado a todas as peças (com o mesmo limite da voluntária da venda avulsa).
    """

    mode: CheckoutMode
    items: list[CheckoutItemInput] = Field(min_length=1, max_length=MAX_CHECKOUT_ITEMS)
    discount: MoneyDecimal = Field(default=Decimal("0.00"), ge=Decimal("0"), le=Decimal("100"))
    payment_method: PaymentMethod | None = None
    # Só para dinheiro: quanto a cliente entregou (a resposta traz o troco).
    amount_received: MoneyDecimal | None = Field(default=None, ge=Decimal("0"))
    customer_name: str | None = Field(default=None, max_length=255)
    recipient_name: str | None = Field(default=None, max_length=255)
    notes: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _rules_by_mode(self) -> CheckoutInput:
        if self.mode == CheckoutMode.venda and self.payment_method is None:
            raise ValueError("Escolha a forma de pagamento para fechar a venda.")
        if self.mode == CheckoutMode.doacao and self.discount > 0:
            raise ValueError("Doação não tem desconto.")
        return self


class CheckoutResponse(CamelModel):
    checkout_id: str
    mode: CheckoutMode
    items_count: int
    # Soma das peças pelo preço de cada uma (promoção já aplicada), antes do desconto geral.
    subtotal: MoneyDecimal
    discount: MoneyDecimal
    # Venda: valor que entra no caixa. Doação: sempre 0.
    total: MoneyDecimal
    amount_received: MoneyDecimal | None = None
    change: MoneyDecimal | None = None
    sales: list[SaleResponse] = Field(default_factory=list)
    donation: DonationResponse | None = None


class CheckoutCancelResponse(CamelModel):
    checkout_id: str
    cancelled_count: int
    sales: list[SaleResponse]
