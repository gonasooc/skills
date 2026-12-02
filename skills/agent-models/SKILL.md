---
name: agent-models
description: Inspect the active and default models and reasoning-effort settings across all installed coding agents (Antigravity/agy, Codex, Claude Code, Gemini CLI) and live Orca orchestration sessions — read-only, secret-safe, and artifact-grounded. Use when the user asks what model or reasoning effort each orchestrator/worker is configured to use, wants to audit multi-agent orchestration defaults before switching orchestrators or spawning workers, or invokes /agent-models or $agent-models.
---

# Agent Models

Read-only inventory of model and reasoning-effort settings across every coding agent installed on this machine — orchestrator and workers alike.

**Why this exists.** In a multi-agent setup (for example Antigravity, Codex, and Claude Code coordinated through Orca, where the orchestrator itself may switch when one provider hits a quota), it is easy to lose track of which model and reasoning effort each CLI defaults to, or whether a worker inherited a weaker setting than intended. Checking the actual config files and live Orca state prevents guessing from memory — and calling out sandbox blocks or in-memory overrides prevents false confidence.

## Non-negotiables

1. **Strictly read-only.** Never edit any config file, launch a worker, or mutate Orca state. This skill inspects and reports; nothing else.
2. **Never dump raw config files or secrets.** Always inspect via the bundled script (`scripts/inspect_agent_models.py`), which extracts an explicit allowlist of model, reasoning/effort, thinking, and provider keys. Never `cat` `~/.codex/config.toml`, `~/.claude/settings.json`, or `~/.gemini/antigravity-cli/settings.json` wholesale into context — they can contain MCP environment variables, tokens, or unrelated local paths.
3. **Never conflate blocked access with a missing file.** Inside a sandboxed shell, reads under `~/.codex`, `~/.claude`, `~/.gemini`, or Orca's runtime directory commonly fail with `EPERM` / `runtime_access_denied`. When the script reports `permission_denied` or `runtime_access_denied`, rerun it outside the sandbox (with user approval if your harness requires it), or report plainly that those paths were blocked and remain unverified. Never report a blocked file as "not configured".
4. **Never guess unverified runtime state.** Disk configs record *defaults*, not in-session switches (such as `agy`'s `/effort`, `claude`'s `/model`, or Orca's **Settings → Agents** UI overrides in its SQLite profile DB). Say plainly what was verified from disk or Orca metadata and what could not be verified.
5. **Do not misread numeric `reasoning_effort` values.** When inspecting transcripts or worker reports, remember that numeric `reasoning_effort` values are not on a 0–100 percentage scale (for example, `low=5`, `medium=10`, `high=15`, `xhigh=40`). Prefer named effort strings (`low`, `medium`, `high`, `xhigh`, `max`) from config files, dispatch flags (`--effort`), or process argv.

## Flow

### 1. Run the bundled read-only inspector

Locate `scripts/inspect_agent_models.py` next to this `SKILL.md` file (for example `~/.agents/skills/agent-models/scripts/inspect_agent_models.py`) and run it against the current workspace directory:

```bash
python3 <skill-dir>/scripts/inspect_agent_models.py --cwd "<current-working-directory>" --json
```

Pass `--skip-orca` only if the user explicitly asks to skip live Orca checks.

### 2. Handle sandbox blocks cleanly

Inspect the JSON output for any of:

- `config_status == "permission_denied"`
- any entry in `sources[]` with `status == "permission_denied"`
- `version_check.status == "permission_denied"`
- `orca.status == "runtime_access_denied"`

If invoking the script itself fails with `Operation not permitted` (when the skill directory sits outside a sandboxed workspace), or if any of those fields appear and your environment supports running the command outside the sandbox, rerun the **exact same script command** once outside the sandbox so the report is grounded in real files rather than sandbox denials. If unsandboxed execution is declined or unavailable, continue with what succeeded and list every blocked path under **Unverified**.

### 3. Inspect active Orca worker details (only when live workers exist)

If `orca.workers` contains active dispatches and a worker's `explicit_model` / `explicit_effort` is missing, you may inspect that dispatch once with:

```bash
orca orchestration worker-show --environment local --dispatch <dispatch_id> --json --full
```

If no explicit `--model` or `--effort` was passed to `worker-start`, report it as **inherited default (no explicit dispatch override)** rather than assuming it matched the user's current intent.

### 4. Report clearly

Present the findings in the user's language in two compact sections:

1. **Agent Defaults (Disk & CLI)** — one table covering Antigravity (`agy`), Codex (`codex`), Claude Code (`claude`), and Gemini CLI (only if installed):
   - Agent & CLI version (or broken binary / missing status)
   - Default model (including any active Codex profile or Claude project/local/env override)
   - Default reasoning / effort (including Claude `alwaysThinkingEnabled` and `modelSettings` breakdown when present)
   - Exact evidence path(s)
2. **Live Orca Orchestration State** (when `orca` is installed):
   - Running Orca agents (orchestrator / chats / terminals)
   - Supervised orchestration workers and their explicit `--model` / `--effort` overrides (or "inherited default")
3. **Unverified & Caveats** — always list what could not be verified from disk or CLI output (in-session `/model` or `/effort` overrides, Orca **Settings → Agents** UI defaults, any sandbox-blocked path, or any CLI binary that failed `--version`).
