# USA country pack

US chart of accounts as data, a short explicit list of state sales-tax rates
as data, and idempotent seed functions that apply both to fresh US books. No
new actions, no new tables, no card surfaces. The USA plugin replaces the base
chart for US books, keeping our numbers where they match.

Generation date: 2026-11-17.

## Sources

No ERP holds a correct US sales-tax-by-place table, so nothing is copied as
truth. Named rates only, each marked until hand-checked.

- ERPNext `erpnext/accounts/doctype/account/chart_of_accounts/verified/us_chart_of_accounts.json`:
  nested tree, 5 roots, 162 `account_number` entries. Converted and compressed
  to 54 leaf rows in `data/usa_chart.json` (6 groups kept: 1000 Assets, 2000
  Liabilities, 3000 Equity, 4000 Income, 5000 Cost of Goods Sold, 6000
  Expenses; total about 60 accounts). Our numbers kept where they match: 1100
  Bank, 1200 Accounts Receivable, 2100 Accounts Payable, 4100 Sales.
  ERPNext-only types dropped (Stock Delivered But Not Billed and the like).
- ERPNext `erpnext/setup/setup_wizard/data/country_wise_tax.json`: the USA
  entry holds 3 samples ("US ST 6%" default, "US ST 4%", "US ST 6.25%").
  Samples only, not a state table. Our `data/usa_rates.json` holds 10 explicit
  named rates instead.
- Odoo `addons/l10n_us_account/__manifest__.py:1-29` (`countries ['us']`,
  `auto_install ['account']`): the trigger shape our manifest cannot express.
  Our `Manifest` has no `countries` or auto-install field, and the loader
  forbids unknown fields, so the gap is recorded here instead of faked. US
  setup, outside this pack, calls the seed explicitly; see below.
- Odoo `addons/l10n_us_account/data/template/account.tax-us.csv` (185 lines:
  23 rates 0%-7.25% x sale/purchase, each with 4 repartition rows) and
  `addons/l10n_us_account/data/template/account.account-us.csv` (130 lines):
  rate-name ideas only. Continuation rows with empty id skipped; no state
  column exists. Our rates take 6 state rates from this list (4%, 5%, 6%,
  6.625%, 6.875%, 7%) plus Ohio 5.75, California 7.25, Texas 6.25 and
  "US ST 0%".
- Odoo `addons/l10n_us/data/res.city.csv` (31,278 lines): address data, no
  rates. Not copied.
- ERPNext `erpnext/regional/united_states/setup.py:31-55`
  (`exempt_from_sales_tax` on Customer, Sales Order, Sales Invoice,
  Quotation): the per-customer exempt idea. No code here; US books use the
  action `set_customer_tax_exempt` (per-customer flag in `tax_exempt_party`).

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
   liability accounts already seeded), then inserts the 54 US leaf rows with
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
