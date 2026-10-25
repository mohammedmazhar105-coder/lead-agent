/**
 * Local declarations for the OpenCode V2 plugin API.
 *
 * The vendored ECC plugin targets OpenCode V2 (`opencode v2.1.3`). The V2 SDK
 * is published as `@opencode/plugin`, which is not installed in this
 * repository, and adding a dependency requires explicit sign-off. These
 * declarations mirror the subset of the V2 API that the plugin and its tools
 * use, so the migration stays type-checked without pulling in a package.
 *
 * Source of truth (verified against the published tarballs):
 * - `@opencode/plugin@2.1.3` -> `dist/promise/{plugin,tool,shell,permission,session,event}.d.ts`
 * - `@opencode/schema@2.1.3` -> `dist/tool.d.ts`
 * - `@opencode/client@2.1.3` -> `dist/promise/generated/types.d.ts`
 *
 * V1 -> V2 migration notes that matter here:
 * - A plugin module default-exports a *definition object* `{ id, setup }`
 *   instead of a bare async function.
 * - Hooks moved from top-level plugin events to domains
 *   (`ctx.tool.hook`, `ctx.shell.hook`, `ctx.session.hook`,
 *   `ctx.permission.hook`).
 * - Tools are registered through `ctx.tool.transform` with a JSON Schema
 *   `input` and an `execute` that returns `{ content }`.
 */

export interface JsonSchema {
  type?: string
  properties?: Record<string, JsonSchema>
  required?: string[]
  additionalProperties?: boolean
  items?: JsonSchema
  enum?: readonly unknown[]
  description?: string
  default?: unknown
  [key: string]: unknown
}

export interface ToolContext {
  readonly sessionID: string
  readonly agent: string
  readonly messageID: string
  readonly id: string
  readonly progress: (update: Record<string, unknown>) => Promise<void>
  readonly signal: AbortSignal
}

export interface ToolResult {
  content?: string
  metadata?: Record<string, unknown>
}

export interface ToolOptions {
  namespace?: string
  permission?: string
  codemode?: boolean
  pinned?: boolean
}

/** A tool as registered with `editor.add(...)`. */
export interface ToolDefinition<Input = unknown> {
  readonly name: string
  readonly description: string
  readonly input: JsonSchema
  readonly options?: ToolOptions
  execute: (input: Input, context: ToolContext) => Promise<ToolResult> | ToolResult
}

export interface ToolEditor {
  namespace(namespace: { name: string; description: string }): void
  add<Input>(tool: ToolDefinition<Input>): void
  update<Input>(id: string, update: (tool: ToolDefinition<Input>) => void): void
  remove(id: string): void
}

export interface Registration {
  dispose(): Promise<void>
}

export interface ToolExecuteBefore {
  readonly tool: string
  readonly sessionID?: string
  readonly agent?: string
  readonly messageID?: string
  readonly id?: string
  input?: unknown
}

export interface ToolExecuteCompleted {
  readonly tool: string
  readonly status: "completed"
  readonly id?: string
  input?: unknown
  result?: ToolResult
}

export interface ToolExecuteFailed {
  readonly tool: string
  readonly status: "error"
  readonly id?: string
  input?: unknown
  error?: { message?: string }
}

export type ToolExecuteAfter = ToolExecuteCompleted | ToolExecuteFailed

export interface ToolDomain {
  transform(callback: (editor: ToolEditor) => void | Promise<void>): Promise<Registration>
  hook(
    name: "execute.before",
    callback: (event: ToolExecuteBefore) => void | Promise<void>,
  ): Promise<Registration>
  hook(
    name: "execute.after",
    callback: (event: ToolExecuteAfter) => void | Promise<void>,
  ): Promise<Registration>
}

export interface ShellCreateBefore {
  command: string
  cwd: string
  timeout: number
  shell: string
  env: Record<string, string | undefined>
}

export interface ShellDomain {
  hook(
    name: "create.before",
    callback: (event: ShellCreateBefore) => void | Promise<void>,
  ): Promise<Registration>
}

export type PermissionEffect = "allow" | "deny" | "ask"

export interface PermissionEvaluation {
  readonly sessionID: string
  readonly agent?: string
  readonly action: string
  readonly resources: readonly string[]
  readonly metadata?: Record<string, unknown>
  readonly source?: { type: "tool"; messageID: string; id: string }
  effect: PermissionEffect
  message?: string
}

export interface PermissionDomain {
  hook(
    name: "evaluate",
    callback: (event: PermissionEvaluation) => void | Promise<void>,
  ): Promise<Registration>
}

export interface SystemPart {
  type: string
  text?: string
  [key: string]: unknown
}

export interface SessionCompaction {
  readonly sessionID: string
  readonly agent?: string
  system: SystemPart[]
  messages?: unknown[]
  result?: { summary: string; [key: string]: unknown }
}

export interface SessionDomain {
  hook(
    name: "compaction",
    callback: (event: SessionCompaction) => void | Promise<void>,
  ): Promise<Registration>
}

/** A server event delivered through `ctx.event.subscribe`. */
export interface PluginEvent {
  id: string
  type: string
  data?: unknown
}

export interface EventDomain {
  subscribe(options: { signal: AbortSignal }): AsyncIterable<PluginEvent>
}

export interface PluginLocation {
  readonly directory: string
  readonly workspaceID?: string
  readonly project: {
    readonly id: string
    readonly directory: string
    readonly canonical: string
  }
}

export interface PluginContext {
  readonly app: { readonly name: string; readonly version: string; readonly channel: string }
  readonly location: PluginLocation
  readonly tool: ToolDomain
  readonly session: SessionDomain
  readonly shell: ShellDomain
  readonly permission: PermissionDomain
  readonly event: EventDomain
}

/** The V2 plugin definition: `{ id, setup }`. */
export interface PluginDefinition {
  id: string
  setup(context: PluginContext): Promise<void | (() => void)>
}
