// ERPClaw: when our own key check withheld a request, the page says so and says how to go on.
//
// The pytest file test_key_check_sealed.py copies this file into packages/session-ui/src/timeline of a tree with all
// chat patches and runs it there. The step's error is what the core makes of our check's refusal and of a provider's
// own refusal with the same words; the provider's keeps its plain sentence.
import { describe, expect, test } from "bun:test"
import type { SessionMessageAssistant, SessionMessageInfo } from "@opencode/client/promise"
import { createRoot } from "solid-js"
import { PLAIN_ERROR_TEXTS } from "./erpclaw-plain-errors"
import { timelinePresets } from "./detail"
import { createTimelineProjection } from "./projection"
import { createNextTimelineProjection } from "../timeline-next/projection"
import { errorInfo } from "../timeline-next/errors"
import { AIError, AIErrorReason, InvalidRequestError } from "../../../ai/src/effect"
import { erpclawWithheld } from "../../../core/src/session/erpclaw-key-check"
import { toSessionError } from "../../../core/src/session/to-session-error"

const WITHHELD = "(message withheld: it held a credential)"
const NEXT_STEP = "If the next message is stopped too, start a new conversation."

const detailed = timelinePresets.find((preset) => preset.id === "detailed")!.value

const step = (rest: Partial<SessionMessageAssistant>): SessionMessageAssistant => ({
  id: "msg_assistant",
  type: "assistant",
  agent: "erpclaw",
  model: { id: "gpt-5.4-mini", providerID: "openai" },
  content: [],
  time: { created: 2, completed: 3 },
  ...rest,
})

const conversation = (assistant: SessionMessageAssistant): SessionMessageInfo[] => [
  { id: "msg_user", type: "user", text: "List my open invoices.", time: { created: 1 } },
  assistant,
]

const errorRows = (assistant: SessionMessageAssistant) => {
  const legacy = createTimelineProjection({
    sessionMessages: conversation(assistant),
    status: { type: "idle" },
    reasoningMode: "full",
  }).rows.filter((row) => row._tag === "Error")
  const next = createRoot((dispose) => {
    const rows = createNextTimelineProjection({
      sessionMessages: () => conversation(assistant),
      status: () => ({ type: "idle" }),
      timelineDetail: () => detailed,
    }).rows()
    dispose()
    return rows
  }).filter((row) => row._tag === "Error")
  return [legacy, next]
}

describe("a request that our key check withheld", () => {
  test("both timelines show that it was withheld and how to go on, not that the AI service could not answer", () => {
    const refusal = erpclawWithheld()
    // The stream client builds a new error from the reason's fields when a stream fails (the WebSocket path).
    const rebuilt = new AIError({
      reason: AIErrorReason.make({ ...refusal.reason, message: refusal.reason.message, cause: refusal.reason.cause }),
    })
    for (const error of [refusal, rebuilt]) {
      const withheld = step({ error: toSessionError(error) })
      for (const rows of errorRows(withheld)) {
        expect(rows.length).toBe(1)
        const text = (rows[0] as unknown as { text: string }).text
        expect(text.startsWith(WITHHELD)).toBe(true)
        expect(text.endsWith(NEXT_STEP)).toBe(true)
        expect(text).not.toContain(PLAIN_ERROR_TEXTS.other)
      }
      expect(errorInfo(withheld).text).toBe(`${WITHHELD} ${NEXT_STEP}`)
    }
  })

  test("a provider's own refusal, also with the same words, keeps the plain sentence of its kind", () => {
    const refusal = new AIError({ reason: new InvalidRequestError({ message: WITHHELD }) })
    const provider = step({ error: toSessionError(refusal) })
    for (const rows of errorRows(provider)) {
      expect(rows.length).toBe(1)
      expect((rows[0] as unknown as { text: string }).text).toBe(PLAIN_ERROR_TEXTS.other)
    }
  })
})
