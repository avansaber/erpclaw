"""Check the published core imports and table names in an app's source."""
from __future__ import annotations

import ast
import re
from collections import defaultdict
from importlib.util import resolve_name
from pathlib import Path

from erpclaw_core.models import CORE_TABLES

NUMBER = 9
TITLE = "The app uses published core helpers and names only core tables and its own tables"
CORE = "erpclaw_core"
_HELPERS_HEADING = "## Core helpers "
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda,
           ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


# Shipped with the kit. The contract page test checks both directions.
PUBLISHED = {module: frozenset(names.split()) for module, names in {
    "accounts": (
        "MULTI_ACCOUNT_ROLES ROOTS SPECIAL_LEAVES check_group_empty check_name_free check_not_fixed "
        "check_not_in_use check_not_last_of_role check_number_free check_parent check_role "
        "create_account find_account holds_postings merged_ids next_account_number norm_name "
        "subtree_ids"
    ),
    "approval_scope": "can_register committing related_issued running_app slot_call",
    "approvals": "Changed approver committing digest row_digest",
    "attachments": "MAX_PER_DOCUMENT attach carriable check_carriable copy_files files_for remove",
    "bank_default": "default_bank_account",
    "catalogue": "Entry capability catalogue switched_on switched_on_names",
    "codes": "next_code peek_code",
    "common": "Ctx Refusal audit company_ctx company_now new_id now",
    "connector_call": "Answer call refusal_for",
    "connector_keys": "given key_test_answer key_test_check_result",
    "contracts": (
        "Amount ApprovalNeeds CARD_VALUE_MAX Card CardAmount Contract Input Money Preview Result card_has_room "
        "Service ServiceModel Shown WriteContract inline_refs planned_text state_token"
    ),
    "core_contracts": "MetricPeriod NOTHING_POSTED reversal_document say",
    "credentials": "refuse_cells",
    "dates": "day_of_timestamp display_day",
    "db": (
        "APPEND Money MoneyText Qty Runtime data_root metadata rate8_check rate_check scale_check "
        "sign_check"
    ),
    "declarations": (
        "AreaDecl DocumentDecl DueBatch DueWork ExportFile OwedSource Poll PostingType Report "
        "RoleDecl ToolPlace"
    ),
    "dialect": (
        "decimal_total id_filters independent_transaction insert_on_conflict_do_nothing is_sqlite json_holds_value json_text_in "
        "json_text_is "
        "pair_filters rows_summed_by starts_with summed"
    ),
    "dimension_contracts": (
        "ADD_DIMENSION_KIND ADD_DIMENSION_VALUE FREEZE_DIMENSION_VALUE LIST_DIMENSIONS "
        "LIST_TAGGED_LINES"
    ),
    "dimensions": "card_tags names_of not_a_master set_for untagged validate",
    "document_numbers": "numbers_and_off numbers_for posting_of_number",
    "documents": (
        "Address Branding DocumentModel Link MoneyBlock Party PricedLine Table TableColumn TaxRow "
        "branding branding_from_dict font_sha256 model_text party_data pdf_name pdf_url render_html "
        "render_pdf render_text"
    ),
    "earlier_books": (
        "Answer EarlierFields OldWages Plan QUESTION_CODE card_rows earlier_books old_items old_wages plan_answer "
        "question standing_line token_parts totals"
    ),
    "export_rows": "money reversal_dates stood_at",
    "files": "PDF_TYPE check_pdf csv_text put sniff_media_type",
    "integration": "account_codes link_external system_of_record",
    "item_contracts": "AddItem committed item_kind_unit item_plan item_stock_plan no_float",
    "items": "item_allows",
    "journal_export": "HEADER cell journal_query",
    "ledger": (
        "CHAIN_BROKEN CLOSING EARLIER_YEAR_OPEN Line NO_NEXT_YEAR NO_YEAR OPENING "
        "RETAINED_EARNINGS_BAD RETAINED_EARNINGS_NONE ROLE_WORDS STOCK_OPENING TRIAL_BALANCE ZERO "
        "account_by_number account_by_type balance check_post check_reverse close_year find_period "
        "for_update lock_chain lock_through open_period periods_not_locked_words post "
        "posting_for_voucher reverse trial_balance_difference verify_chain year_closed_words"
    ),
    "makers": "ask_before_cancel card_plugin",
    "manifest": "Capabilities Events Manifest PUBLISHER ServiceDecl SlotDecl Source",
    "masters": (
        "create_item create_party customer_label customers filter_matches find_customer find_item "
        "find_person find_supplier mark_stock_item match match_noted near normalise_name only_similar "
        "regular_plural same_name similar_refusal suppliers"
    ),
    "metrics": "Metric MetricResult MetricRow",
    "models": (
        "DEBIT_ROOTS ROLE_SIDES account account_map account_role approval attachment audit_log "
        "company currency customer_opening_receivable dimension_set dimension_value external_ref "
        "file_object fiscal_period fiscal_year fiscal_year_close item ledger_entry number_series "
        "operation_outcome outbox outbox_attachment party plugin_install posting principal upload"
    ),
    "module_registry": "Joined join_modules",
    "money": (
        "MAX_INTEGER_DIGITS MINOR_UNITS MoneyError PLAIN books_amount canonical fmt fmt_qty "
        "fmt_rate quantize share_of to_amount to_decimal upper_code"
    ),
    "number_lookup": "ends_with fitting",
    "numbering": "next_journal_entry_number next_number",
    "opening_position": (
        "BALANCES_ALREADY_IMPORTED_TEXT BALANCES_CHECK_ROLES opening_ways "
        "restore_customer_receivable settle_customer_receivable"
    ),
    "outbox": (
        "Attachment OutboundMessage ReadCtx SendOutcome SenderSnapshot enqueue mail_state never_sent "
        "not_sent_reason sender slot_available way_to_email"
    ),
    "outcomes": "committed_result",
    "outside": "for_books get_json",
    "outside_runs": "current",
    "party_contracts": "AddCustomer AddSupplier party_plan",
    "payable_tables": "supplier_payable supplier_payment supplier_payment_allocation",
    "payables": (
        "BILL CREDITS_READ DELIVERY apply_credit authorize check_close_item close_item is_held "
        "items open_item open_items payable_account paying_account set_hold supplier "
        "take_over_receipt_item"
    ),
    "payment_link": "link_for",
    "periods": "Period fiscal_year_bounds fiscal_year_of period_for",
    "plugin_text": "say",
    "plugins": (
        "Plugin call_service declares_service documents_of exports_of is_enabled loaded_order "
        "manifest_of owner_of_contract owner_of_voucher_type pack_for_country reports_of "
        "services_of title_of"
    ),
    "previews": (
        "BudgetRow CardRow PostingLine PreviewBase TaxWord answer_tax_words card_rows_of plain_rows "
        "record_figures require_bank_or_clearing show_budget_rows show_card_rows show_tax_words"
    ),
    "principals": "OWNER by_id owner require",
    "receivable_tables": "customer_opening_receivable",
    "secrets": "binding_store read_smtp_password remove_secret_in_commit",
    "setup": "books_start open_year",
    "text": "same_text",
    "textkey": "text_key",
    "units": (
        "LineUnits books_units company_units line_in_stock_units own_units own_units_words "
        "price_in_stock_units stock_quantity with_unit_words"
    ),
    "uploads": "held read resolve",
    "voucher_numbers": "VoucherNumber VoucherNumbersIn VoucherNumbersOut VoucherPair VoucherPosting",
}.items()}


def helper_rows(page: str) -> dict[str, set[str]]:
    """Read the contract's allowlist of names by module."""
    _, heading, section = page.partition(_HELPERS_HEADING)
    if not heading:
        raise ValueError("the contract page has no core helpers section")
    rows: dict[str, set[str]] = {}
    for line in section.splitlines():
        if line.startswith("## "):
            break
        if line.startswith("| `"):
            module, *names = re.findall(r"`([^\x60]+)`", line)
            if module in rows or not names or len(set(names)) != len(names):
                raise ValueError(f"invalid core helpers row for {module}")
            rows[module] = set(names)
    if not rows:
        raise ValueError("the contract page lists no core helpers")
    return rows


def _core_problem(parts: tuple[str, ...], allowed: dict[str, set[str]]) -> str | None:
    module, *names = parts[1:]
    if module.startswith("_") or (names and names[0].startswith("_")):
        return f"private core name {'.'.join(parts[:3])}"
    if module not in allowed or (names and names[0] not in allowed[module]):
        return f"unlisted core name {'.'.join(parts[:3])}"
    return None


def _access(node: ast.AST) -> tuple[ast.AST, ast.AST | None] | None:
    """The table map and key of a subscript or get call, if it looks like a table lookup."""
    if isinstance(node, ast.Subscript):
        return node.value, node.slice
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
        return node.func.value, node.args[0] if node.args else None
    return None


class _Bindings:
    """Lexical bindings in the target's source. Follow assignments and imports without running the app."""

    def __init__(self, modules, packages):
        self.modules = modules
        self.parents = {}
        self.values = defaultdict(list)
        self.wildcards = defaultdict(list)
        for module, tree in modules.items():
            nodes = list(ast.walk(tree))
            self.parents.update((child, node) for node in nodes for child in ast.iter_child_nodes(node))
            for node in nodes:
                scope = self._scope(node)
                if isinstance(node, ast.ImportFrom):
                    base = resolve_name("." * node.level + (node.module or ""), packages[module])
                    for alias in node.names:
                        if alias.name == "*":
                            self.wildcards[scope].append(tuple(base.split(".")))
                        else:
                            self.values[scope, alias.asname or alias.name].append((*base.split("."), alias.name))
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        parts = tuple(alias.name.split("."))
                        self.values[scope, alias.asname or parts[0]].append(parts if alias.asname else parts[:1])
                elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                    parent = self.parents[node]
                    value = parent.value if isinstance(parent, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) else None
                    self.values[scope, node.id].append(value)
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    self.values[scope, node.name].append(node)
                elif isinstance(node, ast.arg):
                    self.values[scope, node.arg].append(None)  # a caller may supply a different value
                elif isinstance(node, ast.arguments):
                    positional = node.posonlyargs + node.args
                    for arg, default in zip(reversed(positional), reversed(node.defaults)):
                        self.values[scope, arg.arg].append(default)
                    for arg, default in zip(node.kwonlyargs, node.kw_defaults):
                        if default is not None:
                            self.values[scope, arg.arg].append(default)
                elif isinstance(node, (ast.MatchAs, ast.MatchStar, ast.ExceptHandler)) and node.name:
                    self.values[scope, node.name].append(None)
                elif isinstance(node, ast.MatchMapping) and node.rest:
                    self.values[scope, node.rest].append(None)
                elif isinstance(node, ast.Global):
                    for name in node.names:
                        self.values[tree, name].append(None)

    def _scope(self, node):
        child = node
        while child in self.parents:
            parent = self.parents[child]
            if isinstance(parent, ast.arguments) and child in (*parent.defaults, *parent.kw_defaults):
                return self._scope(self.parents[parent])  # defaults bind in the enclosing scope
            if isinstance(parent, _SCOPES):
                return parent
            child = parent
        return child

    def _imported(self, parts, seen):
        module = self.modules.get(".".join(parts[:-1]))
        if module is None or ".".join(parts) in self.modules:
            return {parts}
        return self._binding(module, parts[-1], seen)

    def _binding(self, scope, name, seen):
        key = (scope, name)
        if key in seen:
            return {None}
        results = set()
        if key not in self.values:
            for source in self.wildcards[scope]:
                results.update(self._imported((*source, name), seen | {key}))
            return results or {None}
        for value in self.values[key]:
            if isinstance(value, tuple):
                results.update(self._imported(value, seen | {key}))
            else:
                results.update(self.resolve(value, seen | {key}))
        return results

    def resolve(self, node, seen=frozenset()):
        """Possible module paths, literal constants or function definitions. None means unknown."""
        if isinstance(node, (ast.Constant, ast.FunctionDef, ast.AsyncFunctionDef)):
            return {node}
        if isinstance(node, ast.Attribute):
            values = set()
            for base in self.resolve(node.value, seen):
                if isinstance(base, tuple):
                    values.update(self._imported((*base, node.attr), seen))
                else:
                    values.add(None)
            if node.attr == "metadata" and None in values:
                values.add(("metadata",))
            return values
        if isinstance(node, ast.Name):
            scope = self._scope(node)
            while (scope, node.id) not in self.values and not self.wildcards[scope]:
                if isinstance(scope, ast.Module):
                    return {(node.id,)}
                scope = self._scope(scope)
            return self._binding(scope, node.id, seen)
        return {None}


def _helper(fn: ast.FunctionDef | ast.AsyncFunctionDef,
            accesses: dict[ast.AST, ast.AST | None]) -> tuple[ast.AST, str] | None:
    # A single return of metadata.tables[name], with name supplied by the caller.
    body = fn.body
    if isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
        body = body[1:]
    if len(body) == 1 and isinstance(body[0], ast.Return):
        lookup = body[0].value
        key = accesses.get(lookup)
        args = fn.args
        positional = args.posonlyargs + args.args
        if (isinstance(key, ast.Name) and len(positional) == 1
                and not (args.defaults or args.vararg or args.kwonlyargs or args.kwarg)
                and positional[0].arg == key.id):
            return lookup, key.id
    return None


def _table_reads(modules, bindings):
    """Find table lookups and resolve single-return table helpers at their call sites."""
    reads = {}
    helpers = {}
    for module, tree in modules.items():
        accesses = {}
        for node in ast.walk(tree):
            access = _access(node)
            if access is not None and any(isinstance(path, tuple) and path[-2:] == ("metadata", "tables")
                                          for path in bindings.resolve(access[0])):
                accesses[node] = access[1]
        reads[module] = accesses
        for fn in tree.body:
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and (helper := _helper(fn, accesses)):
                helpers[fn] = helper

    resolved = set()
    for module, tree in modules.items():
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Name, ast.Attribute)) or not isinstance(node.ctx, ast.Load):
                continue
            parent = bindings.parents[node]
            for fn in bindings.resolve(node) & helpers.keys():
                lookup, param = helpers[fn]
                if not isinstance(parent, ast.Call) or parent.func is not node:
                    reads[module][node] = None
                    continue
                resolved.add(lookup)
                key = None
                if len(parent.args) == 1 and not parent.keywords:
                    key = parent.args[0]
                elif not parent.args and len(parent.keywords) == 1 and parent.keywords[0].arg == param:
                    key = parent.keywords[0].value
                reads[module][parent] = key
    for accesses in reads.values():
        for lookup in resolved.intersection(accesses):
            del accesses[lookup]
    return reads


def _scan(tree: ast.Module, helpers, tables: set[str], accesses: dict, bindings) -> list[tuple[int, int, str]]:
    findings: set[tuple[int, int, str]] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names if a.name == CORE or a.name.startswith(CORE + ".")]
        elif (isinstance(node, ast.ImportFrom) and not node.level and node.module
              and (node.module == CORE or node.module.startswith(CORE + "."))):
            names = [f"{node.module}.{a.name}" for a in node.names]
        elif isinstance(node, ast.Attribute):
            # Only check the first member of a core module, even for a longer attribute chain.
            parent = bindings.parents[node]
            if isinstance(parent, ast.Attribute) and parent.value is node:
                continue
            names = [".".join(path) for path in bindings.resolve(node) if isinstance(path, tuple) and path[0] == CORE]
        else:
            continue
        for name in names:
            parts = tuple(name.split("."))
            if len(parts) > 1 and (problem := _core_problem(parts, helpers)):
                findings.add((node.lineno, node.col_offset, problem))

    for lookup, key in accesses.items():
        names = {v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else None
                 for v in bindings.resolve(key)}
        name = names.pop() if len(names) == 1 else None
        if name is None:
            findings.add((lookup.lineno, lookup.col_offset, "cannot resolve the name of a table"))
        elif name not in tables:
            findings.add((lookup.lineno, lookup.col_offset, f"table {name!r} is outside the core and this app's tables"))
    return sorted(findings)


def run(target, engine) -> list[str]:
    """Scan the target's files with a table allowlist independent of the loaded apps."""
    if target.package is None or target.plugin is None:
        return [target.load_error or "no app source was found"]
    tables = CORE_TABLES | set(target.plugin.manifest.owned_tables)
    package = target.package
    root = package if package.is_dir() else package.parent
    sources = sorted(package.rglob("*.py")) if package.is_dir() else [package]
    modules, packages, paths = {}, {}, {}
    for path in sources:
        parts = path.relative_to(package.parent).with_suffix("").parts
        module = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
        modules[module] = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        packages[module] = module if parts[-1] == "__init__" else module.rpartition(".")[0]
        paths[module] = path.relative_to(root)

    bindings = _Bindings(modules, packages)
    reads = _table_reads(modules, bindings)
    helpers = dict(PUBLISHED)
    if target.plugin.name != "email":
        del helpers["secrets"]
    findings = []
    for module, tree in modules.items():
        for line, _, problem in _scan(tree, helpers, tables, reads[module], bindings):
            findings.append(f"{paths[module]}:{line}: {problem}")
    return findings
