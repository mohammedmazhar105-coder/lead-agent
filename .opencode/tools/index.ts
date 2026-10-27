/**
 * ECC Custom Tools for OpenCode
 *
 * These tools extend OpenCode with additional capabilities.
 *
 * Every tool is a factory: OpenCode V2 has no per-call working directory in
 * the tool context, so the plugin injects the project root when it registers
 * the tool.
 */

export { createRunTestsTool, type RunTestsInput } from "./run-tests.ts"
export { createCheckCoverageTool, type CheckCoverageInput } from "./check-coverage.ts"
export { createSecurityAuditTool, type SecurityAuditInput } from "./security-audit.ts"
export { createFormatCodeTool, type FormatCodeInput } from "./format-code.ts"
export { createLintCheckTool, type LintCheckInput } from "./lint-check.ts"
export { createGitSummaryTool, type GitSummaryInput } from "./git-summary.ts"
export { createChangedFilesTool, type ChangedFilesInput } from "./changed-files.ts"
export {
  createDependencyAnalyzerTool,
  type DependencyAnalyzerInput,
} from "./dependency-analyzer.ts"
