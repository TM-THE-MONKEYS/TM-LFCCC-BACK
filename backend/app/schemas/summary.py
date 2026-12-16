from app.core.money import MoneyDecimal
from app.schemas.common import CamelModel


class ProductSummary(CamelModel):
    """Contagens do catálogo ativo (produtos excluídos/inativos ficam de fora)."""

    active: int
    out_of_stock: int
    low_stock: int
    on_promo: int


class SalesSummary(CamelModel):
    """Vendas não canceladas: total geral e do dia (fuso APP_TIMEZONE)."""

    total_revenue: MoneyDecimal
    total_count: int
    today_revenue: MoneyDecimal
    today_count: int


class SummaryResponse(CamelModel):
    products: ProductSummary
    sales: SalesSummary
    low_stock_threshold: int
