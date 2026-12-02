#!/usr/bin/env python3
"""Read-only inspector for model and reasoning-effort settings across coding agents.

Checks actual config files, CLI binaries, and (when available) live Orca
orchestration state. Filters strictly to non-secret model/effort keys and
distinguishes missing files from sandbox/OS permission errors.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

try:
    import tomllib  # Python 3.11+
except ImportError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]


ALLOWLIST_ENV_VARS = (
    "ANTHROPIC_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "CLAUDE_CODE_EFFORT_LEVEL",
    "CLAUDE_CODE_MAX_OUTPUT_TOKENS",
    "CLAUDE_CODE_SUBAGENT_MODEL",
    "OPENAI_MODEL",
    "CODEX_MODEL",
    "GEMINI_MODEL",
)

CLAUDE_SAFE_KEYS = (
    "model",
    "effortLevel",
    "alwaysThinkingEnabled",
    "modelSettings",
    "advisorModel",
    "switchModelsOnFlag",
    "fastMode",
)

AGY_SAFE_KEYS = (
    "model",
    "modelProvider",
    "effort",
    "agentMode",
)

CODEX_SAFE_KEYS = (
    "model",
    "model_reasoning_effort",
    "model_reasoning_summary",
    "model_verbosity",
    "model_provider",
    "profile",
)


def read_text_strict(path: Path) -> tuple[str, str | None, str | None]:
    """Read UTF-8 text without conflating PermissionError with FileNotFoundError."""
    try:
        with path.open("r", encoding="utf-8") as handle:
            return ("ok", handle.read(), None)
    except FileNotFoundError:
        return ("missing", None, None)
    except PermissionError as exc:
        return ("permission_denied", None, str(exc))
    except OSError as exc:
        return ("error", None, str(exc))


def read_json_strict(path: Path) -> tuple[str, dict[str, Any] | None, str | None]:
    status, text, err = read_text_strict(path)
    if status != "ok" or text is None:
        return (status, None, err)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return ("parse_error", None, f"Invalid JSON: {exc}")
    if not isinstance(data, dict):
        return ("parse_error", None, "Expected top-level JSON object")
    return ("ok", data, None)


def parse_toml_fallback(text: str) -> dict[str, Any]:
    """Minimal fallback parser for top-level and [profiles.<name>] string keys."""
    result: dict[str, Any] = {}
    profiles: dict[str, dict[str, Any]] = {}
    current_profile: str | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip()
            match = re.match(r'^profiles\.(?:"([^"]+)"|([A-Za-z0-9_-]+))$', section)
            if match:
                current_profile = match.group(1) or match.group(2)
                profiles.setdefault(current_profile, {})
            else:
                current_profile = "__other__"
            continue
        if "=" not in line:
            continue
        key, raw_val = line.split("=", 1)
        key = key.strip()
        if key not in CODEX_SAFE_KEYS:
            continue
        val = raw_val.split("#", 1)[0].strip()
        if (val.startswith('"') and val.endswith('"')) or (
            val.startswith("'") and val.endswith("'")
        ):
            parsed: Any = val[1:-1]
        elif val.lower() in ("true", "false"):
            parsed = val.lower() == "true"
        else:
            parsed = val

        if current_profile is None:
            result[key] = parsed
        elif current_profile != "__other__":
            profiles[current_profile][key] = parsed

    if profiles:
        result["profiles"] = profiles
    return result


def read_toml_strict(path: Path) -> tuple[str, dict[str, Any] | None, str | None]:
    status, text, err = read_text_strict(path)
    if status != "ok" or text is None:
        return (status, None, err)
    if tomllib is not None:
        try:
            data = tomllib.loads(text)
            if isinstance(data, dict):
                return ("ok", data, None)
            return ("parse_error", None, "Expected top-level TOML table")
        except Exception as exc:
            return ("parse_error", None, f"Invalid TOML: {exc}")
    return ("ok", parse_toml_fallback(text), None)


def run_cmd(cmd: list[str], timeout: float = 5.0) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return {
            "status": "ok" if proc.returncode == 0 else "nonzero",
            "returncode": proc.returncode,
            "stdout": proc.stdout.strip(),
            "stderr": proc.stderr.strip(),
        }
    except FileNotFoundError as exc:
        return {"status": "not_found", "error": str(exc)}
    except PermissionError as exc:
        return {"status": "permission_denied", "error": str(exc)}
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "error": f"Timed out after {timeout}s"}
    except OSError as exc:
        return {"status": "error", "error": str(exc)}


def resolve_binary(name: str, extra_paths: list[Path] | None = None) -> dict[str, Any]:
    found = shutil.which(name)
    if found:
        return {"status": "found", "path": found}
    for candidate in extra_paths or []:
        try:
            if candidate.is_symlink() or candidate.exists():
                target = str(candidate.resolve()) if candidate.is_symlink() else None
                return {
                    "status": "found_unverified_exec",
                    "path": str(candidate),
                    "symlink_target": target,
                }
        except PermissionError as exc:
            return {
                "status": "permission_denied",
                "path": str(candidate),
                "error": str(exc),
            }
    return {"status": "not_found", "path": None}


def filter_safe_env(env_map: dict[str, Any] | None) -> dict[str, str]:
    if not isinstance(env_map, dict):
        return {}
    out: dict[str, str] = {}
    for key in ALLOWLIST_ENV_VARS:
        val = env_map.get(key)
        if val is not None and str(val) != "":
            out[key] = str(val)
    return out


def inspect_antigravity() -> dict[str, Any]:
    binary = resolve_binary("agy", [Path.home() / ".local" / "bin" / "agy"])
    settings_path = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
    status, data, err = read_json_strict(settings_path)

    extracted: dict[str, Any] = {}
    inferred_effort: str | None = None
    notes: list[str] = []

    if status == "ok" and data is not None:
        for key in AGY_SAFE_KEYS:
            if key in data:
                extracted[key] = data[key]
        model_val = extracted.get("model")
        if isinstance(model_val, str):
            match = re.search(r"\((Low|Medium|High|XHigh|Max)\)\s*$", model_val, re.I)
            if match:
                inferred_effort = match.group(1).lower()
    elif status == "permission_denied":
        notes.append(f"Blocked reading {settings_path} (likely sandbox EPERM).")
    elif status == "missing":
        notes.append(f"No settings file at {settings_path}.")
    elif err:
        notes.append(f"Could not parse {settings_path}: {err}")

    notes.append(
        "Session-only /effort or --effort overrides are not persisted in settings.json; verify in-session with /effort."
    )

    return {
        "agent": "antigravity",
        "cli": "agy",
        "binary": binary,
        "config_path": str(settings_path),
        "config_status": status,
        "default_model": extracted.get("model"),
        "default_effort": extracted.get("effort") or inferred_effort,
        "effort_source": (
            "settings.json:effort"
            if extracted.get("effort")
            else ("parsed from model label" if inferred_effort else None)
        ),
        "details": extracted,
        "notes": notes,
    }


def inspect_codex(cwd: Path) -> dict[str, Any]:
    binary = resolve_binary("codex", [Path.home() / ".local" / "bin" / "codex"])
    version_check: dict[str, Any] | None = None
    if binary["path"]:
        version_check = run_cmd([binary["path"], "--version"])

    codex_home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
    paths = [
        ("user", codex_home / "config.toml"),
        ("project", cwd / ".codex" / "config.toml"),
    ]

    sources: list[dict[str, Any]] = []
    effective: dict[str, Any] = {}
    notes: list[str] = []

    for scope, cfg_path in paths:
        status, data, err = read_toml_strict(cfg_path)
        entry: dict[str, Any] = {"scope": scope, "path": str(cfg_path), "status": status}
        if status == "ok" and data is not None:
            safe = {k: data[k] for k in CODEX_SAFE_KEYS if k in data}
            profile_name = safe.get("profile")
            if isinstance(profile_name, str):
                profiles = data.get("profiles")
                if isinstance(profiles, dict) and isinstance(profiles.get(profile_name), dict):
                    prof_table = profiles[profile_name]
                    safe["active_profile_settings"] = {
                        k: prof_table[k] for k in CODEX_SAFE_KEYS if k in prof_table
                    }
            entry["values"] = safe
            for k in CODEX_SAFE_KEYS:
                if k in safe:
                    effective[k] = safe[k]
            active_prof = safe.get("active_profile_settings")
            if isinstance(active_prof, dict):
                for k in ("model", "model_reasoning_effort", "model_reasoning_summary", "model_provider"):
                    if k in active_prof:
                        effective[k] = active_prof[k]
        elif status == "permission_denied":
            entry["error"] = err
            notes.append(f"Blocked reading {cfg_path} (likely sandbox EPERM).")
        elif err:
            entry["error"] = err
            notes.append(f"Could not parse {cfg_path}: {err}")
        sources.append(entry)

    if version_check:
        if version_check["status"] == "permission_denied":
            notes.append("Blocked executing `codex --version` (likely sandbox EPERM).")
        elif version_check["status"] == "nonzero":
            stderr = version_check.get("stderr") or version_check.get("stdout") or ""
            notes.append(f"`codex --version` exited {version_check['returncode']}: {stderr.splitlines()[0] if stderr else 'unknown error'}")

    env_overrides = {
        k: os.environ[k]
        for k in ("OPENAI_MODEL", "CODEX_MODEL")
        if os.environ.get(k)
    }

    return {
        "agent": "codex",
        "cli": "codex",
        "binary": binary,
        "version": version_check.get("stdout") if version_check and version_check["status"] == "ok" else None,
        "version_check": version_check,
        "default_model": env_overrides.get("CODEX_MODEL") or effective.get("model"),
        "default_effort": effective.get("model_reasoning_effort"),
        "profile": effective.get("profile"),
        "env_overrides": env_overrides,
        "sources": sources,
        "notes": notes,
    }


def inspect_claude(cwd: Path) -> dict[str, Any]:
    binary = resolve_binary("claude", [Path.home() / ".local" / "bin" / "claude"])
    version_check: dict[str, Any] | None = None
    if binary["path"]:
        version_check = run_cmd([binary["path"], "--version"])

    claude_dir = Path(os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude"))
    paths = [
        ("user", claude_dir / "settings.json"),
        ("user_local", claude_dir / "settings.local.json"),
        ("project", cwd / ".claude" / "settings.json"),
        ("project_local", cwd / ".claude" / "settings.local.json"),
    ]

    sources: list[dict[str, Any]] = []
    effective: dict[str, Any] = {}
    merged_model_settings: dict[str, Any] = {}
    merged_env: dict[str, str] = {}
    notes: list[str] = []

    for scope, cfg_path in paths:
        status, data, err = read_json_strict(cfg_path)
        entry: dict[str, Any] = {"scope": scope, "path": str(cfg_path), "status": status}
        if status == "ok" and data is not None:
            safe = {k: data[k] for k in CLAUDE_SAFE_KEYS if k in data}
            safe_env = filter_safe_env(data.get("env"))
            if safe_env:
                safe["env"] = safe_env
                merged_env.update(safe_env)
            entry["values"] = safe
            for k in CLAUDE_SAFE_KEYS:
                if k == "modelSettings" and isinstance(safe.get(k), dict):
                    merged_model_settings.update(safe[k])
                elif k in safe:
                    effective[k] = safe[k]
        elif status == "permission_denied":
            entry["error"] = err
            notes.append(f"Blocked reading {cfg_path} (likely sandbox EPERM).")
        elif err:
            entry["error"] = err
            notes.append(f"Could not parse {cfg_path}: {err}")
        sources.append(entry)

    process_env = filter_safe_env(dict(os.environ))
    merged_env.update(process_env)

    if merged_model_settings:
        effective["modelSettings"] = merged_model_settings

    default_model = merged_env.get("ANTHROPIC_MODEL") or effective.get("model")
    default_effort: Any = merged_env.get("CLAUDE_CODE_EFFORT_LEVEL") or effective.get("effortLevel")

    if default_effort is None and merged_model_settings:
        if isinstance(default_model, str) and default_model in merged_model_settings:
            entry_ms = merged_model_settings[default_model]
            if isinstance(entry_ms, dict):
                default_effort = entry_ms.get("effortLevel")
        elif isinstance(default_model, str):
            matching = {
                k: v.get("effortLevel")
                for k, v in merged_model_settings.items()
                if isinstance(v, dict)
                and "effortLevel" in v
                and default_model.lower() in k.lower()
            }
            if len(matching) == 1:
                default_effort = next(iter(matching.values()))
            elif len(matching) > 1:
                default_effort = matching

    if version_check and version_check["status"] == "permission_denied":
        notes.append("Blocked executing `claude --version` (likely sandbox EPERM).")

    return {
        "agent": "claude",
        "cli": "claude",
        "binary": binary,
        "version": version_check.get("stdout") if version_check and version_check["status"] == "ok" else None,
        "version_check": version_check,
        "default_model": default_model,
        "default_effort": default_effort,
        "always_thinking_enabled": effective.get("alwaysThinkingEnabled"),
        "model_settings": merged_model_settings or None,
        "other_model_keys": {
            k: effective[k]
            for k in ("advisorModel", "switchModelsOnFlag", "fastMode")
            if k in effective
        },
        "env_overrides": merged_env,
        "sources": sources,
        "notes": notes,
    }


def inspect_gemini_cli() -> dict[str, Any] | None:
    binary = resolve_binary("gemini")
    settings_path = Path.home() / ".gemini" / "settings.json"
    status, data, err = read_json_strict(settings_path)
    if binary["status"] == "not_found" and status == "missing":
        return None

    model_val: Any = None
    notes: list[str] = []
    if status == "ok" and data is not None:
        raw_model = data.get("model")
        if isinstance(raw_model, dict):
            model_val = raw_model.get("name") or raw_model.get("default")
        elif isinstance(raw_model, str):
            model_val = raw_model
    elif status == "permission_denied":
        notes.append(f"Blocked reading {settings_path} (likely sandbox EPERM).")
    elif err:
        notes.append(f"Could not parse {settings_path}: {err}")

    env_model = os.environ.get("GEMINI_MODEL")
    return {
        "agent": "gemini-cli",
        "cli": "gemini",
        "binary": binary,
        "config_path": str(settings_path),
        "config_status": status,
        "default_model": env_model or model_val,
        "default_effort": None,
        "env_overrides": {"GEMINI_MODEL": env_model} if env_model else {},
        "notes": notes,
    }


def parse_orca_json(cmd_result: dict[str, Any]) -> tuple[str, Any, str | None]:
    raw = cmd_result.get("stdout") or ""
    if not raw:
        return (cmd_result.get("status", "error"), None, cmd_result.get("error") or cmd_result.get("stderr"))
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return ("parse_error", None, raw[:300])
    if isinstance(payload, dict) and payload.get("ok") is False:
        err = payload.get("error") or {}
        code = err.get("code") or "orca_error"
        msg = err.get("message") or str(err)
        return (code, payload, msg)
    return ("ok", payload, None)


def extract_dispatch_model_info(row: dict[str, Any]) -> dict[str, Any]:
    """Safely extract model/effort fields from varied Orca worker-list shapes."""
    containers = [
        row,
        row.get("launch") if isinstance(row.get("launch"), dict) else {},
        row.get("launchOptions") if isinstance(row.get("launchOptions"), dict) else {},
        row.get("options") if isinstance(row.get("options"), dict) else {},
        row.get("dispatch") if isinstance(row.get("dispatch"), dict) else {},
    ]
    model = None
    effort = None
    for box in containers:
        if model is None and box.get("model"):
            model = box.get("model")
        if effort is None and box.get("effort"):
            effort = box.get("effort")
    return {
        "dispatchId": row.get("dispatchId") or row.get("id"),
        "taskId": row.get("taskId"),
        "agent": row.get("agent") or (row.get("launch") or {}).get("agent"),
        "status": row.get("status"),
        "terminalState": row.get("terminalState") or (row.get("resource") or {}).get("terminalState"),
        "workspace": row.get("workspace") or row.get("worktree"),
        "explicit_model": model,
        "explicit_effort": effort,
    }


def inspect_orca() -> dict[str, Any]:
    orca_cmd = os.environ.get("ORCA_CLI_COMMAND") or shutil.which("orca")
    in_orca_env = {
        "in_orca_session": bool(os.environ.get("ORCA_TERMINAL_HANDLE") or os.environ.get("TERM_PROGRAM") == "Orca"),
        "worktree_id": os.environ.get("ORCA_WORKTREE_ID"),
        "terminal_handle": os.environ.get("ORCA_TERMINAL_HANDLE"),
    }
    if not orca_cmd:
        return {
            "status": "not_installed",
            "session": in_orca_env,
            "agents": [],
            "workers": [],
            "notes": ["`orca` CLI not found in PATH."],
        }

    notes: list[str] = []
    agents_res = run_cmd([orca_cmd, "agent", "list", "--json"], timeout=8.0)
    agents_status, agents_payload, agents_err = parse_orca_json(agents_res)

    workers_res = run_cmd(
        [orca_cmd, "orchestration", "worker-list", "--environment", "local", "--json", "--full"],
        timeout=8.0,
    )
    workers_status, workers_payload, workers_err = parse_orca_json(workers_res)

    agents_out: list[dict[str, Any]] = []
    if agents_status == "ok" and isinstance(agents_payload, dict):
        for item in (agents_payload.get("result") or {}).get("agents") or []:
            if isinstance(item, dict):
                agents_out.append(
                    {
                        "agent": item.get("agent"),
                        "kind": item.get("kind"),
                        "state": item.get("state"),
                        "workspace": item.get("workspace"),
                        "repo": item.get("repo"),
                        "title": item.get("title"),
                        "orcaSessionId": item.get("orcaSessionId"),
                    }
                )
    elif agents_status == "runtime_access_denied":
        notes.append("Blocked reading Orca runtime (`runtime_access_denied`); rerun outside sandbox to inspect live Orca sessions.")
    elif agents_err:
        notes.append(f"`orca agent list` failed ({agents_status}): {agents_err}")

    workers_out: list[dict[str, Any]] = []
    if workers_status == "ok" and isinstance(workers_payload, dict):
        result = workers_payload.get("result") or {}
        rows = result.get("workers") or result.get("items") or result.get("dispatches") or []
        for row in rows:
            if isinstance(row, dict):
                workers_out.append(extract_dispatch_model_info(row))
    elif workers_status == "runtime_access_denied":
        if not any("runtime_access_denied" in n for n in notes):
            notes.append("Blocked reading Orca runtime (`runtime_access_denied`); rerun outside sandbox to inspect live Orca workers.")
    elif workers_err:
        notes.append(f"`orca orchestration worker-list` failed ({workers_status}): {workers_err}")

    notes.append(
        "Orca Settings -> Agents UI overrides are stored in Orca's local SQLite profile DB and are not inspected directly here."
    )

    overall_status = "ok"
    if "runtime_access_denied" in (agents_status, workers_status):
        overall_status = "runtime_access_denied"
    elif agents_status != "ok" and workers_status != "ok":
        overall_status = "unavailable"

    return {
        "status": overall_status,
        "orca_cli": orca_cmd,
        "session": in_orca_env,
        "agents": agents_out,
        "workers": workers_out,
        "notes": notes,
    }


def render_markdown(report: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("## Installed Agents (Disk Defaults)")
    lines.append("")
    lines.append("| Agent | CLI / Version | Default Model | Default Reasoning / Effort | Notes |")
    lines.append("| --- | --- | --- | --- | --- |")

    for item in report["agents"]:
        agent = item["agent"]
        bin_info = item.get("binary") or {}
        cli_col = item.get("version") or bin_info.get("path") or bin_info.get("status") or "not found"
        model_col = str(item.get("default_model") or "—")
        effort_val = item.get("default_effort")
        if isinstance(effort_val, dict):
            effort_col = ", ".join(f"{k}={v}" for k, v in effort_val.items())
        elif effort_val is not None:
            effort_col = str(effort_val)
        else:
            effort_col = "—"
        if item.get("always_thinking_enabled") is not None:
            effort_col = f"{effort_col} (alwaysThinking={item['always_thinking_enabled']})"
        note_col = "; ".join(item.get("notes") or []) or "—"
        lines.append(f"| {agent} | {cli_col} | {model_col} | {effort_col} | {note_col} |")

    claude_item = next((a for a in report["agents"] if a["agent"] == "claude"), None)
    if claude_item and claude_item.get("model_settings"):
        lines.append("")
        lines.append("### Claude Per-Model Settings")
        for model_name, cfg in sorted(claude_item["model_settings"].items()):
            lines.append(f"- `{model_name}`: `{json.dumps(cfg, ensure_ascii=False)}`")

    orca = report["orca"]
    lines.append("")
    lines.append(f"## Orca Live State (`{orca['status']}`)")
    if orca.get("agents"):
        lines.append("")
        lines.append("### Active Orca Agents")
        lines.append("| Agent | Kind | State | Workspace | Title |")
        lines.append("| --- | --- | --- | --- | --- |")
        for a in orca["agents"]:
            lines.append(
                f"| {a.get('agent') or '—'} | {a.get('kind') or '—'} | {a.get('state') or '—'} | {a.get('workspace') or '—'} | {a.get('title') or '—'} |"
            )
    if orca.get("workers"):
        lines.append("")
        lines.append("### Supervised Orchestration Workers")
        lines.append("| Dispatch | Agent | Status | Terminal | Explicit Model | Explicit Effort |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for w in orca["workers"]:
            lines.append(
                f"| {w.get('dispatchId') or '—'} | {w.get('agent') or '—'} | {w.get('status') or '—'} | {w.get('terminalState') or '—'} | {w.get('explicit_model') or 'default'} | {w.get('explicit_effort') or 'default'} |"
            )
    elif orca["status"] == "ok":
        lines.append("")
        lines.append("- No active or recorded supervised workers in scope.")

    if orca.get("notes"):
        lines.append("")
        lines.append("### Caveats & Unverified")
        for note in orca["notes"]:
            lines.append(f"- {note}")

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Inspect model and reasoning-effort settings across installed coding agents (read-only)."
    )
    parser.add_argument("--cwd", default=os.getcwd(), help="Working directory for project-level config lookup.")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of Markdown.")
    parser.add_argument("--skip-orca", action="store_true", help="Skip live Orca inspection.")
    args = parser.parse_args()

    cwd = Path(args.cwd).resolve()
    agents: list[dict[str, Any]] = [
        inspect_antigravity(),
        inspect_codex(cwd),
        inspect_claude(cwd),
    ]
    gemini = inspect_gemini_cli()
    if gemini is not None:
        agents.append(gemini)

    orca = (
        {"status": "skipped", "agents": [], "workers": [], "notes": []}
        if args.skip_orca
        else inspect_orca()
    )

    report = {
        "cwd": str(cwd),
        "agents": agents,
        "orca": orca,
    }

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(render_markdown(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
