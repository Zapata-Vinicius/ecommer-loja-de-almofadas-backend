"""Regras de negócio do módulo Financeiro do Painel Admin (Etapa 9)."""

from collections.abc import Iterator
import csv
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import io
import math
from typing import Any, Literal
import unicodedata
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status
from sqlalchemy import Date, String, case, cast, func, or_, select
from sqlalchemy.orm import Session

from app.models.order import Order, OrderItem, PaymentStatus
from app.models.product import Product
from app.models.user import User
from app.schemas.admin_finance import (
    FinanceKpisResponse,
    FinancePeriod,
    FinanceStatusBreakdownItemResponse,
    FinanceSummaryResponse,
    FinanceTimeseriesPointResponse,
    FinanceTopRefundedProductResponse,
    FinanceTopSoldProductResponse,
    FinanceTransactionItemResponse,
    FinanceTransactionsResponse,
    FinanceTransactionStatusFilter,
)

FINANCE_TIMEZONE = "America/Sao_Paulo"
SAO_PAULO_TZ = ZoneInfo(FINANCE_TIMEZONE)
DATE_REFERENCE: Literal["paid_at_or_created_at"] = "paid_at_or_created_at"

MAX_PERIOD_DAYS = 366
DAILY_GRANULARITY_MAX_DAYS = 62
MAX_EXPORT_ROWS = 10_000
EXPORT_BATCH_SIZE = 500

STATUS_BREAKDOWN_ORDER: tuple[PaymentStatus, ...] = (
    PaymentStatus.PAID,
    PaymentStatus.PENDING,
    PaymentStatus.FAILED,
    PaymentStatus.REFUNDED,
)

CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n")


@dataclass(frozen=True)
class ResolvedPeriod:
    period: FinancePeriod
    start_date: date
    end_date: date
    start_utc: datetime
    end_exclusive_utc: datetime
    granularity: Literal["day", "month"]


def _error(status_code: int, code: str, message: str, **extra: Any) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message, **extra},
    )


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _round_int_div(numerator: int, denominator: int) -> int:
    if denominator <= 0:
        return 0
    return int(
        (Decimal(numerator) / Decimal(denominator)).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
    )


def _round_pct(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return 0.0
    return float(
        (Decimal(numerator * 100) / Decimal(denominator)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    )


def _format_brl_csv(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    abs_cents = abs(cents)
    return f"{sign}{abs_cents // 100},{abs_cents % 100:02d}"


def sanitize_csv_cell(value: str) -> str:
    for char in unicodedata.normalize("NFKC", value):
        if char in CSV_FORMULA_PREFIXES:
            return "'" + value
        if not char.isspace() and unicodedata.category(char) not in {"Cc", "Cf"}:
            break
    return value


def resolve_period(
    period: FinancePeriod,
    start_date: date | None = None,
    end_date: date | None = None,
    *,
    today_override: date | None = None,
) -> ResolvedPeriod:
    if end_date == date.max:
        raise _error(422, "invalid_end_date", "end_date must be earlier than 9999-12-31")

    today_brt = today_override or datetime.now(SAO_PAULO_TZ).date()

    if period == FinancePeriod.TODAY:
        resolved_start = today_brt
        resolved_end = today_brt
    elif period == FinancePeriod.LAST_7_DAYS:
        resolved_start = today_brt - timedelta(days=6)
        resolved_end = today_brt
    elif period == FinancePeriod.LAST_30_DAYS:
        resolved_start = today_brt - timedelta(days=29)
        resolved_end = today_brt
    elif period == FinancePeriod.CURRENT_MONTH:
        resolved_start = date(today_brt.year, today_brt.month, 1)
        resolved_end = today_brt
    elif period == FinancePeriod.PREVIOUS_MONTH:
        first_of_current = date(today_brt.year, today_brt.month, 1)
        resolved_end = first_of_current - timedelta(days=1)
        resolved_start = date(resolved_end.year, resolved_end.month, 1)
    elif period == FinancePeriod.CUSTOM:
        if start_date is None or end_date is None:
            raise _error(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "custom_period_requires_dates",
                "start_date and end_date are required when period is custom",
            )
        resolved_start = start_date
        resolved_end = end_date
    else:
        raise _error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "invalid_period",
            "Invalid period preset",
        )

    if resolved_start > resolved_end:
        raise _error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "invalid_date_range",
            "start_date must be less than or equal to end_date",
        )

    total_days = (resolved_end - resolved_start).days + 1
    if total_days > MAX_PERIOD_DAYS:
        raise _error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "period_range_too_large",
            f"Period range cannot exceed {MAX_PERIOD_DAYS} days",
            max_days=MAX_PERIOD_DAYS,
        )

    start_local = datetime(
        resolved_start.year,
        resolved_start.month,
        resolved_start.day,
        0,
        0,
        0,
        tzinfo=SAO_PAULO_TZ,
    )
    next_day = resolved_end + timedelta(days=1)
    end_exclusive_local = datetime(
        next_day.year,
        next_day.month,
        next_day.day,
        0,
        0,
        0,
        tzinfo=SAO_PAULO_TZ,
    )
    granularity: Literal["day", "month"] = (
        "day" if total_days <= DAILY_GRANULARITY_MAX_DAYS else "month"
    )

    return ResolvedPeriod(
        period=period,
        start_date=resolved_start,
        end_date=resolved_end,
        start_utc=start_local.astimezone(timezone.utc),
        end_exclusive_utc=end_exclusive_local.astimezone(timezone.utc),
        granularity=granularity,
    )


def _reference_timestamp() -> Any:
    return func.coalesce(Order.paid_at, Order.created_at)


def _period_conditions(resolved: ResolvedPeriod) -> list[Any]:
    ref_ts = _reference_timestamp()
    return [
        ref_ts >= resolved.start_utc,
        ref_ts < resolved.end_exclusive_utc,
    ]


def validate_search(search: str | None) -> None:
    if search and "\x00" in search:
        raise _error(422, "invalid_search", "search cannot contain NUL")


def _transaction_filter_conditions(
    resolved: ResolvedPeriod,
    *,
    status_filter: FinanceTransactionStatusFilter,
    search: str | None,
) -> list[Any]:
    validate_search(search)
    conditions = _period_conditions(resolved)
    if status_filter != FinanceTransactionStatusFilter.ALL:
        conditions.append(Order.payment_status == PaymentStatus(status_filter.value))

    if search is not None and search.strip():
        query_text = search.strip()
        pattern = f"%{_escape_like(query_text)}%"
        conditions.append(
            or_(
                cast(Order.id, String).ilike(pattern, escape="\\"),
                User.name.ilike(pattern, escape="\\"),
                User.email.ilike(pattern, escape="\\"),
            )
        )
    return conditions


def _iter_months(start: date, end: date) -> Iterator[date]:
    year, month = start.year, start.month
    end_ym = (end.year, end.month)
    while (year, month) <= end_ym:
        yield date(year, month, 1)
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1


def _build_timeseries(
    db: Session,
    resolved: ResolvedPeriod,
    period_conditions: list[Any],
) -> list[FinanceTimeseriesPointResponse]:
    ref_ts = _reference_timestamp()
    local_ts = func.timezone(FINANCE_TIMEZONE, ref_ts)
    if resolved.granularity == "day":
        bucket_expr = cast(local_ts, Date)
    else:
        bucket_expr = cast(func.date_trunc("month", local_ts), Date)

    rows = db.execute(
        select(
            bucket_expr.label("bucket"),
            func.coalesce(
                func.sum(
                    case(
                        (Order.payment_status == PaymentStatus.PAID, Order.total_cents),
                        else_=0,
                    )
                ),
                0,
            ).label("paid_cents"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            Order.payment_status == PaymentStatus.REFUNDED,
                            Order.total_cents,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("refunded_cents"),
            func.coalesce(
                func.sum(
                    case((Order.payment_status == PaymentStatus.PAID, 1), else_=0)
                ),
                0,
            ).label("paid_count"),
            func.coalesce(
                func.sum(
                    case((Order.payment_status == PaymentStatus.REFUNDED, 1), else_=0)
                ),
                0,
            ).label("refunded_count"),
        )
        .where(
            *period_conditions,
            Order.payment_status.in_([PaymentStatus.PAID, PaymentStatus.REFUNDED]),
        )
        .group_by(bucket_expr)
        .order_by(bucket_expr.asc())
    ).all()

    by_bucket: dict[date, tuple[int, int, int, int]] = {
        row.bucket: (
            int(row.paid_cents),
            int(row.refunded_cents),
            int(row.paid_count),
            int(row.refunded_count),
        )
        for row in rows
    }

    points: list[FinanceTimeseriesPointResponse] = []
    if resolved.granularity == "day":
        current = resolved.start_date
        while current <= resolved.end_date:
            paid_cents, refunded_cents, paid_count, refunded_count = by_bucket.get(
                current, (0, 0, 0, 0)
            )
            points.append(
                FinanceTimeseriesPointResponse(
                    label=current.strftime("%d/%m"),
                    date=current.isoformat(),
                    paid_cents=paid_cents,
                    refunded_cents=refunded_cents,
                    paid_count=paid_count,
                    refunded_count=refunded_count,
                )
            )
            current += timedelta(days=1)
    else:
        for month_start in _iter_months(resolved.start_date, resolved.end_date):
            paid_cents, refunded_cents, paid_count, refunded_count = by_bucket.get(
                month_start, (0, 0, 0, 0)
            )
            points.append(
                FinanceTimeseriesPointResponse(
                    label=month_start.strftime("%m/%Y"),
                    date=month_start.strftime("%Y-%m"),
                    paid_cents=paid_cents,
                    refunded_cents=refunded_cents,
                    paid_count=paid_count,
                    refunded_count=refunded_count,
                )
            )
    return points


def _query_product_ranking(
    db: Session,
    period_conditions: list[Any],
    payment_status: PaymentStatus,
) -> list[tuple[Any, str, int, int]]:
    units_expr = func.coalesce(func.sum(OrderItem.quantity), 0).label("units")
    amount_expr = func.coalesce(
        func.sum(OrderItem.quantity * OrderItem.unit_price_cents), 0
    ).label("amount_cents")

    rows = db.execute(
        select(
            OrderItem.product_id,
            Product.name.label("product_name"),
            units_expr,
            amount_expr,
        )
        .join(Order, OrderItem.order_id == Order.id)
        .join(Product, OrderItem.product_id == Product.id)
        .where(
            *period_conditions,
            Order.payment_status == payment_status,
        )
        .group_by(OrderItem.product_id, Product.name)
        .order_by(units_expr.desc(), amount_expr.desc(), Product.name.asc())
        .limit(5)
    ).all()

    return [
        (row.product_id, row.product_name, int(row.units), int(row.amount_cents))
        for row in rows
    ]


def get_finance_summary(
    db: Session,
    *,
    period: FinancePeriod = FinancePeriod.LAST_30_DAYS,
    start_date: date | None = None,
    end_date: date | None = None,
) -> FinanceSummaryResponse:
    resolved = resolve_period(period, start_date, end_date)
    period_conditions = _period_conditions(resolved)

    status_rows = db.execute(
        select(
            Order.payment_status,
            func.count(Order.id).label("order_count"),
            func.coalesce(func.sum(Order.subtotal_cents), 0).label("subtotal_cents"),
            func.coalesce(func.sum(Order.shipping_cents), 0).label("shipping_cents"),
            func.coalesce(func.sum(Order.total_cents), 0).label("total_cents"),
        )
        .where(*period_conditions)
        .group_by(Order.payment_status)
    ).all()

    agg_by_status: dict[PaymentStatus, tuple[int, int, int, int]] = {
        row.payment_status: (
            int(row.order_count),
            int(row.subtotal_cents),
            int(row.shipping_cents),
            int(row.total_cents),
        )
        for row in status_rows
    }

    paid_count, paid_subtotal, paid_shipping, paid_total = agg_by_status.get(
        PaymentStatus.PAID, (0, 0, 0, 0)
    )
    refunded_count, refunded_subtotal, refunded_shipping, refunded_total = (
        agg_by_status.get(PaymentStatus.REFUNDED, (0, 0, 0, 0))
    )
    pending_count, _, _, pending_total = agg_by_status.get(
        PaymentStatus.PENDING, (0, 0, 0, 0)
    )
    failed_count, _, _, failed_total = agg_by_status.get(
        PaymentStatus.FAILED, (0, 0, 0, 0)
    )

    gross_revenue_cents = paid_total + refunded_total
    products_revenue_cents = paid_subtotal + refunded_subtotal
    shipping_revenue_cents = paid_shipping + refunded_shipping
    discount_cents = 0
    refunded_cents = refunded_total
    net_revenue_cents = gross_revenue_cents - refunded_cents

    kpis = FinanceKpisResponse(
        gross_revenue_cents=gross_revenue_cents,
        products_revenue_cents=products_revenue_cents,
        shipping_revenue_cents=shipping_revenue_cents,
        discount_cents=discount_cents,
        refunded_cents=refunded_cents,
        refunded_count=refunded_count,
        refund_rate_orders_pct=_round_pct(refunded_count, paid_count + refunded_count),
        refund_rate_revenue_pct=_round_pct(refunded_cents, gross_revenue_cents),
        net_revenue_cents=net_revenue_cents,
        average_ticket_cents=_round_int_div(net_revenue_cents, paid_count),
        paid_count=paid_count,
        pending_count=pending_count,
        pending_cents=pending_total,
        failed_count=failed_count,
        failed_cents=failed_total,
    )

    status_breakdown = [
        FinanceStatusBreakdownItemResponse(
            status=st,
            count=agg_by_status.get(st, (0, 0, 0, 0))[0],
            total_cents=agg_by_status.get(st, (0, 0, 0, 0))[3],
        )
        for st in STATUS_BREAKDOWN_ORDER
    ]

    timeseries = _build_timeseries(db, resolved, period_conditions)

    top_sold_products = [
        FinanceTopSoldProductResponse(
            product_id=pid,
            product_name=name,
            units=units,
            revenue_cents=amount,
        )
        for pid, name, units, amount in _query_product_ranking(
            db, period_conditions, PaymentStatus.PAID
        )
    ]

    top_refunded_products = [
        FinanceTopRefundedProductResponse(
            product_id=pid,
            product_name=name,
            units=units,
            refunded_cents=amount,
        )
        for pid, name, units, amount in _query_product_ranking(
            db, period_conditions, PaymentStatus.REFUNDED
        )
    ]

    return FinanceSummaryResponse(
        period=resolved.period,
        start_date=resolved.start_date,
        end_date=resolved.end_date,
        timezone=FINANCE_TIMEZONE,
        date_reference=DATE_REFERENCE,
        granularity=resolved.granularity,
        kpis=kpis,
        timeseries=timeseries,
        status_breakdown=status_breakdown,
        top_sold_products=top_sold_products,
        top_refunded_products=top_refunded_products,
    )


def _transactions_base_query(conditions: list[Any], *, limit: int, offset: int = 0) -> Any:
    ref_ts = _reference_timestamp()
    page = (
        select(
            ref_ts.label("reference_at"),
            Order.id.label("order_id"),
            Order.created_at.label("created_at"),
            Order.paid_at.label("paid_at"),
            User.name.label("customer_name"),
            User.email.label("customer_email"),
            Order.subtotal_cents.label("products_cents"),
            Order.shipping_cents.label("shipping_cents"),
            Order.total_cents.label("total_cents"),
            Order.payment_status.label("payment_status"),
        )
        .join(User, Order.user_id == User.id)
        .where(*conditions)
        .order_by(ref_ts.desc(), Order.created_at.desc(), Order.id.desc())
        .offset(offset)
        .limit(limit)
        .cte("page_orders")
    )
    items = (
        select(OrderItem.order_id, func.sum(OrderItem.quantity).label("items_count"))
        .where(OrderItem.order_id.in_(select(page.c.order_id)))
        .group_by(OrderItem.order_id)
        .subquery()
    )
    return (
        select(page, func.coalesce(items.c.items_count, 0).label("items_count"))
        .outerjoin(items, items.c.order_id == page.c.order_id)
        .order_by(page.c.reference_at.desc(), page.c.created_at.desc(), page.c.order_id.desc())
    )


def list_finance_transactions(
    db: Session,
    *,
    period: FinancePeriod = FinancePeriod.LAST_30_DAYS,
    start_date: date | None = None,
    end_date: date | None = None,
    status_filter: FinanceTransactionStatusFilter = FinanceTransactionStatusFilter.ALL,
    search: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> FinanceTransactionsResponse:
    resolved = resolve_period(period, start_date, end_date)
    conditions = _transaction_filter_conditions(
        resolved, status_filter=status_filter, search=search
    )

    count_stmt = (
        select(func.count(Order.id))
        .select_from(Order)
        .join(User, Order.user_id == User.id)
        .where(*conditions)
    )
    total = int(db.scalar(count_stmt) or 0)
    total_pages = math.ceil(total / page_size) if total > 0 else 0

    rows = db.execute(
        _transactions_base_query(conditions, limit=page_size, offset=(page - 1) * page_size)
    ).all()

    items = [
        FinanceTransactionItemResponse(
            order_id=row.order_id,
            created_at=row.created_at,
            paid_at=row.paid_at,
            customer_name=row.customer_name,
            customer_email=row.customer_email,
            items_count=int(row.items_count),
            products_cents=int(row.products_cents),
            shipping_cents=int(row.shipping_cents),
            total_cents=int(row.total_cents),
            payment_status=row.payment_status,
        )
        for row in rows
    ]

    return FinanceTransactionsResponse(
        period=resolved.period,
        start_date=resolved.start_date,
        end_date=resolved.end_date,
        timezone=FINANCE_TIMEZONE,
        date_reference=DATE_REFERENCE,
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )


def export_finance_csv(
    db: Session,
    *,
    period: FinancePeriod = FinancePeriod.LAST_30_DAYS,
    start_date: date | None = None,
    end_date: date | None = None,
    status_filter: FinanceTransactionStatusFilter = FinanceTransactionStatusFilter.ALL,
    search: str | None = None,
) -> tuple[Iterator[bytes], str]:
    resolved = resolve_period(period, start_date, end_date)
    conditions = _transaction_filter_conditions(
        resolved, status_filter=status_filter, search=search
    )
    filename = (
        f"financeiro-{resolved.start_date.isoformat()}"
        f"-a-{resolved.end_date.isoformat()}.csv"
    )
    overflow = (
        select(Order.id)
        .join(User, Order.user_id == User.id)
        .where(*conditions)
        .offset(MAX_EXPORT_ROWS)
        .limit(1)
    )
    if db.scalar(overflow) is not None:
        raise _error(
            422,
            "export_limit_exceeded",
            f"Limite de {MAX_EXPORT_ROWS} pedidos excedido. Reduza o período ou refine os filtros.",
            max_rows=MAX_EXPORT_ROWS,
        )
    stmt = _transactions_base_query(conditions, limit=MAX_EXPORT_ROWS).execution_options(
        yield_per=EXPORT_BATCH_SIZE, stream_results=True
    )

    def _stream() -> Iterator[bytes]:
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")
        buf.write("\ufeff")
        writer.writerow(
            [
                "Pedido",
                "Data",
                "Cliente",
                "E-mail",
                "Itens",
                "Produtos (R$)",
                "Frete (R$)",
                "Total (R$)",
                "Status",
            ]
        )
        yield buf.getvalue().encode("utf-8")

        result = db.execute(stmt)
        for row in result:
            buf = io.StringIO()
            writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")
            ref_dt: datetime = row.paid_at or row.created_at
            local_dt_str = ref_dt.astimezone(SAO_PAULO_TZ).strftime(
                "%d/%m/%Y %H:%M:%S"
            )
            writer.writerow(
                [
                    str(row.order_id),
                    local_dt_str,
                    sanitize_csv_cell(row.customer_name),
                    sanitize_csv_cell(row.customer_email),
                    str(int(row.items_count)),
                    _format_brl_csv(int(row.products_cents)),
                    _format_brl_csv(int(row.shipping_cents)),
                    _format_brl_csv(int(row.total_cents)),
                    row.payment_status.value,
                ]
            )
            yield buf.getvalue().encode("utf-8")

    return _stream(), filename
