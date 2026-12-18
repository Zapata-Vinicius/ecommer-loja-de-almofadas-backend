from typing import Literal
import uuid

from pydantic import BaseModel, ConfigDict

from app.models.order import FulfillmentStatus, PaymentStatus


class CheckoutResponseSchema(BaseModel):
    order_id: uuid.UUID
    provider: str
    external_payment_id: str
    checkout_url: str | None
    pix_qr_code: str | None


class WebhookAckResponse(BaseModel):
    status: Literal["processed", "ignored"]
    reason: str | None = None
    order_id: uuid.UUID
    payment_status: PaymentStatus
    fulfillment_status: FulfillmentStatus


class MockPaymentApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal[
        PaymentStatus.PAID,
        PaymentStatus.FAILED,
        PaymentStatus.REFUNDED,
    ] = PaymentStatus.PAID


class MercadoPagoPreferenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: uuid.UUID


class MercadoPagoPreferenceResponse(BaseModel):
    order_id: uuid.UUID
    preference_id: str
    checkout_url: str
    environment: Literal["sandbox", "production"]


class MercadoPagoWebhookResponse(BaseModel):
    status: Literal["processed", "ignored"]
    reason: str | None = None
    order_id: uuid.UUID | None = None
    payment_status: PaymentStatus | None = None
    fulfillment_status: FulfillmentStatus | None = None
