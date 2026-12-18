from datetime import date, datetime
import enum
from typing import Literal
import uuid

from pydantic import BaseModel

from app.models.order import PaymentStatus


class FinancePeriod(str, enum.Enum):
    TODAY = "today"
    LAST_7_DAYS = "7d"
    LAST_30_DAYS = "30d"
    CURRENT_MONTH = "current_month"
    PREVIOUS_MONTH = "previous_month"
    CUSTOM = "custom"


class FinanceTransactionStatusFilter(str, enum.Enum):
    ALL = "ALL"
    PAID = "PAID"
    PENDING = "PENDING"
    FAILED = "FAILED"
    REFUNDED = "REFUNDED"


class FinanceKpisResponse(BaseModel):
    gross_revenue_cents: int
    products_revenue_cents: int
    shipping_revenue_cents: int
    discount_cents: int
    refunded_cents: int
    refunded_count: int
    refund_rate_orders_pct: float
    refund_rate_revenue_pct: float
    net_revenue_cents: int
    average_ticket_cents: int
    paid_count: int
    pending_count: int
    pending_cents: int
    failed_count: int
    failed_cents: int


class FinanceTimeseriesPointResponse(BaseModel):
    label: str
    date: str
    paid_cents: int
    refunded_cents: int
    paid_count: int
    refunded_count: int


class FinanceStatusBreakdownItemResponse(BaseModel):
    status: PaymentStatus
    count: int
    total_cents: int


class FinanceTopSoldProductResponse(BaseModel):
    product_id: uuid.UUID
    product_name: str
    units: int
    revenue_cents: int


class FinanceTopRefundedProductResponse(BaseModel):
    product_id: uuid.UUID
    product_name: str
    units: int
    refunded_cents: int


class FinanceSummaryResponse(BaseModel):
    period: FinancePeriod
    start_date: date
    end_date: date
    timezone: str
    date_reference: Literal["paid_at_or_created_at"]
    granularity: Literal["day", "month"]
    kpis: FinanceKpisResponse
    timeseries: list[FinanceTimeseriesPointResponse]
    status_breakdown: list[FinanceStatusBreakdownItemResponse]
    top_sold_products: list[FinanceTopSoldProductResponse]
    top_refunded_products: list[FinanceTopRefundedProductResponse]


class FinanceTransactionItemResponse(BaseModel):
    order_id: uuid.UUID
    created_at: datetime
    paid_at: datetime | None
    customer_name: str
    customer_email: str
    items_count: int
    products_cents: int
    shipping_cents: int
    total_cents: int
    payment_status: PaymentStatus


class FinanceTransactionsResponse(BaseModel):
    period: FinancePeriod
    start_date: date
    end_date: date
    timezone: str
    date_reference: Literal["paid_at_or_created_at"]
    items: list[FinanceTransactionItemResponse]
    total: int
    page: int
    page_size: int
    total_pages: int
