from datetime import date

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.db.session import get_db
from app.models.user import User
from app.schemas.admin_finance import (
    FinancePeriod,
    FinanceSummaryResponse,
    FinanceTransactionsResponse,
    FinanceTransactionStatusFilter,
)
from app.services import admin_finance_service


def _finance_snapshot(request: Request, db: Session = Depends(get_db)) -> None:
    admin_finance_service.validate_search(request.query_params.get("search"))
    # A autenticação já lê o usuário na mesma sessão da requisição.
    db.connection(execution_options={
        "isolation_level": "REPEATABLE READ",
        "postgresql_readonly": True,
    })


router = APIRouter(
    prefix="/admin/finance",
    tags=["admin-finance"],
    dependencies=[Depends(_finance_snapshot), Depends(require_admin)],
)


@router.get("/summary", response_model=FinanceSummaryResponse)
def get_finance_summary(
    period: FinancePeriod = Query(default=FinancePeriod.LAST_30_DAYS),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> FinanceSummaryResponse:
    return admin_finance_service.get_finance_summary(
        db,
        period=period,
        start_date=start_date,
        end_date=end_date,
    )


@router.get("/transactions", response_model=FinanceTransactionsResponse)
def list_finance_transactions(
    period: FinancePeriod = Query(default=FinancePeriod.LAST_30_DAYS),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    status: FinanceTransactionStatusFilter = Query(
        default=FinanceTransactionStatusFilter.ALL
    ),
    search: str | None = Query(default=None, max_length=255),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> FinanceTransactionsResponse:
    return admin_finance_service.list_finance_transactions(
        db,
        period=period,
        start_date=start_date,
        end_date=end_date,
        status_filter=status,
        search=search,
        page=page,
        page_size=page_size,
    )


@router.get("/export.csv")
def export_finance_csv(
    period: FinancePeriod = Query(default=FinancePeriod.LAST_30_DAYS),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    status: FinanceTransactionStatusFilter = Query(
        default=FinanceTransactionStatusFilter.ALL
    ),
    search: str | None = Query(default=None, max_length=255),
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> StreamingResponse:
    stream, filename = admin_finance_service.export_finance_csv(
        db,
        period=period,
        start_date=start_date,
        end_date=end_date,
        status_filter=status,
        search=search,
    )
    return StreamingResponse(
        stream,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
