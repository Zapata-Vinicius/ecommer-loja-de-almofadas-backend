from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.api.deps import require_customer
from app.core.csrf import trusted_request_origin
from app.db.session import get_db
from app.models.user import User
from app.schemas.payment import (
    MercadoPagoPreferenceRequest,
    MercadoPagoPreferenceResponse,
)
from app.services import payment_service
from app.services.payment import (
    MercadoPagoPaymentProvider,
    get_mercadopago_provider_dep,
)

router = APIRouter(prefix="/payments", tags=["payments"])


@router.post(
    "/mercadopago/preference",
    response_model=MercadoPagoPreferenceResponse,
)
def create_mercadopago_preference(
    payload: MercadoPagoPreferenceRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_customer),
    mp_provider: MercadoPagoPaymentProvider = Depends(get_mercadopago_provider_dep),
) -> MercadoPagoPreferenceResponse:
    return payment_service.create_mercadopago_preference(
        db,
        user=current_user,
        order_id=payload.order_id,
        mp_provider=mp_provider,
        return_frontend_url=trusted_request_origin(request),
    )
