# Build an app for ERPClaw

This guide is for a Python developer who has never seen ERPClaw.
It is written for version 3.16.0.

ERPClaw is an open source accounting and ERP program.
People use it by chat: they ask for something in plain words.
An app adds new things that people can ask for.

**Read this first.** This is what you can do with 3.16.0:

| Question | Today |
|---|---|
| Can I write an app? | Yes. This guide shows how. |
| Can I test it? | Yes, with the test kit. The kit makes test books on your computer, plays each change of your app in them, and runs nine checks. |
| Can I try it in the chat? | Yes, in demo books on your own computer. See [Try your app in the chat](#try-your-app-in-the-chat). |
| Can I add it to real books, also my own? | No. To real books, ERPClaw adds only a signed app, and this release lists no signing key. |
| Can I give it to other people? | Not directly. An app can reach users only as a part of ERPClaw, after AvanSaber reads its code and accepts it. See [How an app gets to users](#how-an-app-gets-to-users). |

"Outside app" in this guide means an app that is not a part of ERPClaw. Your app is one.

In this guide:

- [What an app can do](#what-an-app-can-do)
- [What an app cannot do](#what-an-app-cannot-do)
- [The rules that protect the books](#the-rules-that-protect-the-books)
- [The parts of an app](#the-parts-of-an-app)
- [Prepare your computer](#prepare-your-computer)
- [Your first app, step by step](#your-first-app-step-by-step)
- [Undo](#undo)
- [Run the test kit](#run-the-test-kit)
- [Try your app in the chat](#try-your-app-in-the-chat)
- [Versions and migrations](#versions-and-migrations)
- [Licences](#licences)
- [How an app gets to users](#how-an-app-gets-to-users)
- [A checklist](#a-checklist)

Every field and every rule is in the full contract page, [contract.md](contract.md).
This guide shows the parts you need first.

## What an app can do

An app is a Python package.
It declares what it adds in one object, the manifest.
ERPClaw reads the manifest when it starts, and refuses an app whose code does not match it.

An app can add:

| What | Example | Manifest field |
|---|---|---|
| An action that changes the books | Record a tip | `contracts`, with the effect `write` |
| An action that only reads | List the tips | `contracts`, with the effect `read` |
| A figure with a written definition | The total of the tips in a period | `metrics` |
| Its own tables | One row for each tip | `owned_tables` |
| Its own kind of posting in the ledger | A tip | `voucher_types` |
| Its own document numbers | `TIP` numbers | `series` |
| A report, or a file in the export | | `reports`, `export_files` |
| A service that other apps call | The number of a tip | `services` |
| A filler for a fixed place in the engine, a slot | An invoice's pay link | `slots` |

An app can call the services of other apps, when it lists them in `uses`.
An app can call hosts on the internet through the functions of the core, when it lists the hosts in `capabilities`.

## What an app cannot do

An app runs in the same process as ERPClaw.
**It is not held in a sandbox.**
So the limits below are held by checks at the start, by the test kit and by a person who reads the code.
They are not walls around the code.

ERPClaw refuses to load an app that does one of these things:

- It declares an action, a figure or a service that is not in its code, or the other way round.
- It uses a name that another app owns.
- It fills a slot that the engine does not have. An app cannot add a slot.
- It fills the slot `send_message`. Only the apps of AvanSaber send email for the books.
- It asks to be on in new books (`tier="default"`). Your app starts switched off. The owner switches it on with a card.

The test kit refuses an app that does one of these things:

- It imports a core name that is not on the list of public names.
- It names a table of another app.
- It gives its own tables, actions or posting types a name that is not the app's name and does not begin with the app's name and `_`.
- One of its scenarios changes the books when the card is declined.

ERPClaw refuses a wheel that holds native code, or that needs a package which the release of ERPClaw does not ship.

An outside app does not run in the Store build of ERPClaw (the build for an app store), or with books that are one SQLite file.
The kit can use a SQLite file for test books. That is only for a test.

## The rules that protect the books

These rules are the reason why people can trust an app with their books.

### 1. Every change comes as a card

An app never changes the books when someone asks for a change.
It prepares a card.
The card shows what will be written.
The books do not change until a person approves the card.

```
 a person asks in the chat
          |
          v
   preview(ctx, inp)       checks the request and builds the card, writes nothing
          |
          v
   a person reads the card and approves it, or declines it
          |
          v
   preview runs again      a difference makes a new card, and nothing is written
          |
          v
   commit(ctx, inp, key)   writes everything in one transaction, or nothing
```

A card is valid for 10 minutes.
A card that waits for another person is valid for 24 hours.
When the same card is approved two times, the books change one time.

There is one exception, and the owner controls it.
The owner can set a posting limit for routine entries.
An entry at or below the limit posts with no card.
This holds only for an action that declares `policy_class="routine"` and states its amount.
An action that declares nothing always asks.
An entry that repeats one from the last 30 minutes always asks too, and the card says so.

### 2. An app never writes the ledger by itself

The ledger is the list of postings.
Your app does not insert rows into it.
It gives the lines to `ledger.post`, inside the commit of an approved card.

The core checks the lines:

- There are at least two lines.
- Each line is a debit or a credit, never both.
- The debits equal the credits.
- The date is in an open period.
- The document is not in the books already.

If a check fails, nothing is written.

Do not write in `preview`.
ERPClaw does not stop a write there, and it would be saved before anyone approves.
Check 7 of the test kit declines a card of each scenario, and fails when a table changed.

### 3. Amounts are exact decimals

Use `Decimal` for money, never `float`.
`to_amount(value, currency)` reads an amount.
It refuses a float, text with an exponent or a thousands separator, and a digit other than zero beyond the decimal places of the currency.

### 4. An undo is a reversing entry

A posting is never changed and never deleted.
To undo it, the app adds a second posting with the debits and the credits swapped.
Both stay in the books.
`ledger.reverse` does this.
A posting can be reversed one time, and never on a date before the original.

### 5. A refusal is a clear sentence

When a request is not clear, or is not allowed, raise `Refusal` with a sentence that a person can read.
`Refusal` can also carry the choices, such as the names of the accounts.
Do not guess an account.

## The parts of an app

The example in this guide is the tip jar.
It records tips, thanks the giver and lists the tips.
It is in the ERPClaw code, in the folder `tests/fixtures/outside_plugin/`.
The folder has three releases of the app: `v1` is release 1.0.0, `v2` is 1.1.0 and `v3` is 1.2.0.

This is release 1.0.0:

```
v1/
  pyproject.toml                      the project, with the entry point
  src/tip_jar/
    __init__.py                       the manifest and the PLUGIN object
    tables.py                         the tables of the app
    tips.py                           the actions
    kit_scenarios.py                  one example of each write, for the test kit
    migrations/versions/
      tip_jar_0001_tips.py            makes the table in the books
```

An app needs one top-level package and one entry point.
An app with no tables needs no `tables.py` and no `migrations` folder.

## Prepare your computer

You need git and [uv](https://docs.astral.sh/uv/).
For the full test of an app with tables you also need PostgreSQL 15 or newer.
The [README](https://github.com/avansaber/erpclaw#readme) shows how to install them.

**The code of an app runs as you.**
It can read your files, use your network and open other books on this computer.
So test only an app that you wrote or that you trust, on a computer without real books.

### Get the code

This also installs the test kit.

```
git clone https://github.com/avansaber/erpclaw.git
cd erpclaw
uv sync --locked --python 3.12
```

Run each `uv run` command of this guide in this folder, `erpclaw`.

### A first test, with no database server

The kit can make its test books in one file.
**The kit drops every table in this file.**
So the kit accepts only a file whose name ends in `_test`, before the `.db`.
Give the full path of the file. `$HOME` is your home folder.

Test the example app, to see that everything works:

```
uv run erpclaw-plugin-kit --path tests/fixtures/outside_plugin/v1/src --object tip_jar:PLUGIN --only 1,2,4,5,6,7,8,9 --database-url "sqlite:///$HOME/tip_jar_test.db"
```

The command prints nine lines.
Eight of them end with `passed`.
The line of check 3 says `not run`, because the command leaves it out.
Check 3 tests the migrations of an app, and it needs PostgreSQL.

This test is good while you write.
An app with no tables needs no more: leave out `--only`, and all nine checks run with the file.

### The full test, with PostgreSQL

Make a database for the test kit.
**The kit drops every table in this database.**
So the kit accepts only a database whose name ends in `_test`.
Use a role of its own for the kit, `erpclaw_kit`.
Do not use `erpclaw_owner` from the README: that role owns real books, and the kit runs the code of the app.

On Ubuntu:

```
sudo -u postgres createuser --login --pwprompt erpclaw_kit
sudo -u postgres createdb -O erpclaw_kit -T template0 tip_jar_test
```

On macOS:

```
createuser --login --pwprompt erpclaw_kit
createdb -O erpclaw_kit -T template0 tip_jar_test
```

`createuser` asks for a new password two times.
Put this line into the file `~/.pgpass`, with that password.
The README shows how to make the file.

```
localhost:5432:tip_jar_test:erpclaw_kit:the-kit-password
```

Now run all nine checks on the example:

```
uv run erpclaw-plugin-kit --path tests/fixtures/outside_plugin/v1/src --object tip_jar:PLUGIN --database-url postgresql+psycopg://erpclaw_kit@localhost:5432/tip_jar_test
```

The address holds no password.
PostgreSQL reads the password from the file `~/.pgpass`.

The command prints nine lines.
Each one ends with `passed`.

## Your first app, step by step

You build the tip jar, release 1.0.0.
Each code block below is a part of the example, with no change.
Some long parts are left out, and the text says so.
The full files are in `tests/fixtures/outside_plugin/v1/`.

Copy the example to a folder `tip-jar` beside the folder `erpclaw`.
Then read the steps with the files open, and change the files:

```
cp -R tests/fixtures/outside_plugin/v1 ../tip-jar
```

For your own app, use your own name in place of `tip_jar`.
A name has 2 to 40 characters: small letters, digits and `_`, and it starts with a letter.
The name is in these places:

- `pyproject.toml`: the project name and the entry point.
- The folder `src/tip_jar`.
- The migration: its file name, `revision`, `branch_labels`, `creates` and the names of the tables.
- `tables.py`: the names of the tables and of their constraints, and the mark `owner`. The migration holds the names of the constraints too.
- `tips.py`: the names of the actions, the figure and the posting type, and the app name in each contract.
- `__init__.py`: `name`, `distribution`, `source`, and the area, also in `tool_areas`.
- `kit_scenarios.py`: the names of the actions.
- The kit command: `--object your_name:PLUGIN`.

Change the series `TIP` too, in `tips.py` and in the manifest. It belongs to the example.
The review gives each app that AvanSaber accepts its own series.

### Step 1. The project file

`pyproject.toml`:

```toml
[project]
name = "tip-jar"
version = "1.0.0"
description = "An example tip jar plugin, kept outside the engine to prove the contract"
license = "MIT"
requires-python = ">=3.12,<3.13"
dependencies = ["erpclaw-core"]

[project.entry-points."erpclaw.plugins"]
tip_jar = "tip_jar:PLUGIN"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"
```

The entry point `tip_jar` is the name of the app.
It points to the object `PLUGIN` in the package `tip_jar`.
ERPClaw needs Python 3.12.

Your app can use only packages that ERPClaw ships, at the version that ERPClaw ships.
The tip jar also imports `sqlalchemy`, `pydantic` and `alembic`.
They come with `erpclaw-core`.

### Step 2. The table

`src/tip_jar/tables.py`:

```python
from sqlalchemy import (Boolean, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint, String, Table,
                        UniqueConstraint)

from erpclaw_core.db import Runtime, metadata

tip = Table(
    "tip_jar_tip", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(30), nullable=False),
    Column("received_on", Date, nullable=False),
    Column("account_id", String(36), nullable=False),
    Column("income_id", String(36), nullable=False),
    Column("thanked", Boolean, nullable=False),
    Column("operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "account_id"], ["account.company_id", "account.id"],
                         name="fk_tip_jar_tip_account"),
    ForeignKeyConstraint(["company_id", "income_id"], ["account.company_id", "account.id"],
                         name="fk_tip_jar_tip_income"),
    UniqueConstraint("company_id", "id", name="uq_tip_jar_tip_company_id"),
    UniqueConstraint("company_id", "number", name="uq_tip_jar_tip_number"),
    UniqueConstraint("operation_key", name="uq_tip_jar_tip_operation_key"),
    info={"owner": "tip_jar", "runtime": Runtime(insert=True, update=("thanked",))},
)
```

Look at these points:

- The name of the table is `tip_jar_tip`. Each table of your app begins with the name of your app and `_`.
- Each row has a `company_id`. Each key to a row of the company holds the `company_id` too.
- There is no amount in the table. The amount is in the posting, and the app reads it from there. So the two can never differ.
- `operation_key` holds the key of the card. With it the app finds the row again.
- `info` holds two marks. `owner` names your app.
- `runtime` says what the running program may do with the table. Here it may add a row, and it may change only the column `thanked`. It may not delete a row. Each table needs this mark. Without it, ERPClaw refuses to give the rights to the running program. The kit has no check for this mark: it can pass, or fail with only the word `'runtime'`.

### Step 3. The migration

A migration makes the table in the books of a user.
ERPClaw uses Alembic for this.

`src/tip_jar/migrations/versions/tip_jar_0001_tips.py`, without its first comment:

```python
from alembic import op
import sqlalchemy as sa

revision = 'tip_jar_0001'
down_revision = None
branch_labels = ('tip_jar',)
depends_on = None
creates = ('tip_jar_tip',)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.create_table('tip_jar_tip',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('number', sa.String(length=30), nullable=False),
        sa.Column('received_on', sa.Date(), nullable=False),
        sa.Column('account_id', sa.String(length=36), nullable=False),
        sa.Column('income_id', sa.String(length=36), nullable=False),
        sa.Column('thanked', sa.Boolean(), nullable=False),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['company_id', 'account_id'], ['account.company_id', 'account.id'],
                                name='fk_tip_jar_tip_account'),
        sa.ForeignKeyConstraint(['company_id', 'income_id'], ['account.company_id', 'account.id'],
                                name='fk_tip_jar_tip_income'),
        sa.UniqueConstraint('company_id', 'id', name='uq_tip_jar_tip_company_id'),
        sa.UniqueConstraint('company_id', 'number', name='uq_tip_jar_tip_number'),
        sa.UniqueConstraint('operation_key', name='uq_tip_jar_tip_operation_key'),
    )


def downgrade() -> None:
    op.drop_table('tip_jar_tip')
```

Your app has its own branch of migrations:

- The first revision has `down_revision = None`.
- Its `branch_labels` holds the name of your app.
- `depends_on` is always `None`.
- `creates` names the tables that the revision makes. All of them together are your `owned_tables`.

ERPClaw never runs `downgrade`.

### Step 4. What a person can say

The rest of the code is in `src/tip_jar/tips.py`.
It begins with these imports and names:

```python
from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field, WithJsonSchema
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.accounts import find_account
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.metrics import Metric, MetricResult, MetricRow
from erpclaw_core.money import PLAIN, MoneyError, quantize, to_amount, to_decimal
from erpclaw_core.numbering import next_number

from . import tables as t

RECORD = "tip_jar_record_tip"
THANK = "tip_jar_thank_tip"
LIST = "tip_jar_list_tips"
VOUCHER = "tip_jar_tip"
SERIES = "TIP"
TOTAL = "tip_jar_tips_total"
```

Import only the names that the contract page lists under "Core helpers an app may import".
Check 9 of the kit refuses any other name.

An input model says what the action takes:

```python
def _plain_amount(value):
    if isinstance(value, (bool, float)) or (isinstance(value, str) and not PLAIN.fullmatch(value.strip())):
        raise ValueError("The amount must be an exact plain number.")
    if isinstance(value, Decimal) and (not value.is_finite() or value.as_tuple().exponent > 0):
        raise ValueError("The amount must be an exact plain number.")
    return value


class RecordTipInput(Input):
    amount: Annotated[Decimal, BeforeValidator(_plain_amount), WithJsonSchema({"type": "string"})] = Field(
        description="The tip received as exact decimal text, e.g. 25.00.")
    cash_account: str = Field(
        max_length=200, description="The account the cash went into, by number or name, exactly as the owner said it.")
    income_account: str = Field(
        max_length=200, description="The income account for the tip, by number or name, exactly as the owner said it.")
    date: dt.date | None = Field(
        default=None, description="The date received, only if the owner said one.")
```

The chat model reads the descriptions, so write them with care.
`Input` refuses a field that you did not declare.
The amount comes as text and becomes an exact `Decimal`.
The date is empty when the person said none.

### Step 5. The plan

The plan checks the request and works out what to write.
It writes nothing.
The card and the commit both use it, so they cannot differ.

```python
@dataclass
class TipPlan:
    amount: Decimal
    cash: dict
    income: dict
    received_on: dt.date
    period: dict


def _resolve(ctx: Ctx, said: str, field: str) -> dict:
    try:
        return find_account(ctx, said)
    except Refusal as refusal:
        refusal.data["field"] = field
        raise


def _plan(ctx: Ctx, inp: RecordTipInput) -> TipPlan:
    try:
        amount = to_amount(inp.amount, ctx.currency)
    except MoneyError as exc:
        raise Refusal(f"The amount must be a plain amount in {ctx.currency}: {exc}.", "bad_amount") from None
    if amount <= 0:
        raise Refusal("The amount must be more than zero.", "bad_amount")
    cash = _resolve(ctx, inp.cash_account, "cash_account")
    income = _resolve(ctx, inp.income_account, "income_account")
    for acc in (cash, income):
        if acc["account_type"] == "stock":
            raise Refusal(f"{acc['number']} {acc['name']} can only be changed by stock actions: "
                          "goods received, opening stock, a stock count.", "stock_account")
    received_on = inp.date or ctx.today
    if received_on > ctx.today:
        raise Refusal("A tip can't be dated in the future.", "future_date")
    period = dict(ledger.open_period(ctx, received_on))
    lines = [ledger.Line(cash["id"], debit=amount), ledger.Line(income["id"], credit=amount)]
    ledger.check_post(ctx, received_on, VOUCHER, None, lines)
    return TipPlan(amount, cash, income, received_on, period)
```

`ctx` is the context of the request.
It holds the connection (`ctx.conn`), the company (`ctx.company_id`), its currency (`ctx.currency`) and its date (`ctx.today`).
Always use `ctx.today`, not the clock of the computer.

`find_account` finds an account by its number or its name.
It refuses a name that it cannot find, and gives the choices.
When the person said only a part of the name, ERPClaw adds a sentence to the card, such as "You said returns. In the books: Sales Returns."

`ledger.check_post` runs the checks of the ledger and writes nothing.
So a person learns about a problem before the card, not after it.

### Step 6. The card

```python
def preview_record_tip(ctx: Ctx, inp: RecordTipInput) -> Preview:
    plan = _plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Record a tip received")
    sh.line("Amount", f"{sh.amount(plan.amount)} {ctx.currency}")
    sh.line("Cash account", f"{plan.cash['number']} {plan.cash['name']}")
    sh.line("Income account", f"{plan.income['number']} {plan.income['name']}")
    sh.line("Date", f"{plan.received_on:%d %b %Y}")
    for acc, debit in ((plan.cash, True), (plan.income, False)):
        sign = "+" if debit == (acc["normal_side"] == "debit") else "-"
        sh.book(f"{acc['name']} ({acc['number']}) {sign}{sh.amount(plan.amount)}")
    return Preview(sh.card(), _token(plan.amount, plan.cash["id"], plan.income["id"], plan.received_on))


def read_set_record_tip(ctx: Ctx, inp: RecordTipInput) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp)
    return [("company", ctx.company_id), ("fiscal_period", plan.period["id"]),
            ("account", plan.cash["id"]), ("account", plan.income["id"])]
```

`Shown` builds the card.
`sh.line` adds a line.
`sh.book` adds a line to the part that shows the effect on the books.
Write each amount with `sh.amount`.
It formats the figure and records it, and ERPClaw compares the two.
On a card, give `sh.amount` only the figure.
A second value is a name for the figure, and it is for the text of an answer, as in the next step.
A figure with a name on a card is an error, and no card is made.

This is what the card holds for a tip of 25.00, from Bank and Sales:

```
Record a tip received

Company          Kit Books
Amount           25.00 USD
Cash account     1100 Bank
Income account   4100 Sales
Date             26 Oct 2026

Bank (1100) +25.00
Sales (4100) +25.00

Valid 10 minutes. Rechecked before saving.
```

ERPClaw adds the line `Company` and the last line.

The second value of `Preview` is a token.
The contract asks that it changes when something that the card depends on changes.
ERPClaw itself finds an old card with the values on the card and with the read set. So put each value that matters on the card or into the read set.
The example makes a hash of the values:

```python
def _token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()
```

`read_set` names the rows that the result depends on.
If one of them changes before the approval, the person gets a new card.

### Step 7. The commit

```python
def _tip_result(ctx: Ctx, row: dict) -> Result:
    cash = dict(ctx.conn.execute(select(m.account).where(m.account.c.id == row["account_id"])).mappings().one())
    income = dict(ctx.conn.execute(select(m.account).where(m.account.c.id == row["income_id"])).mappings().one())
    amount = _amounts(ctx, [row["id"]])[row["id"]]
    sh = Shown(ctx.currency)
    shown = sh.amount(amount, "amount", row["number"])
    text = (f"Recorded tip {row['number']}: {shown} {ctx.currency} received on "
            f"{row['received_on']:%d %b %Y}, into {cash['name']} from {income['name']}.")
    return Result(text, {"number": row["number"], "amount": format(amount, "f")}, [shown], sh.amounts)


def commit_record_tip(ctx: Ctx, inp: RecordTipInput, key: str) -> Result:
    plan = _plan(ctx, inp)
    voucher_id = new_id()
    number = next_number(ctx, SERIES, plan.received_on)
    ctx.conn.execute(t.tip.insert().values(
        id=voucher_id, company_id=ctx.company_id, number=number, received_on=plan.received_on,
        account_id=plan.cash["id"], income_id=plan.income["id"], thanked=False, operation_key=key,
        created_at=now()))
    lines = [ledger.Line(plan.cash["id"], debit=plan.amount),
             ledger.Line(plan.income["id"], credit=plan.amount)]
    posted = ledger.post(ctx, plan.received_on, VOUCHER, voucher_id, lines, operation_key=key)
    audit(ctx, RECORD, t.tip.name, voucher_id,
          detail={"number": number, "amount": str(plan.amount), "posting_id": posted.posting_id})
    row = dict(ctx.conn.execute(select(t.tip).where(t.tip.c.id == voucher_id)).mappings().one())
    return _tip_result(ctx, row)


def record_tip_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(t.tip).where(t.tip.c.operation_key == key)).mappings().first()
    return None if row is None else _tip_result(ctx, dict(row))
```

This runs only after a person approved the card.

- It makes the plan again, so it works with the books as they are now.
- `next_number` gives the next number of the series `TIP`.
- It adds the row, then posts the lines with `ledger.post`.
- `audit` writes who did what.
- `record_tip_by_key` finds the result of a card that was approved before. The loader asks for this function. ERPClaw itself reads the result that it stored.

All of it is one transaction.
If one part fails, the books do not change.

Now join the parts:

```python
RECORD_TIP = WriteContract(
    RECORD, "tip_jar", "write",
    "Record a tip received: debit the account the cash went into, credit an income account.",
    RecordTipInput, preview=preview_record_tip, commit=commit_record_tip,
    find_by_operation_key=record_tip_by_key, read_set=read_set_record_tip,
    amounts=("amount",), moves_money=True)
```

Each write needs `preview`, `commit`, `find_by_operation_key` and `read_set`.
ERPClaw refuses to load a write without them.
`amounts` lists the names of the figures that the answer may hold.

### Step 8. A write that moves no money

The second action marks a tip as thanked.
It posts nothing, and it says so:

```python
class ThankTipInput(Input):
    tip: str = Field(max_length=30, description="The tip's number, as the tip list shows it.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Thanking a tip posts nothing, so it takes no date."""
        return True
```

```python
THANK_TIP = WriteContract(
    THANK, "tip_jar", "write", "Mark one tip as thanked.",
    ThankTipInput, preview=preview_thank_tip, commit=commit_thank_tip,
    find_by_operation_key=thank_tip_by_key, read_set=read_set_thank_tip,
    moves_money=False, no_date_reason={"en": "thanking a tip posts nothing."})
```

Because the action takes no date, it gives a reason.
The reason is one English sentence with no digit, and it ends with a full stop.
The functions between these two parts are in the example file.

### Step 9. A read

The amount of a tip is in its posting.
This function reads it from the ledger:

```python
def _amounts(ctx: Ctx, tip_ids: list[str]) -> dict[str, Decimal]:
    """Each tip's amount, from its own posting: the debit to the account the cash went into."""
    p, e = m.posting, m.ledger_entry
    found: dict[str, Decimal] = {}
    for tip_id, debit in ctx.conn.execute(select(p.c.voucher_id, e.c.debit).join(
            e, (e.c.posting_id == p.c.id) & (e.c.company_id == p.c.company_id)).where(
            p.c.company_id == ctx.company_id, p.c.voucher_type == VOUCHER, p.c.voucher_id.in_(tip_ids))).all():
        found[tip_id] = found.get(tip_id, Decimal("0")) + to_decimal(debit)
    return found
```

The action that lists the tips uses it.
A read has only a `run` function.
It makes no card.

```python
class ListTipsInput(Input):
    pass


def _tip_line(ctx: Ctx, sh: Shown, row: dict, amount: Decimal) -> tuple[str, str]:
    shown = sh.amount(amount, "amount", row["number"])
    thanked = "thanked" if row["thanked"] else "not thanked yet"
    return f"{row['number']}: {shown} {ctx.currency} on {row['received_on']:%d %b %Y} ({thanked}).", shown


def run_list_tips(ctx: Ctx, inp: ListTipsInput) -> Result:
    rows = [dict(r) for r in ctx.conn.execute(select(t.tip).where(
        t.tip.c.company_id == ctx.company_id).order_by(t.tip.c.received_on, t.tip.c.number)).mappings()]
    if not rows:
        return Result("No tips recorded.", {"tips": []})
    amounts = _amounts(ctx, [row["id"] for row in rows])
    sh = Shown(ctx.currency)
    paired = [_tip_line(ctx, sh, row, amounts[row["id"]]) for row in rows]
    lines = [line for line, _ in paired]
    figures = [shown for _, shown in paired]
    data = [{"number": row["number"], "amount": format(amounts[row["id"]], "f"),
             "received_on": row["received_on"].isoformat(), "thanked": row["thanked"]} for row in rows]
    return Result("Tips received:\n" + "\n".join(lines), {"tips": data}, figures, sh.amounts)


LIST_TIPS = Contract(
    LIST, "tip_jar", "read", "List the tips received.",
    ListTipsInput, run=run_list_tips, amounts=("amount",))
```

`sh.amount` records each figure with its name.
ERPClaw checks that each recorded figure is in the text, and that its name is in `amounts`.
If not, it does not show the answer.

The example also has the figure `tip_jar_tips_total`, at the end of the file.
When there are no tips, it answers "no data", never zero.

### Step 10. The manifest

`src/tip_jar/__init__.py`:

```python
"""Tip jar: record tips received, thank the giver, and list the tips."""
from erpclaw_core.declarations import AreaDecl, PostingType, ToolPlace
from erpclaw_core.manifest import Capabilities, Manifest, Source
from erpclaw_core.plugins import Plugin

from . import tables as t
from .tips import LIST, LIST_TIPS, RECORD, RECORD_TIP, THANK, THANK_TIP, TIPS_TOTAL, TOTAL, VOUCHER

MANIFEST = Manifest(
    name="tip_jar", version="1.0.0", publisher="Example Author", distribution="tip-jar",
    licence="MIT", source=Source(repository="https://example.com/example-author/tip-jar",
                                 commit="tip-jar-1.0.0"),
    engine=">=0.0.2", after_core_revision="0039", depends={}, conflicts=[],
    owned_tables=[t.tip.name],
    contracts={RECORD: "write", THANK: "write", LIST: "read"}, calls=[],
    slots={}, voucher_types=[VOUCHER],
    capabilities=Capabilities(network=[], files=[]), metrics=[TOTAL],
    plugin_contract="plugin/5", tier="optional", series=["TIP"],
    areas=[AreaDecl(key="tip_jar", words="tips received", place=10)],
    tool_areas={RECORD: ToolPlace(area="tip_jar", place=10),
                THANK: ToolPlace(area="tip_jar", place=20),
                LIST: ToolPlace(area="tip_jar", place=30)},
    posting_types={VOUCHER: PostingType(moves="movable")},
)
PLUGIN = Plugin(
    manifest=MANIFEST, kind="business-module",
    contracts=[RECORD_TIP, THANK_TIP, LIST_TIPS],
    metrics=[TIPS_TOTAL],
    title="Tip jar", adds="Record tips received, thank the giver, and list the tips.", sends="")
```

Change these fields for your own app:

| Field | What to write |
|---|---|
| `publisher` | Your own name. Write it as plain text in this call. ERPClaw refuses an outside app with the name "AvanSaber Inc". The kit does not. |
| `licence` | One of the accepted licences, see [Licences](#licences). |
| `source` | The address of your code, and the commit you built from. |
| `plugin_contract` | Write `"plugin/6"`. The first two releases of the example are older and say `"plugin/5"`. |
| `after_core_revision` | The newest core migration that your app needs. The core migrations are in `packages/erpclaw-core/src/erpclaw_core/migrations/versions/`. |
| `engine` | The versions of `erpclaw-core` that your app runs on. In 3.16.0 this package has the version 0.0.2. |
| `series` | 1 to 6 capital letters. No other app can have the same series. The review of your app assigns it. |
| `areas`, `tool_areas` | A group for your actions in the list of tools, and the place of each action in it. |
| `posting_types` | For each of your posting types: may its lines be moved to another account later (`movable`), or not (`protected`). |
| `tier` | Always `"optional"`. |

`title`, `adds` and `sends` are words for a person.
They are on the card that switches the app on.
`sends` says what leaves the books through your app. The tip jar sends nothing.

### Step 11. The scenarios

The kit plays each write of your app.
It needs one example of each.

`src/tip_jar/kit_scenarios.py`, without its first comment:

```python
from erpclaw_plugin_kit.play import play

from .tips import RECORD


def _recorded_tip_number(engine) -> str:
    args, _ = record_tip_scenario(engine)
    _, posted = play(engine, RECORD, args)
    return posted["data"]["number"]


def record_tip_scenario(engine):
    return ({"amount": "25.00", "cash_account": "Bank", "income_account": "Sales"},
            "Record a tip of 25.00 received in cash.")


def thank_tip_scenario(engine):
    number = _recorded_tip_number(engine)
    return ({"tip": number}, f"Thank the giver of tip {number}.")


KIT_SCENARIOS = {"tip_jar_record_tip": record_tip_scenario,
                 "tip_jar_thank_tip": thank_tip_scenario}
```

A scenario gets the database engine of the test books.
It returns the arguments of the action, and the words of a person.
When an action needs something in the books first, make it with `play`, as `_recorded_tip_number` does.

## Undo

The tip jar has no undo.
An app that posts to the ledger should have one, because a posting cannot be deleted.
The Transfers app of ERPClaw has a full example, in `plugins/erpclaw-transfer/src/erpclaw_transfer/reverse_transfer.py`.

In the plan, ask the ledger for the reversing lines.
This writes nothing, and it refuses when the undo is not possible:

```python
mirror = ledger.check_reverse(ctx, original["id"], when)
```

In the commit, lock the ledger and post the reversal:

```python
ledger.lock_chain(ctx)
posted = ledger.reverse(ctx, plan.original["id"], plan.when)
```

The undo is a write like any other.
It has its own card, its own `read_set` and its own scenario.
The manifest field `rights` says what a person must hold to approve it.
Transfers asks for the right `reverse`.

## Run the test kit

The kit makes empty test books, switches your app on and runs nine checks.
Run it in the `erpclaw` folder.
Give it the `src` folder of your app.

While you write, use a file:

```
uv run erpclaw-plugin-kit --path ../tip-jar/src --object tip_jar:PLUGIN --only 1,2,4,5,6,7,8,9 --database-url "sqlite:///$HOME/tip_jar_test.db"
```

Before you release, run all nine checks with PostgreSQL:

```
uv run erpclaw-plugin-kit --path ../tip-jar/src --object tip_jar:PLUGIN --database-url postgresql+psycopg://erpclaw_kit@localhost:5432/tip_jar_test
```

| Option | What it does |
|---|---|
| `--path FOLDER` | The folder that holds your package. |
| `--object MODULE:ATTR` | Your `PLUGIN` object. It goes together with `--path`. |
| `--database-url URL` | The test database: PostgreSQL, or the full path of a SQLite file. Without it, the kit reads `ERPCLAW_PG_TEST_URL`. |
| `--only N,N` | Run only these checks, such as `--only 1,9`. |
| `--scenarios FILE` | Read the scenarios from this file. |

In the test books the date is always 26 October 2026.

### Read the result

The kit prints one line for each check.
The line has the number and the title of the check, and then one of these words:

| Word | Meaning |
|---|---|
| `passed` | The check found no problem. |
| `failed:` | The problem follows, sometimes on more than one line. The kit shows only the first problem of each check. Check 9 shows all, with the file and the line. |
| `not run:` | You left the check out with `--only`. |

The exit code is 0 when no check failed, 1 when a check failed, and 2 when the kit could not start.
Exit code 0 with `--only` does not mean that all checks passed.
Your app passes when nine lines end with `passed`.

| Check | What it finds | Look here first |
|---|---|---|
| 1 | A name that is not your app's name and does not begin with it and `_`, or a contract version before `plugin/5`. | `__init__.py` |
| 2 | Test books that do not open with only the core, your app and the apps it declares. | `depends` |
| 3 | A migration that fails, changes another table, or loses data. | `migrations/versions/` |
| 4 | A write with no scenario. | `kit_scenarios.py` |
| 5 | A posting that does not balance, or a change in a table of an app that you did not declare. | Your `commit` |
| 6 | A write that says it moves no money, but changes a money table. | `moves_money` |
| 7 | A declined card that changed something, or a card that posts two times. | Your `preview` and your `commit`. A declined card writes nothing. |
| 8 | An app that cannot be switched off and on with its data kept. | Your tables and actions |
| 9 | A core name that is not on the list of public names, or a table that is not yours and not a core table. | Your imports |

One mistake can fail more than one check.
For example, a posting of the tip jar that does not balance fails checks 5 to 8.
Repair the first one, and run the kit again.

When the app does not load, the kit runs no check.
It prints why, and ends with exit code 2.
Most mistakes in the manifest look like this too.
A name that is not your app's name and does not begin with it and `_`, or a contract version before `plugin/5`, fails check 1.

The kit does not test everything:

- Check 3 tests an update only when you give it a case in `KIT_UPGRADES`. The next part shows how.
- It has no check for the `runtime` mark of a table.
- It plays only the scenarios that you give it.
- It does not show you the card, and it does not run your app in the chat. For that, see [Try your app in the chat](#try-your-app-in-the-chat).
- With a SQLite file, check 3 of an app with tables always fails. It needs a PostgreSQL database.

## Try your app in the chat

You can use your app in the chat, in demo books.
Demo books are empty books that you make for a trial.
They run on your own computer, apart from any real books.

**Do not add an app that you did not write or did not read.**
Its code can read all that your computer user can read, real books too.
Use a computer or a computer user that holds no real books.

Know this before you start:

- Books are demo books only when they are made as demo books. ERPClaw has no command that makes demo books from real books, or real books from demo books.
- Never put real business data in them.
- The name of the company in demo books starts with `DEMO: `. So the page header and each card that asks for your approval show that the books are demo books.
- ERPClaw looks for real books on the database server of each books address in the settings: the books, the migration and the owner address. It does not see books in one file. It passes over a database whose name ends in `_test`, and a database that the login may not open.
- Demo books ask for no consent before they use a hosted model. What stands in them goes to its provider.
- With an app that is not signed, the books server takes no keys of other services.
- Demo books need PostgreSQL. They do not work with one SQLite file, and not in the Store build.

You need these things first:

- The `erpclaw` folder from [Prepare your computer](#prepare-your-computer). This part takes it as `~/erpclaw`.
- The programs of PostgreSQL 16 or newer. Step 2 of the [README](https://github.com/avansaber/erpclaw#readme) installs them. For PostgreSQL 15, see the end of step 1 below.
- The chat program. Step 6 of the README builds it, and needs about 15 minutes.
- A key for a model, as in step 7 of the README.
- An app that passes the test kit. The steps below use the tip jar, in the folder `tip-jar` beside `erpclaw`.

The trial has its own database server, its own files and its own ports, so it does not touch what the README made:

```
              your real books        the trial
database      port 5432              port 5433, in ~/erpclaw-demo/pg
books server  port 8001              port 8002
chat          127.0.0.1:8201         localhost:8202
```

Open a new terminal window for steps 1 to 5.

### 1. Make a database server for the demo books

First, let the terminal find the programs of PostgreSQL.
On Ubuntu:

```
export PATH="$PATH:$(ls -d /usr/lib/postgresql/*/bin | sort -V | tail -1)"
```

On a Mac:

```
export PATH="$(brew --prefix postgresql@18)/bin:$PATH"
```

Then, on both:

```
mkdir -p ~/erpclaw-demo && chmod 700 ~/erpclaw-demo
initdb -D ~/erpclaw-demo/pg -U demo_admin -E UTF8 --auth=scram-sha-256 --pwprompt -c port=5433 -c unix_socket_directories=
pg_ctl -D ~/erpclaw-demo/pg -l ~/erpclaw-demo/pg.log start
createuser -h localhost -p 5433 -U demo_admin --login --pwprompt erpclaw_demo_owner
createuser -h localhost -p 5433 -U demo_admin --login --pwprompt erpclaw_demo_rt
createdb -h localhost -p 5433 -U demo_admin -O erpclaw_demo_owner -T template0 erpclaw_demo
```

Run the lines one at a time, because most of them ask for a password.
Choose three different passwords:

- `initdb` asks two times for a new password. It is for `demo_admin`, who manages this server.
- Each `createuser` asks two times for the password of the new role. Then it asks for the password of `demo_admin`.
- `createdb` asks for the password of `demo_admin`.

Put these two lines into the file `~/.pgpass`, with the passwords of the two roles:

```
localhost:5433:*:erpclaw_demo_owner:the-demo-owner-password
localhost:5433:*:erpclaw_demo_rt:the-demo-runtime-password
```

In a password in this file, write `\:` for `:` and `\\` for `\`.
Then make the file readable by you alone:

```
chmod 600 ~/.pgpass
```

Write the settings of the trial into a file:

```
cat > ~/erpclaw-demo/env <<'END'
ERPCLAW_MIGRATION_URL=postgresql+psycopg://erpclaw_demo_owner@localhost:5433/erpclaw_demo
ERPCLAW_DATABASE_URL=postgresql+psycopg://erpclaw_demo_rt@localhost:5433/erpclaw_demo
ERPCLAW_APPROVED_APPS=$HOME/erpclaw-demo/apps
ERPCLAW_HOME=$HOME/erpclaw-demo/files
ERPCLAW_BOOKS_LISTEN=127.0.0.1:8002
ERPCLAW_BOOKS_PUBLIC_URL=http://localhost:8002
END
```

After a restart of the computer, this database server does not run.
This line starts it again. In a new window, run the `export PATH` line first:

```
pg_ctl -D ~/erpclaw-demo/pg -l ~/erpclaw-demo/pg.log start
```

To stop it, run `pg_ctl -D ~/erpclaw-demo/pg stop`.

**PostgreSQL 15 only.** Its `initdb` does not know `-c`.
Leave out the two parts that start with `-c`, and run this line before the start:

```
printf "port = 5433\nunix_socket_directories = ''\n" >> ~/erpclaw-demo/pg/postgresql.conf
```

### 2. Make the demo books

```
cd ~/erpclaw
set -a; . ~/erpclaw-demo/env; set +a
uv run erpclaw-demo-books create
```

It prints: `Demo books made. They stay demo books for ever. Never put real business data in them.`

### 3. Build the app file

An app file is a Python wheel.
Build it from the folder of your app, the one that holds `pyproject.toml`:

```
uv build --wheel --out-dir ~/erpclaw-demo/dist ../tip-jar
```

The tip jar gives the file `tip_jar-1.0.0-py3-none-any.whl`.

### 4. Add the app

```
uv run erpclaw-demo-books add ~/erpclaw-demo/dist/tip_jar-1.0.0-py3-none-any.whl
```

The command checks the file and reads the manifest.
It adds the tables of your app to the demo books, and leaves the app switched off.
For the tip jar it prints:

```
Adds: Record tips received, thank the giver, and list the tips.
Connects to: Nothing outside this computer.
Tip jar 1.0.0 is in these demo books, switched off. It is not signed and nobody reviewed it. Start the books server and switch it on in the chat.
Do not add an app that you did not write or did not read: its code can read all that your computer user can read.
```

When something is wrong, the command says what. When its message says `Nothing was changed.`, the demo books are as they were.

### 5. Start the books server

Make the token and the sign-in code, then start the server:

```
ERPCLAW_OWNER_DATABASE_URL="$ERPCLAW_MIGRATION_URL" uv run python -m erpclaw_books_server.users --name owner
env -u ERPCLAW_MIGRATION_URL uv run erpclaw-books-server
```

The first line prints `token: ...` and `code: ...`. You need both in the next steps.
The code works once, within 10 minutes.

The server prints one line more than for real books: `DEMO BOOKS. Unsigned app: Tip jar 1.0.0.`
Leave this window open. Press Ctrl and C in it to stop the server.

When you need a new code later, open another window and run these lines:

```
cd ~/erpclaw
set -a; . ~/erpclaw-demo/env; set +a
ERPCLAW_OWNER_DATABASE_URL="$ERPCLAW_MIGRATION_URL" uv run python -m erpclaw_books_server.users --name owner --code-only
```

### 6. Start the chat

Open a second terminal window.
The four `XDG` names give the trial its own folder for the conversations.
Without them, the chat of real books and the chat of the trial show the same conversations.

```
cd ~/erpclaw
mkdir -p ~/erpclaw-demo/work ~/erpclaw-demo/chat
sed 's#https://books.example.com/mcp#http://127.0.0.1:8002/mcp#' chatside/customer-opencode.json > ~/erpclaw-demo/work/opencode.json
cd ~/erpclaw-demo/work
export XDG_DATA_HOME=~/erpclaw-demo/chat XDG_STATE_HOME=~/erpclaw-demo/chat XDG_CONFIG_HOME=~/erpclaw-demo/chat XDG_CACHE_HOME=~/erpclaw-demo/chat
read -rs ERPCLAW_BOOKS_TOKEN && export ERPCLAW_BOOKS_TOKEN
read -rs ANTHROPIC_API_KEY && export ANTHROPIC_API_KEY
read -rs OPENCODE_PASSWORD && export OPENCODE_PASSWORD
export OPENCODE_DISABLE_AUTOUPDATE=1 OPENCODE_DISABLE_MODELS_FETCH=1
export ERPCLAW_BOOKS_URL=http://127.0.0.1:8002
erpclaw serve --hostname 127.0.0.1 --port 8202
```

Run the three `read` lines one at a time. They show nothing while you type:

- The first takes the token from step 5.
- The second takes the key of your model. For another model than Claude, change the file `~/erpclaw-demo/work/opencode.json` and the name of the key, as step 7 of the README says.
- The third takes a new password that you choose for this chat page.

Open `http://localhost:8202` in the browser, type the password and click Connect.
Use `localhost` for each page of the trial, not `127.0.0.1`.
A browser keeps one books sign-in for each of the two names. So a sign-in to the trial at `127.0.0.1` ends the sign-in of your real chat.

### 7. Use the app

1. Click "+" (New session). Ask: *Set up my company: Tip Test, in the United States, in US dollars, the year starts on 1 January.*
2. The chat shows a sign-in card. Enter the name `owner` and the code from step 5, and click Sign in.
3. The set-up card shows the name `DEMO: Tip Test`. Click Yes, go ahead.
4. Ask: *Switch on the tip jar.* The card says `Example Author 1.0.0, not signed, not reviewed by AvanSaber`. Click Yes, go ahead.
5. Ask: *Record a tip of 25.00 into Bank as Sales.* The card is the one from [Step 6](#step-6-the-card), with the company `DEMO: Tip Test`. Click Yes, go ahead.
6. The answer starts with `Recorded tip TIP-` and a number. Ask: *List the tips.*

Now ask for the same things in your own words.
This is the test that the kit cannot do: does the model find your action, and does it fill in the right fields?
When it does not, change the description of the action or of the field.

### Change your app

| You want to | Do this |
|---|---|
| Change the code | Stop the books server. Build the app file and add it again, as in steps 3 and 4. Start the server. The version can stay the same, and the app stays on. |
| Change a table | Add a new migration, as in [Change a table](#change-a-table), and add the app again. A migration that ran in the demo books must not change. |
| Go back to a lower version | Start again with empty demo books. |
| Remove the app | Start again with empty demo books. No command removes one app. |

To start again, stop the books server and run these lines in the first window:

```
dropdb -h localhost -p 5433 -U demo_admin erpclaw_demo
createdb -h localhost -p 5433 -U demo_admin -O erpclaw_demo_owner -T template0 erpclaw_demo
rm -rf ~/erpclaw-demo/files ~/erpclaw-demo/apps
```

Then go on with step 2. The app file is still there, so you can leave out step 3.
The new books have a new token, so stop the chat with Ctrl and C and start it again with the new token.
The chat still lists the old conversations. They belong to the old books: click "+" for a new one.
In a new window, first run the `export PATH` line of step 1, and the first two lines of step 2.

### When the trial does not start

| What you see | What to do |
|---|---|
| `command not found` for `initdb` or `createuser` | Run the `export PATH` line of step 1. Each new window needs it. |
| `could not start server`, and `Address already in use` in `~/erpclaw-demo/pg.log` | Another program uses port 5433. Use another port in all lines, in `~/.pgpass` and in `~/erpclaw-demo/env`. Change `port` in `~/erpclaw-demo/pg/postgresql.conf` too. |
| On a Mac: `postmaster became multithreaded during startup` | Run `export LC_ALL=en_US.UTF-8`, then start the database server again. |
| `The database ... on this database server holds books that are not demo books, or ERPClaw cannot look into it.` | The demo books are on a server that also holds other books, or a database that ERPClaw cannot read. Use the server of step 1. |
| `The database ... on the database server that ERPCLAW_MIGRATION_URL points to holds books that are not demo books, or ERPClaw cannot look into it.` (or `ERPCLAW_OWNER_DATABASE_URL`) | That setting in this window still names the server of other books. Run `unset ERPCLAW_OWNER_DATABASE_URL` (or open a new window), then the first two lines of step 2. |
| `ERPClaw v3 needs PostgreSQL`, or `ERPCLAW_APPROVED_APPS names no folder for the app.` | The settings of the trial are not loaded in this window. Run the first two lines of step 2. |
| `These books were not made as demo books.` | The demo books are not made yet. Run step 2, with its line `erpclaw-demo-books create`. |
| In the chat: `The books are not reachable yet; try again in a moment.` | The demo books server does not run. Start it again (step 5). |
| In the chat: `The books do not accept the token of this chat. ...` | The chat has the token of older demo books. Run the first line of step 5 again for a new token, and start the chat again with it (step 6). |
| A page shows `{"error":"sign_in_needed"}` | You are not signed in under this name. Open the page with `localhost`, not `127.0.0.1`, and sign in from the chat. |
| `This database is not empty.` | The demo books are there already. Go on with step 3. For empty books, start again, as above. |
| `The migration file ... already ran in these books and is not the same any more.` | Put the change into a new migration, or start again. |

A trial is not a way to real use.
For that, your app needs a review. See [How an app gets to users](#how-an-app-gets-to-users).

## Versions and migrations

There are three version numbers.

| Number | Where | Meaning |
|---|---|---|
| The version of your app | `version` in the manifest and in `pyproject.toml` | Raise it with each release, in both files. |
| The contract version | `plugin_contract` | The rules between the app and ERPClaw. In 3.16.0 this is `plugin/6`. A later version only adds. A change that removes a name is a new version. |
| The core revision | `after_core_revision` | The state of the core tables that your app needs. |

ERPClaw refuses an app that needs a newer contract version than it has.

### Change a table

Never change a migration that you released.
Add a new one.
Release 1.1.0 of the tip jar adds a note to each tip.

`v2/src/tip_jar/migrations/versions/tip_jar_0002_note.py`, without its first comment:

```python
from alembic import op
import sqlalchemy as sa

revision = 'tip_jar_0002'
down_revision = 'tip_jar_0001'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    op.add_column('tip_jar_tip', sa.Column('note', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('tip_jar_tip', 'note')
```

- `down_revision` names the revision before this one. Only the first revision has a value in `branch_labels`.
- `creates` is empty, because this revision makes no table.
- The new column is nullable, so the old rows stay valid. A default value in the database is also possible.

Add the column to `tables.py` too.
Raise the version in the manifest and in `pyproject.toml`.

Users update their books in one transaction, so a migration must stay inside it.
It must not commit, open a second connection, write a file or call the internet.
The contract page has the full list of these rules.
The rules are code in `tests/release/migration_rules.py`.
This command prints `[]` when a migration follows them.
Otherwise it prints the line and the name of the rule:

```
uv run python -c "import sys; sys.path.insert(0, 'tests/release'); from pathlib import Path; from migration_rules import lint_file; print(lint_file(Path('../tip-jar/src/tip_jar/migrations/versions/tip_jar_0002_note.py')))"
```

### Test an update

The kit can update books that hold data of an old release.
Tell it what the old data looks like.
This is in `kit_scenarios.py` of release 1.1.0.
Copy its imports too, from the top of that file:

```python
def write_tip_at_first_revision(engine) -> None:
    """One tip row with the first revision's columns only (no note), and its two lines."""
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        cash = find_account(ctx, "Bank")
        income = find_account(ctx, "Sales")
        tip_id = new_id()
        conn.execute(t.tip.insert().values(
            id=tip_id, company_id=ctx.company_id, number=next_number(ctx, "TIP", ctx.today),
            received_on=ctx.today, account_id=cash["id"], income_id=income["id"], thanked=False,
            operation_key=new_id(), created_at=now()))
        amount = Decimal("25.00")
        ledger.post(ctx, ctx.today, "tip_jar_tip", tip_id,
                    [ledger.Line(cash["id"], debit=amount), ledger.Line(income["id"], credit=amount)])


KIT_UPGRADES = [("tip_jar_0001", write_tip_at_first_revision)]
```

The function writes one tip as release 1.0.0 did, with no note.
Check 3 stops at the revision `tip_jar_0001`, runs the function, and then runs the rest of the migrations.
The row must still be there.
Add one entry to `KIT_UPGRADES` for each old revision.

### Show your numbers in the ledger

Release 1.2.0 of the example adds a read service with the name `voucher_numbers`.
With it, the general ledger and the list of transactions show the numbers of your documents.
See `voucher_numbers_fn` in `v3/src/tip_jar/tips.py`.

## Licences

The field `licence` must be one of these:

- `MIT`
- `Apache-2.0`
- `BSD-2-Clause`
- `BSD-3-Clause`
- `GPL-3.0-only`
- `GPL-3.0-or-later`
- `LGPL-3.0-or-later`

ERPClaw refuses an app with any other value.

## How an app gets to users

Today there is one way: your app becomes a part of ERPClaw.

1. Send an email to `support@avansaber.com`. Give the name of your app, what it does, and the address of its source code.
2. A person at AvanSaber reads all of the code.
3. AvanSaber decides. An app that it accepts can ship inside a later release of ERPClaw.

Know this before you start:

- No app is sure to be accepted, and there is no fixed time for an answer.
- Do not send a password, a key or data of a real company.
- ERPClaw loads the apps inside it only when they name `AvanSaber Inc` as the publisher. So an accepted app ships under that name, not under yours.

These ways do not work in 3.16.0:

- **A wheel that you give to another person.** ERPClaw asks for a signature, and this release lists no signing key. An app file with no signature stops at the first check: "The app file carries no signing statement."
- **Your own real books.** The same check stops your own app. Only [demo books](#try-your-app-in-the-chat) take it.

## A checklist

- [ ] The name of each table, action, figure, area and posting type begins with the name of the app.
- [ ] Each table has its `owner` and its `runtime` mark.
- [ ] Each write has `preview`, `read_set`, `commit` and `find_by_operation_key`.
- [ ] `preview` and `read_set` write nothing.
- [ ] Each amount is a `Decimal`.
- [ ] Each posting goes through `ledger.post`, and each undo through `ledger.reverse`.
- [ ] Each old release has a case in `KIT_UPGRADES`.
- [ ] The migrations follow the rules of the contract page.
- [ ] `publisher` is your own name, and `licence` is on the list.
- [ ] The test kit, with PostgreSQL if the app has tables, prints nine lines that end with `passed`.
- [ ] You used each action in the chat, in demo books, and each card shows what you expect.
