# USA country pack

US chart of accounts as data, a short explicit list of state sales-tax rates
as data, and idempotent seed functions that apply both to fresh US books. No
separate chart import is needed. The USA app replaces the base
chart for US books, keeping our numbers where they match.

Generation date: 2026-11-17.

## Sources

No published table of US sales tax by place is taken as truth: the pack holds
named rates only, each marked until hand-checked.

- `data/usa_chart.json`: 62 leaf rows under 6 kept groups (1000 Assets, 2000
  Liabilities, 3000 Equity, 4000 Income, 5000 Cost of Goods Sold, 6000
  Expenses; 68 accounts with the groups), adapted from an open US chart of
  accounts; its source and licence are listed in `THIRD_PARTY_NOTICES.md` at
  the repository root. Our numbers kept where they match: 1100 Bank, 1200
  Accounts Receivable, 2100 Accounts Payable, 4100 Sales. Account types with
  no ERPClaw use are dropped (Stock Delivered But Not Billed and the like).
  Of the 62 rows, 4 fill standard categories the others lacked (3130 Owner's
  Capital, 3220 Owner's Draws, 6850 Interest Expense, 6860 Income Tax
  Expense), and the contra accounts carry their own side (1210, 1490, 3210,
  3220, 4120 and 4130; 1490 and 4130 also their roles).
- `data/usa_rates.json`: 10 explicit named rates (4%, 5%, 6%, 6.625%,
  6.875%, 7%, Ohio 5.75, California 7.25, Texas 6.25 and "US ST 0%"), not a
  state table and no city data.
- The manifest has no country or auto-install field, and the loader forbids
  unknown fields, so nothing here installs itself for US books: US setup,
  outside this pack, calls the seed explicitly; see below.
- Per-customer tax exemption: no code here; US books use the action
  `set_customer_tax_exempt` (per-customer flag in `tax_exempt_party`).

## Per-rate check state

Every rate ships as "not checked" (source null, checked_on null) until a
person records a hand check with its source agency and date. `list_tax_rates`
shows a null source as "not checked".

- Ohio 5.75% (Ohio, 5.75): not checked
- California 7.25% (California, 7.25): not checked
- Texas 6.25% (Texas, 6.25): not checked
- New York 4% (New York, 4): not checked
- Wisconsin 5% (Wisconsin, 5): not checked
- Florida 6% (Florida, 6): not checked
- Indiana 7% (Indiana, 7): not checked
- New Jersey 6.625% (New Jersey, 6.625): not checked
- Minnesota 6.875% (Minnesota, 6.875): not checked
- US ST 0% (exempt, 0): not checked

To check a rate, set its `source` (e.g. "Ohio Department of Taxation") and
`checked_on` (ISO date) in `data/usa_rates.json`.

## How US setup calls the seed

The setup wiring is outside this pack; this pack ships the data, the
functions, and the tests. The setup calls, as the owner on fresh books with no
postings:

1. `apply_usa_chart(ctx)`: refused when any posting exists. Deletes the base
   chart's leaf accounts only (keeps the 6 groups 1000-6000 and any tax
   liability accounts already seeded), then inserts the 62 US leaf rows with
   fixed numbers via `accounts.create_account`. Returns
   `{"accounts": <count>}`. A second run replaces the same rows and returns
   the same count.
2. `seed_usa_rates(ctx, checked_only=False)`: for each rates row, inserts the
   `tax_rate` row (kind sale, percent, price excluded) plus its liability
   account 2210+ via `accounts.next_account_number(ctx, 2210, 2299, step=1)` /
   `create_account` ("Tax payable — {name}" under 2000). Skips names that
   already exist. With `checked_only=True`, rows with null source are skipped;
   when none are checked the result holds no names. Returns
   `{"rates": [...names seeded by this call]}`.

Both refuse once postings exist and run on the caller's transaction (the
runtime holds no DELETE on `account`; the suite connects as the owner).

## Pointers

- Exempt customers: use `set_customer_tax_exempt` (per-customer flag).
  No code here.
