"""Resumo da tela Vender/Estoque, calculado no banco (não depende de paginação)."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, and_, case, func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.money import quantize_money
from app.models.product import Product
from app.models.sale import Sale
from app.schemas.summary import ProductSummary, SalesSummary, SummaryResponse

LOW_STOCK_THRESHOLD = 5


def today_bounds_utc(now: datetime | None = None) -> tuple[datetime, datetime]:
    """[início, fim) do dia corrente em APP_TIMEZONE, convertidos para UTC."""
    tz = ZoneInfo(get_settings().APP_TIMEZONE)
    local_now = (now or datetime.now(UTC)).astimezone(tz)
    start_local = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(UTC), end_local.astimezone(UTC)


def _count_if(condition: ColumnElement[bool]) -> ColumnElement[int]:
    return func.coalesce(func.sum(case((condition, 1), else_=0)), 0)


class SummaryService:
    def __init__(self, db: Session) -> None:
        self._db = db

    def get_summary(self, now: datetime | None = None) -> SummaryResponse:
        active = Product.is_active.is_(True)
        prod = self._db.execute(
            select(
                _count_if(active),
                _count_if(and_(active, Product.quantity == 0)),
                _count_if(
                    and_(
                        active,
                        Product.quantity > 0,
                        Product.quantity <= LOW_STOCK_THRESHOLD,
                    )
                ),
                _count_if(
                    and_(
                        active,
                        Product.promo_price.is_not(None),
                        Product.promo_price < Product.price,
                    )
                ),
            )
        ).one()

        start, end = today_bounds_utc(now)
        is_today = and_(Sale.created_at >= start, Sale.created_at < end)
        sales = self._db.execute(
            select(
                func.coalesce(func.sum(Sale.total), 0),
                func.count(Sale.id),
                func.coalesce(func.sum(case((is_today, Sale.total), else_=0)), 0),
                _count_if(is_today),
            ).where(Sale.cancelled_at.is_(None))
        ).one()

        return SummaryResponse(
            products=ProductSummary(
                active=int(prod[0]),
                out_of_stock=int(prod[1]),
                low_stock=int(prod[2]),
                on_promo=int(prod[3]),
            ),
            sales=SalesSummary(
                total_revenue=quantize_money(sales[0]),
                total_count=int(sales[1]),
                today_revenue=quantize_money(sales[2]),
                today_count=int(sales[3]),
            ),
            low_stock_threshold=LOW_STOCK_THRESHOLD,
        )
