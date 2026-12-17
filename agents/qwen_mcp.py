#!/usr/bin/env python3
"""
qwen_mcp.py - Zero-dependency MCP (stdio) server exposing local Qwen models as coding sub-agents
and the hardened qwen-team multi-agent pipeline.

Supports Qwen4-35B-A3B, Qwen3.8-Flash-Next, and Qwen3.8-27B across Antigravity,
VS Code Agents, and GitHub Copilot CLI.
"""

from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qwen_agent  # noqa: E402

SERVER_INFO = {"name": "qwen-coder", "version": "2.0.0"}

PROFILE_ENUM = ["auto", "qwen4", "qwen3.8-flash-next", "qwen3.8-27b"]

TOOLS: list[dict[str, Any]] = [
    {
        "name": "qwen_status",
        "description": (
            "Check local Qwen server health (llama-swap or direct llama-server: Qwen4-35B-A3B, "
            "Qwen3.8-Flash-Next, or Qwen3.8-27B), installed profiles, and GPU VRAM. Optionally start or switch model_profile."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "ensure_running": {
                    "type": "boolean",
                    "description": "If true, start or switch the server automatically when VRAM is free.",
                    "default": False,
                },
                "model_profile": {
                    "type": "string",
                    "enum": PROFILE_ENUM,
                    "description": "Model profile to check or ensure running.",
                    "default": "auto",
                },
            },
        },
    },
    {
        "name": "qwen_ask",
        "description": (
            "Ask local Qwen (Qwen4-35B-A3B, Qwen3.8-Flash-Next, or Qwen3.8-27B) a fast single-turn coding/SQL/refactor/review question "
            "(optionally attaching read-only file contents). Does not edit files."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "Prompt or coding question"},
                "system_prompt": {"type": "string", "description": "Optional system instruction"},
                "file_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional absolute file paths to include as read-only context",
                },
                "reasoning_effort": {
                    "type": "string",
                    "enum": ["off", "low", "high", "xhigh"],
                    "default": "low",
                },
                "model_profile": {
                    "type": "string",
                    "enum": PROFILE_ENUM,
                    "description": "Use 'auto', 'qwen4' (fast planner/reviewer), 'qwen3.8-flash-next' (125B coder), or 'qwen3.8-27b' (tester).",
                    "default": "auto",
                },
                "max_tokens": {"type": "integer", "default": 2048},
                "auto_start": {"type": "boolean", "default": True},
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "qwen_code_task",
        "description": (
            "Delegate a self-contained coding sub-task to local Qwen (Qwen4-35B-A3B, Qwen3.8-Flash-Next, or Qwen3.8-27B) "
            "inside a workspace directory. The worker reads files, applies edits/writes, runs tests/validation commands, "
            "and returns a summary with files_changed and validation results."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {
                    "type": "string",
                    "description": "Self-contained coding instructions with exact file paths and requirements",
                },
                "workspace_dir": {
                    "type": "string",
                    "description": "Absolute path to the project/workspace root directory",
                },
                "allowed_files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of files (relative to workspace_dir or absolute) the worker is allowed to modify",
                },
                "validation_command": {
                    "type": "string",
                    "description": "Optional PowerShell command to validate edits (e.g. pytest, npm test, node --check)",
                },
                "reasoning_effort": {
                    "type": "string",
                    "enum": ["off", "low", "high", "xhigh"],
                    "default": "low",
                },
                "model_profile": {
                    "type": "string",
                    "enum": PROFILE_ENUM,
                    "description": "Use 'auto', 'qwen4', 'qwen3.8-flash-next', or 'qwen3.8-27b'.",
                    "default": "auto",
                },
                "max_iterations": {"type": "integer", "default": 15},
                "auto_start": {"type": "boolean", "default": True},
            },
            "required": ["task", "workspace_dir"],
        },
    },
    {
        "name": "qwen_team_run",
        "description": (
            "Run the hardened single-GPU qwen-team multi-agent coding pipeline "
            "(Planner -> Coder -> Tester -> Triage/Replan or Codex Escalation -> Reviewer -> Draft PR) "
            "in an isolated git worktree."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "Feature or bug-fix task specification"},
                "workspace_dir": {"type": "string", "description": "Absolute path to target git repository"},
                "local_only": {"type": "boolean", "default": True, "description": "Keep execution local-only (default: true; set false or enable_codex=true to allow Cloud Codex)"},
                "enable_codex": {"type": "boolean", "default": False, "description": "Opt in to Cloud Codex escalation (disabled by default)"},
                "start_codex": {"type": "boolean", "default": False, "description": "Skip local coding and escalate directly to Codex CLI (requires enable_codex=true)"},
                "no_pr": {"type": "boolean", "default": True, "description": "Skip git push and gh pr create --draft (default: true; set false or enable_pr=true to push/create Draft PR)"},
                "enable_pr": {"type": "boolean", "default": False, "description": "Opt in to git push and GitHub Draft PR creation (disabled by default)"},
                "use_worktree": {"type": "boolean", "default": True, "description": "Run in isolated git worktree"},
                "base_ref": {"type": "string", "description": "Optional base git ref (default: origin/<default> or HEAD)"},
                "max_minutes": {"type": "integer", "default": 45},
                "codex_model": {
                    "type": "string",
                    "description": (
                        "Optional Codex model override when escalating "
                        "(e.g. gpt-6.3-astra, gpt-6.2-astra, gpt-6.2-sol, gpt-6.1-terra, gpt-6.1-sol, "
                        "gpt-6-astra, gpt-6-sol, gpt-6-luna, gpt-5.6-luna, gpt-6.2-sol-light)"
                    ),
                },
                "codex_reasoning_effort": {"type": "string", "enum": ["low", "medium", "high", "xhigh"]},
            },
            "required": ["task", "workspace_dir"],
        },
    },
    {
        "name": "qwen_team_resume",
        "description": "Resume a paused or stopped qwen-team pipeline run from its saved checkpoint.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "Run ID to resume"},
                "workspace_dir": {"type": "string", "description": "Absolute path to target git repository"},
            },
            "required": ["run_id", "workspace_dir"],
        },
    },
]


def _send(obj: dict[str, Any]) -> None:
    line = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
    sys.stdout.buffer.write(line)
    sys.stdout.buffer.flush()


def _ok(req_id: Any, result: Any) -> None:
    _send({"jsonrpc": "2.0", "id": req_id, "result": result})


def _err(req_id: Any, code: int, message: str) -> None:
    _send({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})


def _opt_int(args: dict[str, Any], key: str, default: int) -> int:
    val = args.get(key)
    return int(val) if val is not None else default


def _opt_bool(args: dict[str, Any], key: str, default: bool) -> bool:
    val = args.get(key)
    return bool(val) if val is not None else default


def _opt_str(args: dict[str, Any], key: str, default: str) -> str:
    val = args.get(key)
    return str(val) if val is not None else default


def _handle_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    try:
        if name == "qwen_status":
            ensure = _opt_bool(args, "ensure_running", False)
            prof = _opt_str(args, "model_profile", "auto")
            res = qwen_agent.ensure_server_running(profile=prof) if ensure else qwen_agent.get_status()
            return {"content": [{"type": "text", "text": json.dumps(res, indent=2, ensure_ascii=False)}]}

        if name == "qwen_ask":
            res = qwen_agent.ask_qwen(
                prompt=args["prompt"],
                system_prompt=args.get("system_prompt"),
                file_paths=args.get("file_paths"),
                reasoning_effort=_opt_str(args, "reasoning_effort", "low"),
                max_tokens=_opt_int(args, "max_tokens", 2048),
                auto_start=_opt_bool(args, "auto_start", True),
                model_profile=_opt_str(args, "model_profile", "auto"),
            )
            return {"content": [{"type": "text", "text": res["content"]}]}

        if name == "qwen_code_task":
            res = qwen_agent.run_coding_task(
                task=args["task"],
                workspace_dir=args["workspace_dir"],
                allowed_files=args.get("allowed_files"),
                validation_command=args.get("validation_command"),
                max_iterations=_opt_int(args, "max_iterations", 15),
                reasoning_effort=_opt_str(args, "reasoning_effort", "low"),
                auto_start=_opt_bool(args, "auto_start", True),
                model_profile=_opt_str(args, "model_profile", "auto"),
            )
            return {"content": [{"type": "text", "text": json.dumps(res, indent=2, ensure_ascii=False)}]}

        if name == "qwen_team_run":
            import qwen_team  # noqa: E402

            if "enable_codex" in args and args["enable_codex"] is not None:
                local_only = not bool(args["enable_codex"])
            else:
                local_only = _opt_bool(args, "local_only", True)
            if "enable_pr" in args and args["enable_pr"] is not None:
                no_pr = not bool(args["enable_pr"])
            else:
                no_pr = _opt_bool(args, "no_pr", True)

            res = qwen_team.run_pipeline(
                task=args["task"],
                workspace_dir=args["workspace_dir"],
                local_only=local_only,
                start_codex=_opt_bool(args, "start_codex", False),
                no_pr=no_pr,
                use_worktree=_opt_bool(args, "use_worktree", True),
                base_ref=args.get("base_ref"),
                max_minutes=_opt_int(args, "max_minutes", 45),
                codex_model=args.get("codex_model"),
                codex_reasoning_effort=args.get("codex_reasoning_effort"),
            )
            return {"content": [{"type": "text", "text": json.dumps(res, indent=2, ensure_ascii=False)}]}

        if name == "qwen_team_resume":
            import qwen_team  # noqa: E402

            res = qwen_team.resume_pipeline(
                workspace_dir=args["workspace_dir"],
                run_id=args["run_id"],
            )
            return {"content": [{"type": "text", "text": json.dumps(res, indent=2, ensure_ascii=False)}]}

        return {"isError": True, "content": [{"type": "text", "text": f"Unknown tool: {name}"}]}
    except Exception as exc:
        tb = traceback.format_exc()
        sys.stderr.write(f"[qwen-mcp] Tool '{name}' error: {tb}\n")
        sys.stderr.flush()
        return {"isError": True, "content": [{"type": "text", "text": f"Error: {exc}"}]}


def main() -> None:
    while True:
        raw = sys.stdin.buffer.readline()
        if not raw:
            break
        line = raw.decode("utf-8-sig", errors="replace").strip()
        if not line:
            continue

        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            sys.stderr.write(f"[qwen-mcp] Invalid JSON: {exc}\n")
            continue

        method = req.get("method")
        req_id = req.get("id")
        params = req.get("params") or {}

        # Notifications have no id
        if req_id is None:
            continue

        if method == "initialize":
            client_ver = params.get("protocolVersion", "2024-11-05")
            proto = client_ver if client_ver in ("2024-11-05", "2025-03-26", "2025-06-18") else "2024-11-05"
            _ok(
                req_id,
                {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {}},
                    "serverInfo": SERVER_INFO,
                },
            )
        elif method == "ping":
            _ok(req_id, {})
        elif method == "tools/list":
            _ok(req_id, {"tools": TOOLS})
        elif method == "tools/call":
            tool_name = params.get("name", "")
            tool_args = params.get("arguments") or {}
            _ok(req_id, _handle_tool(tool_name, tool_args))
        else:
            _err(req_id, -32601, f"Method not found: {method}")


if __name__ == "__main__":
    main()
