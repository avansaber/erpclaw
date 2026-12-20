"""Currency seed, plus the core scale checks rebuilt.

Revision ID: 0028
Revises: 0027
Data class: schema

The source of the books' currency codes, names and minor units is ISO 4217, from its maintenance agency: list
one (current currencies, published 2026-09-17) and list three (historic denominations, published 2026-01-01).
The revision in `*_iso_currency_rows.py` brings every book's currency rows there, new books included.

This revision inserts the codes missing from the currency table (the 6-row seed is in 0001) with the rows of the
earlier seed, recorded in THIRD_PARTY_NOTICES.md. It keeps writing exactly those rows, because a restore replays
it to prove a backup taken after it; that revision then renames them, adds the missing ISO codes where every scale
check of the books lists them, and removes the two codes that are not ISO's where no row names them. Then it drops
and recreates each core scale check with the same name and the widened SQL from db.scale_check.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import scale_check

revision = '0028'
down_revision = '0027'
branch_labels = None
depends_on = None
creates = ()

# (code, name, minor_units): the earlier seed's rows, unchanged (see the docstring);
# `*_iso_currency_rows.py` holds ISO's.
# The 6 rows from 0001 (EUR, GBP, INR, JPY, KWD, USD) are kept as they are.
CURRENCIES = [
    ("AED", "United Arab Emirates dirham", 2),
    ("AFN", "Afghan afghani", 2),
    ("ALL", "Albanian lek", 2),
    ("AMD", "Armenian dram", 2),
    ("ANG", "Netherlands Antillean guilder", 2),
    ("AOA", "Angolan kwanza", 2),
    ("ARS", "Argentine peso", 2),
    ("AUD", "Australian dollar", 2),
    ("AWG", "Aruban florin", 2),
    ("AZN", "Azerbaijani manat", 2),
    ("BAM", "Bosnia and Herzegovina convertible mark", 2),
    ("BBD", "Barbados dollar", 2),
    ("BDT", "Bangladeshi taka", 2),
    ("BGN", "Bulgarian lev", 2),
    ("BHD", "Bahraini dinar", 3),
    ("BIF", "Burundian franc", 0),
    ("BMD", "Bermudian dollar", 2),
    ("BND", "Brunei dollar", 2),
    ("BOB", "Boliviano", 2),
    ("BRL", "Brazilian real", 2),
    ("BSD", "Bahamian dollar", 2),
    ("BTN", "Bhutanese ngultrum", 2),
    ("BWP", "Botswana pula", 2),
    ("BYN", "Belarusian ruble", 2),
    ("BYR", "Belarusian ruble", 0),
    ("BZD", "Belize dollar", 2),
    ("CAD", "Canadian dollar", 2),
    ("CDF", "Congolese franc", 2),
    ("CHF", "Swiss franc", 2),
    ("CLF", "Unidad de Fomento", 4),
    ("CLP", "Chilean peso", 0),
    ("CNH", "Chinese yuan - Offshore", 2),
    ("CNY", "Chinese yuan", 2),
    ("COP", "Colombian peso", 2),
    ("COU", "Unidad de Valor Real", 2),
    ("CRC", "Costa Rican colón", 2),
    ("CUC", "Cuban convertible peso", 2),
    ("CUP", "Cuban peso", 2),
    ("CVE", "Cape Verdean escudo", 2),
    ("CZK", "Czech koruna", 2),
    ("DJF", "Djiboutian franc", 0),
    ("DKK", "Danish krone", 2),
    ("DOP", "Dominican peso", 2),
    ("DZD", "Algerian dinar", 2),
    ("EGP", "Egyptian pound", 2),
    ("ERN", "Eritrean nakfa", 2),
    ("ETB", "Ethiopian birr", 2),
    ("FJD", "Fiji dollar", 2),
    ("FKP", "Falkland Islands pound", 2),
    ("GEL", "Georgian lari", 2),
    ("GHS", "Ghanaian cedi", 2),
    ("GIP", "Gibraltar pound", 2),
    ("GMD", "Gambian dalasi", 2),
    ("GNF", "Guinean franc", 0),
    ("GTQ", "Guatemalan Quetzal", 2),
    ("GYD", "Guyanese dollar", 2),
    ("HKD", "Hong Kong dollar", 2),
    ("HNL", "Honduran lempira", 2),
    ("HRK", "Croatian kuna", 2),
    ("HTG", "Haitian gourde", 2),
    ("HUF", "Hungarian forint", 2),
    ("IDR", "Indonesian rupiah", 2),
    ("ILS", "Israeli new shekel", 2),
    ("IQD", "Iraqi dinar", 3),
    ("IRR", "Iranian rial", 2),
    ("ISK", "Icelandic króna", 0),
    ("JMD", "Jamaican dollar", 2),
    ("JOD", "Jordanian dinar", 3),
    ("KES", "Kenyan shilling", 2),
    ("KGS", "Kyrgyzstani som", 2),
    ("KHR", "Cambodian riel", 2),
    ("KMF", "Comorian franc", 0),
    ("KPW", "North Korean won", 2),
    ("KRW", "South Korean won", 0),
    ("KYD", "Cayman Islands dollar", 2),
    ("KZT", "Kazakhstani tenge", 2),
    ("LAK", "Lao kip", 2),
    ("LBP", "Lebanese pound", 2),
    ("LKR", "Sri Lankan rupee", 2),
    ("LRD", "Liberian dollar", 2),
    ("LSL", "Lesotho loti", 2),
    ("LTL", "Lithuanian litas", 2),
    ("LVL", "Latvian lats", 2),
    ("LYD", "Libyan dinar", 3),
    ("MAD", "Moroccan dirham", 2),
    ("MDL", "Moldovan leu", 2),
    ("MGA", "Malagasy ariary", 2),
    ("MKD", "Macedonian denar", 2),
    ("MMK", "Myanmar kyat", 2),
    ("MNT", "Mongolian tögrög", 2),
    ("MOP", "Macanese pataca", 2),
    ("MRO", "Mauritanian ouguiya (old)", 2),
    ("MRU", "Mauritanian ouguiya", 2),
    ("MUR", "Mauritian rupee", 2),
    ("MVR", "Maldivian rufiyaa", 2),
    ("MWK", "Malawian kwacha", 2),
    ("MXN", "Mexican peso", 2),
    ("MYR", "Malaysian ringgit", 2),
    ("MZN", "Mozambican metical", 2),
    ("NAD", "Namibian dollar", 2),
    ("NGN", "Nigerian naira", 2),
    ("NIO", "Nicaraguan córdoba", 2),
    ("NOK", "Norwegian krone", 2),
    ("NPR", "Nepalese rupee", 2),
    ("NZD", "New Zealand dollar", 2),
    ("OMR", "Omani rial", 3),
    ("PAB", "Panamanian balboa", 2),
    ("PEN", "Peruvian sol", 2),
    ("PGK", "Papua New Guinean kina", 2),
    ("PHP", "Philippine peso", 2),
    ("PKR", "Pakistani rupee", 2),
    ("PLN", "Polish złoty", 2),
    ("PYG", "Paraguayan guaraní", 0),
    ("QAR", "Qatari riyal", 2),
    ("RON", "Romanian leu", 2),
    ("RSD", "Serbian dinar", 2),
    ("RUB", "Russian ruble", 2),
    ("RWF", "Rwandan franc", 0),
    ("SAR", "Saudi riyal", 2),
    ("SBD", "Solomon Islands dollar", 2),
    ("SCR", "Seychellois rupee", 2),
    ("SDG", "Sudanese pound", 2),
    ("SEK", "Swedish krona", 2),
    ("SGD", "Singapore dollar", 2),
    ("SHP", "Saint Helena pound", 2),
    ("SLE", "Sierra Leonean leone", 2),
    ("SLL", "Sierra Leonean leone", 2),
    ("SOS", "Somali shilling", 2),
    ("SRD", "Surinamese dollar", 2),
    ("SSP", "South Sudanese pound", 2),
    ("STD", "São Tomé and Príncipe dobra", 2),
    ("STN", "São Tomé and Príncipe dobra", 2),
    ("SVC", "Salvadoran Colon", 2),
    ("SYP", "Syrian pound", 2),
    ("SZL", "Swazi lilangeni", 2),
    ("THB", "Thai baht", 2),
    ("TJS", "Tajikistani somoni", 2),
    ("TMT", "Turkmenistan manat", 2),
    ("TND", "Tunisian dinar", 3),
    ("TOP", "Tongan paʻanga", 2),
    ("TRY", "Turkish lira", 2),
    ("TTD", "Trinidad and Tobago dollar", 2),
    ("TWD", "New Taiwan dollar", 0),
    ("TZS", "Tanzanian shilling", 2),
    ("UAH", "Ukraine Hryvnia", 2),
    ("UGX", "Ugandan shilling", 0),
    ("UYI", "Uruguay Peso en Unidades Indexadas", 4),
    ("UYU", "Uruguayan peso", 2),
    ("UYW", "Unidad previsional", 4),
    ("UZS", "Uzbekistan som", 2),
    ("VEF", "Venezuelan bolívar fuerte", 2),
    ("VES", "Venezuelan bolívar soberano", 2),
    ("VND", "Vietnamese đồng", 0),
    ("VUV", "Vanuatu vatu", 0),
    ("WST", "Samoan tālā", 2),
    ("XAF", "CFA franc BEAC", 0),
    ("XCD", "East Caribbean dollar", 2),
    ("XCG", "Caribbean Guilder", 2),
    ("XOF", "CFA franc BCEAO", 0),
    ("XPF", "CFP franc", 0),
    ("YER", "Yemeni rial", 2),
    ("ZAR", "South African rand", 2),
    ("ZIG", "Zimbabwe Gold", 2),
    ("ZMW", "Zambian kwacha", 2),
]

# (table, check name, amount column, currency column)
CHECKS = [
    ("ledger_entry", "ck_entry_functional_debit_scale", "functional_debit", "functional_currency"),
    ("ledger_entry", "ck_entry_functional_credit_scale", "functional_credit", "functional_currency"),
    ("ledger_entry", "ck_entry_debit_scale", "debit", "currency"),
    ("ledger_entry", "ck_entry_credit_scale", "credit", "currency"),
    ("supplier_payable", "ck_supplier_payable_amount_scale", "amount", "currency"),
    ("supplier_payable", "ck_supplier_payable_outstanding_scale", "outstanding", "currency"),
    ("supplier_payment", "ck_supplier_payment_amount_scale", "amount", "currency"),
    ("supplier_payment", "ck_supplier_payment_unallocated_scale", "unallocated", "currency"),
    ("supplier_payment_allocation", "ck_supplier_payment_allocation_amount_scale", "amount", "currency"),
    ("customer_opening_receivable", "ck_customer_opening_receivable_amount_scale", "amount", "currency"),
    ("customer_opening_receivable", "ck_customer_opening_receivable_outstanding_scale", "outstanding", "currency"),
]


def upgrade() -> None:
    op.bulk_insert(sa.table("currency", sa.column("code"), sa.column("name"), sa.column("minor_units")),
                   [{"code": c, "name": n, "minor_units": u} for c, n, u in CURRENCIES])
    for table, name, column, currency_column in CHECKS:
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, scale_check(column, currency_column))


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
