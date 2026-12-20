"""Currency rows from ISO 4217: the names, the added codes, and the codes that are not ISO's.

Revision ID: 0046
Revises: 0045
Data class: backfill

Brings the currency rows of every book, new or existing, to ISO 4217 as its maintenance agency publishes it:
list one (current currencies, published 2026-09-17), each entry whose minor units are a number, and list three
(historic denominations, published 2026-01-01) for 11 withdrawn codes that books may still hold.

What it changes:
- Each row of CURRENCIES gets ISO's name: list one's name as written (without surrounding spaces); for a withdrawn
  code, list three's name from its latest withdrawal. A row's minor units never change here (TWD and UYI keep
  0 and 4; see money.py).
- The codes of list one that the books lack (BOV, CHE, CHW, MXV, USN, VED, XAD and ZWG) are added where every
  scale check of the books accepts them. A scale check lists the currencies it knows and refuses every other one
  (`CASE currency ... ELSE false END`), and books keep the checks they were made with, so a code is added only
  where each check, read from the database's catalogue, has the code's branch with the code's minor units. A check
  that this reading cannot follow accepts no code. New books, whose checks list these codes, get all of them;
  books made before them get none, with an audit row for each company and a warning in the upgrade's log naming
  the codes not added. The 13 codes that list one marks "N.A." are not added: they are not amounts.
- CNH and ZIG are not ISO codes. Each is removed where no row of the books names it (a column named `currency` or
  ending in `_currency`, in any table); where a row names it, it is kept, with an audit row for each company and
  a warning in the upgrade's log.
New books get the same rows: core 0001 and 0028 seed the earlier rows, and this revision brings them here. Those
two revisions keep writing exactly what they wrote, because a restore replays them to prove a backup taken after
them. A restore at or after this revision accepts the rows that differ by book here (an added code missing, CNH
or ZIG kept) and restores the backup's own rows (backup.currency_rows_differ_by_book).
Its downgrade leaves the rows as they are: every name and added code is valid at the earlier revisions, and a
removed code was named by no row.
"""
import json
import logging
import re
import uuid

from alembic import op
import sqlalchemy as sa

revision = '0046'
down_revision = '0045'
branch_labels = None
depends_on = None

# (code, name, minor_units): list one's entries with numeric minor units, then list three's 11 withdrawn codes
# (ANG, BGN, BYR, CUC, HRK, LTL, LVL, MRO, SLL, STD, VEF), in code order.
CURRENCIES = [
    ("AED", "UAE Dirham", 2),
    ("AFN", "Afghani", 2),
    ("ALL", "Lek", 2),
    ("AMD", "Armenian Dram", 2),
    ("ANG", "Netherlands Antillean Guilder", 2),
    ("AOA", "Kwanza", 2),
    ("ARS", "Argentine Peso", 2),
    ("AUD", "Australian Dollar", 2),
    ("AWG", "Aruban Florin", 2),
    ("AZN", "Azerbaijan Manat", 2),
    ("BAM", "Convertible Mark", 2),
    ("BBD", "Barbados Dollar", 2),
    ("BDT", "Taka", 2),
    ("BGN", "Bulgarian Lev", 2),
    ("BHD", "Bahraini Dinar", 3),
    ("BIF", "Burundi Franc", 0),
    ("BMD", "Bermudian Dollar", 2),
    ("BND", "Brunei Dollar", 2),
    ("BOB", "Boliviano", 2),
    ("BOV", "Mvdol", 2),
    ("BRL", "Brazilian Real", 2),
    ("BSD", "Bahamian Dollar", 2),
    ("BTN", "Ngultrum", 2),
    ("BWP", "Pula", 2),
    ("BYN", "Belarusian Ruble", 2),
    ("BYR", "Belarusian Ruble", 0),
    ("BZD", "Belize Dollar", 2),
    ("CAD", "Canadian Dollar", 2),
    ("CDF", "Congolese Franc", 2),
    ("CHE", "WIR Euro", 2),
    ("CHF", "Swiss Franc", 2),
    ("CHW", "WIR Franc", 2),
    ("CLF", "Unidad de Fomento", 4),
    ("CLP", "Chilean Peso", 0),
    ("CNY", "Yuan Renminbi", 2),
    ("COP", "Colombian Peso", 2),
    ("COU", "Unidad de Valor Real", 2),
    ("CRC", "Costa Rican Colon", 2),
    ("CUC", "Peso Convertible", 2),
    ("CUP", "Cuban Peso", 2),
    ("CVE", "Cabo Verde Escudo", 2),
    ("CZK", "Czech Koruna", 2),
    ("DJF", "Djibouti Franc", 0),
    ("DKK", "Danish Krone", 2),
    ("DOP", "Dominican Peso", 2),
    ("DZD", "Algerian Dinar", 2),
    ("EGP", "Egyptian Pound", 2),
    ("ERN", "Nakfa", 2),
    ("ETB", "Ethiopian Birr", 2),
    ("EUR", "Euro", 2),
    ("FJD", "Fiji Dollar", 2),
    ("FKP", "Falkland Islands Pound", 2),
    ("GBP", "Pound Sterling", 2),
    ("GEL", "Lari", 2),
    ("GHS", "Ghana Cedi", 2),
    ("GIP", "Gibraltar Pound", 2),
    ("GMD", "Dalasi", 2),
    ("GNF", "Guinean Franc", 0),
    ("GTQ", "Quetzal", 2),
    ("GYD", "Guyana Dollar", 2),
    ("HKD", "Hong Kong Dollar", 2),
    ("HNL", "Lempira", 2),
    ("HRK", "Kuna", 2),
    ("HTG", "Gourde", 2),
    ("HUF", "Forint", 2),
    ("IDR", "Rupiah", 2),
    ("ILS", "New Israeli Sheqel", 2),
    ("INR", "Indian Rupee", 2),
    ("IQD", "Iraqi Dinar", 3),
    ("IRR", "Iranian Rial", 2),
    ("ISK", "Iceland Krona", 0),
    ("JMD", "Jamaican Dollar", 2),
    ("JOD", "Jordanian Dinar", 3),
    ("JPY", "Yen", 0),
    ("KES", "Kenyan Shilling", 2),
    ("KGS", "Som", 2),
    ("KHR", "Riel", 2),
    ("KMF", "Comorian Franc", 0),
    ("KPW", "North Korean Won", 2),
    ("KRW", "Won", 0),
    ("KWD", "Kuwaiti Dinar", 3),
    ("KYD", "Cayman Islands Dollar", 2),
    ("KZT", "Tenge", 2),
    ("LAK", "Lao Kip", 2),
    ("LBP", "Lebanese Pound", 2),
    ("LKR", "Sri Lanka Rupee", 2),
    ("LRD", "Liberian Dollar", 2),
    ("LSL", "Loti", 2),
    ("LTL", "Lithuanian Litas", 2),
    ("LVL", "Latvian Lats", 2),
    ("LYD", "Libyan Dinar", 3),
    ("MAD", "Moroccan Dirham", 2),
    ("MDL", "Moldovan Leu", 2),
    ("MGA", "Malagasy Ariary", 2),
    ("MKD", "Denar", 2),
    ("MMK", "Kyat", 2),
    ("MNT", "Tugrik", 2),
    ("MOP", "Pataca", 2),
    ("MRO", "Ouguiya", 2),
    ("MRU", "Ouguiya", 2),
    ("MUR", "Mauritius Rupee", 2),
    ("MVR", "Rufiyaa", 2),
    ("MWK", "Malawi Kwacha", 2),
    ("MXN", "Mexican Peso", 2),
    ("MXV", "Mexican Unidad de Inversion (UDI)", 2),
    ("MYR", "Malaysian Ringgit", 2),
    ("MZN", "Mozambique Metical", 2),
    ("NAD", "Namibia Dollar", 2),
    ("NGN", "Naira", 2),
    ("NIO", "Cordoba Oro", 2),
    ("NOK", "Norwegian Krone", 2),
    ("NPR", "Nepalese Rupee", 2),
    ("NZD", "New Zealand Dollar", 2),
    ("OMR", "Rial Omani", 3),
    ("PAB", "Balboa", 2),
    ("PEN", "Sol", 2),
    ("PGK", "Kina", 2),
    ("PHP", "Philippine Peso", 2),
    ("PKR", "Pakistan Rupee", 2),
    ("PLN", "Zloty", 2),
    ("PYG", "Guarani", 0),
    ("QAR", "Qatari Rial", 2),
    ("RON", "Romanian Leu", 2),
    ("RSD", "Serbian Dinar", 2),
    ("RUB", "Russian Ruble", 2),
    ("RWF", "Rwanda Franc", 0),
    ("SAR", "Saudi Riyal", 2),
    ("SBD", "Solomon Islands Dollar", 2),
    ("SCR", "Seychelles Rupee", 2),
    ("SDG", "Sudanese Pound", 2),
    ("SEK", "Swedish Krona", 2),
    ("SGD", "Singapore Dollar", 2),
    ("SHP", "Saint Helena Pound", 2),
    ("SLE", "Leone", 2),
    ("SLL", "Leone", 2),
    ("SOS", "Somali Shilling", 2),
    ("SRD", "Surinam Dollar", 2),
    ("SSP", "South Sudanese Pound", 2),
    ("STD", "Dobra", 2),
    ("STN", "Dobra", 2),
    ("SVC", "El Salvador Colon", 2),
    ("SYP", "Syrian Pound", 2),
    ("SZL", "Lilangeni", 2),
    ("THB", "Baht", 2),
    ("TJS", "Somoni", 2),
    ("TMT", "Turkmenistan New Manat", 2),
    ("TND", "Tunisian Dinar", 3),
    ("TOP", "Pa’anga", 2),
    ("TRY", "Turkish Lira", 2),
    ("TTD", "Trinidad and Tobago Dollar", 2),
    ("TWD", "New Taiwan Dollar", 0),
    ("TZS", "Tanzanian Shilling", 2),
    ("UAH", "Hryvnia", 2),
    ("UGX", "Uganda Shilling", 0),
    ("USD", "US Dollar", 2),
    ("USN", "US Dollar (Next day)", 2),
    ("UYI", "Uruguay Peso en Unidades Indexadas (UI)", 4),
    ("UYU", "Peso Uruguayo", 2),
    ("UYW", "Unidad Previsional", 4),
    ("UZS", "Uzbekistan Sum", 2),
    ("VED", "Bolívar Soberano", 2),
    ("VEF", "Bolívar", 2),
    ("VES", "Bolívar Soberano", 2),
    ("VND", "Dong", 0),
    ("VUV", "Vatu", 0),
    ("WST", "Tala", 2),
    ("XAD", "Arab Accounting Dinar", 2),
    ("XAF", "CFA Franc BEAC", 0),
    ("XCD", "East Caribbean Dollar", 2),
    ("XCG", "Caribbean Guilder", 2),
    ("XOF", "CFA Franc BCEAO", 0),
    ("XPF", "CFP Franc", 0),
    ("YER", "Yemeni Rial", 2),
    ("ZAR", "Rand", 2),
    ("ZMW", "Zambian Kwacha", 2),
    ("ZWG", "Zimbabwe Gold", 2),
]

NOT_ISO = ("CNH", "ZIG")  # removed where no row names them, else kept
_AUDIT = uuid.UUID("5d0c7a0e-62f1-4d1b-9f3e-0c4e1a7b2d44")

# One branch of a scale check as the catalogue prints it, once its casts and the brackets around a bare column
# are taken out: no places, or the given number of places.
_NO_PLACES = re.compile(r"\(strpos\((\w+), '\.'\) = 0\)")
_PLACES = re.compile(r"\(\(strpos\((\w+), '\.'\) > 0\) AND \(strpos\((\w+), '\.'\) = \(length\((\w+)\) - ([1-9])\)\)\)")
_BRANCH = re.compile(r"'([A-Z]{3})' THEN (.+)")


def _scale_checks(bind) -> dict[str, str]:
    """Every scale check of these books, by "table.check", with its definition as the catalogue prints it: each
    check named `*_scale`, and each check with a CASE."""
    return dict(bind.execute(sa.text(
        "SELECT c.conrelid::regclass::text || '.' || c.conname, pg_get_constraintdef(c.oid) FROM pg_constraint c "
        "JOIN pg_namespace n ON n.oid = c.connamespace WHERE n.nspname = current_schema() AND c.contype = 'c' "
        "AND (c.conname LIKE '%\\_scale' OR pg_get_constraintdef(c.oid) ~ '\\mCASE\\M') ORDER BY 1")).all())


def _accepted(definition: str) -> dict[str, int]:
    """The currencies a scale check accepts, each with the places it requires; empty when the check is not exactly
    one CASE over a currency column, ending ELSE false, whose every branch is one of the two forms it is built
    with on one amount column."""
    text = re.sub(r"::(?:text|bpchar|character varying)\b", "", definition)
    while True:
        bare = re.sub(r"(?<!\w)\(([A-Za-z_]\w*)\)", r"\1", text)  # "(debit)", never "length(debit)"
        if bare == text:
            break
        text = bare
    text = " ".join(text.split())
    case = re.fullmatch(r"CHECK \(.* AND CASE (\w+) (WHEN .+) ELSE false END\)+", text)
    if case is None or text.count("CASE ") != 1:
        return {}
    accepted: dict[str, int] = {}
    columns = set()
    for branch in case.group(2).split("WHEN ")[1:]:
        found = _BRANCH.fullmatch(branch.strip())
        if found is None:
            return {}
        code, test = found.groups()
        if (zero := _NO_PLACES.fullmatch(test)) is not None:
            columns.add(zero.group(1))
            places = 0
        elif (some := _PLACES.fullmatch(test)) is not None and len(set(some.groups()[:3])) == 1:
            columns.add(some.group(1))
            places = int(some.group(4))
        else:
            return {}
        accepted.setdefault(code, places)  # CASE takes the first branch that names the code
    return accepted if len(columns) == 1 else {}


def _naming_columns(bind) -> list[tuple[str, str]]:
    """Every (table, column) of the books that holds a currency code: `currency` and `*_currency` text columns."""
    return [tuple(r) for r in bind.execute(sa.text(
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name <> 'currency' "
        "AND data_type = 'character varying' AND (column_name = 'currency' OR column_name LIKE '%\\_currency') "
        "ORDER BY table_name, column_name")).all()]


def _named_in(bind, columns, code: str) -> list[str]:
    """The (table.column) names whose rows hold `code`."""
    quote = bind.dialect.identifier_preparer.quote_identifier
    return [f"{table}.{column}" for table, column in columns if bind.execute(sa.text(
        f"SELECT EXISTS (SELECT 1 FROM {quote(table)} WHERE {quote(column)} = :code)"), {"code": code}).scalar()]


def _audit(bind, action: str, key: str, detail: dict) -> None:
    """One audit row for each company of the books; its detail names this revision, which a restore checks."""
    text = json.dumps({**detail, "revision": revision}, sort_keys=True)
    for (company_id,) in bind.execute(sa.text("SELECT id FROM company ORDER BY id")).all():
        bind.execute(sa.text(
            "INSERT INTO audit_log (id, company_id, at, actor, action, document_type, document_id, approval_id, "
            "detail) VALUES (:id, :company, CURRENT_TIMESTAMP, 'upgrade', :action, NULL, NULL, NULL, :detail)"),
            {"id": str(uuid.uuid5(_AUDIT, f"{company_id}:{key}")), "company": company_id, "action": action,
             "detail": text})


def upgrade() -> None:
    bind = op.get_bind()
    log = logging.getLogger(__name__)
    held = set(bind.execute(sa.text("SELECT code FROM currency")).scalars())
    names = [{"code": c, "name": n} for c, n, _ in CURRENCIES if c in held]
    if names:
        bind.execute(sa.text("UPDATE currency SET name = :name WHERE code = :code AND name IS DISTINCT FROM :name"),
                     names)
    missing = [(c, n, u) for c, n, u in CURRENCIES if c not in held]
    if missing:
        checks = [_accepted(definition) for definition in _scale_checks(bind).values()]
        # No check found is a reading that failed (every book has the ledger's), never a yes.
        added = [(c, n, u) for c, n, u in missing if checks and all(check.get(c) == u for check in checks)]
        if added:
            bind.execute(sa.text("INSERT INTO currency (code, name, minor_units) VALUES (:code, :name, :units)"),
                         [{"code": c, "name": n, "units": u} for c, n, u in added])
        not_added = [c for c, n, u in missing if (c, n, u) not in added]
        if not_added:
            log.warning("Currencies %s of ISO 4217 are not added: a scale check of these books does not accept "
                        "them.", ", ".join(not_added))
            _audit(bind, "currency_not_added", "not_added",
                   {"codes": not_added, "reason": "a scale check of these books does not accept them"})
    columns = _naming_columns(bind)
    for code in NOT_ISO:
        if bind.execute(sa.text("SELECT 1 FROM currency WHERE code = :code"), {"code": code}).first() is None:
            continue
        named = _named_in(bind, columns, code)
        if not named:
            bind.execute(sa.text("DELETE FROM currency WHERE code = :code"), {"code": code})
            continue
        log.warning("Currency %s is not an ISO 4217 code; it is kept because these books name it (%s).", code,
                    ", ".join(named))
        _audit(bind, "currency_kept", code, {"code": code, "named_in": named,
                                             "reason": "not an ISO 4217 code; the books name it"})


def downgrade() -> None:
    pass
