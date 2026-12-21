"""Company setup: currencies, chart, fiscal periods and installed plugins."""
from __future__ import annotations

import calendar
import json
import uuid
from datetime import date

from sqlalchemy import inspect, select, text
from sqlalchemy.engine import Connection, Engine

from . import dialect, models as m
from .administration import ensure_owner
from .common import Refusal, new_id, now, validate_time_zone
from .db import OWNER_MARK, SETUP_LOCK_KEY, books_identity, create_all, owner
from .manifest import PUBLISHER
from .migrate import upgrade, upgrade_plugin
from .periods import fiscal_year_bounds
from .plugins import MESSAGE_SLOTS, REGISTRY, install_into, load_plugins, migration_order, record_disabled

CHART = [  # number, name, root, type, is_group, parent; the normal side is the root's unless SIDES says otherwise
    ("1000", "Assets", "asset", None, True, None),
    ("1100", "Bank", "asset", "bank", False, "1000"),
    ("1200", "Accounts Receivable", "asset", "receivable", False, "1000"),
    ("1300", "Inventory", "asset", "stock", False, "1000"),
    ("1910", "Temporary Opening", "asset", "opening_clearing", False, "1000"),
    ("1920", "Suspense", "asset", "suspense", False, "1000"),
    ("2000", "Liabilities", "liability", None, True, None),
    ("2100", "Accounts Payable", "liability", "payable", False, "2000"),
    ("2180", "Credit Card Payable", "liability", "credit_card", False, "2000"),
    ("2300", "Stock Received Not Billed", "liability", "stock_received_not_billed", False, "2000"),
    ("2310", "Asset Received Not Billed", "liability", None, False, "2000"),
    ("3000", "Equity", "equity", None, True, None),
    ("3100", "Retained Earnings", "equity", "retained_earnings", False, "3000"),
    ("3900", "Opening Balance Equity", "equity", "opening_balance", False, "3000"),
    ("4000", "Income", "income", None, True, None),
    ("4100", "Sales", "income", "income", False, "4000"),
    ("4130", "Sales Returns", "income", "sales_returns", False, "4000"),
    ("4120", "Discounts Given", "income", None, False, "4000"),
    ("5000", "Cost of Goods Sold", "expense", None, True, None),
    ("5100", "Cost of Goods Sold", "expense", "cost_of_goods_sold", False, "5000"),
    ("5200", "Stock Adjustment", "expense", "stock_adjustment", False, "5000"),
    ("5210", "Inventory Write-offs", "expense", "stock_write_off", False, "5000"),
    ("5220", "Purchase Price Variance", "expense", "purchase_price_variance", False, "5000"),
    ("5240", "Standard Cost Variance", "expense", "standard_cost_variance", False, "5000"),
    ("6000", "Expenses", "expense", None, True, None),
    ("6810", "Realized Exchange Gain/Loss", "expense", "exchange_gain_loss_realised", False, "6000"),
    ("6820", "Unrealized Exchange Gain/Loss", "expense", "exchange_gain_loss_unrealised", False, "6000"),
    ("6900", "Rounding", "expense", "rounding", False, "6000"),
    ("6830", "Bad Debt Expense", "expense", None, False, "6000"),
    ("6100", "Rent", "expense", None, False, "6000"),
    ("6200", "Electricity", "expense", None, False, "6000"),
    ("6210", "Phone", "expense", None, False, "6000"),
    ("6300", "Office Supplies", "expense", None, False, "6000"),
]
SIDES = {"4130": "debit", "4120": "debit"}  # sales returns and discounts given: income, debit-normal


ALREADY = "These books already exist."


def create_company(engine: Engine, name: str, currency: str = "USD", fy_start_month: int = 1,
                   years: range = range(2025, 2028), date_order: str | None = None,
                   time_zone: str = "UTC") -> str:
    """A new company. `date_order` is how the owner writes figure dates ("MDY" or "DMY"), unset by default: it is
    the owner's choice and never follows from the currency."""
    if date_order is not None and date_order not in m.DATE_ORDERS:
        raise ValueError(f"date order {date_order!r} is not one of {', '.join(m.DATE_ORDERS)}")
    time_zone = validate_time_zone(time_zone)
    create_all(engine)
    load_plugins()
    with engine.begin() as conn:
        if dialect.is_sqlite(conn) and conn.execute(select(m.company.c.id).limit(1)).first():
            raise Refusal(ALREADY, "books_exist")  # one file, one company, on every caller
        if conn.execute(select(m.currency.c.code).where(m.currency.c.code == currency)).first() is None:
            raise ValueError(f"currency {currency} is not supported")
        cid = new_id()
        conn.execute(m.company.insert().values(id=cid, name=name, functional_currency=currency,
                                               fiscal_year_start_month=fy_start_month, date_order=date_order, time_zone=time_zone,
                                               status="ready", created_at=now()))
        _chart(conn, cid)
        for fy in years:
            open_year(conn, cid, fy, fy_start_month)
        ensure_owner(conn, cid)  # the owner principal holds every permission on each company
        _install_plugins(conn)
    return cid


def create_own_books(engine: Engine, runtime_role: str | None = None) -> str:
    """The trusted bootstrap of the owner's own books, in one transaction: the schema and the first-party plugins, as
    `create_company` installs them, and one pending company with the 6 group accounts, its chain head and the owner's
    grants. It makes no business choice: no name, currency, fiscal year, date order, party or item; those are the
    owner's, on the setup card. The approved set-up lays one chart of leaves on the groups. Refused, changing nothing,
    when the books already hold a company; books that hold the schema and no company (made by an earlier step that
    stopped) are finished. With `runtime_role`, its grants are applied in the same transaction."""
    load_plugins()
    with engine.begin() as conn:
        dialect.advisory_lock(conn, SETUP_LOCK_KEY)  # one bootstrap at a time; the file lock itself on SQLite
        if inspect(conn).has_table(m.company.name) and conn.execute(select(m.company.c.id).limit(1)).first():
            raise Refusal(ALREADY, "books_exist")
        _schema(conn)
        cid = new_id()
        conn.execute(m.company.insert().values(id=cid, name=None, functional_currency=None,
                                               fiscal_year_start_month=None, date_order=None, status="pending",
                                               created_at=now()))
        _chart_groups(conn, cid)
        ensure_owner(conn, cid)
        _record_all_plugins(conn)
        if runtime_role and not dialect.is_sqlite(conn):  # SQLite books have no roles or grants.
            from .grants import apply_grants

            apply_grants(conn, runtime_role)
    return cid


def _schema(conn: Connection) -> None:
    """What `db.create_all` makes, on the caller's transaction: core's tables by migration, the engine's ownership
    mark and the books' identity, each only if absent."""
    upgrade(conn)
    if not conn.execute(select(owner.c.mark)).first():
        conn.execute(owner.insert().values(mark=OWNER_MARK))
    if not conn.execute(select(books_identity.c.books_id)).first():  # written once, at the books' first init
        conn.execute(books_identity.insert().values(id=1, books_id=str(uuid.uuid4())))


def _chart(conn: Connection, cid: str) -> None:
    """The chain head (it exists before the first posting) and the base chart, which names
    no currency and no year."""
    _chart_groups(conn, cid)
    insert_standard_leaves(conn, cid)


def _chart_groups(conn: Connection, cid: str) -> None:
    """The chain head and the 6 group accounts (1000-6000): the pending chart. The approved set-up
    lays one chart of leaves on top: the standard leaves, or the US chart for US books."""
    conn.execute(m.posting_chain_head.insert().values(company_id=cid, last_seq=0, last_hash="0" * 64))
    for number, aname, root, atype, grp, parent in CHART:
        if not grp:
            continue
        conn.execute(m.account.insert().values(id=new_id(), company_id=cid, number=number, name=aname,
                                               root_type=root, account_type=atype, is_group=True,
                                               parent_id=None))


def insert_standard_leaves(conn: Connection, cid: str) -> None:
    """Every CHART row with `is_group` false, under the company's groups, same columns as `_chart`.
    Numbers already present are left alone, so books whose pending chart was laid whole keep it."""
    have = set(conn.execute(select(m.account.c.number).where(m.account.c.company_id == cid)).scalars())
    parents = dict(conn.execute(select(m.account.c.number, m.account.c.id).where(
        m.account.c.company_id == cid, m.account.c.is_group.is_(True))).all())
    for number, aname, root, atype, grp, parent in CHART:
        if grp or number in have:
            continue
        side = {"normal_side": SIDES[number]} if number in SIDES else {}
        conn.execute(m.account.insert().values(id=new_id(), company_id=cid, number=number, name=aname,
                                               root_type=root, account_type=atype, is_group=False,
                                               parent_id=parents[parent], **side))


def books_start(ctx) -> date:
    """The first date the books cover, read from the set_up_company audit row, key books_start. When the key is
    absent it is the first day of the first financial year."""
    row = ctx.conn.execute(select(m.audit_log.c.detail).where(
        m.audit_log.c.company_id == ctx.company_id,
        m.audit_log.c.action == "set_up_company").order_by(m.audit_log.c.at).limit(1)).scalar_one_or_none()
    if row:
        try:
            detail = json.loads(row) if isinstance(row, str) else row
        except (ValueError, TypeError):
            detail = None
        if isinstance(detail, dict) and detail.get("books_start"):
            return date.fromisoformat(detail["books_start"])
    first = ctx.conn.execute(select(m.fiscal_year.c.start_date).where(
        m.fiscal_year.c.company_id == ctx.company_id).order_by(m.fiscal_year.c.label).limit(1)).scalar_one()
    return first


def open_year(conn: Connection, cid: str, fy: int, fy_start_month: int) -> None:
    """Fiscal year `fy`, open, with twelve calendar-month periods, contiguous from its start."""
    start, end = fiscal_year_bounds(fy, fy_start_month)
    fyid = new_id()
    conn.execute(m.fiscal_year.insert().values(id=fyid, company_id=cid, label=fy, start_date=start,
                                               end_date=end, status="open"))
    for i in range(12):
        mi = (start.month - 1 + i) % 12 + 1
        y = start.year + (start.month - 1 + i) // 12
        conn.execute(m.fiscal_period.insert().values(
            id=new_id(), company_id=cid, fiscal_year_id=fyid, period_no=i + 1, start_date=date(y, mi, 1),
            end_date=date(y, mi, calendar.monthrange(y, mi)[1]), status="open"))


def _record_all_plugins(conn: Connection) -> None:
    """Every loaded plugin except core, in migration order: its tables, then its record. A default plugin is
    switched on, as the company install leaves it; every other plugin is recorded switched off, without the
    dependency and mail-connector checks. The grants that follow cover every plugin's tables, so a card can switch
    one on later."""
    recorded = set(conn.execute(select(m.plugin_install.c.name)).scalars())  # per books, not per company
    for name in migration_order(REGISTRY.order):  # core is not an installable plugin
        if name == "core" or name in recorded:
            continue
        p = REGISTRY.plugins[name]
        if p.manifest.tier == "default" and p.manifest.publisher == PUBLISHER:
            install_into(conn, p)  # its branch, its record and the checks, as the company install does
        else:
            if p.migrations is not None:
                upgrade_plugin(conn, p.name)  # its branch to its head, on the caller's transaction
            record_disabled(conn, p)


def _install_plugins(conn: Connection) -> None:
    """The first-party plugins these books do not have yet; never a mail connector that sends for real."""
    installed = set(conn.execute(select(m.plugin_install.c.name)).scalars())  # per books, not per company
    # one message connector per set of books: a set that has one keeps it, whichever the owner chose
    connector = any(MESSAGE_SLOTS & set(REGISTRY.plugins[n].slots) for n in installed if n in REGISTRY.plugins)
    for name in migration_order(REGISTRY.order):  # core is not an installable plugin
        p = REGISTRY.plugins[name]
        # a mail connector that sends for real is the owner's choice, installed by them; the folder connector is not
        sends = "send_message" in p.slots
        if name == "core" or name in installed or sends or (connector and MESSAGE_SLOTS & set(p.slots)):
            continue
        if p.kind == "country-pack":  # a country pack is the owner's choice: recorded off, switched on
            record_disabled(conn, p)  # by its own setup
            continue
        if p.manifest.publisher != PUBLISHER:  # never switched on in new books, approval or none
            if p.migrations is not None:
                upgrade_plugin(conn, p.name)  # its tables, so the switch-on card has them
            record_disabled(conn, p)
            continue
        install_into(conn, p)  # its branch, then its record
        connector = connector or bool(MESSAGE_SLOTS & set(p.slots))
