"""finance (docs/specs/finance.md): accounts (+ funds, statement), expenses, payables, transfers,
summary."""

from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient

from app.core.time import business_today
from app.features.users.models import User
from tests.conftest import auth_headers

F = "/api/v1/ops/finance"
TODAY = business_today()
DAY = timedelta(days=1)


def _iso(days_ago: int = 0) -> str:
    return (TODAY - DAY * days_ago).isoformat()


async def _account(
    http: AsyncClient,
    user: User,
    name: str = "MoMo wallet",
    category: str = "mobile_money",
    account_type: str = "mobile_money",
    **kw: Any,
) -> dict[str, Any]:
    body = {"name": name, "category": category, "account_type": account_type, **kw}
    r = await http.post(f"{F}/accounts", json=body, headers=auth_headers(user))
    assert r.status_code == 201, r.text
    data: dict[str, Any] = r.json()
    return data


async def _categories(http: AsyncClient, user: User) -> dict[str, str]:
    r = await http.get(f"{F}/expense-categories", headers=auth_headers(user))
    assert r.status_code == 200
    return {c["name"]: c["id"] for c in r.json()}


async def _truck(http: AsyncClient, admin: User, plate: str = "RAE451B") -> str:
    r = await http.post(
        "/api/v1/ops/vehicles",
        json={"plate": plate, "type": "cold_chain"},
        headers=auth_headers(admin),
    )
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


async def _expense(
    http: AsyncClient, user: User, account_id: str, **overrides: Any
) -> dict[str, Any]:
    cats = await _categories(http, user)
    body: dict[str, Any] = {
        "kind": "expense",
        "expense_date": _iso(),
        "category_id": cats["Fuel"],
        "payee": "SP Kicukiro",
        "description": "Diesel 120 L",
        "amount": 200000,
        "account_id": account_id,
    }
    body.update(overrides)
    r = await http.post(f"{F}/expenses", json=body, headers=auth_headers(user))
    assert r.status_code == 201, r.text
    data: dict[str, Any] = r.json()
    return data


async def _payable(http: AsyncClient, user: User, **overrides: Any) -> dict[str, Any]:
    cats = await _categories(http, user)
    body: dict[str, Any] = {
        "kind": "payable",
        "expense_date": _iso(),
        "due_date": _iso(-10),
        "category_id": cats["Government and taxes"],
        "payee": "RRA",
        "amount": 50000,
    }
    body.update(overrides)
    r = await http.post(f"{F}/expenses", json=body, headers=auth_headers(user))
    assert r.status_code == 201, r.text
    data: dict[str, Any] = r.json()
    return data


async def _balance(http: AsyncClient, user: User, account_id: str) -> float:
    r = await http.get(f"{F}/accounts?include_inactive=true", headers=auth_headers(user))
    return float(next(a["balance"] for a in r.json()["items"] if a["id"] == account_id))


async def _pay(
    http: AsyncClient,
    user: User,
    payable_id: str,
    account_id: str,
    amount: float,
    day: str | None = None,
) -> Any:
    return await http.post(
        f"{F}/expenses/{payable_id}/payments",
        json={"payment_date": day or _iso(), "amount": amount, "account_id": account_id},
        headers=auth_headers(user),
    )


# --- roles ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/accounts"),
        ("post", "/accounts"),
        ("get", "/expense-categories"),
        ("get", "/expenses"),
        ("post", "/expenses"),
        ("get", "/transfers"),
        ("post", "/transfers"),
        ("get", "/summary"),
    ],
)
async def test_dispatcher_cannot_use_finance(
    client: AsyncClient, staff: User, method: str, path: str
) -> None:
    kwargs: dict[str, Any] = {"headers": auth_headers(staff)}
    if method == "post":
        kwargs["json"] = {}
    r = await getattr(client, method)(f"{F}{path}", **kwargs)
    assert r.status_code == 403


async def test_no_token_is_401(client: AsyncClient) -> None:
    assert (await client.get(f"{F}/accounts")).status_code == 401


async def test_accountant_and_admin_can_use_finance(
    client: AsyncClient, admin: User, accountant: User
) -> None:
    account = await _account(client, accountant)
    expense = await _expense(client, admin, account["id"])
    assert expense["recorded_by_name"] == "Ada Admin"
    assert (await client.get(f"{F}/summary", headers=auth_headers(accountant))).status_code == 200


# --- accounts ------------------------------------------------------------------------------------


async def test_account_code_is_made_up_and_names_codes_are_unique(
    client: AsyncClient, admin: User
) -> None:
    made = await _account(client, admin, "Cash box", "cash", "cash")
    assert made["code"].startswith("ACC-")
    mine = await _account(client, admin, "I&M", "bank", "bank_transfer", code="Bank-1")
    assert mine["code"] == "Bank-1"
    for body, code in (
        ({"name": "CASH BOX", "category": "cash", "account_type": "cash"}, "account_exists"),
        (
            {"name": "Other", "code": "bank-1", "category": "bank", "account_type": "other"},
            "account_code_exists",
        ),
    ):
        r = await client.post(f"{F}/accounts", json=body, headers=auth_headers(admin))
        assert r.status_code == 409
        assert r.json()["error"]["code"] == code


async def test_opening_balance_and_switch_off(client: AsyncClient, admin: User) -> None:
    account = await _account(
        client,
        admin,
        "Bank of Kigali",
        "bank",
        "bank_transfer",
        opening_balance=1_000_000,
        description="Main account",
    )
    assert (account["balance"], account["description"]) == (1_000_000, "Main account")
    r = await client.patch(
        f"{F}/accounts/{account['id']}", json={"is_active": False}, headers=auth_headers(admin)
    )
    assert r.json()["is_active"] is False
    listed = (await client.get(f"{F}/accounts", headers=auth_headers(admin))).json()
    assert account["id"] not in [a["id"] for a in listed["items"]]


async def test_delete_only_an_unused_account(client: AsyncClient, admin: User) -> None:
    unused = await _account(client, admin, "Typo account", "cash", "cash")
    r = await client.delete(f"{F}/accounts/{unused['id']}", headers=auth_headers(admin))
    assert r.status_code == 204
    used = await _account(client, admin)
    await _expense(client, admin, used["id"])
    r = await client.delete(f"{F}/accounts/{used['id']}", headers=auth_headers(admin))
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "account_in_use"


async def test_add_and_withdraw_funds(client: AsyncClient, admin: User) -> None:
    cash = await _account(client, admin, "Cash box", "cash", "cash", opening_balance=1000)
    url = f"{F}/accounts/{cash['id']}/funds"
    added = await client.post(
        url,
        json={
            "direction": "add",
            "amount": 50000,
            "adjustment_date": _iso(),
            "note": "Owner top-up",
        },
        headers=auth_headers(admin),
    )
    assert added.status_code == 201, added.text
    await client.post(
        url,
        json={"direction": "withdraw", "amount": 6000, "adjustment_date": _iso()},
        headers=auth_headers(admin),
    )
    assert await _balance(client, admin, cash["id"]) == 45000
    r = await client.post(
        f"{F}/account-adjustments/{added.json()['id']}/cancel",
        json={"reason": "Wrong account"},
        headers=auth_headers(admin),
    )
    assert r.json()["cancelled_at"] is not None
    assert await _balance(client, admin, cash["id"]) == -5000
    future = await client.post(
        url,
        json={"direction": "add", "amount": 1, "adjustment_date": _iso(-1)},
        headers=auth_headers(admin),
    )
    assert future.status_code == 422


async def test_statement_lists_every_movement_with_running_balance(
    client: AsyncClient, admin: User, sale_categories: dict[str, str]
) -> None:
    momo = await _account(client, admin, opening_balance=10000)
    bank = await _account(client, admin, "Bank", "bank", "bank_transfer")
    truck = await _truck(client, admin)
    await client.post(
        "/api/v1/ops/sales",
        json={
            "sale_date": _iso(3),
            "origin": "Musanze",
            "destination": "Kigali",
            "vehicle_id": truck,
            "amount": 100000,
            "payment_method": "mobile_money",
            "account_id": momo["id"],
            "category_id": sale_categories["Fresh"],
        },
        headers=auth_headers(admin),
    )
    await _expense(client, admin, momo["id"], expense_date=_iso(2), amount=30000, payee="SP")
    await client.post(
        f"{F}/transfers",
        json={
            "transfer_date": _iso(1),
            "from_account_id": momo["id"],
            "to_account_id": bank["id"],
            "amount": 20000,
        },
        headers=auth_headers(admin),
    )
    await client.post(
        f"{F}/accounts/{momo['id']}/funds",
        json={"direction": "add", "amount": 5000, "adjustment_date": _iso()},
        headers=auth_headers(admin),
    )

    r = await client.get(f"{F}/accounts/{momo['id']}/transactions", headers=auth_headers(admin))
    assert r.status_code == 200
    rows = r.json()["items"]
    assert [(t["kind"], t["money_in"], t["money_out"], t["balance"]) for t in rows] == [
        ("add", 5000, 0, 65000),
        ("transfer_out", 0, 20000, 60000),
        ("expense", 0, 30000, 80000),
        ("sale", 100000, 0, 110000),
    ]
    assert rows[1]["description"] == "Transfer to Bank"
    assert {t["recorded_by_name"] for t in rows} == {"Ada Admin"}
    assert r.json()["account"]["balance"] == 65000


async def test_assign_unassigned_sales_raises_the_balance(
    client: AsyncClient, admin: User, sale_categories: dict[str, str]
) -> None:
    truck = await _truck(client, admin)
    for amount, method in ((100000, "mobile_money"), (50000, "mobile_money"), (7000, "cash")):
        r = await client.post(
            "/api/v1/ops/sales",
            json={
                "sale_date": _iso(),
                "origin": "Musanze",
                "destination": "Kigali",
                "vehicle_id": truck,
                "amount": amount,
                "payment_method": method,
                "category_id": sale_categories["Fresh"],
            },
            headers=auth_headers(admin),
        )
        assert r.status_code == 201, r.text
    momo = await _account(client, admin)
    listed = (await client.get(f"{F}/accounts", headers=auth_headers(admin))).json()
    unassigned = {u["payment_method"]: u for u in listed["unassigned_sales"]}
    assert unassigned["mobile_money"] == {
        "payment_method": "mobile_money",
        "count": 2,
        "amount": 150000,
    }
    r = await client.post(
        f"{F}/accounts/{momo['id']}/assign-sales",
        json={"payment_method": "mobile_money"},
        headers=auth_headers(admin),
    )
    assert r.json() == {"assigned": 2, "amount": 150000}
    assert await _balance(client, admin, momo["id"]) == 150000


async def test_sale_recorded_into_an_account(
    client: AsyncClient, admin: User, sale_categories: dict[str, str]
) -> None:
    truck = await _truck(client, admin)
    momo = await _account(client, admin)
    r = await client.post(
        "/api/v1/ops/sales",
        json={
            "sale_date": _iso(),
            "origin": "Musanze",
            "destination": "Kigali",
            "vehicle_id": truck,
            "amount": 80000,
            "payment_method": "mobile_money",
            "account_id": momo["id"],
            "category_id": sale_categories["Fresh"],
        },
        headers=auth_headers(admin),
    )
    assert r.status_code == 201, r.text
    assert r.json()["account_name"] == "MoMo wallet"
    assert await _balance(client, admin, momo["id"]) == 80000


# --- expenses ------------------------------------------------------------------------------------


async def test_expense_is_paid_through_its_account(client: AsyncClient, admin: User) -> None:
    momo = await _account(client, admin, opening_balance=500000)
    expense = await _expense(client, admin, momo["id"], reference="MP1")
    assert (expense["status"], expense["balance"], expense["paid_through"]) == (
        "paid",
        0,
        "MoMo wallet",
    )
    assert await _balance(client, admin, momo["id"]) == 300000
    cats = await _categories(client, admin)
    missing = await client.post(
        f"{F}/expenses",
        json={"kind": "expense", "expense_date": _iso(), "category_id": cats["Fuel"], "amount": 1},
        headers=auth_headers(admin),
    )
    assert "account_id" in missing.json()["error"]["details"]["fields"]


async def test_correcting_an_expense_amount_moves_its_payment(
    client: AsyncClient, admin: User
) -> None:
    momo = await _account(client, admin, opening_balance=500000)
    expense = await _expense(client, admin, momo["id"])
    r = await client.patch(
        f"{F}/expenses/{expense['id']}", json={"amount": 150000}, headers=auth_headers(admin)
    )
    assert r.json()["status"] == "paid"
    assert await _balance(client, admin, momo["id"]) == 350000


async def test_cancelling_an_expense_puts_the_money_back(client: AsyncClient, admin: User) -> None:
    momo = await _account(client, admin, opening_balance=500000)
    expense = await _expense(client, admin, momo["id"])
    r = await client.post(
        f"{F}/expenses/{expense['id']}/cancel",
        json={"reason": "Recorded twice"},
        headers=auth_headers(admin),
    )
    assert r.json()["status"] == "cancelled"
    assert await _balance(client, admin, momo["id"]) == 500000
    listed = (await client.get(f"{F}/expenses?kind=expense", headers=auth_headers(admin))).json()
    assert listed["total"] == 0
    again = await client.post(
        f"{F}/expenses/{expense['id']}/cancel", json={"reason": "x"}, headers=auth_headers(admin)
    )
    assert again.status_code == 409


async def test_expense_list_filters_and_search(client: AsyncClient, admin: User) -> None:
    momo = await _account(client, admin)
    cash = await _account(client, admin, "Cash", "cash", "cash")
    cats = await _categories(client, admin)
    await _expense(
        client, admin, momo["id"], payee="Kalisa", description="Transport", expense_date=_iso(5)
    )
    await _expense(
        client,
        admin,
        cash["id"],
        payee="ISHIMWE",
        category_id=cats["Rent and utilities"],
        reference="R-77",
    )
    await _payable(client, admin)
    h = auth_headers(admin)
    assert (await client.get(f"{F}/expenses?kind=expense", headers=h)).json()["total"] == 2
    assert (await client.get(f"{F}/expenses?kind=payable", headers=h)).json()["total"] == 1
    assert [
        e["payee"]
        for e in (await client.get(f"{F}/expenses?kind=expense&q=r-77", headers=h)).json()["items"]
    ] == ["ISHIMWE"]
    assert (await client.get(f"{F}/expenses?kind=expense&from={_iso(1)}", headers=h)).json()[
        "total"
    ] == 1
    assert (
        await client.get(f"{F}/expenses?kind=expense&account_id={momo['id']}", headers=h)
    ).json()["items"][0]["payee"] == "Kalisa"
    assert (
        await client.get(f"{F}/expenses?kind=expense&category_id={cats['Fuel']}", headers=h)
    ).json()["total"] == 1


async def test_expense_rules(client: AsyncClient, admin: User) -> None:
    momo = await _account(client, admin)
    cats = await _categories(client, admin)
    future = await client.post(
        f"{F}/expenses",
        json={
            "kind": "expense",
            "expense_date": _iso(-1),
            "category_id": cats["Fuel"],
            "amount": 1,
            "account_id": momo["id"],
        },
        headers=auth_headers(admin),
    )
    assert "expense_date" in future.json()["error"]["details"]["fields"]
    expense = await _expense(client, admin, momo["id"])
    no_pay = await _pay(client, admin, expense["id"], momo["id"], 1)
    assert no_pay.json()["error"]["code"] == "not_payable"


async def test_expense_on_an_order_takes_its_truck(
    client: AsyncClient, admin: User, staff: User
) -> None:
    from tests.features.orders.conftest import OPS_ORDERS, staff_order

    truck = await _truck(client, admin)
    momo = await _account(client, admin)
    order = await staff_order(client, staff)
    r = await client.patch(
        f"{OPS_ORDERS}/{order['id']}", json={"vehicle_id": truck}, headers=auth_headers(staff)
    )
    assert r.status_code == 200, r.text
    expense = await _expense(client, admin, momo["id"], order_id=order["id"])
    assert expense["vehicle_id"] == truck
    assert expense["order_reference"] == order["reference"]


# --- payables ------------------------------------------------------------------------------------


async def test_payable_needs_payee_and_due_date(client: AsyncClient, admin: User) -> None:
    cats = await _categories(client, admin)
    base = {
        "kind": "payable",
        "expense_date": _iso(),
        "category_id": cats["Communication"],
        "amount": 20000,
    }
    for body, field in (
        ({**base, "payee": "MTN"}, "due_date"),
        ({**base, "due_date": _iso(-5)}, "payee"),
    ):
        r = await client.post(f"{F}/expenses", json=body, headers=auth_headers(admin))
        assert field in r.json()["error"]["details"]["fields"]


async def test_payable_part_payments_then_paid_and_no_overpaying(
    client: AsyncClient, admin: User
) -> None:
    momo = await _account(client, admin)
    bill = await _payable(client, admin, amount=300000)
    assert (bill["status"], bill["paid_through"]) == ("unpaid", None)
    r = await _pay(client, admin, bill["id"], momo["id"], 100000)
    assert r.status_code == 201
    assert (r.json()["status"], r.json()["balance"], r.json()["paid_through"]) == (
        "partly_paid",
        200000,
        "MoMo wallet",
    )
    too_much = await _pay(client, admin, bill["id"], momo["id"], 200001)
    assert too_much.json()["error"]["code"] == "overpayment"
    r = await _pay(client, admin, bill["id"], momo["id"], 200000)
    assert r.json()["status"] == "paid"
    assert await _balance(client, admin, momo["id"]) == -300000


async def test_overdue_payable_status_filter_and_aging(client: AsyncClient, admin: User) -> None:
    late = await _payable(
        client, admin, expense_date=_iso(50), due_date=_iso(40), amount=90000, payee="Jean Landlord"
    )
    await _payable(client, admin, due_date=_iso(-5), amount=10000)
    r = await client.get(f"{F}/expenses?kind=payable&status=overdue", headers=auth_headers(admin))
    assert [e["id"] for e in r.json()["items"]] == [late["id"]]
    assert r.json()["items"][0]["status"] == "overdue"
    due = await client.get(
        f"{F}/expenses?kind=payable&due_from={_iso(41)}&due_to={_iso(39)}",
        headers=auth_headers(admin),
    )
    assert due.json()["total"] == 1
    payables = (await client.get(f"{F}/summary", headers=auth_headers(admin))).json()["payables"]
    assert (payables["owed"], payables["overdue"]) == (100000, 90000)
    aging = {b["key"]: b for b in payables["aging"]}
    assert aging["31_60"] == {"key": "31_60", "amount": 90000, "count": 1}


async def test_cancelling_a_payable_payment_puts_it_back(client: AsyncClient, admin: User) -> None:
    momo = await _account(client, admin, opening_balance=500000)
    bill = await _payable(client, admin, amount=40000)
    paid = (await _pay(client, admin, bill["id"], momo["id"], 40000)).json()
    has = await client.post(
        f"{F}/expenses/{bill['id']}/cancel", json={"reason": "x"}, headers=auth_headers(admin)
    )
    assert has.json()["error"]["code"] == "has_payments"
    r = await client.post(
        f"{F}/expense-payments/{paid['payments'][0]['id']}/cancel",
        json={"reason": "Wrong account"},
        headers=auth_headers(admin),
    )
    assert r.json()["status"] == "unpaid"
    assert await _balance(client, admin, momo["id"]) == 500000
    cancelled = await client.post(
        f"{F}/expenses/{bill['id']}/cancel",
        json={"reason": "Not owed"},
        headers=auth_headers(admin),
    )
    assert cancelled.json()["status"] == "cancelled"
    summary = (await client.get(f"{F}/summary", headers=auth_headers(admin))).json()
    assert (summary["spent"], summary["payables"]["owed"]) == (0, 0)


async def test_edit_payable_amount_not_below_paid(
    client: AsyncClient, admin: User, accountant: User
) -> None:
    momo = await _account(client, admin)
    bill = await _payable(client, admin, amount=100000)
    await _pay(client, admin, bill["id"], momo["id"], 60000)
    low = await client.patch(
        f"{F}/expenses/{bill['id']}", json={"amount": 50000}, headers=auth_headers(accountant)
    )
    assert low.json()["error"]["code"] == "amount_below_paid"
    ok = await client.patch(
        f"{F}/expenses/{bill['id']}",
        json={"amount": 60000, "payee": "RRA Kigali"},
        headers=auth_headers(accountant),
    )
    assert (ok.json()["status"], ok.json()["payee"], ok.json()["edited_by_name"]) == (
        "paid",
        "RRA Kigali",
        "Amina Accountant",
    )


# --- transfers and summary -----------------------------------------------------------------------


async def test_transfer_moves_money_and_can_be_cancelled(client: AsyncClient, admin: User) -> None:
    cash = await _account(client, admin, "Cash box", "cash", "cash", opening_balance=400000)
    bank = await _account(client, admin, "Bank", "bank", "bank_transfer")
    r = await client.post(
        f"{F}/transfers",
        json={
            "transfer_date": _iso(),
            "from_account_id": cash["id"],
            "to_account_id": bank["id"],
            "amount": 250000,
        },
        headers=auth_headers(admin),
    )
    assert r.status_code == 201, r.text
    accounts = (await client.get(f"{F}/accounts", headers=auth_headers(admin))).json()
    assert {a["name"]: a["balance"] for a in accounts["items"]} == {
        "Cash box": 150000,
        "Bank": 250000,
    }
    await client.post(
        f"{F}/transfers/{r.json()['id']}/cancel",
        json={"reason": "Not deposited"},
        headers=auth_headers(admin),
    )
    assert await _balance(client, admin, cash["id"]) == 400000


async def test_summary_spending_without_profit(
    client: AsyncClient, admin: User, sale_categories: dict[str, str]
) -> None:
    truck_a = await _truck(client, admin, "RAE451B")
    truck_b = await _truck(client, admin, "RAB662E")
    momo = await _account(client, admin)
    await client.post(
        "/api/v1/ops/sales",
        json={
            "sale_date": _iso(),
            "origin": "Musanze",
            "destination": "Kigali",
            "vehicle_id": truck_a,
            "amount": 500000,
            "payment_method": "mobile_money",
            "account_id": momo["id"],
            "category_id": sale_categories["Fresh"],
        },
        headers=auth_headers(admin),
    )
    await _expense(
        client, admin, momo["id"], vehicle_id=truck_a, amount=150000, payee="SP Kicukiro"
    )
    await _expense(
        client, admin, momo["id"], vehicle_id=truck_a, amount=50000, payee="sp kicukiro "
    )
    fuel = (await _categories(client, admin))["Fuel"]
    bill = await _payable(
        client, admin, vehicle_id=truck_b, amount=250000, category_id=fuel, due_date=_iso(-3)
    )
    await _pay(client, admin, bill["id"], momo["id"], 100000)
    cats = await _categories(client, admin)
    await _expense(
        client,
        admin,
        momo["id"],
        category_id=cats["Rent and utilities"],
        amount=50000,
        payee="Landlord",
    )

    data = (
        await client.get(f"{F}/summary?from={_iso()}&to={_iso()}", headers=auth_headers(admin))
    ).json()
    assert not {"income", "profit"} & set(data)
    assert (data["spent"], data["records"], data["paid_out"]) == (500000, 4, 350000)
    trucks = {t["plate"]: t for t in data["by_truck"]}
    assert trucks["RAE451B"] == {
        "vehicle_id": truck_a,
        "plate": "RAE451B",
        "amount": 200000,
        "count": 2,
    }
    assert (trucks["RAB662E"]["amount"], trucks[None]["amount"]) == (250000, 50000)
    assert data["by_month"] == [{"month": _iso()[:7], "spent": 500000, "paid_out": 350000}]
    assert data["by_day"] == [{"date": _iso(), "spent": 500000, "paid_out": 350000}]
    assert data["by_category"][0] == {
        "category_id": fuel,
        "name": "Fuel",
        "amount": 450000,
        "count": 3,
    }
    assert data["top_payees"][0] == {"payee": "RRA", "amount": 250000, "count": 1}
    # The same payee typed twice differently is one line.
    sp = [p for p in data["top_payees"] if p["payee"].lower() == "sp kicukiro"]
    assert [(p["amount"], p["count"]) for p in sp] == [(200000, 2)]
    assert [(d["payee"], d["balance"]) for d in data["due_soon"]] == [("RRA", 150000)]
    accounts = {a["name"]: a for a in data["accounts"]}
    assert (accounts["MoMo wallet"]["money_in"], accounts["MoMo wallet"]["money_out"]) == (
        500000,
        350000,
    )
    assert data["cash_total"] == 150000


async def test_categories_are_seeded_and_unique(client: AsyncClient, admin: User) -> None:
    cats = await _categories(client, admin)
    assert {"Fuel", "Communication", "Government and taxes", "Other"} <= set(cats)
    r = await client.post(
        f"{F}/expense-categories", json={"name": "fuel"}, headers=auth_headers(admin)
    )
    assert r.status_code == 409


# --- receipts ------------------------------------------------------------------------------------

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
PDF = b"%PDF-1.7\n" + b"0" * 64


@pytest.fixture
def uploads(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "uploads_dir", str(tmp_path))
    return tmp_path


async def _upload(
    http: AsyncClient,
    user: User,
    expense_id: str,
    data: bytes,
    kind: str = "image/png",
    name: str = "receipt%20june.png",
) -> Any:
    headers = {**auth_headers(user), "Content-Type": kind, "X-File-Name": name}
    return await http.put(f"{F}/expenses/{expense_id}/receipt", content=data, headers=headers)


async def test_receipt_upload_view_replace_remove(
    client: AsyncClient, admin: User, uploads: Any
) -> None:
    momo = await _account(client, admin)
    expense = await _expense(client, admin, momo["id"])
    assert expense["receipt"] is None
    r = await _upload(client, admin, expense["id"], PNG)
    assert r.status_code == 200, r.text
    assert r.json()["receipt"] == {
        "name": "receipt june.png",
        "content_type": "image/png",
        "size": len(PNG),
    }
    view = await client.get(f"{F}/expenses/{expense['id']}/receipt", headers=auth_headers(admin))
    assert (view.status_code, view.content, view.headers["content-type"]) == (200, PNG, "image/png")
    assert len(list((uploads / "receipts").iterdir())) == 1

    replaced = await _upload(client, admin, expense["id"], PDF, "application/pdf", "invoice.pdf")
    assert replaced.json()["receipt"]["content_type"] == "application/pdf"
    assert len(list((uploads / "receipts").iterdir())) == 1  # the old file is gone

    listed = (await client.get(f"{F}/expenses?kind=expense", headers=auth_headers(admin))).json()
    assert listed["items"][0]["receipt"]["name"] == "invoice.pdf"
    removed = await client.delete(
        f"{F}/expenses/{expense['id']}/receipt", headers=auth_headers(admin)
    )
    assert removed.json()["receipt"] is None
    assert list((uploads / "receipts").iterdir()) == []
    gone = await client.get(f"{F}/expenses/{expense['id']}/receipt", headers=auth_headers(admin))
    assert gone.status_code == 404


async def test_receipt_size_and_type_are_checked(
    client: AsyncClient, admin: User, uploads: Any
) -> None:
    bill = await _payable(client, admin)
    big = await _upload(client, admin, bill["id"], PNG + b"\x00" * (3 * 1024 * 1024))
    assert (big.status_code, big.json()["error"]["code"]) == (422, "file_too_large")
    # A name or Content-Type that lies does not help: the content decides.
    fake = await _upload(
        client, admin, bill["id"], b"MZ\x90\x00 not an image", "image/png", "photo.png"
    )
    assert fake.json()["error"]["code"] == "file_type_not_allowed"
    empty = await _upload(client, admin, bill["id"], b"")
    assert empty.status_code == 422
    ok = await _upload(client, admin, bill["id"], PDF, "application/pdf", "..%2F..%2Fsecret.pdf")
    assert ok.json()["receipt"]["name"] == "secret.pdf"


async def test_dispatcher_cannot_touch_receipts(
    client: AsyncClient, admin: User, staff: User, uploads: Any
) -> None:
    momo = await _account(client, admin)
    expense = await _expense(client, admin, momo["id"])
    assert (await _upload(client, staff, expense["id"], PNG)).status_code == 403
    assert (
        await client.get(f"{F}/expenses/{expense['id']}/receipt", headers=auth_headers(staff))
    ).status_code == 403


async def test_transactions_across_accounts_with_filters(
    client: AsyncClient, admin: User, staff: User, sale_categories: dict[str, str]
) -> None:
    momo = await _account(client, admin, opening_balance=10000)
    bank = await _account(client, admin, "Bank", "bank", "bank_transfer")
    truck = await _truck(client, admin)
    await client.post(
        "/api/v1/ops/sales",
        json={
            "sale_date": _iso(3),
            "origin": "Musanze",
            "destination": "Kigali",
            "vehicle_id": truck,
            "amount": 100000,
            "payment_method": "mobile_money",
            "account_id": momo["id"],
            "category_id": sale_categories["Fresh"],
        },
        headers=auth_headers(admin),
    )
    await _expense(
        client, admin, momo["id"], expense_date=_iso(2), amount=30000, payee="SP Kicukiro"
    )
    await client.post(
        f"{F}/transfers",
        json={
            "transfer_date": _iso(1),
            "from_account_id": momo["id"],
            "to_account_id": bank["id"],
            "amount": 20000,
        },
        headers=auth_headers(admin),
    )
    h = auth_headers(admin)

    every = (await client.get(f"{F}/transactions", headers=h)).json()
    # A transfer is two lines: out of MoMo, into the bank; each keeps its account's balance.
    assert [(t["kind"], t["account_name"]) for t in every["items"]][:2] in (
        [("transfer_out", "MoMo wallet"), ("transfer_in", "Bank")],
        [("transfer_in", "Bank"), ("transfer_out", "MoMo wallet")],
    )
    assert (every["total"], every["money_in"], every["money_out"]) == (4, 120000, 50000)

    outs = (await client.get(f"{F}/transactions?direction=out", headers=h)).json()
    assert {t["kind"] for t in outs["items"]} == {"expense", "transfer_out"}
    sales = (await client.get(f"{F}/transactions?kind=sale", headers=h)).json()
    assert [t["money_in"] for t in sales["items"]] == [100000]
    dated = (await client.get(f"{F}/transactions?from={_iso(2)}&to={_iso(2)}", headers=h)).json()
    assert [t["kind"] for t in dated["items"]] == ["expense"]
    searched = (await client.get(f"{F}/transactions?q=kicukiro", headers=h)).json()
    assert searched["total"] == 1
    one = (await client.get(f"{F}/transactions?account_id={bank['id']}", headers=h)).json()
    assert [(t["kind"], t["balance"]) for t in one["items"]] == [("transfer_in", 20000)]

    statement = (
        await client.get(f"{F}/accounts/{momo['id']}/transactions?direction=in", headers=h)
    ).json()
    assert [(t["kind"], t["balance"]) for t in statement["items"]] == [("sale", 110000)]
    assert (statement["money_in"], statement["money_out"]) == (100000, 0)
    dispatcher = await client.get(f"{F}/transactions", headers=auth_headers(staff))
    assert dispatcher.status_code == 403
