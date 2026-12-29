// ERPClaw: the cost of each Claude model of our settings counts a cache write at the 1-hour price of the build's own
// model table, the price of the cache that our settings ask for.
//
// The pytest file test_cache_price.py copies this file into packages/core/test of a tree with all chat patches and
// runs it there, with the models of our settings in ERPCLAW_CLAUDE_MODELS. The expected figures come from the table
// itself (packages/core/src/models-dev/snapshot.txt), read here as plain JSON, not from the code that maps it.
import { expect, test } from "bun:test"
import { readFileSync } from "node:fs"
import { Effect } from "effect"
import { ModelsDev } from "@opencode/core/models-dev"

const MODELS = (process.env.ERPCLAW_CLAUDE_MODELS ?? "").split(",").filter(Boolean)

test("each Claude model of our settings costs a cache write at the 1-hour price of the table", async () => {
  expect(MODELS.length).toBeGreaterThan(0)
  const text = readFileSync(new URL("../src/models-dev/snapshot.txt", import.meta.url), "utf8")
  const table = JSON.parse(text)
  // The program's own reading of the same table, as the chat counts the cost from it.
  const providers = await Effect.runPromise(ModelsDev.decodeSnapshot(text))
  const anthropic = providers.find((provider) => provider.info.id === "anthropic")
  expect(anthropic).toBeDefined()
  for (const id of MODELS) {
    const write = table.anthropic.models[id].cost.text.input.cache.write
    // The table lists both prices, and they differ: otherwise this case would prove nothing.
    expect({ id, both: typeof write["5m"] === "number" && typeof write["1h"] === "number" }).toEqual({ id, both: true })
    expect(write["1h"]).not.toBe(write["5m"])
    const model = anthropic!.models.find((item) => item.id === id)
    expect({ id, write: Number(model?.cost[0]?.cache.write) }).toEqual({ id, write: write["1h"] })
  }
})

// Our settings ask the provider anthropic, and no other, for the 1-hour cache. A Claude model through OpenRouter uses
// the default cache, so its cache write keeps the first price that the table lists, as before; so does each model of
// any other provider. A model of the provider anthropic takes the 1-hour price.
test("a Claude model through OpenRouter keeps the first price of the table, and a model of the provider anthropic takes the 1-hour price", async () => {
  const text = readFileSync(new URL("../src/models-dev/snapshot.txt", import.meta.url), "utf8")
  const table = JSON.parse(text)
  const providers = await Effect.runPromise(ModelsDev.decodeSnapshot(text))
  const both = (write: unknown): write is Record<string, number> =>
    typeof write === "object" &&
    write !== null &&
    typeof (write as Record<string, unknown>)["5m"] === "number" &&
    typeof (write as Record<string, unknown>)["1h"] === "number" &&
    (write as Record<string, number>)["5m"] !== (write as Record<string, number>)["1h"]
  // Per group, the cache write price that the chat counts, and the price the table says it must be.
  const groups = { openrouterClaude: { got: [], want: [] }, anthropic: { got: [], want: [] }, other: { got: [], want: [] } } as Record<
    string,
    { got: { id: string; write: number }[]; want: { id: string; write: number }[] }
  >
  for (const provider of providers) {
    for (const model of provider.models) {
      const write = table[provider.info.id]?.models?.[model.id]?.cost?.text?.input?.cache?.write
      if (!both(write)) continue
      const id = `${provider.info.id}/${model.id}`
      const group =
        provider.info.id === "anthropic"
          ? groups.anthropic
          : provider.info.id === "openrouter" && model.id.startsWith("anthropic/")
            ? groups.openrouterClaude
            : groups.other
      group.got.push({ id, write: Number(model.cost[0]?.cache.write) })
      group.want.push({ id, write: provider.info.id === "anthropic" ? write["1h"] : Object.values(write)[0] })
    }
  }
  // Both sides were seen, or this case would prove nothing.
  expect(groups.openrouterClaude.want.length).toBeGreaterThan(0)
  expect(groups.anthropic.want.length).toBeGreaterThan(0)
  expect(groups.openrouterClaude.got).toEqual(groups.openrouterClaude.want)
  expect(groups.anthropic.got).toEqual(groups.anthropic.want)
  expect(groups.other.got).toEqual(groups.other.want)
})
