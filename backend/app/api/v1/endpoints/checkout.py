from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_role
from app.api.openapi_responses import OPENAPI_ERRORS
from app.core.enums import UserRole
from app.models.user import User
from app.schemas.checkout import CheckoutInput, CheckoutMode, CheckoutResponse
from app.schemas.common import StandardResponse
from app.schemas.donation import DonationResponse
from app.schemas.sale import SaleResponse
from app.services.checkout_service import CheckoutService

router = APIRouter()


@router.post(
    "",
    response_model=StandardResponse[CheckoutResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Fechar o caixa: várias peças como venda ou doação",
    operation_id="close_checkout",
    responses=OPENAPI_ERRORS,
)
def close_checkout(
    data: CheckoutInput,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.admin, UserRole.operator)),
):
    result = CheckoutService(db).close(data, actor=current_user)
    message = (
        "Venda registrada com sucesso."
        if result.mode == CheckoutMode.venda
        else "Doação registrada com sucesso."
    )
    return StandardResponse(
        message=message,
        data=CheckoutResponse(
            checkout_id=result.checkout_id,
            mode=result.mode,
            items_count=result.items_count,
            subtotal=result.subtotal,
            discount=result.discount,
            total=result.total,
            amount_received=result.amount_received,
            change=result.change,
            sales=[SaleResponse.model_validate(s) for s in result.sales],
            donation=(
                DonationResponse.model_validate(result.donation) if result.donation else None
            ),
        ),
    )
