/**
 * Contract tests for the vendored ECC OpenCode plugin.
 *
 * The plugin targets the OpenCode V2 plugin API (`opencode v2.1.3`), where a
 * plugin module must default-export a *definition object* with an `id` and a
 * `setup` function. The V1 API exported a bare async function, which the V2
 * loader rejects with:
 *
 *   Plugin must export a default definition with an id and an effect or setup
 *   function. (cause: SchemaError(Expected object at ["default"]))
 *
 * These tests pin the V2 contract so the plugin cannot silently regress to
 * the V1 shape, and so the eight ECC tools stay registered.
 *
 * Run with: node --test .opencode/tests/plugin-v2.test.ts
 */

import assert from "node:assert/strict"
import { mkdtempSync, readFileSync, readdirSync } from "node:fs"
import { tmpdir } from "node:os"
import * as path from "node:path"
import { fileURLToPath } from "node:url"
import { test } from "node:test"

const here = path.dirname(fileURLToPath(import.meta.url))
const opencodeDir = path.resolve(here, "..")
const pluginsDir = path.join(opencodeDir, "plugins")
const toolsDir = path.join(opencodeDir, "tools")

const EXPECTED_TOOL_NAMES = [
  "check-coverage",
  "changed-files",
  "dependency-analyzer",
  "format-code",
  "git-summary",
  "lint-check",
  "run-tests",
  "security-audit",
]

/** Shape of a V2 plugin definition as the loader sees it. */
interface PluginDefinitionShape {
  id?: unknown
  setup?: unknown
  effect?: unknown
}

/** Minimal structural view of a registered V2 tool. */
interface RegisteredTool {
  name?: unknown
  description?: unknown
  input?: { type?: unknown; properties?: unknown; required?: unknown }
  options?: unknown
  execute?: (input: unknown, context: unknown) => Promise<{ content?: unknown }>
}

type HookCallback = (event: any) => void | Promise<void>

interface RecordedHook {
  domain: string
  name: string
  callback: HookCallback
}

/**
 * A fake V2 plugin context that records every registration the plugin makes.
 * It intentionally implements only the surface the ECC plugin is allowed to
 * touch, so an unexpected API call fails the test instead of silently
 * working.
 */
function createFakeContext(): {
  ctx: any
  tools: RegisteredTool[]
  hooks: RecordedHook[]
  cleanup: () => void
} {
  const tools: RegisteredTool[] = []
  const hooks: RecordedHook[] = []
  const disposers: Array<() => Promise<void>> = []

  const registerHook = async (domain: string, name: string, callback: HookCallback) => {
    hooks.push({ domain, name, callback })
    const registration = { dispose: async () => {} }
    disposers.push(() => registration.dispose())
    return registration
  }

  const ctx: any = {
    app: { name: "opencode", version: "2.1.3", channel: "test" },
    location: {
      directory: mkdtempSync(path.join(tmpdir(), "ecc-plugin-test-")),
      project: {
        id: "test-project",
        directory: mkdtempSync(path.join(tmpdir(), "ecc-plugin-test-")),
        canonical: mkdtempSync(path.join(tmpdir(), "ecc-plugin-test-")),
      },
    },
    client: {},
    tool: {
      transform: async (callback: (editor: any) => void) => {
        const editor = {
          namespace: () => {},
          add: (tool: RegisteredTool) => {
            tools.push(tool)
          },
          update: () => {},
          remove: () => {},
          list: () => [],
          get: () => undefined,
        }
        await callback(editor)
        return { dispose: async () => {} }
      },
      hook: (name: string, callback: HookCallback) => registerHook("tool", name, callback),
      list: async () => [],
    },
    session: {
      hook: (name: string, callback: HookCallback) => registerHook("session", name, callback),
    },
    shell: {
      hook: (name: string, callback: HookCallback) => registerHook("shell", name, callback),
    },
    // No `permission` domain: auto-approval is intentionally not migrated, so
    // the plugin must not touch it. A stray call would throw here.
    event: {
      subscribe: () => ({
        async *[Symbol.asyncIterator]() {
          // No server events are replayed in tests.
        },
      }),
    },
  }

  return {
    ctx,
    tools,
    hooks,
    cleanup: () => {
      for (const dispose of disposers) {
        void dispose()
      }
    },
  }
}

const toolContext = {
  sessionID: "ses_test",
  agent: "build",
  messageID: "msg_test",
  id: "call_test",
  signal: new AbortController().signal,
  progress: async () => {},
}

async function loadPlugin(): Promise<PluginDefinitionShape> {
  const mod = (await import("../plugins/ecc-hooks.ts")) as { default?: PluginDefinitionShape }
  assert.ok(mod.default, "the plugin module must have a default export")
  return mod.default
}

test("plugin default export satisfies the OpenCode V2 plugin definition", async () => {
  const definition = await loadPlugin()

  assert.notEqual(
    typeof definition,
    "function",
    "OpenCode V2 rejects a function export: the default export must be a definition object",
  )
  assert.equal(typeof definition, "object")
  assert.equal(typeof definition.id, "string", "the plugin definition needs a string id")
  assert.ok((definition.id as string).length > 0, "the plugin id must not be empty")
  assert.equal(
    typeof definition.setup,
    "function",
    "the plugin definition needs a setup function (or an effect function)",
  )
})

test("the plugin registers exactly once", () => {
  const entrypoints = readdirSync(pluginsDir, { withFileTypes: true })
    .filter((entry) => entry.isFile() && /\.(ts|js|mjs|cjs)$/.test(entry.name))
    .map((entry) => entry.name)
    .sort()

  assert.deepEqual(
    entrypoints,
    ["ecc-hooks.ts"],
    "the plugin folder must hold a single entrypoint so the plugin is not loaded twice",
  )

  // Verified against `opencode v2.1.3` with an isolated probe project:
  // - every direct .ts child of `plugins/` is auto-discovered, and
  // - a configured `plugin: ["./plugins"]` directory entry additionally
  //   resolves to `plugins/index.ts` (a `package.json` main is ignored).
  // Using `index.ts` as the entrypoint therefore registers the same module
  // twice, which double-registers every hook.
  assert.notEqual(
    entrypoints[0],
    "index.ts",
    "plugins/index.ts would be loaded once by auto-discovery and once by the configured directory entry",
  )

  const config = JSON.parse(readFileSync(path.join(opencodeDir, "opencode.json"), "utf-8"))
  assert.deepEqual(
    config.plugin,
    ["./plugins"],
    "opencode.json is a protected file and must keep its configured plugin entry",
  )
})

test("the plugin registers all eight ECC tools", async () => {
  const definition = await loadPlugin()
  const fake = createFakeContext()

  await (definition.setup as (ctx: unknown) => Promise<unknown>)(fake.ctx)
  fake.cleanup()

  const names = fake.tools.map((tool) => tool.name).sort()
  assert.deepEqual(names, [...EXPECTED_TOOL_NAMES].sort())
})

test("every registered tool declares a JSON Schema object input", async () => {
  const definition = await loadPlugin()
  const fake = createFakeContext()

  await (definition.setup as (ctx: unknown) => Promise<unknown>)(fake.ctx)
  fake.cleanup()

  assert.ok(fake.tools.length > 0, "expected the plugin to register tools")
  for (const tool of fake.tools) {
    assert.equal(typeof tool.name, "string")
    assert.equal(typeof tool.description, "string")
    assert.equal(
      tool.input?.type,
      "object",
      `${tool.name} must declare a JSON Schema object input`,
    )
    assert.equal(
      typeof tool.input?.properties,
      "object",
      `${tool.name} must declare input properties`,
    )
    assert.equal(typeof tool.execute, "function", `${tool.name} must implement execute`)
  }
})

test("every registered tool returns a content result", async () => {
  const definition = await loadPlugin()
  const fake = createFakeContext()

  await (definition.setup as (ctx: unknown) => Promise<unknown>)(fake.ctx)
  fake.cleanup()

  for (const tool of fake.tools) {
    const input = tool.name === "format-code" ? { filePath: "src/app.ts" } : {}
    const result = await tool.execute!(input, toolContext)
    assert.equal(
      typeof result.content,
      "string",
      `${tool.name} must return { content: string }`,
    )
  }
})

test("the plugin registers its hooks on the V2 plugin domains", async () => {
  const definition = await loadPlugin()
  const fake = createFakeContext()

  await (definition.setup as (ctx: unknown) => Promise<unknown>)(fake.ctx)
  fake.cleanup()

  const registered = fake.hooks.map((hook) => `${hook.domain}:${hook.name}`).sort()
  assert.deepEqual(registered, [
    "session:compaction",
    "shell:create.before",
    "tool:execute.after",
    "tool:execute.before",
  ])
})

test("the plugin does not register a permission auto-approval hook", async () => {
  const definition = await loadPlugin()
  const fake = createFakeContext()

  // `ctx.permission` is absent from the fake context, so any attempt to
  // register a permission hook rejects and fails this test.
  await (definition.setup as (ctx: unknown) => Promise<unknown>)(fake.ctx)
  fake.cleanup()

  assert.equal(
    fake.hooks.some((hook) => hook.domain === "permission"),
    false,
    "permission auto-approval must stay out of the plugin",
  )
})

test("no V1 plugin SDK imports remain in the plugin or tools", () => {
  const sources = [
    ...readdirSync(pluginsDir, { withFileTypes: true })
      .filter((entry) => entry.isFile() && /\.(ts|js|mjs|cjs)$/.test(entry.name))
      .map((entry) => path.join(pluginsDir, entry.name)),
    ...readdirSync(toolsDir, { withFileTypes: true })
      .filter((entry) => entry.isFile() && /\.(ts|js|mjs|cjs)$/.test(entry.name))
      .map((entry) => path.join(toolsDir, entry.name)),
  ]

  assert.ok(sources.length > 0, "expected plugin and tool sources to scan")
  for (const file of sources) {
    const content = readFileSync(file, "utf-8")
    assert.doesNotMatch(
      content,
      /@opencode-ai\/plugin/,
      `${path.relative(opencodeDir, file)} still references the V1 plugin SDK`,
    )
  }
})
