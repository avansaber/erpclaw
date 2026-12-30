# The ERPClaw plugin contract, plugin/6

An app adds operations, figures, documents and services to the books.
This page is the contract between the engine and an app.
It lists each field, each slot and each service of the core.

## What an app is

Apps are found through the `erpclaw.plugins` entry point group.
Each one exposes a `PLUGIN` object.
The object holds its manifest plus the contracts, metrics, slot callbacks and services that the manifest declares.
Four kinds exist: core, business-module, connector and country-pack.
An app is in-process code.
It runs in the engine's process.
This is not a sandbox.
An entry point loads only from a distribution that this build bundled.
Each bundled app holds the publisher `PUBLISHER`, which is `AvanSaber Inc`.
An app of another publisher runs only from the exact files its approval in these books binds:
the reviewed wheel's signature verifies against the shipped keys and revocations, the folder's files digest matches the approval, and a revoked signature or key keeps it out.
An unsigned app runs only in books that were made as demo books, and never in the Store build.
The Store build runs only its bundled apps.

## Which apps load

Each build of ERPClaw holds a record, `build_record.json`, in the core package.
It has two keys.
`store_build` is true for the Store build and false for every other build.
`bundled` lists the distributions in the bundle of that build, each once.
The loader reads the record once, before the first app loads.
It admits an entry point only from a bundled distribution, before it imports any of the app's code.
A missing or malformed record loads no app.
No setting, start option or screen changes the record after the build.
`erpclaw-books-server --check` prints `store_build=on` or `store_build=off` from it.

The Store build loads its bundled apps only.
An app that is not in the bundle never runs in the Store build, even when it is installed later.

## Versions

Each version added one thing.

Contract 1.0 is `plugin/6`.
Text for app authors calls this app contract 1.0.

| Version | What it added |
|---|---|
| `plugin/1` | The manifest, contracts and services, with `uses`. |
| `plugin/2` | The two message slots. |
| `plugin/3` | Optional uses, with `?`. |
| `plugin/4` | `WriteContract`: whether it moves money, and the no-date reason. |
| `plugin/5` | The declarations below. The `events` field becomes optional. |
| `plugin/6` | Core helpers and declaration reads, the per-books presence check, `planned_areas`, discovered service uses, `person_host` and `key_header`, the slot-call seam and kit check 9. Each app lists its services in its manifest. The load-time refusal of a second slot filler and the app service rows on this page were removed. |

The field `plugin_contract` names the version an app needs.
The loader refuses an app that needs a newer version.
The test kit refuses an app of another publisher that names a version before `plugin/5`.
The loader can say "app sample: needs plugin contract plugin/7, this engine offers plugin/6. Install a newer engine."
The promise: a later version only adds.
It adds an optional field, a slot, a service or a declaration.
A change that removes or changes a name is a new version.
This page says what it removed.

## The manifest

One row for each field of `Manifest`.
The field in backticks, its type, its default or required, what it declares, what the loader refuses.

| Field | Type | Default | Declares | The loader refuses |
|---|---|---|---|---|
| `name` | text | required | The app name. | A name that breaks the name rule. |
| `version` | text | required | The app version. | A version that is not PEP 440. |
| `publisher` | text | required | Who ships the app. | An installed app whose publisher is not ours, or an approved app that claims ours. |
| `distribution` | text | required | The distribution that ships it. | A name that does not match its entry point. |
| `licence` | text | required | The licence. | A licence outside the allowed set. |
| `source` | Source | required | Where the code comes from. | A missing repository or commit. |
| `engine` | text | required | The engine versions it needs. | An engine outside the range. |
| `after_core_revision` | text | required | The core revision it needs. | A revision this engine does not have. |
| `depends` | map | required | The apps it needs. | A missing app or a version outside the range. |
| `conflicts` | list | required | Apps it cannot run with. | A listed app that is loaded. |
| `owned_tables` | list | required | The tables it owns. | Tables it does not define, or that another app owns. |
| `contracts` | map | required | Its operations with their effects. | Operations that differ from its code. |
| `calls` | list | required | Contracts of other apps it calls. | A call no declared dependency provides. |
| `events` | Events | empty | The events it emits and consumes. | An event no declared dependency emits. |
| `slots` | map | required | The core slots it fills. | An unknown slot or a wrong cardinality. |
| `voucher_types` | list | required | Its posting types. | A type another app owns. |
| `capabilities` | Capabilities | required | What it may reach. | Nothing here. |
| `metrics` | list | required | Its measures. | Measures that differ from its code. |
| `services` | list | empty | The services it offers other apps. | A service it does not register, or one that accepts unknown fields. |
| `uses` | list | empty | The services of other apps it calls. | A use without its dependency, or of a service not declared. |
| `plugin_contract` | text | `plugin/1` | The contract version it needs, as `plugin/N`. | A version newer than the engine offers. |
| `tier` | default or optional | optional | Whether the owner's `erpclaw-books-create` command switches the app on. | A connector that says default. |
| `countries` | list | empty | The country codes this country pack serves, two upper-case letters each. Set-up asks which pack serves the stated country. | A code that is not two upper-case letters, countries on an app that is not a country pack, or a country another pack serves. |
| `setup_action` | text or none | none | One of its write contracts, named on the switch-on card. | A name that is not one of its write contracts. |
| `open_work` | text or none | none | One of its read services: the open work only this app can close. | A name that is not one of its read services. |
| `planned_areas` | list of text | empty | IDs of planned catalogue entries that the app delivers when it is switched on. | An unknown ID or an ID already declared by another app. |
| `areas` | list of AreaDecl | empty | The areas it owns in the tool index. | An area key that another app owns. |
| `tool_areas` | map of ToolPlace | empty | Where each of its contracts sits in the tool index. | A contract that is not its own. |
| `series` | list | empty | Its number series, 1 to 6 capital letters each. | A series that another app owns. |
| `posting_types` | map of PostingType | empty | For each of its voucher types, whether its lines move. | A type that is not its own, or an undo action that is not its contract. |
| `rights` | map | empty | The right each of its contracts needs to approve. | A contract that is not its own, or a right that is not a permission. |
| `account_roles` | list of RoleDecl | empty | The account roles it owns. | A role that another app owns. |
| `documents` | list of DocumentDecl | empty | Its numbered documents. | A kind that another app owns, a series no loaded app declares, or a model that is not its read service. |
| `reports` | list | empty | The names of its `Report` objects. | Names that differ from its reports, or a report that another app owns. |
| `export_files` | list | empty | The file names of its `ExportFile` objects. | Names that differ from its export files, or a file that another app owns. |
| `approval_amounts` | list | empty | Its write contracts whose preview states an approval amount. The card reads that amount when it asks who may approve. | A name that is not one of its write contracts, or a write contract that declares no amount names in `amounts`. |
| `key_names` | list | empty | The names of the keys the connector reads. The switch-on card shows each name in words. The server holds the secret value in memory. | A name that breaks the name rule or comes twice, an app that is not a connector, or a connector with no network host and no `person_host`. |
| `due_work` | list of DueWork | empty | Its due-work kinds for the shared daily run, each with the batch cards the run may prepare. | A service that is not one of its read services or comes twice, a service that does not take a date alone or answers no count and summary, or a batch that does not name its own write and read contracts. |
| `poll` | Poll or none | none | A connector's one poll: the read that fetches findings and keeps them in its state tables. | An app that is not a connector, no network host and no `person_host`, no state table, or a read that is not its own or takes more than an empty call. |
| `state_tables` | list | empty | A connector's state tables: cursors, the rows it fetched, and the time of the last complete check. A poll changes only these. | An app that is not a connector, no network host and no `person_host`, or a table that is not one of its owned tables. |
| `attachment_types` | list | empty | Its document types that may carry files, each by the name rule and at most 40 characters. The engine attaches, copies and removes files only on a type that a loaded app declares. | A type that another app owns. |
| `upload_types` | list | empty | The held upload types it reads beyond PDF, PNG and JPEG. Only `text/csv` exists. The upload holds such a file only when an app switched on in the books declares it. | Any other type. |
| `owed_sources` | list of OwedSource | empty | Its voucher types that may change what a supplier or a customer is owed. The payables and receivables read them. | A type that is not one of its voucher types, an item on a receivable or a reversal, a type and side twice, or a type and side that another app owns. |
| `cancel_check` | text or none | none | One of its read services, asked before another app cancels a document this app made. It takes the document's kind, id and number and answers `allow` and `text`. When `allow` is false, the cancel is refused with its text. | A name that is not one of its read services, an input that does not take the kind, id and number, or an output with no `allow` yes or no and no `text`. |
| `key_header` | text | `Authorization` | The header the keyed data call carries this connector's key in. In `Authorization` the key keeps its scheme; in any other header it goes as it is. The token request and an access address keep `Authorization`. | A name that is not one plain header name, or one of `Host`, `Content-Length`, `Content-Type`, `Cookie` and `Transfer-Encoding`. |
| `person_host` | bool | false | Whether the person names one host of their own on this connector's switch-on card, such as their shop. The books store that host, and the outside door reaches it beside the network hosts. | An app that is not a connector. |
| `name_columns` | list | empty | The columns of its own tables that hold names of people or businesses, each as `table.column`. The feedback file masks the names a company's books hold in them, also while the app is switched off. | A column that is not a text column of one of its owned tables with a `company_id`, or a column twice. |

The `engine` field is a version range of the `erpclaw-core` distribution.
Today that distribution is `0.0.2`.
The `plugin_contract` field is the one to rely on for the interface version.
A manifest that leaves the optional fields empty, or at their default, keeps its old digest.
`DIGEST_OPTIONAL` names those fields.

## Declaration models

One heading for each pydantic model that a manifest field holds.
One row for each field.

### Source

| Field | Type | Default | What it is |
|---|---|---|---|
| `repository` | text | required | Where the code lives. |
| `commit` | text | required | The commit that was shipped. |

### SlotDecl

| Field | Type | Default | What it is |
|---|---|---|---|
| `cardinality` | one or many | required | How many apps may fill the slot. |
| `selection` | text | required | How the filler is chosen. |

### Events

The `events` field is optional from `plugin/5`.

| Field | Type | Default | What it is |
|---|---|---|---|
| `emits` | list | required | The events the app emits. |
| `consumes` | list | required | The events the app consumes. |

### Capabilities

| Field | Type | Default | What it is |
|---|---|---|---|
| `network` | list | required | The hosts it may call. |
| `files` | list | required | The file kinds it may use. |

### ServiceDecl

| Field | Type | Default | What it is |
|---|---|---|---|
| `name` | text | required | The service name. |
| `effect` | read or write | required | What the service may do. |

### AreaDecl

An area the app owns in the tool index. One owner holds each key.

| Field | Type | Default | What it is |
|---|---|---|---|
| `key` | text | required | The area key, by the name rule. |
| `words` | text | required | What the area holds, in the owner's words. |
| `place` | number | required | Where the area sits in the index. |

### ToolPlace

Where one of the app's own contracts sits.

| Field | Type | Default | What it is |
|---|---|---|---|
| `area` | text | required | The area key. |
| `place` | number | required | Its place in that area. |

### PostingType

Whether a voucher type's lines move to another account, and the words when they do not.

| Field | Type | Default | What it is |
|---|---|---|---|
| `moves` | protected or movable | required | Whether its lines may move. |
| `label` | text or none | none | What it is, such as a supplier payment. A protected type needs it. |
| `undo` | text or none | none | How its undo reads. A protected type needs it. |
| `undo_action` | text or none | none | The contract that undoes it, one of the app's own. |
| `source` | text or none | none | What the control-account refusal names instead of that document. |
| `direct_lines_move` | bool | false | A posting with no document id may move. |

### RoleDecl

An account role the app owns. One owner holds each role.

| Field | Type | Default | What it is |
|---|---|---|---|
| `name` | text | required | The role name. |
| `root` | text or none | none | The root type it fixes. Set with `side`, or both empty. |
| `side` | text or none | none | The normal side it fixes. Set with `root`, or both empty. |

### DocumentDecl

A numbered document the app declares. One owner holds each kind.

| Field | Type | Default | What it is |
|---|---|---|---|
| `kind` | text | required | The document kind. |
| `series` | text | required | Its number series, declared by a loaded app. |
| `model` | text | required | The read service that gives its model. |

### DueWork

One due-work kind of an app, for the shared daily run.
A kind with no batch is read only: it is in the daily line, and the run prepares no card for it.
Its read makes no outside call.

| Field | Type | Default | What it is |
|---|---|---|---|
| `service` | text | required | One of its read services. Its input takes a date alone, and it answers a count and a summary. |
| `batches` | list of DueBatch | empty | The batch cards the run may prepare for this kind. |

### DueBatch

One batch card the shared daily run may prepare.
Only a kind with due work gets a card.

| Field | Type | Default | What it is |
|---|---|---|---|
| `action` | text | required | One of its write contracts, which makes the card. |
| `gate` | text | required | One of its read contracts, which says whether the card is due. |

### Poll

A connector's one poll.
It runs with a budget: a number of outside calls before a deadline.

| Field | Type | Default | What it is |
|---|---|---|---|
| `read` | text | required | One of its read contracts, which fetches findings and keeps them in its state tables. It takes an empty call. |
| `calls` | number | required | The outside calls one run may make, 1 to 100. |
| `seconds` | number | required | The seconds one run may last, 1 to 300. |

### OwedSource

A voucher type of the app that may change what a party is owed.
Its line names a party on the payable or the receivable account.
Each type and side has one owner among the loaded apps.
The database keeps its own fixed lists of these types as a backstop.
An app that declares a new owed type widens that backstop in its own migration.
Without it the database refuses the posting that the declaration allows.

| Field | Type | Default | What it is |
|---|---|---|---|
| `voucher_type` | text | required | One of its voucher types, or one of them with `:reversal`. |
| `side` | payable or receivable | required | The account the party line sits on. |
| `item` | bool | false | The type opens a supplier's open item. Only a payable type that is not a reversal may. |

## The app object

### Plugin

| Field | Type | Default | What it is |
|---|---|---|---|
| `manifest` | Manifest | required | What the app declares. |
| `kind` | text | required | Core, business-module, connector or country-pack. |
| `contracts` | list | empty | The operations it offers. |
| `metrics` | list | empty | The measures it offers. |
| `slots` | map | empty | The slot callbacks it fills. |
| `artifact_digest` | text or none | none | The digest of its files on disk. |
| `migrations` | path or none | none | Its branch versions folder. |
| `services` | list | empty | The services it registers. |
| `reports` | list | empty | Its `Report` objects, named by the manifest's `reports`. |
| `exports` | list | empty | Its `ExportFile` objects, named by the manifest's `export_files`. |
| `title` | text | empty | The owner name for it. |
| `adds` | text | empty | What switching it on adds. |
| `sends` | text | empty | What leaves the books through it. |
| `migrates_after` | list | empty | The apps it does not depend on whose tables its migrations use. An engine from before this field refuses to start with an app that passes it, so an app which must run there leaves the field out. |

### Metric

| Field | Type | Default | What it is |
|---|---|---|---|
| `name` | text | required | The measure name. |
| `title` | text | required | The title shown with its value. |
| `definition` | text | required | The written definition. |
| `run` | function | required | It computes the value. |
| `as_of` | bool | false | A balance, never past today. |
| `planned` | text or none | none | The name of a later release. While it is set, the measure is off. |

### Report

It is built like `Metric`.
The manifest names the reports, the app carries them, and the loader checks the names.
Each report has one owner.

| Field | Type | Default | What it is |
|---|---|---|---|
| `name` | text | required | The report name. |
| `title` | text | required | The title shown with it. |
| `build` | function | required | It builds the report. |

### ExportFile

A file the app puts in the export.
The manifest names the files, the app carries them, and the loader checks the names.
Each file has one owner.

| Field | Type | Default | What it is |
|---|---|---|---|
| `area` | text | required | The export area it sits in. |
| `file` | text | required | The file name. |
| `place` | number | required | Its place in that area. |
| `build` | function | required | It builds the file. |

## Contracts

Four effects exist: read, draft, write and destructive.
The card path is preview, read set, commit and the operation-key read-back.
A write posts only inside its approved commit.
Core does not stop a direct write to a table in `preview` or `read_set`: do not write there.
A service model refuses unknown fields.
`call_service(ctx, caller, name, input)` calls another app's service on the caller's context.
`Ctx.register_check(key, fn)` registers a check that the approved commit runs before it ends.

### Contract

| Field | Type | Default | What it is |
|---|---|---|---|
| `name` | text | required | The operation name. |
| `plugin` | text | required | The app that owns it. |
| `effect` | effect | required | Read, draft, write or destructive. |
| `description` | text | required | What it does. |
| `input_model` | model | required | The input it takes. |
| `run` | function or none | none | A read runs this. |
| `preview` | function or none | none | It builds the card. |
| `commit` | function or none | none | It writes on approval. |
| `find_by_operation_key` | function or none | none | It reads back by operation key. |
| `schema_hook` | function or none | none | It fills the tool schema. |
| `read_set` | function or none | none | The rows the outcome depends on. |
| `planned` | text or none | none | The name of a later release. While it is set, the operation is off. |
| `plain` | text | empty | What it does, after I can. |
| `planned_name` | text | empty | Its name in the answer that says it is off. |
| `amounts` | tuple | empty | The amount names its answers may carry. |

### WriteContract

It adds these fields to `Contract`.

| Field | Type | Default | What it is |
|---|---|---|---|
| `moves_money` | bool | required | Whether it moves money. |
| `no_date_reason` | map or none | none | Why it takes no date, one sentence per language. |
| `policy_class` | text or none | none | The most it may be under the owner's posting limit: `ask`, `routine`, `money_out`, `mails` or `deletion`. None is read as `ask`; only `routine` may post with no card. Since 3.7 (plugin/5: an optional field). |

### Preview

| Field | Type | Default | What it is |
|---|---|---|---|
| `card` | Card | required | What the owner approves. Build it with `Shown`: each figure on it is formatted with no name, and a named figure is an error. |
| `state_token` | text | required | It changes when a dependency changes. |
| `needs` | ApprovalNeeds or none | none | What the card needs from its approver, beyond the rights of its action. |
| `policy_class` | text or none | none | The card's own class when one of its fields makes it ask (a mail asked for, money out); never more than its contract's. |

### ApprovalNeeds

What a card needs beyond the rights of its action.
Empty means nothing more.
The card keeps it, so its digest covers it.
A write states an amount only when the manifest lists it in `approval_amounts`.

| Field | Type | Default | What it is |
|---|---|---|---|
| `amount` | decimal or none | none | One approval amount, in the books currency. |
| `rights` | tuple | empty | Extra rights the approver must hold. |
| `approvers` | tuple | empty | The people of one named approver group. |
| `waits_for` | text | empty | The name of that group. It is required with `approvers`. |

### Ctx

| Field | Type | Default | What it is |
|---|---|---|---|
| `conn` | connection | required | The books connection. |
| `company_id` | text | required | The company id. |
| `company_name` | text | required | The company name. |
| `currency` | text | required | The books currency. |
| `today` | date | required | The company date. |
| `actor` | text | owner | Who acts. |
| `extra` | map | empty | Commit holds the approval id here. |
| `checks` | map | empty | The checks the commit runs. |
| `date_order` | text or none | none | MDY, DMY or none when unset. |

### Service

| Field | Type | Default | What it is |
|---|---|---|---|
| `name` | text | required | The service name. |
| `effect` | read or write | required | What the service may do. |
| `input_model` | model | required | The input it validates. |
| `output_model` | model | required | The output it validates. |
| `fn` | function | required | It runs on the caller context. |
| `read_when_disabled` | bool | false | Allows a listed tax history read to run while tax is switched off. |

## Core helpers an app may import

An app may import the following names from these modules under `erpclaw_core`.

| Module | Public names |
|---|---|
| `accounts` | `check_group_empty`, `check_name_free`, `check_not_fixed`, `check_not_in_use`, `check_not_last_of_role`, `check_number_free`, `check_parent`, `check_role`, `create_account`, `find_account`, `holds_postings`, `merged_ids`, `MULTI_ACCOUNT_ROLES`, `next_account_number`, `norm_name`, `ROOTS`, `SPECIAL_LEAVES`, `subtree_ids` |
| `approval_scope` | `can_register`, `committing`, `related_issued`, `running_app`, `slot_call` |
| `approvals` | `approver`, `Changed`, `committing`, `digest`, `row_digest` |
| `attachments` | `attach`, `carriable`, `check_carriable`, `copy_files`, `files_for`, `MAX_PER_DOCUMENT`, `remove` |
| `bank_default` | `default_bank_account` |
| `catalogue` | `capability`, `catalogue`, `Entry`, `switched_on`, `switched_on_names` |
| `codes` | `next_code`, `peek_code` |
| `common` | `audit`, `company_ctx`, `company_now`, `Ctx`, `new_id`, `now`, `Refusal` |
| `connector_call` | `Answer`, `call`, `refusal_for` |
| `connector_keys` | `given`, `key_test_answer`, `key_test_check_result` |
| `contracts` | `Amount`, `ApprovalNeeds`, `Card`, `card_has_room`, `CARD_VALUE_MAX`, `CardAmount`, `Contract`, `inline_refs`, `Input`, `Money`, `planned_text`, `Preview`, `Result`, `Service`, `ServiceModel`, `Shown`, `state_token`, `WriteContract` |
| `core_contracts` | `MetricPeriod`, `NOTHING_POSTED`, `reversal_document`, `say` |
| `credentials` | `refuse_cells` |
| `dates` | `day_of_timestamp`, `display_day` |
| `db` | `APPEND`, `data_root`, `metadata`, `Money`, `MoneyText`, `Qty`, `rate8_check`, `rate_check`, `Runtime`, `scale_check`, `sign_check` |
| `declarations` | `AreaDecl`, `DocumentDecl`, `DueBatch`, `DueWork`, `ExportFile`, `OwedSource`, `Poll`, `PostingType`, `Report`, `RoleDecl`, `ToolPlace` |
| `dialect` | `decimal_total`, `id_filters`, `independent_transaction`, `insert_on_conflict_do_nothing`, `is_sqlite`, `json_holds_value`, `json_text_in`, `json_text_is`, `pair_filters`, `rows_summed_by`, `starts_with`, `summed` |
| `dimension_contracts` | `ADD_DIMENSION_KIND`, `ADD_DIMENSION_VALUE`, `FREEZE_DIMENSION_VALUE`, `LIST_DIMENSIONS`, `LIST_TAGGED_LINES` |
| `dimensions` | `card_tags`, `names_of`, `not_a_master`, `set_for`, `untagged`, `validate` |
| `document_numbers` | `numbers_and_off`, `numbers_for`, `posting_of_number` |
| `documents` | `Address`, `Branding`, `branding`, `branding_from_dict`, `DocumentModel`, `font_sha256`, `Link`, `model_text`, `MoneyBlock`, `Party`, `party_data`, `pdf_name`, `pdf_url`, `PricedLine`, `render_html`, `render_pdf`, `render_text`, `Table`, `TableColumn`, `TaxRow` |
| `earlier_books` | `Answer`, `EarlierFields`, `OldWages`, `Plan`, `QUESTION_CODE`, `card_rows`, `earlier_books`, `old_items`, `old_wages`, `plan_answer`, `question`, `standing_line`, `token_parts`, `totals` |
| `export_rows` | `money`, `reversal_dates`, `stood_at` |
| `files` | `check_pdf`, `csv_text`, `PDF_TYPE`, `put`, `sniff_media_type` |
| `integration` | `account_codes`, `link_external`, `system_of_record` |
| `item_contracts` | `AddItem`, `committed`, `item_kind_unit`, `item_plan`, `item_stock_plan`, `no_float` |
| `items` | `item_allows` |
| `journal_export` | `cell`, `HEADER`, `journal_query` |
| `ledger` | `account_by_number`, `account_by_type`, `balance`, `CHAIN_BROKEN`, `check_post`, `check_reverse`, `close_year`, `CLOSING`, `EARLIER_YEAR_OPEN`, `find_period`, `for_update`, `Line`, `lock_chain`, `lock_through`, `NO_NEXT_YEAR`, `NO_YEAR`, `open_period`, `OPENING`, `periods_not_locked_words`, `post`, `posting_for_voucher`, `RETAINED_EARNINGS_BAD`, `RETAINED_EARNINGS_NONE`, `reverse`, `ROLE_WORDS`, `STOCK_OPENING`, `TRIAL_BALANCE`, `trial_balance_difference`, `verify_chain`, `year_closed_words`, `ZERO` |
| `makers` | `ask_before_cancel`, `card_plugin` |
| `manifest` | `Capabilities`, `Events`, `Manifest`, `PUBLISHER`, `ServiceDecl`, `SlotDecl`, `Source` |
| `masters` | `create_item`, `create_party`, `customer_label`, `customers`, `filter_matches`, `find_customer`, `find_item`, `find_person`, `find_supplier`, `mark_stock_item`, `match`, `match_noted`, `near`, `normalise_name`, `only_similar`, `regular_plural`, `same_name`, `similar_refusal`, `suppliers` |
| `metrics` | `Metric`, `MetricResult`, `MetricRow` |
| `models` | `account`, `account_map`, `account_role`, `approval`, `attachment`, `audit_log`, `company`, `currency`, `customer_opening_receivable`, `DEBIT_ROOTS`, `dimension_set`, `dimension_value`, `external_ref`, `file_object`, `fiscal_period`, `fiscal_year`, `fiscal_year_close`, `item`, `ledger_entry`, `number_series`, `operation_outcome`, `outbox`, `outbox_attachment`, `party`, `plugin_install`, `posting`, `principal`, `ROLE_SIDES`, `upload` |
| `module_registry` | `join_modules`, `Joined` |
| `money` | `books_amount`, `canonical`, `fmt`, `fmt_qty`, `fmt_rate`, `MAX_INTEGER_DIGITS`, `MINOR_UNITS`, `MoneyError`, `PLAIN`, `quantize`, `share_of`, `to_amount`, `to_decimal`, `upper_code` |
| `number_lookup` | `ends_with`, `fitting` |
| `numbering` | `next_journal_entry_number`, `next_number` |
| `opening_position` | `BALANCES_ALREADY_IMPORTED_TEXT`, `BALANCES_CHECK_ROLES`, `opening_ways`, `restore_customer_receivable`, `settle_customer_receivable` |
| `outbox` | `Attachment`, `enqueue`, `mail_state`, `never_sent`, `not_sent_reason`, `OutboundMessage`, `ReadCtx`, `sender`, `SenderSnapshot`, `SendOutcome`, `slot_available`, `way_to_email` |
| `outcomes` | `committed_result` |
| `outside` | `for_books`, `get_json` |
| `outside_runs` | `current` |
| `party_contracts` | `AddCustomer`, `AddSupplier`, `party_plan` |
| `payable_tables` | `supplier_payable`, `supplier_payment`, `supplier_payment_allocation` |
| `payables` | `apply_credit`, `authorize`, `BILL`, `check_close_item`, `close_item`, `CREDITS_READ`, `DELIVERY`, `is_held`, `items`, `open_item`, `open_items`, `payable_account`, `paying_account`, `set_hold`, `supplier`, `take_over_receipt_item` |
| `payment_link` | `link_for` |
| `periods` | `fiscal_year_bounds`, `fiscal_year_of`, `Period`, `period_for` |
| `plugin_text` | `say` |
| `plugins` | `call_service`, `declares_service`, `documents_of`, `exports_of`, `is_enabled`, `loaded_order`, `manifest_of`, `owner_of_contract`, `owner_of_voucher_type`, `pack_for_country`, `Plugin`, `reports_of`, `services_of`, `title_of` |
| `previews` | `answer_tax_words`, `BudgetRow`, `card_rows_of`, `CardRow`, `plain_rows`, `PostingLine`, `PreviewBase`, `record_figures`, `require_bank_or_clearing`, `show_budget_rows`, `show_card_rows`, `show_tax_words`, `TaxWord` |
| `principals` | `by_id`, `OWNER`, `owner`, `require` |
| `receivable_tables` | `customer_opening_receivable` |
| `setup` | `books_start`, `open_year` |
| `text` | `same_text` |
| `textkey` | `text_key` |
| `units` | `books_units`, `company_units`, `line_in_stock_units`, `LineUnits`, `own_units`, `own_units_words`, `price_in_stock_units`, `stock_quantity`, `with_unit_words` |
| `uploads` | `held`, `read`, `resolve` |
| `voucher_numbers` | `VoucherNumber`, `VoucherNumbersIn`, `VoucherNumbersOut`, `VoucherPair`, `VoucherPosting` |

Use `is_enabled(conn, name)` to check whether a loaded app is switched on in these books.
The declaration reads return detached declarations from the loaded registry and take no books connection.
`manifest_of` and `title_of` give the manifest and title, or None for an unloaded app.
`loaded_order` gives the loaded names in registry order.
`services_of` gives qualified service names and `documents_of` gives document kinds, both in declaration order.
`reports_of` and `exports_of` give the report and export file objects in registry order.
`owner_of_contract` gives the app that declares a contract.
`owner_of_voucher_type` gives the app and its posting declaration, each of which can be absent.
`declares_service` checks the calling app's declared uses.

A sale line that names a unit goes through `line_in_stock_units` once, where the tool reads its input.
It gives the quantity in stock units and the price of one stock unit.
It refuses a count or a price that has no exact form at 4 places, with both amounts.
Every later step reads the line in stock units; `with_unit_words` ends the item row with the count and the price as said, such as "(7 crate 6 at 15.00)".
`price_in_stock_units` gives the price of one stock unit for a price said for one of another unit.

An app that sends mail tells the person when a mail will not go out, before and after it queues it.
`never_sent(conn, sender)` says whether a message queued now with this sender would be stored as not sent.
`way_to_email(conn, then)` gives the steps to a mail that goes out, ending in `then`, as one sentence without its full stop; with no Email app installed it says that instead.
`not_sent_reason(conn, oid)` gives the recorded reason of a message whose status is failed, such as one that `enqueue` stored as not sent, and None for a message with another status.
Pass the id of a message of the running company, such as the one that `enqueue` returned: the function does not check the company.
An id with no message raises `sqlalchemy.exc.NoResultFound`, so that a wrong id is never read as a mail that goes out.

Kit scenarios can prepare a prerequisite card on their test books through `erpclaw_plugin_kit.play.play`.

The registered contract read and schema hook, metric, report and export builders, service function and selected slot callback run as their app. A draft or approval requested inside those callbacks is refused.

When core builds a registered contract's tool schema, validates its input at the door, or validates and serializes the input to prepare and approve its card, the model hooks run as the registering app. These hooks cannot draft or approve a card as a person. The input and output model hooks invoked by `call_service` run as the service provider.
When core calls a read service with no app already running, its callback runs as the provider for the selected company.

In the daily run, the validators of a poll's input and of a due-work read's input and output run as their app. They cannot approve a card.

While a slot's filler runs, it runs as its app. A selected payment-link filler of our own apps is the caller of its service calls: in an approved card's commit, in a preview, in a read and in a document. It calls a read service it declares in `uses`, through `call_service` with its own name and the context the slot gave it. An undeclared service is refused. A write service is always refused, in an approved card's commit too. This lasts only while the filler runs: copied work and another context are refused.

A filler cannot draft or approve a card. Outside an approved card's commit, core's outside calls are closed to it.

A payment-link filler of another publisher calls a read service it declares only inside an approved card's commit. Elsewhere its service calls are refused.

## Services other apps may call

Core services are listed here. Each other app lists its services and their effects in its own manifest.
Each qualified name reads as `plugin.service`.
For example, the US pack declares `seed_us_books` with the effect `write`. Its qualified name is `usa.seed_us_books`.

| Service | Effect | What it does |
|---|---|---|
| `core.make_dimension_value` | write | It makes a tag value, and its kind when asked, inside the caller's approved card. |
| `core.make_opening_balances` | write | It posts the opening balances of a trial balance file as one opening voucher on the books' start, inside the caller's approved card. |
| `core.make_supplier_payment` | write | It pays a supplier inside the caller's approved card. |
| `core.preview_dimension_value` | read | It runs every check of `make_dimension_value` and writes nothing. |
| `core.preview_opening_balances` | read | It runs every check of `make_opening_balances` and writes nothing. |
| `core.preview_supplier_payment` | read | It runs every check of `make_supplier_payment` and writes nothing. |
| `core.write_earlier_books` | write | It stores the owner's answer about the earlier books, with its accounts, the tax inside old items and the old bills left out, inside the caller's approved card. It posts nothing. |

To use one, list it in `uses` with `?` at the end, such as `core.make_supplier_payment?`.
A use that ends with `?` is optional.
It is checked only when its app is loaded.

One use is discovered: `*.voucher_numbers?`.
It asks every loaded app that declares a `voucher_numbers` service, in registry order.
Each voucher type has one owner, so the first owner of a type answers for it.
An app that is switched off is skipped, and its lines keep the reader's fallback.
The reader's own service is never asked.
The use is optional only, it is no dependency, and it names no other service.
The loader refuses it with no `?`, on another service, or beside a named use of `voucher_numbers`.
An app that posts under an internal id declares a `voucher_numbers` service and lists its voucher types.
Its lines then show its numbers, with no change in the apps that read them.
A write service runs only inside the caller approved commit.
Core honors `Service(read_when_disabled=True)` only for `tax.rates_by_id`, `tax.stored_lines` and
`tax.stored_lines_batch`. Tax must be loaded and recorded in the books, and the caller must declare the service in `uses`.
These reads return stored facts on the caller's connection for the caller's company. After tax is switched off,
`tax.remove_unposted`, `tax.choices_on` and `tax.exempt_row` refuse with `plugin_not_enabled`.

A service of any other app that is not switched on in the books refuses with `plugin_not_enabled`.

The core is never in `depends`.
The core has no install row.

## Slots

One row for each core slot.
Each row names its cardinality and its words.

| Slot | Cardinality | Words |
|---|---|---|
| `deliver_message` | one | delivers messages |
| `send_message` | one | sends email |
| `message_sender` | one | gives the company's email sender |
| `post_journal` | one | posts journals to an external system |
| `import_journal` | many | imports journals |
| `sync_parties` | many | syncs customers and suppliers |
| `sync_items` | many | syncs items |
| `import_payroll` | one | imports payroll |
| `fetch_balances` | one | fetches balances from an external system |
| `approval_rules` | one | names the approver group for an approval amount |
| `payment_link` | one | gives an invoice's pay link |
| `seed_country_books` | many | seeds new books for its country |

The slots are fixed by core: this table is the whole list, and an app cannot add a slot.
A new slot comes only with a new version of this contract.
In one set of books, at most one enabled app fills a slot whose cardinality is one; switch-on refuses a second filler.
Only our own apps fill `send_message`; an app of another publisher that fills it is refused before it can be added.

An empty slot is the guard.
When no enabled app fills the slot, the engine takes the empty path.

## Names

The name rule is `NAME`: lower case, digits and underscores, 2 to 40 characters, starting with a letter.
Series are 1 to 6 capital letters.
One owner holds each name, as the loader checks it.
An account role and a right are two different things.
A right is what a person must hold to approve.
An account role is what an account is for.

Every name has one owner.
The loader refuses a second owner of a contract, a metric, a voucher type and a table.
It also refuses a second owner of a series, an area, an account role, a document kind, a report and an export file.
It refuses a second owner of each later declaration that says so.

An app of another publisher holds a publisher that is not `PUBLISHER`.
An installed outside app's name or title may not match another loaded app's name or title, case and spacing set aside.
Only our own apps declare tier `default`; an app of another publisher that declares it is refused.
Each name that it adds to a shared list is its own name, or begins with its name and `_`.
This holds its tables, voucher types, contracts, metrics, area keys, account roles, document kinds, reports and export files.
Its series and its key names carry no prefix.
A series is capital letters.
One owner holds each series.
A key name belongs to its connector, so two connectors can use the same key name.
The kit check 1 checks this rule.

For our own apps the prefix is not checked.
One owner still holds for their names.

### Reserved for outside apps

Review assigns each outside app its series and its planned areas.
The table below lists each assignment by app.
A bundled app declares none of them.
A series carries no prefix, so two apps that declare one series cannot both load.
Declare only the series and planned areas that review gave your app.

| App | Series | Planned areas |
|---|---|---|
| `tip_jar` | `TIP` | none |

`tip_jar` is the example app of this page.
No build bundles it.

## Tables and migrations

Each table carries its owner mark.
The mark names core or its app.
Each table carries its runtime policy too, a `Runtime` of `erpclaw_core.db`.
Both are in the table's `info`: `info={"owner": "tip_jar", "runtime": Runtime(insert=True, update=("thanked",))}`.
`insert` lets the running app add rows, `update` names the columns it may change, and `delete` lets it delete rows.
Reading is always allowed.
ERPClaw refuses to grant rights in books that hold a table with no policy.
The `owned_tables` list equals what the app's own branch creates.
Its branch has one base labelled with its name, with no `depends_on`.
Each revision declares `creates` with the tables it creates.
Each table is created once.
The apps' migrations run in one order: each app after every app in its `depends` or its `migrates_after`, whatever the apps are called.
An update, a restore and new books follow it.
In an update or a restore, apps the books never recorded come after those they record.
An app names each other app whose tables its migrations read, change or hold a key into, in `depends` or in `migrates_after`.
A name belongs in `migrates_after` when the app runs without the other app.
It asks for no switch-on and blocks no switch-off, and a name that is not loaded holds nothing back.
Books may lack a named app, so the migration still runs without its tables.
The loader refuses apps whose migrations wait for each other.
The `after_core_revision` names the core revision the app needs.
A new column is nullable or has a server default, so old rows stay valid.
An app that declares a new owed type widens the core database backstop in its own migration.
The runtime login holds exactly the rights that the policy of each table names.

One row for each rule of the migration lint, with its reason.
The rules are code in `tests/release/migration_rules.py`.

| Rule | Reason |
|---|---|
| `populated_books_refusal` | Refusing populated books needs a reviewed revision and reason. |
| `commit` | COMMIT ends the update one transaction. |
| `rollback` | ROLLBACK ends the update one transaction. |
| `autocommit_block` | An autocommit block runs outside the update transaction. |
| `concurrently` | CONCURRENTLY cannot run inside a transaction. |
| `vacuum` | VACUUM cannot run inside a transaction. |
| `alter_system` | ALTER SYSTEM changes the server, not the books. |
| `alter_type_add_value` | ALTER TYPE ADD VALUE is not usable until committed. |
| `dblink` | A dblink is a second connection outside the transaction. |
| `second_connection` | A second engine or connection is outside the given transaction. |
| `file_write` | A migration writes only the books, never a file. |
| `network` | A migration never reaches the network. |
| `process` | A migration never starts a process. |

## Books

An outside app runs only with its approval in these books.
The approved add-app card records the checked package for these books, and the owner update records a new app switched off after a restart.
For an app these books already record, that update replaces the old version and keeps the app on or off as recorded; the card refuses an older version.
When the owner runs `erpclaw-books-create`, the new books record the loaded apps.
Default apps such as Sales and Stock start on. Optional apps such as Manufacturing and Email start off.
The switch-on card offers the app with its title and its words.
When the app declares a `setup_action`, the card names it.
The `open_work` field names the read service that counts what only this app can close.
A changed version, manifest or code needs `erpclaw-books-update`.
The books do not open until the update runs.
`erpclaw-books-server --apps-dir DIR`, `erpclaw-books-update --apps-dir DIR` and `erpclaw-books-create --apps-dir DIR` name the approved apps folder, and `erpclaw-books-server --check-app WHEEL --backup DIR` checks one signed app file and prints one JSON answer; the Store build refuses the folder option and the check command for an outside app.
Books in one SQLite file refuse them too.

## Outside calls and keys

The `capabilities.network` list names the hosts an app may call.
Every outside call goes through `get_json` of the outside door or the keyed outside call.
A connector with `person_host` also reaches the one host the person named on its switch-on card, only in the books that store it, and only while its manifest still allows it.
The card shows that host and says the key is sent there; the host is `https` on port 443, with no user name or password, and is replaced only by a new switch-on card.
The keyed call refuses an unrelated host, a subdomain of the stored host and a host stored for another connector or another set of books before sending a request.
Every answer carries its source: the host that answered and when.
A connector names its keys in `key_names`.
The server reads the values into memory at startup.
The switch-on card shows the names of the keys, never a value.
A bearer request can reach a manifest host or the host stored for that connector in the current books.
With `auth="address"`, it takes the user name and password from the access address, sends them in `Authorization: Basic`, and leaves them out of the request address.
With `auth="bearer"`, the request sends `Bearer` and the key in `Authorization` by default. A connector that declares another header in `key_header` sends the raw key in that header.
If a read, preview, poll or commit asks for another app's key, the keyed call raises a fault before sending the request.
A connector's `poll` names the read that fetches findings and keeps them in its state tables.
It runs with a budget of calls and seconds.
After it runs, the engine proves that only the connector's `state_tables` changed; otherwise nothing is saved.
A poll runs when a person asks for it, or on a timed run.
A page load never runs it.
A due-work read makes no outside call.

## The test kit

One row for each check.
The command is `erpclaw-plugin-kit`.
It takes one app and runs each check.

| Check | What it checks |
|---|---|
| 1 | The manifest is valid; names carry the app's prefix; the contract version is one that the engine has. |
| 2 | The app loads with the core and its declared apps only. |
| 3 | Its migrations run from nothing to the head, touch only its own tables, and upgrade the books of each released version with their data. |
| 4 | Each write action has one scenario. |
| 5 | For each scenario, through the card: the posting balances, the chain is whole, the trial balance is zero, and only the app's tables and its declared services changed. |
| 6 | A write that says "no money" changes no money table. |
| 7 | A refused card changes nothing; the same card approved two times posts one time. |
| 8 | Switch off and on with data: the books open, the tools go and come back, no table is dropped. |
| 9 | The app uses published core helpers and names only core tables and its own tables. |

Check 3 tests an upgrade only for the cases that the app gives in `KIT_UPGRADES`.
With no case, it tests no upgrade, and the line still reads `passed`.
Check 5 plays the scenarios of the writes that move money.
It lets a scenario change the app's own tables, the core tables, and the tables of the apps it reaches by `depends` or `uses`.
The kit reads the catalogs of PostgreSQL in check 3, so an app with tables needs a PostgreSQL database for that check.
The other checks also run with a SQLite file, given by its full path, such as `sqlite:////full/path/app_test.db`.
The kit refuses a database or a file whose name does not end in `_test`.

Check 9 inspects imports and table lookups in the app's Python source. It checks table names reached through assignment aliases, module constants, single-return table helpers and parameters defaulted to the metadata object or its table map. An unresolved key in an identified lookup is refused.

## Review and signing

In this release AvanSaber signs no app of another publisher.
An app that it accepts ships inside a later release of ERPClaw, under the publisher `AvanSaber Inc`.
[How an app gets to users](build-an-app.md#how-an-app-gets-to-users) shows the way that works today.
The rules below are the rules for a signed app. They count from the first release that lists a signing key.

A person at AvanSaber reviews and signs each version. That person reads every file in the submitted wheel under
app contract 1.0. They check for side effects at import, calls to undeclared hosts, reads of another app's key and
writes outside a card. In a read, preview, poll or commit, an app can make a keyed call with its own key.
Asking for another app's key on those paths raises an error before the request is sent.
A direct keyed call can use the named app's key when no app is running.

The app must pass the test kit, including check 9 for imports of private core code and use of other apps' tables,
and the migration lint. Ship a pure Python wheel with one top-level package and no native files.
Use dependencies from the engine's release. The installed version must match the release pin and satisfy the
requirement. For example, requesting `pyjwt[crypto]` also checks the extra's version requirement for `cryptography`.

After review, the statement of the wheel is signed with Ed25519. The signature covers canonical JSON with these fields.

| Field | Meaning |
|---|---|
| `distribution` | The wheel's distribution name in the engine's normalized form. |
| `name` | The reviewed app name. |
| `version` | The reviewed wheel version. |
| `manifest_digest` | The SHA-256 digest of the reviewed manifest. |
| `files_digest` | The SHA-256 digest over sorted paths and file hashes, including distribution metadata. |
| `key_id` | The ID of the signing key. |
| `signed_at` | The signing time in UTC, in ISO 8601 format to the second. |
| `maker` | The maker's name as shown on the Add app card, 1 to 100 characters of plain text without control characters. |

A change to any file of the signed wheel, its `RECORD` included,
makes the engine refuse the wheel before staging any files. The engine reads the public keys and revocations from the packaged
`signing_keys.json`. The signature ID is the SHA-256 digest of the signature bytes. Before it can stage a signed
outside app, the engine must ship the matching trusted public key and check both the key and signature for revocation.

## For outside authors

This chapter takes an app of another publisher from its source to a set of books, under app contract 1.0.
The other parts of this page hold the full rules.
The example is a tip jar: it records tips, thanks the giver and lists them.

An app is in-process code and this is not a sandbox.
The Store build runs its bundled apps only.

### The package

Ship one pure Python wheel with one top-level package.
The package has one `erpclaw.plugins` entry point, and the entry point names an object `PLUGIN`.
The entry point's name is the app's name.
This is the project file of the tip jar, without its entry point.

```toml
[project]
name = "tip-jar"
version = "1.2.0"
license = "MIT"
requires-python = ">=3.12,<3.13"
dependencies = ["erpclaw-core"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"
```

The entry point is the line `tip_jar = "tip_jar:PLUGIN"` in the table `[project.entry-points."erpclaw.plugins"]`.

Build the wheel in the app's folder with `uv build --wheel`.
Migrations, when the app owns tables, go in `migrations/versions/` inside the package.

The engine refuses a wheel that holds native code, a bytecode cache, a link or a second top-level package.
It refuses a wheel over 32 MiB or over 2048 files.
It refuses a distribution or an app name that a bundled app holds.
Each dependency must be one that the engine's release ships, at the version it ships.

### Fields to fill

`PLUGIN` is a `Plugin` that holds a `Manifest`.
Fill each field below; the tables under "The manifest" and "Declaration models" give their shapes.
An empty list or map is a fair answer where the app declares nothing.

| Field | What to put |
|---|---|
| `name` | The app name, by the name rule. |
| `version` | The wheel's version. Raise it with each change you submit. |
| `publisher` | Your own name, never `PUBLISHER`. Write it as plain text in the `Manifest` call. |
| `distribution` | The wheel's distribution name, such as `tip-jar`. |
| `licence` | One of `MIT`, `Apache-2.0`, `BSD-2-Clause`, `BSD-3-Clause`, `GPL-3.0-only`, `GPL-3.0-or-later` or `LGPL-3.0-or-later`. |
| `source` | The repository and the commit that the wheel was built from. |
| `engine` | The range of `erpclaw-core` versions the app runs on, such as `>=0.0.2`. |
| `after_core_revision` | The core revision the app needs. |
| `depends` | The apps it needs, each with a version range. |
| `conflicts` | The apps it cannot run with. |
| `owned_tables` | The tables its own migrations create. |
| `contracts` | Each of its operations with its effect. |
| `calls` | The contracts of other apps it calls. |
| `slots` | The core slots it fills, never `send_message`. |
| `voucher_types` | Its posting types. |
| `capabilities` | The hosts it connects to and the file kinds it uses. |
| `metrics` | Its measures. |
| `plugin_contract` | `plugin/6`, which is app contract 1.0. |
| `tier` | `optional`. The loader refuses `default` from another publisher. |

The `Plugin` object also holds the kind, the contracts, metrics, slot callbacks and services, and the words a person reads.
These are its `title`, what it `adds` and what it `sends`.
The `Plugin` object carries the title; the manifest has no field for it.
The name and the title must differ from the name and title of each other loaded app, case and spacing set aside.

Each table, voucher type, contract, metric and area key of the app is the app's name, or begins with the name and `_`.
"Names" lists the rest of the rule.
Import only the helpers under "Core helpers an app may import", and name only core tables and your own tables.
A connector names its keys in `key_names`.
In a read, preview, poll or commit, a keyed call reads only the running app's own key.

To put your documents' numbers in the general ledger and the transaction list, offer a read service named `voucher_numbers`.
List your posting type in `voucher_types` and take `VoucherNumbersIn` and `VoucherNumbersOut` of `erpclaw_core.voucher_numbers`.
The tip jar does this for its `tip_jar_tip` postings.

### Try it

Run the test kit on your source folder.
It takes a database whose name ends in `_test` and drops every table in it, so give it one that holds nothing you need.

For the tip jar the command is `erpclaw-plugin-kit --path src --object tip_jar:PLUGIN --database-url URL`, with the address of that database as `URL`.

Put one scenario for each write in a `kit_scenarios` module in your package, under `KIT_SCENARIOS`.
Give `KIT_UPGRADES` a case for each released revision, so that check 3 upgrades books that hold its data.
The app passes when the command ends with exit code 0 and each check line reads `passed`.

The loader runs an unsigned app only from an approval in demo books, in the direct download.
It never runs one in the Store build.
Books are demo books only when they were made so: their identity says it, and it never changes. A demo mark that is added later does not count.
`erpclaw-demo-books create` makes demo books in an empty PostgreSQL database. `erpclaw-demo-books add WHEEL` checks the app file, records its approval with no signature, and adds the app switched off.
The app does not run when another database on the same server holds books that are not demo books, or that ERPClaw cannot look into. A database whose name ends in `_test`, and a database that takes no connections or that the login has no CONNECT right on, are passed over.
A process that ran unsigned code opens only demo books, and a server with an unsigned app takes no connector keys.
The add card takes signed apps only.
So the kit tests an app, and demo books are where an author tries it in the chat before review.

### Submit it

Today you send the address of your source code by email, as [How an app gets to users](build-an-app.md#how-an-app-gets-to-users) says.
AvanSaber takes no wheel for signing in this release.
From the first release that lists a signing key, you give AvanSaber the wheel for review.
"Review and signing" says what a person at AvanSaber reads and what is signed.
The wheel must pass the test kit, with check 9, and the lint of its migrations.
After review, the statement and its signature are one line of JSON.
The signed app file is the wheel with that line as its ZIP comment: one file to send, to download and to check.
The comment is outside the wheel's files, so their digest stays the one that was signed.
The engine trusts only the public keys in its `signing_keys.json`, and that file lists no key in this build.
So no signed outside app verifies in this build.

### What is checked before the card

With the books server stopped, the owner checks one signed app file against a backup of the books:
`erpclaw-books-server --check-app WHEEL --backup DIR`.
The command prints one JSON answer: the ID of the checked app and its card data, or the step that refused and why.
It runs three checks, in this order.

1. Signature: the app file is read as data. The wheel rules above hold, and the signature verifies for exactly these files, this name and this version. Nothing of the app runs.
2. Manifest: a separate process loads the app beside the bundled and approved apps. The loader's refusals apply, and the manifest's digest must be the signed one.
3. Trial: the app's migrations run on a private copy of the books, made from the backup. The copy is dropped after a pass or a failure. The books and the backup stay as they were.

The process that runs the app holds one open session on that copy, and no address or login of the books.
The check runs the app's code as your own system user, before you approve it.
It is given no login to your books, but it is not a sandbox, and it can read what your user can read, password files included.
If your PostgreSQL server lets local users in without a password, the app's code can open your books as their owner.
The database role of the owner needs `CREATEDB` and `CREATEROLE`, for the copy and its temporary role.
Use PostgreSQL 16 or newer for these rights.
Before 16, a role with `CREATEROLE` can give itself server roles that run programs and read files.
From 16, it can grant only the roles it was given the right to administer, such as those it made.
Only an app that passed all three waits for the add card, in the folder for checked apps that `ERPCLAW_STAGED_APPS` names.
Without that folder the command checks nothing.
`ERPCLAW_APPROVED_APPS` names the approved apps folder, so that the new app is checked beside the apps these books already approved.
The Store build and books in one SQLite file refuse the command.
This release lists no signing key, so no outside app passes the first check.

### Add it to books

The add card is `add_app`; for the tip jar its title is "Add the Tip jar app 1.2.0".
It is offered only while a checked app waits, to a person who may install apps.
It shows what the app adds, where it connects, which keys it takes, what is sent, who made it, the review's signature ID and what approving does.
After the check, start ERPClaw with `ERPCLAW_STAGED_APPS` naming the folder for checked apps and with `--apps-dir DIR` naming the approved apps folder.
The card is offered for an app in the first folder, and approving it copies the app into the second.

1. Approve the card. The approval is recorded for these books only, and nothing of the app runs yet.
2. Stop ERPClaw. The owner runs `erpclaw-books-update --apps-dir DIR`, with the approved apps folder as `DIR`; it records the new app switched off.
3. Start ERPClaw again with the same `--apps-dir DIR`.
4. Approve the switch-on card, `switch_on_plugin`. It refuses when another enabled app fills a one-filler slot of yours.

Each new version needs a new review, a new signature and a new add card for its exact files.
The owner update replaces the old version and keeps the app on or off as it was.
An older version is not added.
An owner update that fails changes nothing in the books, but the new version stays approved, so while its folder is in `DIR` unchanged, the books do not open until the update succeeds.
One way back is to move the new version's whole folder out of `DIR`: the books still record the old version, and they open on it again if its folder is still in `DIR`.
Keep the folder you moved: to try the update again, put it back, because the add card refuses a version these books have already approved.
Move the whole folder as it is: do not edit it or remove part of it.
Another way back is a backup made before the add card: it restores books that run the old version, without what was posted after it.

A revoked signature or key keeps the app out.
Books that record it then do not open, and the message names the app and the way out.
An approved app whose folder fails its check before its code is loaded is left out in the same way: ERPClaw starts without it, and the books that record it do not open.
An app that fails after its code is loaded stops the start.
