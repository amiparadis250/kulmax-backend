"""Finance, mounted under `/api/v1/ops/finance`. Admin and accountant only (finance.md)."""

import uuid
from datetime import date
from typing import Literal
from urllib.parse import quote, unquote

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CurrentUser, require_roles
from app.core.db import get_session
from app.core.errors import ERROR_RESPONSES, BusinessRuleError
from app.core.pagination import Page, PageParams, page_params
from app.core.roles import FINANCE
from app.core.time import business_today
from app.features.finance import service
from app.features.finance.models import ExpenseKind
from app.features.finance.repository import ExpenseFilters
from app.features.finance.schemas import (
    AccountCreate,
    AccountList,
    AccountRead,
    AccountTransactions,
    AccountUpdate,
    AdjustmentRead,
    AssignSalesIn,
    AssignSalesOut,
    CancelIn,
    ExpenseCategoryCreate,
    ExpenseCategoryRead,
    ExpenseCategoryUpdate,
    ExpenseCreate,
    ExpenseDetail,
    ExpensePage,
    ExpenseStatus,
    ExpenseUpdate,
    FinanceSummary,
    FundsIn,
    PaymentCreate,
    TransactionPage,
    TransferCreate,
    TransferRead,
)
from app.features.finance.service import TransactionFilters

router = APIRouter(
    prefix="/finance",
    tags=["ops-finance"],
    responses=ERROR_RESPONSES,
    dependencies=[Depends(require_roles(*FINANCE))],
)

# Routes that record who did it take the user; the router-level dependency already checks roles.
Finance = Depends(require_roles(*FINANCE))


# --- money accounts ------------------------------------------------------------------------------


@router.get("/accounts", response_model=AccountList)
async def list_accounts(
    include_inactive: bool = False, session: AsyncSession = Depends(get_session)
) -> AccountList:
    """Every account with its balance, and sales not yet assigned to an account."""
    return await service.list_accounts(session, include_inactive=include_inactive)


@router.post("/accounts", response_model=AccountRead, status_code=status.HTTP_201_CREATED)
async def create_account(
    data: AccountCreate, session: AsyncSession = Depends(get_session)
) -> AccountRead:
    return await service.create_account(session, data)


@router.patch("/accounts/{account_id}", response_model=AccountRead)
async def update_account(
    account_id: uuid.UUID, data: AccountUpdate, session: AsyncSession = Depends(get_session)
) -> AccountRead:
    """Rename, change the opening balance, or deactivate (`is_active: false`)."""
    return await service.update_account(session, account_id, data)


@router.post("/accounts/{account_id}/assign-sales", response_model=AssignSalesOut)
async def assign_sales(
    account_id: uuid.UUID, data: AssignSalesIn, session: AsyncSession = Depends(get_session)
) -> AssignSalesOut:
    """Every sale of this payment method that has no account goes into this account."""
    return await service.assign_sales(session, account_id, data.payment_method)


@router.delete(
    "/accounts/{account_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response
)
async def delete_account(
    account_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> Response:
    """Only an account no money has moved through (409 `account_in_use`: switch it off instead)."""
    await service.delete_account(session, account_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/accounts/{account_id}/funds",
    response_model=AdjustmentRead,
    status_code=status.HTTP_201_CREATED,
)
async def move_funds(
    account_id: uuid.UUID,
    data: FundsIn,
    user: CurrentUser = Finance,
    session: AsyncSession = Depends(get_session),
) -> AdjustmentRead:
    """Add money to the account, or withdraw it (not a sale, an expense or a transfer)."""
    return await service.move_funds(session, user, account_id, data)


@router.post("/account-adjustments/{adjustment_id}/cancel", response_model=AdjustmentRead)
async def cancel_adjustment(
    adjustment_id: uuid.UUID,
    data: CancelIn,
    user: CurrentUser = Finance,
    session: AsyncSession = Depends(get_session),
) -> AdjustmentRead:
    return await service.cancel_adjustment(session, user, adjustment_id, data.reason)


TransactionKindQuery = Literal[
    "sale", "expense", "payable_payment", "transfer_in", "transfer_out", "add", "withdraw"
]


def transaction_filters(
    from_: date | None = Query(None, alias="from", description="On or after this day"),
    to: date | None = Query(None, description="On or before this day"),
    kind: list[TransactionKindQuery] | None = Query(None, description="Types of line (repeatable)"),
    direction: Literal["in", "out"] | None = Query(None, description="Money in or money out only"),
    q: str | None = Query(
        None, max_length=100, description="Description, reference, account or who"
    ),
) -> TransactionFilters:
    return TransactionFilters(
        date_from=from_,
        date_to=to,
        kinds=tuple(kind or ()),
        direction=direction,
        q=(q or "").strip() or None,
    )


@router.get("/accounts/{account_id}/transactions", response_model=AccountTransactions)
async def account_transactions(
    account_id: uuid.UUID,
    params: PageParams = Depends(page_params),
    filters: TransactionFilters = Depends(transaction_filters),
    session: AsyncSession = Depends(get_session),
) -> AccountTransactions:
    """The account's statement: every movement, newest first, with the balance after each."""
    return await service.account_transactions(session, account_id, params, filters)


@router.get("/transactions", response_model=TransactionPage)
async def list_transactions(
    params: PageParams = Depends(page_params),
    filters: TransactionFilters = Depends(transaction_filters),
    account_id: uuid.UUID | None = None,
    session: AsyncSession = Depends(get_session),
) -> TransactionPage:
    """Every money movement of every account (or `account_id`'s), newest first, with totals."""
    return await service.list_transactions(session, params, filters, account_id)


# --- categories ----------------------------------------------------------------------------------


@router.get("/expense-categories", response_model=list[ExpenseCategoryRead])
async def list_categories(
    include_inactive: bool = False, session: AsyncSession = Depends(get_session)
) -> list[ExpenseCategoryRead]:
    return await service.list_categories(session, include_inactive=include_inactive)


@router.post(
    "/expense-categories",
    response_model=ExpenseCategoryRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_category(
    data: ExpenseCategoryCreate, session: AsyncSession = Depends(get_session)
) -> ExpenseCategoryRead:
    return await service.create_category(session, data)


@router.patch("/expense-categories/{category_id}", response_model=ExpenseCategoryRead)
async def update_category(
    category_id: uuid.UUID,
    data: ExpenseCategoryUpdate,
    session: AsyncSession = Depends(get_session),
) -> ExpenseCategoryRead:
    return await service.update_category(session, category_id, data)


# --- expenses ------------------------------------------------------------------------------------


@router.get("/expenses", response_model=ExpensePage)
async def list_expenses(
    params: PageParams = Depends(page_params),
    kind: ExpenseKind | None = Query(None, description="expense or payable; both when left out"),
    from_: date | None = Query(None, alias="from", description="Date on or after"),
    to: date | None = Query(None, description="Date on or before"),
    due_from: date | None = Query(None, description="Due date on or after (payables)"),
    due_to: date | None = Query(None, description="Due date on or before (payables)"),
    category_id: uuid.UUID | None = None,
    vehicle_id: uuid.UUID | None = None,
    order_id: uuid.UUID | None = None,
    account_id: uuid.UUID | None = Query(None, description="Paid (partly) through this account"),
    status: list[ExpenseStatus] | None = Query(
        None,
        description="unpaid, partly_paid, paid, overdue, cancelled. Default: all but cancelled",
    ),
    q: str | None = Query(
        None, max_length=100, description="Reason, merchant / payee or reference"
    ),
    session: AsyncSession = Depends(get_session),
) -> ExpensePage:
    """Expenses newest first; payables soonest due first."""
    return await service.list_expenses(
        session,
        params,
        ExpenseFilters(
            today=business_today(),
            kind=kind,
            date_from=from_,
            date_to=to,
            due_from=due_from,
            due_to=due_to,
            category_id=category_id,
            vehicle_id=vehicle_id,
            order_id=order_id,
            account_id=account_id,
            statuses=tuple(status) if status else ("unpaid", "partly_paid", "paid", "overdue"),
            q=(q or "").strip() or None,
        ),
    )


@router.post("/expenses", response_model=ExpenseDetail, status_code=status.HTTP_201_CREATED)
async def create_expense(
    data: ExpenseCreate,
    user: CurrentUser = Finance,
    session: AsyncSession = Depends(get_session),
) -> ExpenseDetail:
    """An expense (paid now through `account_id`) or a payable (`payee`, `due_date`; paid later)."""
    return await service.create_expense(session, user, data)


@router.get("/expenses/{expense_id}", response_model=ExpenseDetail)
async def get_expense(
    expense_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> ExpenseDetail:
    return await service.get_expense(session, expense_id)


@router.patch("/expenses/{expense_id}", response_model=ExpenseDetail)
async def update_expense(
    expense_id: uuid.UUID,
    data: ExpenseUpdate,
    user: CurrentUser = Finance,
    session: AsyncSession = Depends(get_session),
) -> ExpenseDetail:
    return await service.update_expense(session, user, expense_id, data)


@router.post("/expenses/{expense_id}/cancel", response_model=ExpenseDetail)
async def cancel_expense(
    expense_id: uuid.UUID,
    data: CancelIn,
    user: CurrentUser = Finance,
    session: AsyncSession = Depends(get_session),
) -> ExpenseDetail:
    """An expense goes with its payment; a payable only once its payments are cancelled."""
    return await service.cancel_expense(session, user, expense_id, data.reason)


@router.post(
    "/expenses/{expense_id}/payments",
    response_model=ExpenseDetail,
    status_code=status.HTTP_201_CREATED,
)
async def add_payment(
    expense_id: uuid.UUID,
    data: PaymentCreate,
    user: CurrentUser = Finance,
    session: AsyncSession = Depends(get_session),
) -> ExpenseDetail:
    return await service.add_payment(session, user, expense_id, data)


RECEIPT_BODY = {
    "requestBody": {
        "required": True,
        "content": {
            t: {"schema": {"type": "string", "format": "binary"}}
            for t in ("application/pdf", "image/jpeg", "image/png", "image/webp")
        },
    }
}


@router.put(
    "/expenses/{expense_id}/receipt", response_model=ExpenseDetail, openapi_extra=RECEIPT_BODY
)
async def upload_receipt(
    expense_id: uuid.UUID,
    request: Request,
    x_file_name: str | None = Header(None, description="The file's name, URL-encoded"),
    user: CurrentUser = Finance,
    session: AsyncSession = Depends(get_session),
) -> ExpenseDetail:
    """Attach or replace the receipt: the file itself is the request body (no form), at most
    3 MB, PDF / JPEG / PNG / WebP (checked from the file's content)."""
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > service.RECEIPT_MAX_BYTES:
            raise BusinessRuleError(
                "The file is larger than 3 MB",
                code="file_too_large",
                details={"fields": {"file": "At most 3 MB"}},
            )
    name = unquote(x_file_name) if x_file_name else None
    return await service.set_receipt(session, user, expense_id, bytes(data), name)


@router.get(
    "/expenses/{expense_id}/receipt",
    response_class=FileResponse,
    responses={200: {"content": {"application/octet-stream": {}}, "description": "The file"}},
)
async def download_receipt(
    expense_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> FileResponse:
    receipt = await service.get_receipt(session, expense_id)
    return FileResponse(
        receipt.path,
        media_type=receipt.content_type,
        headers={
            "Content-Disposition": f"inline; filename*=UTF-8''{quote(receipt.name)}",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete("/expenses/{expense_id}/receipt", response_model=ExpenseDetail)
async def remove_receipt(
    expense_id: uuid.UUID,
    user: CurrentUser = Finance,
    session: AsyncSession = Depends(get_session),
) -> ExpenseDetail:
    return await service.remove_receipt(session, user, expense_id)


@router.post("/expense-payments/{payment_id}/cancel", response_model=ExpenseDetail)
async def cancel_payment(
    payment_id: uuid.UUID,
    data: CancelIn,
    user: CurrentUser = Finance,
    session: AsyncSession = Depends(get_session),
) -> ExpenseDetail:
    """The amount goes back on the bill and the account."""
    return await service.cancel_payment(session, user, payment_id, data.reason)


# --- transfers -----------------------------------------------------------------------------------


@router.get("/transfers", response_model=Page[TransferRead])
async def list_transfers(
    params: PageParams = Depends(page_params),
    from_: date | None = Query(None, alias="from"),
    to: date | None = None,
    account_id: uuid.UUID | None = None,
    session: AsyncSession = Depends(get_session),
) -> Page[TransferRead]:
    return await service.list_transfers(
        session, params, date_from=from_, date_to=to, account_id=account_id
    )


@router.post("/transfers", response_model=TransferRead, status_code=status.HTTP_201_CREATED)
async def create_transfer(
    data: TransferCreate,
    user: CurrentUser = Finance,
    session: AsyncSession = Depends(get_session),
) -> TransferRead:
    return await service.create_transfer(session, user, data)


@router.post("/transfers/{transfer_id}/cancel", response_model=TransferRead)
async def cancel_transfer(
    transfer_id: uuid.UUID,
    data: CancelIn,
    user: CurrentUser = Finance,
    session: AsyncSession = Depends(get_session),
) -> TransferRead:
    return await service.cancel_transfer(session, user, transfer_id, data.reason)


# --- summary -------------------------------------------------------------------------------------


@router.get("/summary", response_model=FinanceSummary)
async def summary(
    from_: date | None = Query(None, alias="from", description="Default: first day of this month"),
    to: date | None = Query(None, description="Default: today"),
    session: AsyncSession = Depends(get_session),
) -> FinanceSummary:
    today = business_today()
    return await service.summary(session, from_ or today.replace(day=1), to or today)
