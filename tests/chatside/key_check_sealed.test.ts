// ERPClaw: the key check and a model provider's own sealed reasoning.
//
// The pytest file test_key_check_sealed.py copies this file into packages/core/test of a tree with all chat patches
// and runs it there. Each fake key is built at run time from parts, with a random tail; no whole one stands here.
//
// A provider seals its reasoning (encrypted reasoning, a thinking signature, a thought signature) and wants it back
// unchanged. Such a text is long and random, so a key's shape can turn up in it by chance. The check lets it go back
// only to the provider, model, conversation and host that sent it, at its own place, unchanged. Every other place,
// and every other text, is read as before. A stored answer whose sealed text the program cannot know (after a
// restart, the record is empty) and that looks like a key goes out without the provider's own data; the check then
// reads what is left.
import { describe, expect } from "bun:test"
import { AIError, InvalidRequestError, LLMClient, Message, ToolCallPart, ToolResultPart } from "@opencode/ai/effect"
import { AnthropicMessages, Gemini, OpenAIResponses } from "@opencode/ai/protocols"
import * as OpenRouter from "@opencode/ai/providers/openrouter"
import * as XAI from "@opencode/ai/providers/xai"
import { RequestExecutor, type WebSocketConnector } from "@opencode/ai/route"
import { Agent } from "@opencode/schema/agent"
import { Money } from "@opencode/schema/money"
import { Session } from "@opencode/schema/session"
import { Location } from "@opencode/core/location"
import { Project } from "@opencode/core/project"
import { AbsolutePath } from "@opencode/core/schema"
import { SessionModelRequest } from "@opencode/core/session/model-request"
import { SessionModelTransport } from "@opencode/core/session/model-transport"
import { SessionRunnerModel } from "@opencode/core/session/runner/model"
import { toSessionError } from "@opencode/core/session/to-session-error"
import { DateTime, Effect, Queue, Stream } from "effect"
import { ERPCLAW_KEY_SHAPES, erpclawKeyKind } from "../../util/src/erpclaw-key-check"
import { sseEvents } from "../../ai/test/lib/sse"
import { testEffect } from "./lib/effect"
import { PluginTestLayer } from "./plugin/fixture"

const it = testEffect(PluginTestLayer)

const WITHHELD = "(message withheld: it held a credential)"
const PAGE_TEXT = `${WITHHELD} If the next message is stopped too, start a new conversation.`

const ALNUM = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz0123456789"
const pick = (alphabet: string, length: number) =>
  Array.from({ length }, () => alphabet[Math.floor(Math.random() * alphabet.length)]).join("")
const alnum = (length: number) => pick(ALNUM, length)

// One value of each shape of the key list, put together from parts at run time.
const fakeKeys = (): Array<readonly [string, string]> => [
  ["stripe_secret_key", ["sk", "live", alnum(24)].join("_")],
  ["stripe_restricted_key", ["rk", "test", alnum(24)].join("_")],
  ["stripe_webhook_secret", ["wh", "sec_"].join("") + alnum(24)],
  ["openrouter_key", ["sk", "or", "v1", pick("0123456789abcdef", 40)].join("-")],
  ["anthropic_key", ["sk", "ant", alnum(24)].join("-")],
  ["openai_key", ["sk", "proj", alnum(24)].join("-")],
  ["google_api_key", ["AI", "za"].join("") + alnum(35)],
  ["xai_api_key", ["xai", alnum(84)].join("-")],
  ["gitlab_token", ["gl", "pat-"].join("") + alnum(24)],
  ["huggingface_token", ["hf", alnum(34)].join("_")],
  ["private_key", ["-----BEGIN", "RSA", "PRIVATE", "KEY-----"].join(" ")],
  ["aws_access_key", ["AK", "IA"].join("") + pick("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567", 16)],
  ["github_token", ["gh", "p_"].join("") + alnum(36)],
  ["slack_token", ["xo", "xb-"].join("") + alnum(24)],
  ["azure_account_key", ["Account", "Key="].join("") + alnum(44)],
  ["bearer_token", ["Bear", "er "].join("") + alnum(24)],
  ["jwt", [["ey", "J"].join("") + alnum(12), ["ey", "J"].join("") + alnum(12), alnum(12)].join(".")],
  ["database_url_password", ["postgres", "//books:" + alnum(12) + "@db.example.test"].join(":")],
  ["password_assignment", ["pass", "word="].join("") + alnum(12)],
]

// Long random text like a sealed reasoning item, with one fake key inside it.
const sealedWith = (key: string) => "gAAAAB" + pick(ALNUM + "-_", 120) + "-" + key + "." + pick(ALNUM + "-_", 120)

const project = Project.ID.global
const sessionInfo = (id: string) =>
  Session.Info.make({
    id: Session.ID.make(id),
    projectID: project,
    cost: Money.USD.zero,
    tokens: { input: 0, output: 0, reasoning: 0, cache: { read: 0, write: 0 } },
    time: { created: DateTime.makeUnsafe(0), updated: DateTime.makeUnsafe(0) },
    location: Location.Ref.make({ directory: AbsolutePath.make("/project") }),
  })
let sessions = 0
const newSession = () => sessionInfo(`ses_sealed_${++sessions}_${alnum(8)}`)

const resolve = (model: Parameters<typeof SessionRunnerModel.resolved>[0]) =>
  SessionRunnerModel.resolved(model, {
    capabilities: { tools: true, input: ["text", "pdf"], output: ["text"] },
    cost: [],
    limit: { context: 200_000, output: 32_000 },
  })

const transport = SessionModelTransport.Service.of({
  bind: () => ({ execute: () => Effect.die("unused WebSocket execution") }),
  close: () => Effect.void,
  closeAll: Effect.void,
})

type Body = Record<string, any>

// Each protocol that our settings use and that sends a sealed text: the provider's answer with the sealed text in a
// reasoning part, and where the next request carries it back.
interface Case {
  readonly name: string
  readonly model: () => Parameters<typeof SessionRunnerModel.resolved>[0]
  readonly answer: (sealed: string) => string
  readonly placed: (body: Body) => ReadonlyArray<string>
  /** The same field and value as the sealed place, as a tool answer, a file or a typed text could hold it. */
  readonly lookalike: (sealed: string) => unknown
  /** A part with no readable summary: the adapter sends no text of it. */
  readonly noSummary?: boolean
}

const responsesAnswer = (sealed: string) =>
  sseEvents(
    { type: "response.output_item.added", item: { type: "reasoning", id: "rs_1", encrypted_content: null } },
    { type: "response.reasoning_summary_part.added", item_id: "rs_1", summary_index: 0 },
    { type: "response.reasoning_summary_text.delta", item_id: "rs_1", summary_index: 0, delta: "Reading the books." },
    { type: "response.reasoning_summary_part.done", item_id: "rs_1", summary_index: 0 },
    { type: "response.output_item.done", item: { type: "reasoning", id: "rs_1", encrypted_content: sealed } },
    { type: "response.output_text.delta", item_id: "msg_1", delta: "Done." },
    { type: "response.completed", response: {} },
  )
const responsesPlaced = (body: Body) =>
  (body.input ?? []).filter((item: Body) => item.type === "reasoning").map((item: Body) => item.encrypted_content)

const CASES: ReadonlyArray<Case> = [
  {
    name: "OpenAI Responses",
    model: () => OpenAIResponses.route.model({ id: "gpt-5.4-mini" }),
    answer: responsesAnswer,
    placed: responsesPlaced,
    lookalike: (sealed) => ({ type: "reasoning", id: "rs_1", encrypted_content: sealed }),
  },
  {
    name: "xAI Responses",
    model: () => XAI.routes[0].model({ id: "grok-4.3" }),
    answer: responsesAnswer,
    placed: responsesPlaced,
    lookalike: (sealed) => ({ type: "reasoning", id: "rs_1", encrypted_content: sealed }),
  },
  {
    name: "Anthropic thinking signature",
    model: () => AnthropicMessages.route.model({ id: "claude-haiku-5-5" }),
    answer: (sealed) =>
      sseEvents(
        { type: "message_start", message: { usage: { input_tokens: 5 } } },
        { type: "content_block_start", index: 0, content_block: { type: "thinking", thinking: "" } },
        { type: "content_block_delta", index: 0, delta: { type: "thinking_delta", thinking: "Reading the books." } },
        { type: "content_block_delta", index: 0, delta: { type: "signature_delta", signature: sealed } },
        { type: "content_block_stop", index: 0 },
        { type: "content_block_start", index: 1, content_block: { type: "text", text: "" } },
        { type: "content_block_delta", index: 1, delta: { type: "text_delta", text: "Done." } },
        { type: "content_block_stop", index: 1 },
        { type: "message_delta", delta: { stop_reason: "end_turn" }, usage: { output_tokens: 5 } },
        { type: "message_stop" },
      ),
    placed: (body) =>
      (body.messages ?? [])
        .filter((message: Body) => message.role === "assistant" && Array.isArray(message.content))
        .flatMap((message: Body) => message.content)
        .filter((part: Body) => part.type === "thinking")
        .map((part: Body) => part.signature),
    lookalike: (sealed) => ({ type: "thinking", thinking: "Reading the books.", signature: sealed }),
  },
  {
    name: "Anthropic redacted thinking",
    model: () => AnthropicMessages.route.model({ id: "claude-sonnet-5-5" }),
    answer: (sealed) =>
      sseEvents(
        { type: "message_start", message: { usage: { input_tokens: 5 } } },
        { type: "content_block_start", index: 0, content_block: { type: "redacted_thinking", data: sealed } },
        { type: "content_block_stop", index: 0 },
        { type: "content_block_start", index: 1, content_block: { type: "text", text: "" } },
        { type: "content_block_delta", index: 1, delta: { type: "text_delta", text: "Done." } },
        { type: "content_block_stop", index: 1 },
        { type: "message_delta", delta: { stop_reason: "end_turn" }, usage: { output_tokens: 5 } },
        { type: "message_stop" },
      ),
    placed: (body) =>
      (body.messages ?? [])
        .filter((message: Body) => message.role === "assistant" && Array.isArray(message.content))
        .flatMap((message: Body) => message.content)
        .filter((part: Body) => part.type === "redacted_thinking")
        .map((part: Body) => part.data),
    lookalike: (sealed) => ({ type: "redacted_thinking", data: sealed }),
    noSummary: true,
  },
  {
    name: "Gemini thought signature",
    model: () => Gemini.route.model({ id: "gemini-3.5-flash" }),
    answer: (sealed) =>
      sseEvents(
        {
          candidates: [
            {
              index: 0,
              content: { role: "model", parts: [{ text: "Reading the books.", thought: true, thoughtSignature: sealed }] },
            },
          ],
        },
        {
          candidates: [{ index: 0, content: { role: "model", parts: [{ text: "Done." }] }, finishReason: "STOP" }],
          usageMetadata: { promptTokenCount: 5, candidatesTokenCount: 2, totalTokenCount: 7 },
        },
      ),
    placed: (body) =>
      (body.contents ?? [])
        .filter((content: Body) => content.role === "model")
        .flatMap((content: Body) => content.parts ?? [])
        .filter((part: Body) => part.thought === true)
        .map((part: Body) => part.thoughtSignature),
    lookalike: (sealed) => ({ text: "Reading the books.", thought: true, thoughtSignature: sealed }),
  },
  {
    name: "OpenRouter encrypted reasoning",
    model: () => OpenRouter.route.model({ id: "qwen/qwen3.5-9b" }),
    answer: (sealed) =>
      sseEvents(
        {
          id: "gen-1",
          choices: [
            {
              index: 0,
              delta: {
                role: "assistant",
                reasoning_details: [{ type: "reasoning.encrypted", data: sealed, id: "rd_1", format: "unknown", index: 0 }],
              },
            },
          ],
        },
        { id: "gen-1", choices: [{ index: 0, delta: { content: "Done." } }] },
        { id: "gen-1", choices: [{ index: 0, delta: {}, finish_reason: "stop" }] },
      ),
    placed: (body) =>
      (body.messages ?? [])
        .filter((message: Body) => message.role === "assistant")
        .flatMap((message: Body) => message.reasoning_details ?? [])
        .filter((detail: Body) => detail.type === "reasoning.encrypted")
        .map((detail: Body) => detail.data),
    lookalike: (sealed) => ({ type: "reasoning.encrypted", data: sealed, id: "rd_1", format: "unknown", index: 0 }),
  },
  {
    name: "OpenRouter reasoning signature",
    model: () => OpenRouter.route.model({ id: "qwen/qwen3.5-27b" }),
    answer: (sealed) =>
      sseEvents(
        {
          id: "gen-1",
          choices: [
            {
              index: 0,
              delta: {
                role: "assistant",
                reasoning_details: [
                  { type: "reasoning.text", text: "Reading the books.", signature: sealed, format: "unknown", index: 0 },
                ],
              },
            },
          ],
        },
        { id: "gen-1", choices: [{ index: 0, delta: { content: "Done." } }] },
        { id: "gen-1", choices: [{ index: 0, delta: {}, finish_reason: "stop" }] },
      ),
    placed: (body) =>
      (body.messages ?? [])
        .filter((message: Body) => message.role === "assistant")
        .flatMap((message: Body) => message.reasoning_details ?? [])
        .filter((detail: Body) => detail.type === "reasoning.text")
        .map((detail: Body) => detail.signature),
    lookalike: (sealed) => ({ type: "reasoning.text", text: "Reading the books.", signature: sealed, index: 0 }),
  },
]

// A stand-in provider: it answers each request with the next text and keeps each body it received.
const standIn = (answers: ReadonlyArray<string>) => {
  const bodies: string[] = []
  const urls: string[] = []
  const fetch_ = Object.assign(
    async (...args: Parameters<typeof fetch>) => {
      const request = new Request(...args)
      urls.push(request.url)
      bodies.push(await request.text())
      return new Response(answers[Math.min(bodies.length - 1, answers.length - 1)], {
        headers: { "content-type": "text/event-stream" },
      })
    },
    { preconnect: fetch.preconnect },
  )
  return { bodies, urls, fetch: fetch_ }
}

const requests = SessionModelRequest.Service.pipe(Effect.provide(SessionModelRequest.layer))

// One request of the conversation through the session's request step (the key check and its record included),
// to the stand-in provider. `raw` replaces the messages after the step, as text that the check alone must stop.
const send = (input: {
  readonly session: Session.Info
  readonly model: ReturnType<typeof resolve>
  readonly messages: ReadonlyArray<Message>
  readonly provider: ReturnType<typeof standIn>
  readonly raw?: ReadonlyArray<Message>
  /** Changes the messages that the step gave, as text that the check alone must stop. */
  readonly edit?: (messages: ReadonlyArray<Message>) => ReadonlyArray<Message>
  /** Sees the messages that the step gave. */
  readonly seen?: (messages: ReadonlyArray<Message>) => void
}) =>
  Effect.gen(function* () {
    const service = yield* requests
    const { request, options } = yield* service.primary({
      session: input.session,
      agent: Agent.ID.make("build"),
      model: input.model,
      system: [],
      messages: [...input.messages],
    })
    input.seen?.(request.messages)
    const messages = input.raw ?? input.edit?.(request.messages)
    return yield* LLMClient.generate(
      { ...request, ...(messages ? { messages: [...messages] } : {}), fetch: input.provider.fetch },
      options,
    ).pipe(Effect.provide(LLMClient.layer), Effect.provide(RequestExecutor.fetchLayer), Effect.result)
  })

// The first answer of a conversation, which brings a sealed text; then the replay of that answer.
const firstAnswer = (one: Case, sealed: string, session = newSession(), model = resolve(one.model())) =>
  Effect.gen(function* () {
    const provider = standIn([one.answer(sealed)])
    const outcome = yield* send({ session, model, messages: [Message.user("Show my open invoices.")], provider })
    expect(outcome._tag).toBe("Success")
    if (outcome._tag !== "Success") throw new Error("the first answer failed")
    // The stand-in's Responses stream opens no item for its text, so the answer has none; a stored answer has it.
    const message = outcome.success.message
    const assistant = message.content.some((part) => part.type === "text")
      ? message
      : Message.assistant([...message.content, Message.text("Done.")])
    return { session, model, assistant }
  })

const history = (assistant: Message) => [Message.user("Show my open invoices."), assistant, Message.user("And the paid ones?")]

// An answer as the store keeps it, whose sealed text this program received in another conversation only. To the
// request step it is the same as a stored answer after a restart: the record of the conversation holds nothing.
const storedAnswer = (one: Case, sealed: string, said = "Done.") =>
  Effect.gen(function* () {
    const { assistant } = yield* firstAnswer(one, sealed)
    return Message.assistant(assistant.content.map((part) => (part.type === "text" ? { ...part, text: said } : part)))
  })

// The request went out once, and none of the given texts is in it.
const expectSentWithout = (
  outcome: { _tag: string },
  provider: ReturnType<typeof standIn>,
  name: string,
  ...texts: ReadonlyArray<string>
) => {
  expect({ name, outcome: outcome._tag, sent: provider.bodies.length }).toEqual({ name, outcome: "Success", sent: 1 })
  for (const text of texts) expect({ name, held: provider.bodies[0]!.includes(text) }).toEqual({ name, held: false })
}

// Each of the given texts is in the request that went out.
const expectHolds = (provider: ReturnType<typeof standIn>, name: string, ...texts: ReadonlyArray<string>) => {
  for (const text of texts) expect({ name, text, held: provider.bodies[0]!.includes(text) }).toEqual({ name, text, held: true })
}

const BOOKS_CALL = { id: "call_books", name: "books_list_invoices" }
const booksAnswer = (value: string) => Message.tool(ToolResultPart.make({ ...BOOKS_CALL, result: { type: "text", value } }))

const expectWithheld = (outcome: { _tag: string; failure?: unknown }, provider: ReturnType<typeof standIn>) => {
  expect(provider.bodies).toHaveLength(0)
  expect(outcome._tag).toBe("Failure")
  const failure = (outcome as { failure: AIError }).failure
  expect(failure.reason._tag).toBe("InvalidRequest")
  expect(failure.message).toBe(WITHHELD)
  expect(toSessionError(failure)).toEqual({ type: "erpclaw.key-withheld", message: PAGE_TEXT })
}

describe("the key check and a provider's sealed reasoning", () => {
  it.effect("each fake key matches its own shape, and the list has no shape without one", () =>
    Effect.sync(() => {
      const keys = new Map(fakeKeys())
      expect([...keys.keys()].sort()).toEqual(ERPCLAW_KEY_SHAPES.map((shape) => shape.label).sort())
      for (const shape of ERPCLAW_KEY_SHAPES) {
        const value = keys.get(shape.label)!
        expect(new RegExp(shape.source, shape.flags + "u").test(value)).toBe(true)
        expect(erpclawKeyKind(sealedWith(value))).toBeDefined()
      }
    }),
  )

  for (const one of CASES) {
    it.effect(`${one.name}: a sealed text holding each shape goes back to its own provider unchanged`, () =>
      Effect.gen(function* () {
        for (const [, key] of fakeKeys()) {
          const sealed = sealedWith(key)
          const { session, model, assistant } = yield* firstAnswer(one, sealed)
          const provider = standIn([one.answer(sealedWith(alnum(8)))])
          const outcome = yield* send({ session, model, messages: history(assistant), provider })
          expect(outcome._tag).toBe("Success")
          expect(provider.bodies).toHaveLength(1)
          expect(one.placed(JSON.parse(provider.bodies[0]!))).toEqual([sealed])
        }
      }).pipe(Effect.provideService(SessionModelTransport.Service, transport)),
    )

    it.effect(`${one.name}: the same key in the summary, a typed text, a tool answer or a file is stopped`, () =>
      Effect.gen(function* () {
        const key = fakeKeys().find(([label]) => label === "huggingface_token")![1]
        const sealed = sealedWith(key)
        const { session, model, assistant } = yield* firstAnswer(one, sealed)
        const reasoning = assistant.content.find((part) => part.type === "reasoning")!
        const call = ToolCallPart.make({ id: "call_books", name: "books_list_invoices", input: {} })
        const answer = (value: string) =>
          Message.tool(ToolResultPart.make({ id: "call_books", name: "books_list_invoices", result: { type: "text", value } }))
        const places: Record<string, ReadonlyArray<Message>> = {
          "the readable summary": [
            Message.user("Show my open invoices."),
            Message.assistant([{ ...reasoning, text: `Reading the books. ${sealed}` }, Message.text("Done.")]),
            Message.user("And the paid ones?"),
          ],
          "a typed text": [...history(assistant).slice(0, 2), Message.user(`And the paid ones? ${sealed}`)],
          "a tool answer": [...history(assistant), Message.assistant([call]), answer(sealed)],
          "a tool answer under the same field name": [
            ...history(assistant),
            Message.assistant([call]),
            answer(JSON.stringify(one.lookalike(sealed))),
          ],
          "a typed text under the same field name": [
            ...history(assistant).slice(0, 2),
            Message.user(JSON.stringify(one.lookalike(sealed))),
          ],
          "a file": [
            ...history(assistant).slice(0, 2),
            Message.user([Message.text("And the paid ones?"), Message.text(`\n\nAttached file: notes.txt\n\n${sealed}`)]),
          ],
        }
        if (one.noSummary) delete places["the readable summary"]
        for (const [place, raw] of Object.entries(places)) {
          const provider = standIn([one.answer(sealedWith(alnum(8)))])
          const outcome = yield* send({ session, model, messages: history(assistant), provider, raw })
          expect({ place, sent: provider.bodies.length }).toEqual({ place, sent: 0 })
          expectWithheld(outcome, provider)
        }
        // The step before the transport also keeps the key out of the request it builds.
        for (const [place, messages] of Object.entries(places)) {
          if (place === "the readable summary") continue
          const provider = standIn([one.answer(sealedWith(alnum(8)))])
          yield* send({ session, model, messages, provider })
          for (const body of provider.bodies) {
            const parsed = JSON.parse(body)
            const elsewhere = JSON.stringify({ ...parsed, ...{ input: undefined, messages: undefined, contents: undefined } })
            expect({ place, elsewhere: elsewhere.includes(key) }).toEqual({ place, elsewhere: false })
            expect({ place, count: body.split(key).length - 1 }).toEqual({ place, count: one.placed(parsed).length })
          }
        }
      }).pipe(Effect.provideService(SessionModelTransport.Service, transport)),
    )
  }

  it.effect("a sealed text goes to no other provider, model, host or conversation, and is left out when it would", () =>
    Effect.gen(function* () {
      const key = fakeKeys().find(([label]) => label === "openai_key")![1]
      const sealed = sealedWith(key)
      const openai = CASES[0]!
      const { session, assistant } = yield* firstAnswer(openai, sealed)
      const reasoning = assistant.content.find((part) => part.type === "reasoning")!
      const native = reasoning.providerMetadata?.openai
      expect(native?.reasoningEncryptedContent).toBe(sealed)
      // The same text under the other provider's own name, so that its adapter writes it at the same place.
      const asXai = Message.assistant([{ ...reasoning, providerMetadata: { xai: native! } }, Message.text("Done.")])
      const targets = [
        { name: "another provider", session, model: resolve(XAI.routes[0].model({ id: "grok-4.3" })), assistant: asXai },
        { name: "another model", session, model: resolve(OpenAIResponses.route.model({ id: "gpt-5.5" })), assistant },
        {
          name: "another host",
          session,
          model: resolve(
            OpenAIResponses.route.with({ endpoint: { baseURL: "https://proxy.example.test/v1" } }).model({ id: "gpt-5.4-mini" }),
          ),
          assistant,
        },
        { name: "another conversation", session: newSession(), model: resolve(openai.model()), assistant },
      ]
      for (const target of targets) {
        const provider = standIn([openai.answer(sealedWith(alnum(8)))])
        const outcome = yield* send({ ...target, messages: history(target.assistant), provider })
        expectSentWithout(outcome, provider, target.name, key)
        expectHolds(provider, target.name, "Show my open invoices.", "Done.", "And the paid ones?")
      }
      // The conversation itself still goes on.
      const provider = standIn([openai.answer(sealedWith(alnum(8)))])
      const outcome = yield* send({ session, model: resolve(openai.model()), messages: history(assistant), provider })
      expect(outcome._tag).toBe("Success")
      expect(openai.placed(JSON.parse(provider.bodies[0]!))).toEqual([sealed])
    }).pipe(Effect.provideService(SessionModelTransport.Service, transport)),
  )

  it.effect("a sealed text that was changed, or that never came from the provider, is left out", () =>
    Effect.gen(function* () {
      const key = fakeKeys().find(([label]) => label === "huggingface_token")![1]
      for (const one of CASES) {
        const sealed = sealedWith(key)
        const { session, model, assistant } = yield* firstAnswer(one, sealed)
        const swap = (from: string, to: string) =>
          Message.assistant(
            assistant.content.map((part) =>
              part.type === "reasoning"
                ? { ...part, providerMetadata: JSON.parse(JSON.stringify(part.providerMetadata).replaceAll(from, to)) }
                : part,
            ),
          )
        const changed = [
          { name: "one letter changed", text: sealed.slice(0, 7) + (sealed[7] === "x" ? "y" : "x") + sealed.slice(8) },
          { name: "one letter added", text: sealed + "x" },
          { name: "a sealed text this program never received", text: sealedWith(key.slice(0, -1) + "Q") },
        ]
        for (const change of changed) {
          const provider = standIn([one.answer(sealedWith(alnum(8)))])
          const outcome = yield* send({ session, model, messages: history(swap(sealed, change.text)), provider })
          const name = `${one.name}, ${change.name}`
          expectSentWithout(outcome, provider, name, change.text, key.slice(0, -1))
          expectHolds(provider, name, "Show my open invoices.", "Done.", "And the paid ones?")
        }
      }
    }).pipe(Effect.provideService(SessionModelTransport.Service, transport)),
  )

  // A key that a person, a tool or a file puts into the conversation, at each place, into messages that the request
  // step already gave: only the check of the body can stop these.
  const placesOf = (key: string): Record<string, (messages: ReadonlyArray<Message>) => ReadonlyArray<Message>> => ({
    "a typed text": (messages) => [...messages.slice(0, -1), Message.user(`And the paid ones? ${key}`)],
    "a tool answer": (messages) => [
      ...messages,
      Message.assistant([ToolCallPart.make({ ...BOOKS_CALL, input: {} })]),
      booksAnswer(`Two invoices are open. ${key}`),
    ],
    "a tool answer under the name of a sealed field": (messages) => [
      ...messages,
      Message.assistant([ToolCallPart.make({ ...BOOKS_CALL, input: {} })]),
      booksAnswer(JSON.stringify({ signature: key, encrypted_content: key, thoughtSignature: key })),
    ],
    "a file": (messages) => [
      ...messages.slice(0, -1),
      Message.user([Message.text("And the paid ones?"), Message.text(`\n\nAttached file: notes.txt\n\n${key}`)]),
    ],
    "the readable summary": (messages) =>
      messages.map((message) =>
        message.role === "assistant"
          ? Message.make({
              ...message,
              content: [{ type: "reasoning", text: `Reading the books. ${key}` }, ...message.content.filter((part) => part.type !== "reasoning")],
            })
          : message,
      ),
  })

  for (const one of CASES) {
    it.effect(`${one.name}: after a restart, a stored sealed text with a key's shape is left out and the rest goes`, () =>
      Effect.gen(function* () {
        const key = fakeKeys().find(([label]) => label === "huggingface_token")![1]
        const stored = yield* storedAnswer(one, sealedWith(key))
        const messages = [
          ...history(stored),
          Message.assistant([ToolCallPart.make({ ...BOOKS_CALL, input: {} })]),
          booksAnswer("Two invoices are open."),
        ]
        const provider = standIn([one.answer(sealedWith(alnum(8)))])
        const outcome = yield* send({ session: newSession(), model: resolve(one.model()), messages, provider })
        expectSentWithout(outcome, provider, one.name, key)
        expectHolds(
          provider,
          one.name,
          "Show my open invoices.",
          "Done.",
          "And the paid ones?",
          BOOKS_CALL.name,
          "Two invoices are open.",
        )
      }).pipe(Effect.provideService(SessionModelTransport.Service, transport)),
    )

    it.effect(`${one.name}: after a restart and after the provider's data was left out, a key elsewhere is still stopped`, () =>
      Effect.gen(function* () {
        const sealedKey = fakeKeys().find(([label]) => label === "huggingface_token")![1]
        const sealed = sealedWith(sealedKey)
        const stored = yield* storedAnswer(one, sealed)
        const session = newSession()
        const model = resolve(one.model())
        // The conversation itself goes, without the provider's own data of the stored answer.
        let given: ReadonlyArray<Message> = []
        const provider = standIn([one.answer(sealedWith(alnum(8)))])
        const outcome = yield* send({ session, model, messages: history(stored), provider, seen: (messages) => (given = messages) })
        expectSentWithout(outcome, provider, one.name, sealedKey)
        const parts = given.flatMap((message) => (message.role === "assistant" ? message.content : []))
        expect(parts.length).toBeGreaterThan(0)
        expect(parts.filter((part) => "providerMetadata" in part && part.providerMetadata !== undefined)).toEqual([])

        for (const [label, key] of [...fakeKeys(), ["the sealed text itself", sealed] as const]) {
          // After the step took the data away: each place is stopped by the check of the body.
          for (const [place, edit] of Object.entries(placesOf(key))) {
            const name = `${one.name}, ${label}, ${place}`
            const stopped = standIn([one.answer(sealedWith(alnum(8)))])
            const outcome = yield* send({ session, model, messages: history(stored), provider: stopped, edit })
            expect({ name, held: stopped.bodies.some((body) => body.includes(key)) }).toEqual({ name, held: false })
            // A part with no provider data may be dropped by the adapter (unsigned reasoning); every other place is
            // in the body, so the whole request is stopped.
            if (place !== "the readable summary") {
              expect({ name, sent: stopped.bodies.length }).toEqual({ name, sent: 0 })
              expectWithheld(outcome, stopped)
            }
          }
          // Through the step itself, from the stored conversation with the key in it: the key leaves in no body.
          for (const [place, edit] of Object.entries(placesOf(key))) {
            const name = `${one.name}, ${label}, ${place}, through the step`
            const through = standIn([one.answer(sealedWith(alnum(8)))])
            yield* send({ session, model, messages: edit(history(stored)), provider: through })
            expect({ name, held: through.bodies.some((body) => body.includes(key)) }).toEqual({ name, held: false })
          }
        }
      }).pipe(Effect.provideService(SessionModelTransport.Service, transport)),
    )

    it.effect(`${one.name}: of two sealed answers, the one this program received goes back unchanged`, () =>
      Effect.gen(function* () {
        const key = fakeKeys().find(([label]) => label === "anthropic_key")![1]
        const known = sealedWith(alnum(8))
        const { session, model, assistant } = yield* firstAnswer(one, known)
        const unknown = yield* storedAnswer(one, sealedWith(key), "First answer.")
        const messages = [
          Message.user("Show my open invoices."),
          unknown,
          Message.user("And the paid ones?"),
          assistant,
          Message.user("And the due ones?"),
        ]
        const provider = standIn([one.answer(sealedWith(alnum(8)))])
        const outcome = yield* send({ session, model, messages, provider })
        expectSentWithout(outcome, provider, one.name, key)
        expectHolds(provider, one.name, "First answer.", "Done.", "And the due ones?")
        expect(one.placed(JSON.parse(provider.bodies[0]!)).filter(Boolean)).toEqual([known])
      }).pipe(Effect.provideService(SessionModelTransport.Service, transport)),
    )

    it.effect(`${one.name}: a running tool call loses the provider's data with its reasoning, and keeps its result`, () =>
      Effect.gen(function* () {
        const key = fakeKeys().find(([label]) => label === "github_token")![1]
        const stored = yield* storedAnswer(one, sealedWith(key))
        const metadataKey = Object.keys(stored.content.find((part) => part.type === "reasoning")!.providerMetadata!)[0]!
        const running = Message.assistant([
          ...stored.content.filter((part) => part.type === "reasoning"),
          ToolCallPart.make({ ...BOOKS_CALL, input: {}, providerMetadata: { [metadataKey]: { itemId: "fc_1" } } }),
        ])
        // The answer's tool call waits for this result: the request carries it.
        const messages = [Message.user("Show my open invoices."), running, booksAnswer("Two invoices are open.")]
        let given: ReadonlyArray<Message> = []
        const provider = standIn([one.answer(sealedWith(alnum(8)))])
        const outcome = yield* send({
          session: newSession(),
          model: resolve(one.model()),
          messages,
          provider,
          seen: (messages) => (given = messages),
        })
        expectSentWithout(outcome, provider, one.name, key, "fc_1")
        expectHolds(provider, one.name, BOOKS_CALL.name, "Two invoices are open.")
        const answer = given.find((message) => message.role === "assistant")!
        expect(answer.content.filter((part) => "providerMetadata" in part && part.providerMetadata !== undefined)).toEqual([])
        expect(answer.content.filter((part) => part.type === "tool-call").map((part) => part.id)).toEqual([BOOKS_CALL.id])
        const results = given.flatMap((message) => (message.role === "tool" ? message.content : []))
        expect(results.map((part) => part.id)).toEqual([BOOKS_CALL.id])
      }).pipe(Effect.provideService(SessionModelTransport.Service, transport)),
    )
  }

  for (const one of CASES.filter((item) => item.name.startsWith("Anthropic"))) {
    it.effect(`${one.name}: after one answer lost its data, the later answers that are not on the record lose it too`, () =>
      Effect.gen(function* () {
        const key = fakeKeys().find(([label]) => label === "stripe_secret_key")![1]
        const said = ["First answer.", "Second answer.", "Third answer."]
        const texts = [sealedWith(key), sealedWith(alnum(8)), sealedWith(alnum(8))]
        const stored: Message[] = []
        for (const [index, text] of texts.entries()) stored.push(yield* storedAnswer(one, text, said[index]))
        const turns = stored.flatMap((answer, index) => [Message.user(`Question ${index + 1}.`), answer])
        const session = newSession()
        const model = resolve(one.model())
        const newest = sealedWith(alnum(8))
        const first = standIn([one.answer(newest)])
        const outcome = yield* send({ session, model, messages: [...turns, Message.user("Question 4.")], provider: first })
        expectSentWithout(outcome, first, one.name, ...texts)
        expectHolds(first, one.name, ...said, "Question 4.")
        expect(one.placed(JSON.parse(first.bodies[0]!)).filter(Boolean)).toEqual([])

        // The answer to that request was made after the data was left out, so it stays as it is in the next request.
        if (outcome._tag !== "Success") throw new Error("the request failed")
        const next = standIn([one.answer(sealedWith(alnum(8)))])
        const messages = [...turns, Message.user("Question 4."), outcome.success.message, Message.user("Question 5.")]
        const again = yield* send({ session, model, messages, provider: next })
        expectSentWithout(again, next, one.name, ...texts)
        expectHolds(next, one.name, ...said, "Question 5.")
        expect(one.placed(JSON.parse(next.bodies[0]!)).filter(Boolean)).toEqual([newest])
      }).pipe(Effect.provideService(SessionModelTransport.Service, transport)),
    )
  }

  it.effect("for OpenAI, of three stored answers only the one with a key's shape loses its data", () =>
    Effect.gen(function* () {
      const openai = CASES[0]!
      const key = fakeKeys().find(([label]) => label === "stripe_secret_key")![1]
      const later = [sealedWith(alnum(8)), sealedWith(alnum(8))]
      // After a restart: the record knows none of the three.
      const stored = [
        yield* storedAnswer(openai, sealedWith(key), "First answer."),
        yield* storedAnswer(openai, later[0]!, "Second answer."),
        yield* storedAnswer(openai, later[1]!, "Third answer."),
      ]
      const turns = stored.flatMap((answer, index) => [Message.user(`Question ${index + 1}.`), answer])
      const provider = standIn([openai.answer(sealedWith(alnum(8)))])
      const outcome = yield* send({
        session: newSession(),
        model: resolve(openai.model()),
        messages: [...turns, Message.user("Question 4.")],
        provider,
      })
      expectSentWithout(outcome, provider, openai.name, key)
      expectHolds(provider, openai.name, "First answer.", "Second answer.", "Third answer.", "Question 4.")
      expect(openai.placed(JSON.parse(provider.bodies[0]!))).toEqual(later)
    }).pipe(Effect.provideService(SessionModelTransport.Service, transport)),
  )

  it.effect("Gemini: a signature with a key's shape on a tool call and on an answer is left out, and the rest goes", () =>
    Effect.gen(function* () {
      const gemini = CASES.find((item) => item.name.startsWith("Gemini"))!
      const onCall = fakeKeys().find(([label]) => label === "google_api_key")![1]
      const onAnswer = fakeKeys().find(([label]) => label === "openai_key")![1]
      const messages = [
        Message.user("Show my open invoices."),
        Message.assistant([
          ToolCallPart.make({ ...BOOKS_CALL, input: {}, providerMetadata: { google: { thoughtSignature: sealedWith(onCall) } } }),
        ]),
        booksAnswer("Two invoices are open."),
        Message.assistant([{ type: "text", text: "Two are open.", providerMetadata: { google: { thoughtSignature: sealedWith(onAnswer) } } }]),
        Message.user("And the paid ones?"),
      ]
      const provider = standIn([gemini.answer(sealedWith(alnum(8)))])
      const outcome = yield* send({ session: newSession(), model: resolve(gemini.model()), messages, provider })
      expectSentWithout(outcome, provider, gemini.name, onCall, onAnswer)
      expectHolds(provider, gemini.name, BOOKS_CALL.name, "Two invoices are open.", "Two are open.", "And the paid ones?")
    }).pipe(Effect.provideService(SessionModelTransport.Service, transport)),
  )

  it.effect("only our own check's refusal gets the page's two sentences", () =>
    Effect.sync(() => {
      // A provider's own refusal with the same words stays a provider error, with the page's plain sentence.
      const provider = new AIError({ reason: new InvalidRequestError({ message: WITHHELD }) })
      expect(toSessionError(provider).type).toBe("provider.invalid-request")
    }),
  )
})

// The OpenAI and xAI routes send over the session's WebSocket by default (the durable runner asks for it), and the
// stream client builds a new error when a stream fails. The same rules hold there, and the page still knows our refusal.
describe("the key check over the session's WebSocket", () => {
  // A stand-in provider on the WebSocket: each frame it receives gets the events of the next answer.
  const socketProvider = (answers: ReadonlyArray<ReadonlyArray<unknown>>) => {
    const sent: string[] = []
    const urls: string[] = []
    const connector: WebSocketConnector = {
      open: (input) =>
        Effect.gen(function* () {
          urls.push(input.url)
          const messages = yield* Queue.unbounded<string | Uint8Array, AIError>()
          return {
            sendText: (message: string) =>
              Effect.sync(() => {
                sent.push(message)
                const answer = answers[Math.min(sent.length - 1, answers.length - 1)]!
                for (const event of answer) Queue.offerUnsafe(messages, JSON.stringify(event))
              }),
            messages: Stream.fromQueue(messages),
            close: Queue.shutdown(messages).pipe(Effect.asVoid),
          }
        }),
    }
    return { sent, urls, connector }
  }
  const socketAnswer = (sealed: string, id = `resp_${alnum(8)}`) => [
    { type: "response.created", response: { id } },
    { type: "response.output_item.added", output_index: 0, item: { type: "reasoning", id: "rs_1", encrypted_content: null } },
    { type: "response.reasoning_summary_part.added", item_id: "rs_1", summary_index: 0 },
    { type: "response.reasoning_summary_text.delta", item_id: "rs_1", summary_index: 0, delta: "Reading the books." },
    { type: "response.reasoning_summary_part.done", item_id: "rs_1", summary_index: 0 },
    { type: "response.output_item.done", output_index: 0, item: { type: "reasoning", id: "rs_1", encrypted_content: sealed } },
    { type: "response.output_text.delta", item_id: "msg_1", delta: "Done." },
    { type: "response.completed", response: { id } },
  ]
  const overSocket = (model: ReturnType<typeof resolve>) => ({ ...model, transport: "websocket" as const })

  // One request as the runner sends it: the session's request step asks for the WebSocket, the stream client runs it.
  // Each request opens its own connection, so the frame holds the whole conversation.
  const sendOverSocket = (input: {
    readonly session: Session.Info
    readonly model: ReturnType<typeof resolve>
    readonly messages: ReadonlyArray<Message>
    readonly provider: ReturnType<typeof socketProvider>
  }) =>
    Effect.gen(function* () {
      const service = yield* requests
      const { request, options } = yield* service.primary({
        session: input.session,
        agent: Agent.ID.make("build"),
        model: input.model,
        system: [],
        messages: [...input.messages],
        webSocket: "session",
      })
      expect(options.webSocket).toBeDefined()
      return yield* LLMClient.stream(request, options).pipe(
        Stream.runCollect,
        Effect.provide(LLMClient.layer),
        Effect.provide(RequestExecutor.fetchLayer),
        Effect.result,
      )
    }).pipe(Effect.provide(SessionModelTransport.makeLayer(input.provider.connector)), Effect.scoped)

  const assistantOf = (events: Iterable<{ type: string }>, sealed: string) => {
    const received = Array.from(events as Iterable<{ type: string; providerMetadata?: Record<string, Record<string, unknown>> }>)
      .filter((event) => event.type.startsWith("reasoning-"))
      .map((event) => event.providerMetadata?.openai?.reasoningEncryptedContent)
    expect(received).toContain(sealed)
    return Message.assistant([
      {
        type: "reasoning",
        text: "Reading the books.",
        providerMetadata: { openai: { itemId: "rs_1", reasoningEncryptedContent: sealed } },
      },
      Message.text("Done."),
    ])
  }

  const expectPageWords = (outcome: { _tag: string; failure?: unknown }) => {
    expect(outcome._tag).toBe("Failure")
    const failure = (outcome as { failure: AIError }).failure
    expect(failure.message).toBe(WITHHELD)
    expect(toSessionError(failure)).toEqual({ type: "erpclaw.key-withheld", message: PAGE_TEXT })
  }

  it.effect("a typed key is withheld and the page names our check, over the WebSocket and over HTTP", () =>
    Effect.gen(function* () {
      const key = fakeKeys().find(([label]) => label === "stripe_secret_key")![1]
      const messages = [Message.user(`Pay with ${key}`)]
      const model = resolve(OpenAIResponses.route.model({ id: "gpt-5.4-mini" }))
      const socket = socketProvider([socketAnswer(sealedWith(alnum(8)))])
      // The step before the transport already took the typed key out; put it back, as text only the check can stop.
      const raw = yield* Effect.gen(function* () {
        const service = yield* requests
        const { request, options } = yield* service.primary({
          session: newSession(),
          agent: Agent.ID.make("build"),
          model: overSocket(model),
          system: [],
          messages,
          webSocket: "session",
        })
        expect(options.webSocket).toBeDefined()
        return yield* LLMClient.stream({ ...request, messages }, options).pipe(
          Stream.runCollect,
          Effect.provide(LLMClient.layer),
          Effect.provide(RequestExecutor.fetchLayer),
          Effect.result,
        )
      }).pipe(Effect.provide(SessionModelTransport.makeLayer(socket.connector)), Effect.scoped)
      expect(socket.sent).toHaveLength(0)
      expectPageWords(raw)

      const http = standIn([responsesAnswer(sealedWith(alnum(8)))])
      const overHttp = yield* Effect.gen(function* () {
        const service = yield* requests
        const { request, options } = yield* service.primary({
          session: newSession(),
          agent: Agent.ID.make("build"),
          model,
          system: [],
          messages,
        })
        return yield* LLMClient.stream({ ...request, messages, fetch: http.fetch }, options).pipe(
          Stream.runCollect,
          Effect.provide(LLMClient.layer),
          Effect.provide(RequestExecutor.fetchLayer),
          Effect.result,
        )
      }).pipe(Effect.provideService(SessionModelTransport.Service, transport))
      expect(http.bodies).toHaveLength(0)
      expectPageWords(overHttp)
    }),
  )

  it.effect("a sealed text that came over the WebSocket goes back over it; elsewhere, or to another host, it is left out", () =>
    Effect.gen(function* () {
      const key = fakeKeys().find(([label]) => label === "huggingface_token")![1]
      const sealed = sealedWith(key)
      const session = newSession()
      const model = overSocket(resolve(OpenAIResponses.route.model({ id: "gpt-5.4-mini" })))
      // The first answer brings the sealed text through the stream; the session's request step records it there.
      const first = socketProvider([socketAnswer(sealed)])
      const one = yield* sendOverSocket({ session, model, messages: [Message.user("Show my open invoices.")], provider: first })
      expect(one._tag).toBe("Success")
      expect(first.sent).toHaveLength(1)
      expect(first.urls[0]).toContain("api.openai.com")
      const assistant = assistantOf(one._tag === "Success" ? one.success : [], sealed)

      const back = socketProvider([socketAnswer(sealedWith(alnum(8)))])
      const two = yield* sendOverSocket({ session, model, messages: history(assistant), provider: back })
      expect(two._tag).toBe("Success")
      expect(back.sent).toHaveLength(1)
      expect(responsesPlaced(JSON.parse(back.sent[0]!))).toEqual([sealed])

      // A sealed text that never came through the stream is left out, and the rest goes.
      const never = sealedWith(key.slice(0, -1) + "Q")
      const forged = socketProvider([socketAnswer(sealedWith(alnum(8)))])
      const notReceived = yield* sendOverSocket({
        session,
        model,
        messages: history(
          Message.assistant([
            { type: "reasoning", text: "", providerMetadata: { openai: { itemId: "rs_1", reasoningEncryptedContent: never } } },
            Message.text("Done."),
          ]),
        ),
        provider: forged,
      })
      expect(notReceived._tag).toBe("Success")
      expect(forged.sent).toHaveLength(1)
      expect(forged.sent[0]!.includes(key.slice(0, -1))).toBe(false)
      expect(forged.sent[0]).toContain("Done.")

      // The same text to another host is left out, and the rest goes.
      const proxy = socketProvider([socketAnswer(sealedWith(alnum(8)))])
      const elsewhere = yield* sendOverSocket({
        session,
        model: overSocket(
          resolve(
            OpenAIResponses.route.with({ endpoint: { baseURL: "https://proxy.example.test/v1" } }).model({ id: "gpt-5.4-mini" }),
          ),
        ),
        messages: history(assistant),
        provider: proxy,
      })
      expect(elsewhere._tag).toBe("Success")
      expect(proxy.sent).toHaveLength(1)
      expect(proxy.sent[0]!.includes(key)).toBe(false)
      expect(proxy.sent[0]).toContain("Done.")
    }),
  )
})
