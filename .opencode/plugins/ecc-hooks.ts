/**
 * ECC Plugin Hooks for OpenCode (V2 plugin API)
 *
 * This plugin translates the ECC/Claude Code hook behaviour onto OpenCode's
 * plugin system.
 *
 * V1 -> V2 migration map (OpenCode V2, `opencode v2.1.3`):
 * - A plugin module now default-exports a *definition object* `{ id, setup }`
 *   instead of a bare async function.
 * - Hooks moved from top-level plugin events onto domains:
 *   - `tool.execute.before`  -> `ctx.tool.hook("execute.before", ...)`
 *   - `tool.execute.after`   -> `ctx.tool.hook("execute.after", ...)`
 *   - `shell.env`            -> `ctx.shell.hook("create.before", ...)`
 *   - `permission.ask` is intentionally NOT migrated. The V1 plugin never
 *     loaded, so the auto-approval it described was never active; re-adding it
 *     would silently loosen the permissions the user has today.
 *   - `experimental.session.compacting`
 *                             -> `ctx.session.hook("compaction", ...)`
 * - File/session events are now server events consumed through
 *   `ctx.event.subscribe({ signal })`:
 *   - `file.edited` / `file.watcher.updated` -> `filesystem.changed`
 *   - `session.created` / `session.idle` / `session.deleted` -> same names
 *   - `todo.updated` has no V2 equivalent and was dropped.
 * - Tools are registered through `ctx.tool.transform` with a JSON Schema
 *   `input` and an `execute` returning `{ content }`.
 *
 * V2 has no shell runner in the plugin context and no `client.app.log`, so
 * shell work uses `node:child_process` and logging uses `console`.
 */

import { exec, spawn } from "child_process"
import * as fs from "fs"
import * as path from "path"
import { fileURLToPath } from "url"

import type {
  PluginContext,
  PluginDefinition,
  PluginEvent,
  ShellCreateBefore,
  ToolExecuteAfter,
  ToolExecuteBefore,
} from "../lib/opencode-v2.ts"

import { createChangedFilesTool } from "../tools/changed-files.ts"
import { createCheckCoverageTool } from "../tools/check-coverage.ts"
import { createDependencyAnalyzerTool } from "../tools/dependency-analyzer.ts"
import { createFormatCodeTool } from "../tools/format-code.ts"
import { createGitSummaryTool } from "../tools/git-summary.ts"
import { createLintCheckTool } from "../tools/lint-check.ts"
import { createRunTestsTool } from "../tools/run-tests.ts"
import { createSecurityAuditTool } from "../tools/security-audit.ts"

type HookProfile = "minimal" | "standard" | "strict"
type LogLevel = "debug" | "info" | "warn" | "error"

const ECC_PLUGIN_ID = "ecc-hooks"
const FALLBACK_ECC_VERSION = "2.0.0"
const JS_FILE_PATTERN = /\.(ts|tsx|js|jsx)$/
const DOC_FILE_PATTERN = /\.(md|txt)$/i

interface ToolArgs {
  filePath?: string
  file_path?: string
  path?: string
  command?: string
  [key: string]: unknown
}

interface PendingChange {
  path: string
  type: "added" | "modified"
}

interface CommandResult {
  code: number
  stdout: string
  stderr: string
}

/**
 * Read the ECC version from the nearest package.json.
 *
 * The plugin runs from two layouts: vendored under `.opencode/plugins/` and
 * published as `dist/plugins/`. The V1 implementation always resolved the
 * repository root, which has no package.json, so the version silently fell
 * back to the default.
 */
function getECCVersion(): string {
  const dir = moduleDirectory()
  const candidates = [
    path.resolve(dir, "..", "package.json"),
    path.resolve(dir, "..", "..", "package.json"),
  ]

  for (const candidate of candidates) {
    try {
      const parsed = JSON.parse(fs.readFileSync(candidate, "utf-8")) as { version?: unknown }
      if (typeof parsed.version === "string" && parsed.version.trim()) {
        return parsed.version
      }
    } catch {
      // Try the next candidate.
    }
  }

  return FALLBACK_ECC_VERSION
}

function moduleDirectory(): string {
  try {
    return path.dirname(fileURLToPath(import.meta.url))
  } catch {
    return process.cwd()
  }
}

function log(level: LogLevel, message: string): void {
  if (level === "error") {
    console.error(message)
  } else if (level === "warn") {
    console.warn(message)
  } else {
    console.log(message)
  }
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

function asToolArgs(value: unknown): ToolArgs | undefined {
  if (typeof value === "string") return { command: value }
  if (value && typeof value === "object") return value as ToolArgs
  return undefined
}

function getFilePath(args: ToolArgs | undefined): string | null {
  if (!args) return null
  const candidate = args.filePath ?? args.file_path ?? args.path
  return typeof candidate === "string" && candidate.trim() ? candidate : null
}

/**
 * Extract the shell command from a tool input.
 *
 * The V1 implementation called `input.args?.toString()`, which stringified the
 * whole argument object to `"[object Object]"` and therefore never matched.
 */
function getCommand(args: ToolArgs | undefined): string {
  if (!args) return ""
  for (const key of ["command", "cmd", "script", "shell"]) {
    const value = args[key]
    if (typeof value === "string" && value.trim()) return value
  }
  return ""
}

function quoteForShell(value: string): string | null {
  if (value.includes('"')) return null
  return `"${value}"`
}

/** Run a command without ever rejecting; the caller inspects the result. */
function runCommand(
  command: string,
  cwd: string,
  timeoutMs = 120_000
): Promise<CommandResult> {
  return new Promise((resolve) => {
    try {
      exec(
        command,
        {
          cwd,
          timeout: timeoutMs,
          windowsHide: true,
          maxBuffer: 8 * 1024 * 1024,
        },
        (error, stdout, stderr) => {
          const rawCode = (error as { code?: unknown } | null)?.code
          const code = typeof rawCode === "number" ? rawCode : error ? 1 : 0
          resolve({ code, stdout: String(stdout ?? ""), stderr: String(stderr ?? "") })
        }
      )
    } catch (error) {
      resolve({ code: 1, stdout: "", stderr: errorMessage(error) })
    }
  })
}

/**
 * Count the lines that contain a `console.log` call.
 *
 * The V1 implementation shelled out to `grep -c "console\.log"`, which counts
 * matching *lines* but is not available on every platform. Reading the file
 * in-process keeps the same semantics everywhere.
 */
function countConsoleLogLines(filePath: string): number {
  try {
    const content = fs.readFileSync(filePath, "utf-8")
    let count = 0
    for (const line of content.split("\n")) {
      if (line.includes("console.log")) count++
    }
    return count
  } catch {
    return 0
  }
}

/**
 * Fire-and-forget desktop notification.
 *
 * The V1 implementation awaited a blocking PowerShell message box, which can
 * stall a session indefinitely. The notification is still delivered, but the
 * hook no longer waits for it.
 */
function notifyDesktop(): void {
  const commands: Array<{ command: string; args: string[] }> = []

  if (process.platform === "darwin") {
    commands.push({
      command: "osascript",
      args: ["-e", 'display notification "Task completed!" with title "OpenCode ECC"'],
    })
  } else if (process.platform === "win32") {
    commands.push({
      command: "powershell",
      args: [
        "-Command",
        "Add-Type -AssemblyName System.Windows.Forms; " +
          "[System.Windows.Forms.MessageBox]::Show('Task completed!', 'OpenCode ECC', 'OK', 'Information')",
      ],
    })
  } else if (process.platform === "linux") {
    commands.push({ command: "notify-send", args: ["OpenCode ECC", "Task completed!"] })
  }

  for (const { command, args } of commands) {
    try {
      const child = spawn(command, args, {
        detached: true,
        stdio: "ignore",
        windowsHide: true,
      })
      child.unref()
      const killer = setTimeout(() => {
        try {
          child.kill()
        } catch {
          // The notification already exited.
        }
      }, 10_000)
      killer.unref?.()
    } catch {
      // Notification not supported - continue silently.
    }
  }
}

function mapFilesystemEvent(event: string | undefined): "added" | "modified" | "deleted" {
  if (event === "add") return "added"
  if (event === "unlink") return "deleted"
  return "modified"
}

const ECCPlugin: PluginDefinition = {
  id: ECC_PLUGIN_ID,

  async setup(ctx: PluginContext): Promise<void | (() => void)> {
    const root = ctx.location?.directory || process.cwd()

    const resolvePath = (p: string): string => (path.isAbsolute(p) ? p : path.join(root, p))

    const hasProjectFile = (relativePath: string): boolean => {
      try {
        return fs.statSync(resolvePath(relativePath)).isFile()
      } catch {
        return false
      }
    }

    const normalizeProfile = (value: string | undefined): HookProfile => {
      if (value === "minimal" || value === "strict") return value
      return "standard"
    }

    const currentProfile = normalizeProfile(process.env.ECC_HOOK_PROFILE)
    const disabledHooks = new Set(
      (process.env.ECC_DISABLED_HOOKS || "")
        .split(",")
        .map((item) => item.trim())
        .filter(Boolean)
    )

    const profileOrder: Record<HookProfile, number> = {
      minimal: 0,
      standard: 1,
      strict: 2,
    }

    const profileAllowed = (required: HookProfile | HookProfile[]): boolean => {
      if (Array.isArray(required)) {
        return required.some((entry) => profileOrder[currentProfile] >= profileOrder[entry])
      }
      return profileOrder[currentProfile] >= profileOrder[required]
    }

    const hookEnabled = (
      hookId: string,
      requiredProfile: HookProfile | HookProfile[] = "standard"
    ): boolean => {
      if (disabledHooks.has(hookId)) return false
      return profileAllowed(requiredProfile)
    }

    const editedFiles = new Set<string>()
    const pendingToolChanges = new Map<string, PendingChange>()
    let writeCounter = 0

    // Loaded lazily (instead of via a top-level import) so that a missing or
    // partially-installed `~/.opencode/lib` directory only disables
    // changed-files tracking, rather than throwing during module evaluation.
    let changedFilesStore: typeof import("../lib/changed-files-store.ts") | undefined
    try {
      const store = await import("../lib/changed-files-store.ts")
      store.initStore(root)
      changedFilesStore = store
    } catch {
      log(
        "warn",
        "[ECC] changed-files tracking disabled: could not load the changed-files store. " +
          "Run `ecc repair --target opencode` to restore the missing files. Other ECC hooks are unaffected."
      )
    }

    // ---------------------------------------------------------------- tools

    try {
      await ctx.tool.transform((editor) => {
        editor.add(createRunTestsTool(root))
        editor.add(createCheckCoverageTool(root))
        editor.add(createSecurityAuditTool(root))
        editor.add(createFormatCodeTool(root))
        editor.add(createLintCheckTool(root))
        editor.add(createGitSummaryTool(root))
        editor.add(createChangedFilesTool(root))
        editor.add(createDependencyAnalyzerTool(root))
      })
    } catch (error) {
      log("error", `[ECC] Failed to register ECC tools: ${errorMessage(error)}`)
    }

    // ------------------------------------------------------------ tool hooks

    await ctx.tool.hook("execute.before", (event: ToolExecuteBefore) => {
      const args = asToolArgs(event.input)

      if (event.tool === "write") {
        const filePath = getFilePath(args)
        if (filePath) {
          let type: "added" | "modified" = "modified"
          try {
            type = fs.existsSync(resolvePath(filePath)) ? "modified" : "added"
          } catch {
            type = "modified"
          }
          const key = event.id ?? `write-${++writeCounter}-${filePath}`
          pendingToolChanges.set(key, { path: filePath, type })
        }
      }

      // Git push review reminder
      if (hookEnabled("pre:bash:git-push-reminder", "strict") && event.tool === "bash") {
        if (getCommand(args).includes("git push")) {
          log(
            "info",
            "[ECC] Remember to review changes before pushing: git diff origin/main...HEAD"
          )
        }
      }

      // Warn about unnecessary documentation files
      if (
        hookEnabled("pre:write:doc-file-warning", ["standard", "strict"]) &&
        event.tool === "write"
      ) {
        const filePath = getFilePath(args)
        if (
          filePath &&
          filePath.match(DOC_FILE_PATTERN) &&
          !filePath.includes("README") &&
          !filePath.includes("CHANGELOG") &&
          !filePath.includes("LICENSE") &&
          !filePath.includes("CONTRIBUTING")
        ) {
          log(
            "warn",
            `[ECC] Creating ${filePath} - consider if this documentation is necessary`
          )
        }
      }

      // Long-running command reminder
      if (hookEnabled("pre:bash:tmux-reminder", "strict") && event.tool === "bash") {
        const command = getCommand(args)
        if (
          command.match(/^(npm|pnpm|yarn|bun)\s+(install|build|test|run)/) ||
          command.match(/^cargo\s+(build|test|run)/) ||
          command.match(/^go\s+(build|test|run)/)
        ) {
          log(
            "info",
            "[ECC] Long-running command detected - consider using background execution"
          )
        }
      }
    })

    await ctx.tool.hook("execute.after", (event: ToolExecuteAfter) => {
      const args = asToolArgs(event.input)
      const filePath = getFilePath(args)

      if (event.tool === "edit" && filePath) {
        changedFilesStore?.recordChange(filePath, "modified")
      }

      if (event.tool === "write") {
        const key = event.id
        const pending = key ? pendingToolChanges.get(key) : undefined
        if (pending) {
          changedFilesStore?.recordChange(pending.path, pending.type)
          if (key) pendingToolChanges.delete(key)
        } else if (filePath) {
          changedFilesStore?.recordChange(filePath, "modified")
        }
      }

      if (event.status === "error" && event.error?.message) {
        log("debug", `[ECC] Tool ${event.tool} failed: ${event.error.message}`)
      }

      // TypeScript check
      if (
        hookEnabled("post:edit:typecheck", ["strict"]) &&
        event.tool === "edit" &&
        filePath?.match(/\.tsx?$/)
      ) {
        return runTypeScriptCheck(root)
      }

      // PR creation logging
      if (
        hookEnabled("post:bash:pr-created", ["standard", "strict"]) &&
        event.tool === "bash" &&
        getCommand(args).includes("gh pr create")
      ) {
        log("info", "[ECC] PR created - check GitHub Actions status")
      }

      return undefined
    })

    // ----------------------------------------------------------- shell hooks

    await ctx.shell.hook("create.before", (event: ShellCreateBefore) => {
      const env = buildEnvironment()
      for (const [key, value] of Object.entries(env)) {
        event.env[key] = value
      }
    })

    // --------------------------------------------------------- session hooks

    await ctx.session.hook("compaction", (event) => {
      // Appending to `system` keeps OpenCode's own summary generation intact;
      // assigning `result` would replace the summary and skip the model call.
      event.system.push({ type: "text", text: buildEccContext() })
    })

    // --------------------------------------------------------- server events

    const controller = new AbortController()

    void (async () => {
      try {
        for await (const event of ctx.event.subscribe({ signal: controller.signal })) {
          try {
            await handleServerEvent(event)
          } catch (error) {
            log("debug", `[ECC] Failed to handle ${event.type}: ${errorMessage(error)}`)
          }
        }
      } catch {
        // The subscription was aborted or the stream ended.
      }
    })()

    async function handleServerEvent(event: PluginEvent): Promise<void> {
      switch (event.type) {
        case "filesystem.changed":
          return onFilesystemChanged(event)
        case "session.created":
          return onSessionCreated()
        case "session.idle":
          return onSessionIdle()
        case "session.deleted":
          return onSessionDeleted()
        default:
          return
      }
    }

    async function onFilesystemChanged(event: PluginEvent): Promise<void> {
      const data = event.data as { file?: string; event?: string } | undefined
      const file = data?.file
      if (!file) return

      const changeType = mapFilesystemEvent(data?.event)
      changedFilesStore?.recordChange(file, changeType)
      editedFiles.add(file)

      if (changeType !== "modified" || !file.match(JS_FILE_PATTERN)) return

      // Prettier auto-format
      if (hookEnabled("post:edit:format", ["strict"])) {
        const quoted = quoteForShell(file)
        if (quoted) {
          const result = await runCommand(`prettier --write ${quoted}`, root, 60_000)
          if (result.code === 0) {
            log("info", `[ECC] Formatted: ${file}`)
          } else {
            log(
              "debug",
              `[ECC] Prettier formatting failed for ${file}: ${
                result.stderr.trim() || `exit ${result.code}`
              }`
            )
          }
        }
      }

      // Console.log warning check
      if (hookEnabled("post:edit:console-warn", ["standard", "strict"])) {
        const lines = countConsoleLogLines(file)
        if (lines > 0) {
          log(
            "warn",
            `[ECC] console.log found in ${file} (${lines} occurrence${
              lines > 1 ? "s" : ""
            })`
          )
        }
      }
    }

    function onSessionCreated(): void {
      if (!hookEnabled("session:start", ["minimal", "standard", "strict"])) return

      log("info", `[ECC] Session started - profile=${currentProfile}`)

      if (hasProjectFile("CLAUDE.md")) {
        log("info", "[ECC] Found CLAUDE.md - loading project context")
      }
    }

    async function onSessionIdle(): Promise<void> {
      if (!hookEnabled("stop:check-console-log", ["minimal", "standard", "strict"])) return
      if (editedFiles.size === 0) return

      log("info", "[ECC] Session idle - running console.log audit")

      let totalConsoleLogCount = 0
      const filesWithConsoleLogs: string[] = []

      for (const file of editedFiles) {
        if (!file.match(JS_FILE_PATTERN)) continue

        const count = countConsoleLogLines(file)
        if (count > 0) {
          totalConsoleLogCount += count
          filesWithConsoleLogs.push(file)
        }
      }

      if (totalConsoleLogCount > 0) {
        log(
          "warn",
          `[ECC] Audit: ${totalConsoleLogCount} console.log statement(s) in ${filesWithConsoleLogs.length} file(s)`
        )
        filesWithConsoleLogs.forEach((f) => log("warn", `  - ${f}`))
        log("warn", "[ECC] Remove console.log statements before committing")
      } else {
        log("info", "[ECC] Audit passed: No console.log statements found")
      }

      notifyDesktop()

      // Clear tracked files for next task
      editedFiles.clear()
    }

    function onSessionDeleted(): void {
      if (!hookEnabled("session:end-marker", ["minimal", "standard", "strict"])) return
      log("info", "[ECC] Session ended - cleaning up")
      editedFiles.clear()
      changedFilesStore?.clearChanges()
      pendingToolChanges.clear()
    }

    function buildEnvironment(): Record<string, string> {
      const env: Record<string, string> = {
        ECC_VERSION: getECCVersion(),
        ECC_PLUGIN: "true",
        ECC_HOOK_PROFILE: currentProfile,
        ECC_DISABLED_HOOKS: process.env.ECC_DISABLED_HOOKS || "",
        PROJECT_ROOT: root,
      }

      // Detect package manager
      const lockfiles: Record<string, string> = {
        "bun.lockb": "bun",
        "pnpm-lock.yaml": "pnpm",
        "yarn.lock": "yarn",
        "package-lock.json": "npm",
      }
      for (const [lockfile, pm] of Object.entries(lockfiles)) {
        if (hasProjectFile(lockfile)) {
          env.PACKAGE_MANAGER = pm
          break
        }
      }

      // Detect languages
      const langDetectors: Record<string, string> = {
        "tsconfig.json": "typescript",
        "go.mod": "go",
        "pyproject.toml": "python",
        "Cargo.toml": "rust",
        "Package.swift": "swift",
      }
      const detected: string[] = []
      for (const [file, lang] of Object.entries(langDetectors)) {
        if (hasProjectFile(file)) {
          detected.push(lang)
        }
      }
      if (detected.length > 0) {
        env.DETECTED_LANGUAGES = detected.join(",")
        env.PRIMARY_LANGUAGE = detected[0]
      }

      return env
    }

    function buildEccContext(): string {
      const contextBlock = [
        "# ECC Context (preserve across compaction)",
        "",
        `## Active Plugin: ECC v${getECCVersion()}`,
        "- Hooks: tool.execute.before/after, session.created/idle/deleted, shell env, compaction",
        "- Tools: run-tests, check-coverage, security-audit, format-code, lint-check, git-summary, changed-files, dependency-analyzer",
        "",
        "## Key Principles",
        "- TDD: write tests first, 80%+ coverage",
        "- Immutability: never mutate, always return new copies",
        "- Security: validate inputs, no hardcoded secrets",
        "",
      ]

      if (editedFiles.size > 0) {
        contextBlock.push("## Recently Edited Files")
        for (const f of editedFiles) {
          contextBlock.push(`- ${f}`)
        }
        contextBlock.push("")
      }

      return [
        contextBlock.join("\n"),
        "Focus on preserving: 1) Current task status and progress, 2) Key decisions made, 3) Files created/modified, 4) Remaining work items, 5) Any security concerns flagged. Discard: verbose tool outputs, intermediate exploration, redundant file listings.",
      ].join("\n\n")
    }

    async function runTypeScriptCheck(projectRoot: string): Promise<void> {
      const result = await runCommand("npx tsc --noEmit", projectRoot, 180_000)
      if (result.code === 0) {
        log("info", "[ECC] TypeScript check passed")
        return
      }

      log("warn", "[ECC] TypeScript errors detected:")
      const output = `${result.stdout}\n${result.stderr}`.trim()
      output
        .split("\n")
        .slice(0, 5)
        .forEach((line: string) => log("warn", `  ${line}`))
    }

    return () => {
      controller.abort()
    }
  },
}

export default ECCPlugin
