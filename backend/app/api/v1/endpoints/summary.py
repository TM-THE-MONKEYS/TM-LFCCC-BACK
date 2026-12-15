from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db
from app.api.openapi_responses import OPENAPI_ERRORS
from app.models.user import User
from app.schemas.common import StandardResponse
from app.schemas.summary import SummaryResponse
from app.services.summary_service import SummaryService

router = APIRouter()


@router.get(
    "",
    response_model=StandardResponse[SummaryResponse],
    summary="Resumo de produtos e vendas (cartões da tela Vender/Estoque)",
    operation_id="get_summary",
    responses={401: OPENAPI_ERRORS[401]},
)
def get_summary(
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    return StandardResponse(
        message="Resumo gerado com sucesso.", data=SummaryService(db).get_summary()
    )
