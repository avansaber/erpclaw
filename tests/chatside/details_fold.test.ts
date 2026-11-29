// In patch 18, the read card's
// Details fold stays folded and shows only when it holds something that the
// rows above do not show; the loader's answer (kind "loaded")
// folds into its card's Details part and
// shows no row of its own. By the JSON's keys only, never by its words.
//
// This file is no part of a patch (test_list_rows pins patch 18's files):
// tests/chatside/test_details_fold.py copies it beside the read card's
// module in a patched copy of the pinned source, as
// packages/session-ui/src/tools/erpclaw-details-fold.test.ts, and runs
// it from that folder with patch 18's preload (so the package's shared JSX
// preload, which cannot run a .tsx view, is not loaded):
//   bun test --conditions=browser --preload ./erpclaw-books-list-rows-preload.ts ./erpclaw-details-fold.test.ts
import { GlobalRegistrator } from "@happy-dom/global-registrator"
import { afterAll, afterEach, describe, expect, test } from "bun:test"
import { BOOKS_LIST_ROWS_SHOWN, parseBooksResult } from "./erpclaw-books-results"

// The view registers its click handler on the document when it loads, so the
// page comes first and the view after it.
GlobalRegistrator.register()
afterAll(() => GlobalRegistrator.unregister())

const drawing = await (async () => {
  try {
    const web = await import("solid-js/web")
    const view = await import("./erpclaw-books-results-view")
    const probe = document.createElement("div")

    web.render(() => view.BooksResultsTool({ tool: "books_get_metric", input: {}, metadata: {} }), probe)()

    return { render: web.render, BooksResultsTool: view.BooksResultsTool }
  } catch {
    return null
  }
})()
const drawTest = drawing === null ? test.skip : test
// A draw under a loaded machine can pass bun's 5 s default.
const DRAW_TIMEOUT = 30_000

// Rows and amounts only: the card shows all of it.
const ROWS_ONLY = {
  kind: "read",
  action: "list_customers",
  fields: {},
  text: "Customers: 2.",
  data: {
    rows: [
      { name: "Acme Corporation", value: "56.00" },
      { name: "Hooli", value: "135.00" },
    ],
  },
  amounts: [
    { what: "row", of: "Acme Corporation", value: "56.00", currency: "USD" },
    { what: "row", of: "Hooli", value: "135.00", currency: "USD" },
  ],
  source: null,
}

// The same with more keys of data, which no row shows (get_metric's shape).
const METRIC = {
  ...ROWS_ONLY,
  action: "get_metric",
  fields: { metric: "receivables" },
  data: { ...ROWS_ONLY.data, metric: "receivables", value: "191.00" },
}

// A table's rows show every key; nothing more.
function tableRead(count: number) {
  return {
    kind: "read",
    action: "list_recurring_invoices",
    fields: {},
    text: `Recurring invoices: ${count}.`,
    data: {
      rows: Array.from({ length: count }, (_, index) => ({
        number: `REC-${String(index + 1).padStart(4, "0")}`,
        customer: "Acme Corporation",
        total: "56.00",
        end_date: null,
      })),
    },
    amounts: [],
    source: null,
  }
}

const TABLE_ONLY = tableRead(1)

const FRANKFURTER = { name: "Frankfurter", host: "api.frankfurter.dev", as_of: "2026-11-13" }

// A stand-in for the loader's answer (cards.py loaded_result).
const LOADED = {
  kind: "loaded",
  area: "quotes_orders",
  tools: ["create_estimate", "create_sales_order"],
  text: "Ready: quotes (estimates) and sales orders.",
}

function readOf(result: unknown) {
  const view = parseBooksResult(JSON.stringify(result))

  if (view.kind !== "read") throw new Error(`not a read: ${view.kind}`)

  return view
}

const mounted: (() => void)[] = []

afterEach(() => {
  for (const dispose of mounted.splice(0)) dispose()
  document.body.innerHTML = ""
})

// The tool part as the timeline draws it for a completed books tool.
function draw(result: unknown, tool = "books_get_metric"): HTMLElement {
  const host = document.createElement("div")
  const { render, BooksResultsTool } = drawing!

  document.body.appendChild(host)
  mounted.push(
    render(() => BooksResultsTool({ tool, input: {}, metadata: {}, status: "completed", output: JSON.stringify(result) }), host),
  )

  return host
}

function readCard(host: HTMLElement): Element {
  const card = host.querySelector('[data-component="erpclaw-books-result"][data-kind="read"]')

  if (card === null) throw new Error("no read card drawn")

  return card
}

describe("the Details fold", () => {
  test("holds more only for what the rows above do not show", () => {
    // All shown: name and value rows with their amounts, a table, nothing.
    expect(readOf(ROWS_ONLY).detailsMore).toBe(false)
    expect(readOf(TABLE_ONLY).detailsMore).toBe(false)
    expect(readOf(tableRead(BOOKS_LIST_ROWS_SHOWN + 2)).detailsMore).toBe(false)
    expect(readOf({ ...ROWS_ONLY, data: {}, amounts: [] }).detailsMore).toBe(false)
    expect(readOf({ ...ROWS_ONLY, amounts: [{ what: "value", of: null, value: "1.00", currency: null }] }).detailsMore).toBe(
      false,
    )
    // More: another key of data, a source, an amount's other key, a row
    // that is no record, rows that are no list, an amount that is no record,
    // a currency that is no text.
    expect(readOf(METRIC).detailsMore).toBe(true)
    expect(readOf({ ...ROWS_ONLY, source: FRANKFURTER }).detailsMore).toBe(true)
    expect(readOf({ ...ROWS_ONLY, amounts: [{ ...ROWS_ONLY.amounts[0], index: 1 }] }).detailsMore).toBe(true)
    expect(readOf({ ...ROWS_ONLY, data: { rows: [...ROWS_ONLY.data.rows, "a row that is no record"] } }).detailsMore).toBe(
      true,
    )
    expect(readOf({ ...ROWS_ONLY, data: { rows: "no list" } }).detailsMore).toBe(true)
    expect(readOf({ ...ROWS_ONLY, amounts: ["56.00"] }).detailsMore).toBe(true)
    expect(readOf({ ...ROWS_ONLY, amounts: [{ ...ROWS_ONLY.amounts[0], currency: { code: "USD" } }] }).detailsMore).toBe(
      true,
    )
    // The words of the text never count: the same keys with other words.
    expect(readOf({ ...ROWS_ONLY, text: "Details: source, data, amounts." }).detailsMore).toBe(false)
    // The technical block itself is unchanged.
    expect(JSON.parse(readOf(ROWS_ONLY).details)).toEqual({ data: ROWS_ONLY.data, amounts: ROWS_ONLY.amounts, source: null })
  })

  drawTest(
    "a read whose rows show everything draws no Details fold",
    () => {
      const card = readCard(draw(ROWS_ONLY))

      expect(card.querySelectorAll("details")).toHaveLength(0)
      expect(card.textContent).toContain("Acme Corporation")
      expect(card.textContent).toContain("135.00")
      expect(readCard(draw(TABLE_ONLY)).querySelectorAll("details")).toHaveLength(0)
      // A long list keeps its own "Show details" fold, and no Details fold.
      const long = readCard(draw(tableRead(BOOKS_LIST_ROWS_SHOWN + 2), "books_list_recurring_invoices"))
      const folds = Array.from(long.querySelectorAll("details"))

      expect(folds.map((fold) => fold.getAttribute("data-slot"))).toEqual(["books-list-more"])
      expect(long.querySelector('[data-slot="books-details"]')).toBeNull()
    },
    DRAW_TIMEOUT,
  )

  drawTest(
    "a read that holds more draws the Details fold, closed",
    () => {
      for (const result of [METRIC, { ...ROWS_ONLY, source: FRANKFURTER }]) {
        const card = readCard(draw(result))
        const folds = Array.from(card.querySelectorAll("details")) as HTMLDetailsElement[]

        expect(folds).toHaveLength(1)
        expect(folds[0]!.getAttribute("data-slot")).toBe("books-details")
        expect(folds[0]!.open).toBe(false)
        expect(folds[0]!.querySelector("summary")?.textContent).toBe("Details")
      }
    },
    DRAW_TIMEOUT,
  )
})

describe("the loader's answer", () => {
  test("is its own kind, with the whole answer as its technical block", () => {
    const view = parseBooksResult(JSON.stringify(LOADED))

    expect(view.kind).toBe("loaded")
    if (view.kind !== "loaded") return
    expect(JSON.parse(view.details)).toEqual(LOADED)
    // Any other unknown kind still shows its text (patch 11).
    expect(parseBooksResult(JSON.stringify({ ...LOADED, kind: "not_loaded" }))).toEqual({ kind: "raw", text: LOADED.text })
  })

  drawTest(
    "folds into its card's Details part and shows no row of its own",
    () => {
      const host = draw(LOADED, "books_load_tools")
      const card = host.querySelector('[data-component="erpclaw-books-result"]')!

      expect(card.getAttribute("data-kind")).toBe("loaded")
      expect(Array.from(card.children).map((child) => child.tagName.toLowerCase())).toEqual(["details"])
      const fold = card.querySelector("details") as HTMLDetailsElement

      expect(fold.getAttribute("data-slot")).toBe("books-details")
      expect(fold.open).toBe(false)
      expect(fold.querySelector("summary")?.textContent).toBe("Details")
      expect(JSON.parse(fold.querySelector('[data-slot="books-details-body"]')?.textContent ?? "")).toEqual(LOADED)
      // No row of its own: no title, no kind line, no text, no rows, no raw text.
      expect(host.querySelector('[data-slot="books-text"]')).toBeNull()
      expect(host.querySelector('[data-slot="books-result-title"]')).toBeNull()
      expect(host.querySelector('[data-slot="books-result-kind"]')).toBeNull()
      expect(host.querySelector('[data-slot="books-rows"]')).toBeNull()
      expect(host.querySelector("pre[data-kind='raw']")).toBeNull()
      // Folded, the card shows only the word Details.
      const shown = Array.from(card.querySelectorAll("summary")).map((summary) => summary.textContent)

      expect(shown).toEqual(["Details"])
    },
    DRAW_TIMEOUT,
  )
})
