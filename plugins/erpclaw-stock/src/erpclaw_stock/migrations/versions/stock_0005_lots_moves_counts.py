"""Lots, serials, moves, requests, count plans, barcodes and categories.

Revision ID: stock_0005
Revises: stock_0004
Data class: schema

Ten new stock tables, frozen literal DDL: stock_lot, stock_serial, stock_request, stock_request_line, stock_move,
stock_count_plan, stock_count_line, stock_barcode, stock_category and stock_category_item. The changed tables gain
nullable columns only, so old rows stay valid: the ledger entry gains lot, serial and unit; the layer gains lot; the
voucher gains the move kind and the plan it closes; the voucher line gains lot and unit, and its line key carries the
lot, so a count holds one line for each lot. The warehouse guard is replaced: it refuses DELETE and an UPDATE of any
column but the name and the default flag. Each new table gets the no-change and no-truncate guards on
erpclaw_stock_refuse(), but the barcode guard refuses UPDATE only, since a barcode may be deleted.
The literal scale checks list the currencies of money.MINOR_UNITS (ISO 4217's eight added codes
included); books made before them keep the checks they were made with.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = "stock_0005"
down_revision = "stock_0004"
branch_labels = None
depends_on = None
creates = (
    "stock_lot",
    "stock_serial",
    "stock_request",
    "stock_request_line",
    "stock_move",
    "stock_count_plan",
    "stock_count_line",
    "stock_barcode",
    "stock_category",
    "stock_category_item",
)

NO_CHANGE = (
    "stock_lot",
    "stock_serial",
    "stock_request",
    "stock_request_line",
    "stock_move",
    "stock_count_plan",
    "stock_count_line",
    "stock_category",
    "stock_category_item",
)

DDL = (
    r"""CREATE TABLE stock_lot (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    item_id VARCHAR(36) NOT NULL,
    number VARCHAR(60) NOT NULL,
    expiry_date DATE,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_stock_lot_item FOREIGN KEY(company_id, item_id) REFERENCES item (company_id, id),
    CONSTRAINT uq_stock_lot_company_id UNIQUE (company_id, id),
    CONSTRAINT uq_stock_lot_number UNIQUE (company_id, item_id, number),
    CONSTRAINT ck_stock_lot_number CHECK (number <> ''),
    FOREIGN KEY(company_id) REFERENCES company (id)
)""",
    r"""CREATE TABLE stock_serial (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    item_id VARCHAR(36) NOT NULL,
    number VARCHAR(60) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_stock_serial_item FOREIGN KEY(company_id, item_id) REFERENCES item (company_id, id),
    CONSTRAINT uq_stock_serial_company_id UNIQUE (company_id, id),
    CONSTRAINT uq_stock_serial_number UNIQUE (company_id, item_id, number),
    CONSTRAINT ck_stock_serial_number CHECK (number <> ''),
    FOREIGN KEY(company_id) REFERENCES company (id)
)""",
    r"""CREATE TABLE stock_request (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    number VARCHAR(40) NOT NULL,
    request_date DATE NOT NULL,
    source_warehouse_id VARCHAR(36) NOT NULL,
    target_warehouse_id VARCHAR(36) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_stock_request_source FOREIGN KEY(company_id, source_warehouse_id) REFERENCES stock_warehouse (company_id, id),
    CONSTRAINT fk_stock_request_target FOREIGN KEY(company_id, target_warehouse_id) REFERENCES stock_warehouse (company_id, id),
    CONSTRAINT uq_stock_request_company_id UNIQUE (company_id, id),
    CONSTRAINT uq_stock_request_number UNIQUE (company_id, number),
    CONSTRAINT ck_stock_request_warehouses CHECK (source_warehouse_id <> target_warehouse_id),
    FOREIGN KEY(company_id) REFERENCES company (id)
)""",
    r"""CREATE TABLE stock_request_line (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    request_id VARCHAR(36) NOT NULL,
    line_no INTEGER NOT NULL,
    item_id VARCHAR(36) NOT NULL,
    qty VARCHAR(40) NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_stock_request_line_request FOREIGN KEY(company_id, request_id) REFERENCES stock_request (company_id, id),
    CONSTRAINT fk_stock_request_line_item FOREIGN KEY(company_id, item_id) REFERENCES item (company_id, id),
    CONSTRAINT uq_stock_request_line_company_id UNIQUE (company_id, id),
    CONSTRAINT uq_stock_request_line_number UNIQUE (request_id, line_no),
    CONSTRAINT uq_stock_request_line_item UNIQUE (request_id, item_id),
    CONSTRAINT ck_stock_request_line_number CHECK (line_no > 0),
    CONSTRAINT ck_stock_request_line_qty_positive CHECK (qty ~ '^(0|[1-9][0-9]*)(\.[0-9]{1,4})?$' AND qty ~ '[1-9]'),
    CONSTRAINT ck_stock_request_line_qty_canonical CHECK (qty ~ '^(0|[1-9][0-9]*)(\.[0-9]{0,3}[1-9])?$')
)""",
    r"""CREATE TABLE stock_move (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    voucher_id VARCHAR(36) NOT NULL,
    source_warehouse_id VARCHAR(36) NOT NULL,
    target_warehouse_id VARCHAR(36) NOT NULL,
    request_id VARCHAR(36),
    PRIMARY KEY (id),
    CONSTRAINT fk_stock_move_voucher FOREIGN KEY(company_id, voucher_id) REFERENCES stock_voucher (company_id, id),
    CONSTRAINT fk_stock_move_source FOREIGN KEY(company_id, source_warehouse_id) REFERENCES stock_warehouse (company_id, id),
    CONSTRAINT fk_stock_move_target FOREIGN KEY(company_id, target_warehouse_id) REFERENCES stock_warehouse (company_id, id),
    CONSTRAINT fk_stock_move_request FOREIGN KEY(company_id, request_id) REFERENCES stock_request (company_id, id),
    CONSTRAINT uq_stock_move_company_id UNIQUE (company_id, id),
    CONSTRAINT uq_stock_move_voucher UNIQUE (company_id, voucher_id),
    CONSTRAINT ck_stock_move_warehouses CHECK (source_warehouse_id <> target_warehouse_id),
    FOREIGN KEY(company_id) REFERENCES company (id)
)""",
    r"""CREATE TABLE stock_count_plan (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    number VARCHAR(40) NOT NULL,
    warehouse_id VARCHAR(36) NOT NULL,
    plan_date DATE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_stock_count_plan_warehouse FOREIGN KEY(company_id, warehouse_id) REFERENCES stock_warehouse (company_id, id),
    CONSTRAINT uq_stock_count_plan_company_id UNIQUE (company_id, id),
    CONSTRAINT uq_stock_count_plan_number UNIQUE (company_id, number),
    FOREIGN KEY(company_id) REFERENCES company (id)
)""",
    r"""CREATE TABLE stock_count_line (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    plan_id VARCHAR(36) NOT NULL,
    line_no INTEGER NOT NULL,
    item_id VARCHAR(36) NOT NULL,
    lot_id VARCHAR(36),
    currency VARCHAR(3) NOT NULL,
    expected_qty VARCHAR(40) NOT NULL,
    expected_value VARCHAR(40) NOT NULL,
    head_seq INTEGER NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_stock_count_line_plan FOREIGN KEY(company_id, plan_id) REFERENCES stock_count_plan (company_id, id),
    CONSTRAINT fk_stock_count_line_item FOREIGN KEY(company_id, item_id) REFERENCES item (company_id, id),
    CONSTRAINT fk_stock_count_line_lot FOREIGN KEY(company_id, lot_id) REFERENCES stock_lot (company_id, id),
    CONSTRAINT uq_stock_count_line_company_id UNIQUE (company_id, id),
    CONSTRAINT uq_stock_count_line_number UNIQUE (plan_id, line_no),
    CONSTRAINT uq_stock_count_line_item UNIQUE NULLS NOT DISTINCT (plan_id, item_id, lot_id),
    CONSTRAINT ck_stock_count_line_number CHECK (line_no > 0),
    CONSTRAINT ck_stock_count_line_head_seq CHECK (head_seq > 0),
    CONSTRAINT ck_stock_count_line_expected_qty_positive CHECK (expected_qty ~ '^(0|[1-9][0-9]*)(\.[0-9]{1,4})?$' AND expected_qty ~ '[1-9]'),
    CONSTRAINT ck_stock_count_line_expected_qty_canonical CHECK (expected_qty ~ '^(0|[1-9][0-9]*)(\.[0-9]{0,3}[1-9])?$'),
    CONSTRAINT ck_stock_count_line_expected_value_scale CHECK ((expected_value ~ '^-?(0|[1-9][0-9]*)(\.[0-9]+)?$' AND expected_value !~ '^-0(\.0+)?$') AND (CASE currency WHEN 'AED' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'AFN' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'ALL' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'AMD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'ANG' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'AOA' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'ARS' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'AUD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'AWG' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'AZN' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'BAM' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'BBD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'BDT' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'BGN' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'BHD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 3 WHEN 'BIF' THEN strpos(expected_value, '.') = 0 WHEN 'BMD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'BND' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'BOB' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'BOV' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'BRL' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'BSD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'BTN' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'BWP' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'BYN' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'BYR' THEN strpos(expected_value, '.') = 0 WHEN 'BZD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'CAD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'CDF' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'CHE' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'CHF' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'CHW' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'CLF' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 4 WHEN 'CLP' THEN strpos(expected_value, '.') = 0 WHEN 'CNH' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'CNY' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'COP' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'COU' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'CRC' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'CUC' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'CUP' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'CVE' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'CZK' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'DJF' THEN strpos(expected_value, '.') = 0 WHEN 'DKK' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'DOP' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'DZD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'EGP' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'ERN' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'ETB' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'EUR' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'FJD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'FKP' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'GBP' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'GEL' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'GHS' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'GIP' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'GMD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'GNF' THEN strpos(expected_value, '.') = 0 WHEN 'GTQ' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'GYD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'HKD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'HNL' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'HRK' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'HTG' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'HUF' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'IDR' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'ILS' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'INR' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'IQD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 3 WHEN 'IRR' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'ISK' THEN strpos(expected_value, '.') = 0 WHEN 'JMD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'JOD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 3 WHEN 'JPY' THEN strpos(expected_value, '.') = 0 WHEN 'KES' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'KGS' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'KHR' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'KMF' THEN strpos(expected_value, '.') = 0 WHEN 'KPW' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'KRW' THEN strpos(expected_value, '.') = 0 WHEN 'KWD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 3 WHEN 'KYD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'KZT' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'LAK' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'LBP' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'LKR' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'LRD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'LSL' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'LTL' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'LVL' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'LYD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 3 WHEN 'MAD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'MDL' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'MGA' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'MKD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'MMK' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'MNT' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'MOP' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'MRO' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'MRU' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'MUR' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'MVR' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'MWK' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'MXN' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'MXV' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'MYR' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'MZN' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'NAD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'NGN' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'NIO' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'NOK' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'NPR' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'NZD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'OMR' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 3 WHEN 'PAB' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'PEN' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'PGK' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'PHP' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'PKR' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'PLN' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'PYG' THEN strpos(expected_value, '.') = 0 WHEN 'QAR' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'RON' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'RSD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'RUB' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'RWF' THEN strpos(expected_value, '.') = 0 WHEN 'SAR' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'SBD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'SCR' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'SDG' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'SEK' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'SGD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'SHP' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'SLE' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'SLL' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'SOS' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'SRD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'SSP' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'STD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'STN' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'SVC' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'SYP' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'SZL' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'THB' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'TJS' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'TMT' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'TND' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 3 WHEN 'TOP' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'TRY' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'TTD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'TWD' THEN strpos(expected_value, '.') = 0 WHEN 'TZS' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'UAH' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'UGX' THEN strpos(expected_value, '.') = 0 WHEN 'USD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'USN' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'UYI' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 4 WHEN 'UYU' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'UYW' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 4 WHEN 'UZS' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'VED' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'VEF' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'VES' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'VND' THEN strpos(expected_value, '.') = 0 WHEN 'VUV' THEN strpos(expected_value, '.') = 0 WHEN 'WST' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'XAD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'XAF' THEN strpos(expected_value, '.') = 0 WHEN 'XCD' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'XCG' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'XOF' THEN strpos(expected_value, '.') = 0 WHEN 'XPF' THEN strpos(expected_value, '.') = 0 WHEN 'YER' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'ZAR' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'ZIG' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'ZMW' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 WHEN 'ZWG' THEN strpos(expected_value, '.') > 0 AND strpos(expected_value, '.') = length(expected_value) - 2 ELSE false END)),
    CONSTRAINT ck_stock_count_line_expected_value_sign CHECK (NOT (expected_value ~ '^-')),
    FOREIGN KEY(currency) REFERENCES currency (code)
)""",
    r"""CREATE TABLE stock_barcode (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    code VARCHAR(64) NOT NULL,
    kind VARCHAR(10) NOT NULL,
    item_id VARCHAR(36) NOT NULL,
    unit VARCHAR(20),
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_stock_barcode_item FOREIGN KEY(company_id, item_id) REFERENCES item (company_id, id),
    CONSTRAINT uq_stock_barcode_company_id UNIQUE (company_id, id),
    CONSTRAINT uq_stock_barcode_code UNIQUE (company_id, code),
    CONSTRAINT ck_stock_barcode_kind CHECK (kind in ('EAN-13','EAN-8','UPC-A','CODE-39','plain')),
    FOREIGN KEY(company_id) REFERENCES company (id)
)""",
    r"""CREATE TABLE stock_category (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    name VARCHAR(140) NOT NULL,
    parent_id VARCHAR(36),
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_stock_category_parent FOREIGN KEY(company_id, parent_id) REFERENCES stock_category (company_id, id),
    CONSTRAINT uq_stock_category_company_id UNIQUE (company_id, id),
    CONSTRAINT uq_stock_category_name UNIQUE NULLS NOT DISTINCT (company_id, parent_id, name),
    FOREIGN KEY(company_id) REFERENCES company (id)
)""",
    r"""CREATE TABLE stock_category_item (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    category_id VARCHAR(36) NOT NULL,
    item_id VARCHAR(36) NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_stock_category_item_category FOREIGN KEY(company_id, category_id) REFERENCES stock_category (company_id, id),
    CONSTRAINT fk_stock_category_item_item FOREIGN KEY(company_id, item_id) REFERENCES item (company_id, id),
    CONSTRAINT uq_stock_category_item_company_id UNIQUE (company_id, id),
    CONSTRAINT uq_stock_category_item_pair UNIQUE (category_id, item_id)
)""",
)

ALTERS = (
    r"""ALTER TABLE stock_ledger_entry ADD COLUMN lot_id VARCHAR(36)""",
    r"""ALTER TABLE stock_ledger_entry ADD COLUMN serial_id VARCHAR(36)""",
    r"""ALTER TABLE stock_ledger_entry ADD COLUMN unit VARCHAR(20)""",
    r"""ALTER TABLE stock_ledger_entry ADD COLUMN unit_qty VARCHAR(40)""",
    r"""ALTER TABLE stock_ledger_entry ADD CONSTRAINT fk_stock_entry_lot FOREIGN KEY(company_id, lot_id) REFERENCES stock_lot (company_id, id)""",
    r"""ALTER TABLE stock_ledger_entry ADD CONSTRAINT fk_stock_entry_serial FOREIGN KEY(company_id, serial_id) REFERENCES stock_serial (company_id, id)""",
    r"""ALTER TABLE stock_ledger_entry ADD CONSTRAINT ck_stock_entry_unit CHECK ((unit is null) = (unit_qty is null))""",
    r"""ALTER TABLE stock_ledger_entry ADD CONSTRAINT ck_stock_entry_unit_qty CHECK (unit_qty ~ '^(0|[1-9][0-9]*)(\.[0-9]{0,3}[1-9])?$')""",
    r"""ALTER TABLE stock_ledger_entry ADD CONSTRAINT ck_stock_entry_serial CHECK ((serial_id is null or qty = '1'))""",
    r"""ALTER TABLE stock_layer ADD COLUMN lot_id VARCHAR(36)""",
    r"""ALTER TABLE stock_layer ADD CONSTRAINT fk_stock_layer_lot FOREIGN KEY(company_id, lot_id) REFERENCES stock_lot (company_id, id)""",
    r"""ALTER TABLE stock_voucher ADD COLUMN count_plan_id VARCHAR(36)""",
    r"""ALTER TABLE stock_voucher ADD CONSTRAINT fk_stock_voucher_count_plan FOREIGN KEY(company_id, count_plan_id) REFERENCES stock_count_plan (company_id, id)""",
    r"""ALTER TABLE stock_voucher ADD CONSTRAINT uq_stock_voucher_count_plan UNIQUE (company_id, count_plan_id)""",
    r"""ALTER TABLE stock_voucher DROP CONSTRAINT ck_stock_voucher_kind""",
    r"""ALTER TABLE stock_voucher ADD CONSTRAINT ck_stock_voucher_kind CHECK (kind in ('opening','count','write_off','goods_received','move'))""",
    r"""ALTER TABLE stock_voucher_line ADD COLUMN lot_id VARCHAR(36)""",
    r"""ALTER TABLE stock_voucher_line ADD COLUMN unit VARCHAR(20)""",
    r"""ALTER TABLE stock_voucher_line ADD COLUMN unit_qty VARCHAR(40)""",
    r"""ALTER TABLE stock_voucher_line ADD CONSTRAINT fk_stock_voucher_line_lot FOREIGN KEY(company_id, lot_id) REFERENCES stock_lot (company_id, id)""",
    r"""ALTER TABLE stock_voucher_line DROP CONSTRAINT uq_stock_voucher_line_pair""",
    r"""ALTER TABLE stock_voucher_line ADD CONSTRAINT uq_stock_voucher_line_pair UNIQUE NULLS NOT DISTINCT (voucher_id, item_id, warehouse_id, lot_id)""",
)

WAREHOUSE_COLUMNS = "id, company_id, account_id, position, created_at"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    for statement in DDL:
        op.execute(statement)
    for statement in ALTERS:
        op.execute(statement)
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    # Reuse stock_0001's pinned refusal function, explicitly in the books schema.
    op.execute(f"DROP TRIGGER stock_warehouse_no_change ON {schema}.stock_warehouse")
    op.execute(f"CREATE TRIGGER stock_warehouse_no_change BEFORE DELETE OR UPDATE OF {WAREHOUSE_COLUMNS} "
               f"ON {schema}.stock_warehouse FOR EACH ROW EXECUTE FUNCTION {schema}.erpclaw_stock_refuse()")
    for table in NO_CHANGE:
        op.execute(f"CREATE TRIGGER {table}_no_change BEFORE UPDATE OR DELETE ON {schema}.{table} "
                   f"FOR EACH ROW EXECUTE FUNCTION {schema}.erpclaw_stock_refuse()")
        op.execute(f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {schema}.{table} "
                   f"FOR EACH STATEMENT EXECUTE FUNCTION {schema}.erpclaw_stock_refuse()")
    op.execute("CREATE TRIGGER stock_barcode_no_change BEFORE UPDATE "
               f"ON {schema}.stock_barcode FOR EACH ROW EXECUTE FUNCTION {schema}.erpclaw_stock_refuse()")
    op.execute("CREATE TRIGGER stock_barcode_no_truncate BEFORE TRUNCATE "
               f"ON {schema}.stock_barcode FOR EACH STATEMENT EXECUTE FUNCTION {schema}.erpclaw_stock_refuse()")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
