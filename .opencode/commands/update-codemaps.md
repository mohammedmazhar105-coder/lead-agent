---
description: Update codemaps and the Archify architecture diagram
agent: doc-updater
subtask: true
---

# Update Codemaps Command

Update codemaps and the Archify architecture diagram to reflect current codebase
structure: $ARGUMENTS

## Your Task

Generate or update codemaps in `docs/CODEMAPS/` directory:

1. **Analyze codebase structure**
2. **Generate component maps**
3. **Document relationships**
4. **Update navigation guides**

## Codemap Types

### Architecture Map
```
docs/CODEMAPS/ARCHITECTURE.md
```
- High-level system overview
- Component relationships
- Data flow diagrams

### Module Map
```
docs/CODEMAPS/MODULES.md
```
- Module descriptions
- Public APIs
- Dependencies

### File Map
```
docs/CODEMAPS/FILES.md
```
- Directory structure
- File purposes
- Key files

## Codemap Format

### [Module Name]

**Purpose**: [Brief description]

**Location**: `src/[path]/`

**Key Files**:
- `file1.ts` - [purpose]
- `file2.ts` - [purpose]

**Dependencies**:
- [Module A]
- [Module B]

**Exports**:
- `functionName()` - [description]
- `ClassName` - [description]

**Usage Example**:
```typescript
import { functionName } from '@/module'
```

## Generation Process

1. Scan directory structure
2. Parse imports/exports
3. Build dependency graph
4. Generate markdown maps
5. Validate links
6. Refresh the Archify architecture diagram (below)

## Archify Architecture Diagram

The visual counterpart to `docs/CODEMAPS/ARCHITECTURE.md` is an Archify render.
Refresh it in the same pass as the codemaps, using the exact, verified sequence
in `docs/TOOLING.md`. Do not invent CLI arguments — the CLI entry is
`.agents\skills\archify\bin\archify.mjs` and the flow is:

1. Create a **fresh** output folder (`architecture-lead-agent-<timestamp>/`) so
   `finalize` does not refuse to overwrite a stale receipt.
2. Author/update `candidate.json`, then `archify validate` the spec.
3. `archify finalize` to render, check and gate in one pass.
4. `archify browser-check` for the independent provenance gate.
5. Point `docs/CODEMAPS/ARCHITECTURE.md` at the new artifact path and keep
   `docs/TOOLING.md`'s "Artifact for this repo" line in sync.

`.archify/` is local, gitignored working output — never stage or commit it.

---

**TIP**: Keep codemaps and the Archify diagram updated when adding new modules or
significant refactoring.
