// ERPClaw: a 401 on the card path. The card store (patch 10's
// createBooksCard) pauses its poll and shows the sign-in line at once while
// the sign-in card is open; after a sign-in it clears the line, loads the
// card again and polls again; a declined sign-in keeps the line and stops.
// Every other error keeps the poll going, as before.
//
// This suite lives beside tests/chatside/test_card_401.py and is copied
// next to books-card.ts in a patched copy of the pinned source when it runs;
// it is no part of a patch.
import { afterEach, beforeEach, describe, expect, jest, test } from "bun:test"
import { createRoot } from "solid-js"
import {
  BOOKS_CARD_LOAD_FAILED_LINE,
  BOOKS_CARD_POLL_MS,
  BOOKS_CARD_SIGN_IN_LINE,
  createBooksCard,
  type BooksCardData,
} from "./books-card"
import type { BooksFetch } from "./books-sign-in"

const TOKEN = "t450-made-up-card-token-for-unit-tests-only"

function waitsCard(): BooksCardData {
  return {
    state: "waits",
    action: "create_invoice",
    title: "Create a sales invoice",
    rows: [
      { label: "Customer", value: "Acme Corporation" },
      { label: "Company", value: "Stark Manufacturing" },
      { label: "Total", value: "56.00 USD" },
    ],
    books: [],
    warnings: [],
    filled_in: [],
    prepared_by: "owner",
    prepared_at: "2026-11-15T10:42:07Z",
    approvable: true,
    replaces: false,
    expires_in_sec: 571,
    version: 1,
  }
}

const settled = async (rounds = 30) => {
  for (let i = 0; i < rounds; i++) await Promise.resolve()
}

// The stand-in books: GETs of the card answer by `answer()`; the sign-in
// card stays open until the test settles it.
function world(answer: () => Response | Promise<Response>) {
  let gets = 0
  const fetchBooks: BooksFetch = async (_path, init) => {
    if (init?.method === "GET") gets += 1
    return answer()
  }
  let shown = 0
  let settle: ((ok: boolean) => void) | undefined
  const owner = createRoot((dispose) => ({
    store: createBooksCard({
      token: TOKEN,
      fetchBooks,
      signIn: {
        show: () => {
          shown += 1
          return new Promise<boolean>((resolve) => {
            settle = resolve
          })
        },
        signOut: async () => {},
      },
    }),
    dispose,
  }))
  return {
    store: owner.store,
    dispose: owner.dispose,
    gets: () => gets,
    shown: () => shown,
    signIn: async (ok: boolean) => {
      expect(settle).toBeDefined()
      settle?.(ok)
      await settled()
    },
  }
}

const tick = async (times = 1) => {
  for (let i = 0; i < times; i++) {
    jest.advanceTimersByTime(BOOKS_CARD_POLL_MS)
    await settled()
  }
}

beforeEach(() => {
  jest.useFakeTimers()
})

afterEach(() => {
  jest.clearAllTimers()
  jest.useRealTimers()
})

describe("a 401 on the card path", () => {
  test("pauses the poll and shows the sign-in line at once, then loads the card after the sign-in", async () => {
    let signedIn = false
    const w = world(() =>
      signedIn ? Response.json(waitsCard()) : Response.json({ error: "sign_in_needed" }, { status: 401 }),
    )
    try {
      await settled()
      expect(w.gets()).toBe(1)
      expect(w.shown()).toBe(1)
      // The line is there while the sign-in card is open: no "Loading".
      expect(w.store.error()).toBe(BOOKS_CARD_SIGN_IN_LINE)
      expect(w.store.loading()).toBe(false)
      expect(w.store.card()).toBeUndefined()
      // A minute of ticks sends no GET and opens no second sign-in.
      await tick(12)
      expect(w.gets()).toBe(1)
      expect(w.shown()).toBe(1)
      expect(w.store.error()).toBe(BOOKS_CARD_SIGN_IN_LINE)
      // The sign-in: the line clears and the card loads by itself.
      signedIn = true
      await w.signIn(true)
      expect(w.gets()).toBe(2)
      expect(w.store.card()?.state).toBe("waits")
      expect(w.store.error()).toBeUndefined()
      expect(w.store.loading()).toBe(false)
      // The poll runs again on its interval.
      await tick()
      expect(w.gets()).toBe(3)
      await tick()
      expect(w.gets()).toBe(4)
      expect(w.shown()).toBe(1)
    } finally {
      w.dispose()
    }
  })

  test("shows Loading the card again, not a blank, while the card loads after the sign-in", async () => {
    let signedIn = false
    let release: ((response: Response) => void) | undefined
    const w = world(() => {
      if (!signedIn) return Response.json({ error: "sign_in_needed" }, { status: 401 })
      return new Promise<Response>((resolve) => {
        release = resolve
      })
    })
    try {
      await settled()
      expect(w.store.error()).toBe(BOOKS_CARD_SIGN_IN_LINE)
      signedIn = true
      await w.signIn(true)
      expect(w.gets()).toBe(2)
      expect(w.store.error()).toBeUndefined()
      expect(w.store.loading()).toBe(true)
      release?.(Response.json(waitsCard()))
      await settled()
      expect(w.store.card()?.state).toBe("waits")
      expect(w.store.loading()).toBe(false)
    } finally {
      w.dispose()
    }
  })

  test("a 401 on a poll of a shown card keeps the card, shows the line and pauses until the sign-in", async () => {
    let status = 200
    const w = world(() =>
      status === 200 ? Response.json(waitsCard()) : Response.json({ error: "sign_in_needed" }, { status }),
    )
    try {
      await settled()
      expect(w.store.card()?.state).toBe("waits")
      expect(w.gets()).toBe(1)
      status = 401
      await tick()
      expect(w.gets()).toBe(2)
      expect(w.shown()).toBe(1)
      expect(w.store.error()).toBe(BOOKS_CARD_SIGN_IN_LINE)
      expect(w.store.card()?.state).toBe("waits")
      await tick(12)
      expect(w.gets()).toBe(2)
      status = 200
      await w.signIn(true)
      expect(w.gets()).toBe(3)
      expect(w.store.error()).toBeUndefined()
      expect(w.store.card()?.state).toBe("waits")
      await tick()
      expect(w.gets()).toBe(4)
    } finally {
      w.dispose()
    }
  })

  test("a declined sign-in keeps the line and stops the poll", async () => {
    const w = world(() => Response.json({ error: "sign_in_needed" }, { status: 401 }))
    try {
      await settled()
      expect(w.store.error()).toBe(BOOKS_CARD_SIGN_IN_LINE)
      await w.signIn(false)
      expect(w.store.error()).toBe(BOOKS_CARD_SIGN_IN_LINE)
      expect(w.store.loading()).toBe(false)
      await tick(12)
      expect(w.gets()).toBe(1)
      expect(w.shown()).toBe(1)
    } finally {
      w.dispose()
    }
  })

  test("any other error keeps the load-failed line and the poll", async () => {
    let status = 500
    const w = world(() => (status === 200 ? Response.json(waitsCard()) : new Response("{}", { status })))
    try {
      await settled()
      expect(w.store.error()).toBe(BOOKS_CARD_LOAD_FAILED_LINE)
      expect(w.store.loading()).toBe(false)
      await tick(2)
      expect(w.gets()).toBe(3)
      expect(w.shown()).toBe(0)
      status = 200
      await tick()
      expect(w.gets()).toBe(4)
      expect(w.store.card()?.state).toBe("waits")
      expect(w.store.error()).toBeUndefined()
    } finally {
      w.dispose()
    }
  })
})
