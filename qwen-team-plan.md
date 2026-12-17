# `qwen-team` Implementation Blueprint — Hardened v2 (`C:\Qwen\qwen-team-plan.md`)

> **Execution Prompt for Implementing Agent:**
> Implement the complete `qwen-team` single-GPU multi-agent coding pipeline in `C:\Qwen` strictly following this hardened v2 specification.
> Do not ask clarifying questions unless a blocking external failure occurs. Inspect existing files (`C:\Qwen\agents\qwen_agent.py`, `C:\Qwen\agents\qwen_mcp.py`, `C:\Qwen\run-qwen4-server.ps1`, `C:\Qwen\run-qwen38-flash-next-server.ps1`, `C:\Qwen\stop-qwen.cmd`, `C:\Qwen\switch-model.cmd`, `C:\Qwen\switch_qwen.cmd`) before editing, make minimal clean changes, write all new files in UTF-8 without BOM, and verify every step via `py_compile`, unit tests, and CLI checks.

---

## 1. Environment & Verified Baseline Facts (`ATA-MA-WD2633`)

- **OS / Shell / Hardware:**
  - Windows 11 Enterprise (Domain-joined), Windows PowerShell 5.1 (never pipe `Get-Content | Set-Content -Encoding utf8`; always write UTF-8 without BOM).
  - Single GPU: `NVIDIA RTX 5000 Ada Generation` (`32,760 MiB` VRAM, WDDM) + `64 GB` System RAM.
  - Windows Firewall is disabled across profiles on `ATA-MA-WD2633` — **all unattended/team servers MUST bind `127.0.0.1` by default** unless `--lan` + API key / token auth is explicitly passed.
  - **Shared GPU Contender (`PLIM` Stack):** `C:\Users\Public\PLIM\dev_scripts\run_plim_gpu.ps1` supervises `C:\Users\Public\PLIM\tools\ollama\ollama.exe` (`127.0.0.1:11434`), holding ~30 GB VRAM when active. Never kill `ollama.exe` alone (its supervisor immediately respawns it); note that `C:\Qwen\switch_qwen.cmd vscode` stops PLIM **but also starts legacy `C:\llamacpp\start-qwen.ps1` on `:8080`**, which conflicts with `start-llama-swap.cmd`. Detect `run_plim_gpu.ps1` / `:11434` in `doctor` and instruct stopping the PLIM supervisor cleanly (or running `switch_qwen.cmd vscode` followed by `C:\Qwen\stop-qwen.cmd --quiet` before `start-llama-swap.cmd`).
- **Workspace Root:** `C:\Qwen`
- **Verified Binaries & Exact Invocations:**
  - **Python Executable Resolution (Critical on Windows 11):** Bare `python` in `PATH` hits the broken Microsoft Store stub `%LOCALAPPDATA%\Microsoft\WindowsApps\python.exe`. All `.cmd` wrappers and verification commands MUST resolve Python in priority order, explicitly skipping any path containing `WindowsApps`:
    1. `QWEN_PYTHON` env var (if set and exists)
    2. `C:\actions-runner\python\python.exe` (Python 3.11.15 — works both inside and outside sandbox)
    3. `%USERPROFILE%\.local\bin\python3.14.exe`
    4. `shutil.which("python")` (only if `"WindowsApps"` not in path)
  - **`llama-server.exe`:** `C:\Qwen\bin\llama-server.exe` (`llama.cpp` b13002 CUDA 12.4)
  - **`llama-swap.exe`:** `C:\Qwen\bin\llama-swap.exe` *(download in Step 1 if absent)*
  - **`codex` CLI (`codex-cli 0.174.0`):** `%APPDATA%\npm\codex.cmd`
    - **Verified `0.174.0` syntax (`--full-auto` was removed in `0.174.0` and errors out — NEVER pass `--full-auto`; verify `--sandbox workspace-write` alongside `--approve-for-me` does not conflict in `0.174.0` and omit `--sandbox` if `--approve-for-me` already enforces it):**
      `codex.cmd exec --cd <ws> --sandbox workspace-write --approve-for-me --ephemeral --add-dir <worktree_gitdir> --output-last-message <run_dir>\codex_last.md -`
    - Pass prompt on stdin encoded as `UTF-8` with env `PYTHONUTF8=1`, `GIT_OPTIONAL_LOCKS=0`, `HTTP_PROXY=http://127.0.0.1:8789`, `HTTPS_PROXY=http://127.0.0.1:8789`, `NO_PROXY=127.0.0.1,localhost,::1`.
  - **`gh` CLI:** Resolve via `shutil.which("gh")` with fallback to `C:\Users\Public\PLIM\tools\gh\bin\gh.exe`.
  - **Corporate Smart Proxy (AIGW Relay):** `http://127.0.0.1:8789`.
    - **Localhost Proxy Bypass Rule:** Windows WinINET `<local>` only bypasses dotless hostnames (`localhost`), **NOT** `127.0.0.1`! In Python `_http_json()`, whenever the target URL host is `127.0.0.1`, `localhost`, or `::1`, use `urllib.request.build_opener(urllib.request.ProxyHandler({}))` so local `:8080` LLM calls NEVER leak into `:8789`.
- **Local Models (`C:\Qwen\models\`):**
  1. **Planner / Triage / Reviewer:** `Qwen4-35B-A3B` (`C:\Qwen\models\Qwen4-35B-A3B-GGUF\Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf`, 3 shards, 256K ctx, ~29.0 GB VRAM, MTP + mmproj + multilingual-fix LoRA)
  2. **Coder:** `Qwen3.8-Flash-Next` (`C:\Qwen\models\Qwen3.8-Flash-Next-GGUF\Qwen3.8-Flash-Next-UD-IQ3_XXS-00001-of-00004.gguf`, 4 shards, 125B MoE, 64K ctx, ~28.4 GB VRAM + ~17 GB RAM)
  3. **Tester:** `Qwen3.8-27B` (`C:\Qwen\models\Qwen3.8-27B-GGUF\Qwen3.8-27B-UD-Q4_K_M.gguf`, `16564259744` bytes, 128K ctx, ~19.2 GB VRAM)

---

## 2. Approved Architecture — Option B (Hardened v2)

### 2.1 Pipeline Flow & Bounded State Machine

```mermaid
flowchart TD
    IN["Task / Queue Item"] --> PRE["0. Preflight Doctor + Atomic GPU Lock\n+ Clean Worktree (<git-common-dir>/qwen-worktrees/qwen-<id>)"]
    PRE --> PLAN["1. Planner (Read-Only Tools)\n(Qwen4-35B-A3B -> plan.json)"]

    PLAN -->|"Physical Limit Only:\npython_est_tokens > 48K OR --start-codex"| ESC["Escalate: Codex CLI\n(workspace-write + --add-dir worktree_gitdir)"]
    PLAN -->|"Local-First Always"| CODE["2. Coder (Write Scoped to allowed_files)\n(Qwen3.8-Flash-Next)"]

    CODE -->|"git diff + coder_report"| TEST["3. Tester (Scoped to test globs)\n(Qwen3.8-27B, fallback Qwen4)"]
    TEST -->|"passed == true\n& anti-cheat pass"| REV["4. Reviewer (Read-Only Tools)\n(Qwen4-35B-A3B)"]
    TEST -->|"fail (cycle_attempt < 2\n& new error_fingerprint)"| CODE
    TEST -->|"fail >= 2 OR repeated error\nOR Coder max_iter"| TRIAGE["1b. Triage & Replan Gate\n(Qwen4-35B-A3B)"]

    TRIAGE -->|"replan_count == 0 AND plan_gap\nAND structural diff -> Reset Worktree"| CODE
    TRIAGE -->|"replan_count >= 1 OR beyond_local\nOR unchanged plan -> Snapshot (+ Reset if plan_gap)"| ESC

    ESC -->|"Deterministic Validation\n+ Anti-CheatScanner"| POST_ESC_REV["4b. Post-Codex Final Review\n(Qwen4-35B-A3B, Warm in VRAM)"]
    POST_ESC_REV -->|"APPROVE & validation passed"| GUARD
    POST_ESC_REV -->|"Not approved OR validation failed"| HOLD["Hold Local Branch + Summary\n(Never loop back to Local Coder)"]

    REV -->|"APPROVE"| GUARD["5a. Secret Scan + Blast Radius Guard\n+ Protected-Branch Check"]
    REV -->|"REVISE (review_rev_count < 1)"| CODE
    REV -->|"REVISE (review_rev_count >= 1)"| HOLD
    REV -->|"ESCALATE (blocking bug & codex_calls == 0)\n-> Snapshot (Keep usable diff)"| ESC
    REV -->|"ESCALATE (codex_calls >= 1)"| HOLD

    GUARD -->|"Pass"| PR["5b. Idempotent Commit + Push qwen/<id>\n+ gh pr create --draft"]
    GUARD -->|"Guard Triggered"| HOLD
```

### 2.2 Anti-Eager Escalation, Anti-Loop, & State-Hygiene Rules
1. **No Subjective Pre-Escalation:** Round 1 **always** runs Local-First unless:
   - Python-computed context estimate `python_estimated_tokens > 48000` (computed deterministically from `sum(file_size_bytes for f in plan.allowed_files if exists) / 3.5 + 6000`, taking `max(python_estimated_tokens, plan.estimated_context_tokens)` only when actual referenced files on disk exceed `120 KB`), OR
   - User passed `--start-codex`.
2. **Hard Loop Caps (enforced strictly in Python Orchestrator, never by LLM):**
   - `max_code_attempts_per_plan = 2` (resets to `0` only on the single permitted `REPLAN`; `REVISE` from Reviewer gets `1` focused Coder->Tester pass)
   - `max_replan = 1` (total across the entire run)
   - `max_review_revisions = 1` (total across the entire run — closes `REV -> CODE -> TEST -> REV` infinite loop)
   - `max_codex_calls = 1` (total across the entire run)
3. **Post-Codex One-Way Gate (No Regression to Local Coder):**
   - Once `ESC (Codex CLI)` runs, **never** route back to `Stage 2: Coder` or re-invoke `ESC`.
   - Orchestrator runs deterministic `validation_command` (via `RunCommand` policy) + `Test-Cheating Guard`, then invokes `4b. Post-Codex Final Review` (`Qwen4-35B-A3B`, still hot in VRAM!). If approved and validation passed -> `Stage 5a/5b`; otherwise -> `HOLD` local branch cleanly for human inspection.
4. **Confirmation-Bias Guard in `1b. Triage`:**
   - Triage returns structured JSON: `root_cause_category` (`"plan_gap"` | `"implementation_bug"` | `"beyond_local_capability"`), `decision` (`"REPLAN"` | `"ESCALATE"`), `updated_plan`, and `root_cause_summary`.
   - `REPLAN` is permitted **only if** `replan_count == 0` AND `root_cause_category == "plan_gap"` AND `updated_plan` structurally differs from `plan.json` (canonical hash of normalized `allowed_files` + `subtasks` differs). Otherwise, force escalation to `ESC` (or `HOLD` if `--local-only`).
5. **Selective Worktree Reset Before `REPLAN` vs `ESC`:**
   - Before **`REPLAN`**, always save `<run_dir>/abandoned_attempt_<n>.diff` and run `git -C <ws> reset --hard <base_sha>` + `git -C <ws> clean -fd` so broken edits from a wrong plan never contaminate the new plan.
   - Before **`ESC (Codex CLI)`**, always save `<run_dir>/pre_codex_attempt_<n>.diff`. Reset to `<base_sha>` **only** when `root_cause_category == "plan_gap"` or `reset_before_codex: true` (corrupted/off-track diff); when `root_cause_category == "implementation_bug"` (or escalated from Reviewer), **keep the current worktree edits** so Codex CLI fixes the remaining bug directly instead of rewriting from scratch.
6. **Role-Scoped Tool Schemas & Thinking Budgets:**
   - **Planner / Triage / Reviewer (`Qwen4-35B-A3B`):** Receive **`READONLY_TOOL_SCHEMAS`** (`Read`, `ListFiles`, `Grep`, `done` — **no** `Write`, `Edit`, or `RunCommand`) so Planner inspects real repository paths before outputting `plan.json` without any risk of mutating files. Final JSON extraction calls use `max_tokens=8192`, `reasoning_effort="low"`, `response_format={"type": "json_object"}` (with graceful fallback), and strip `<think>...</think>` + ```` ```json ```` fences so `<think>` tokens never starve the JSON body.
   - **Coder (`Qwen3.8-Flash-Next`):** Full `TOOL_SCHEMAS`, writes strictly restricted to `plan.allowed_files`.
   - **Tester (`Qwen3.8-27B` / fallback `Qwen4-35B-A3B`):** Full `TOOL_SCHEMAS`, writes restricted by `allowed_file_globs` to test files only (`**/test_*`, `**/*_test.*`, `**/*.test.*`, `**/*.spec.*`, `**/tests/**`). If Tester modifies/creates a new test that fails while existing baseline tests pass, record `new_test_files` in `test_report` and temporarily include them in Coder's `allowed_files` (or allow Triage to inspect test validity) so blame inversion cannot trap Coder.
7. **Hot-VRAM Advantage & Pre-Warm Separation:**
   - `Qwen4-35B-A3B` has `ttl: 900` in `llama-swap.yaml`, keeping it warm in VRAM throughout Codex CLI cloud execution (`0` VRAM).
   - Separate model loading from generation: before entering any stage's LLM loop under `llama-swap`, call `prewarm_model(base_url, model_alias, timeout=300)` (`max_tokens=1` minimal ping if `/running` does not already list `model_alias`, plus 2s WDDM settle delay when swapping) so `Qwen3.8-Flash-Next`'s 90–210s load time never eats into `_call_chat()`'s generation timeout.

---

## 3. Windows 11 + Single-GPU Production Essentials

1. **Junction-Free Worktree & Dependency Bootstrap:**
   - Resolve `<git_common_dir>` via `git -C <repo> rev-parse --git-common-dir` and `<base_ref>` via `origin/<default_branch>` (falling back to `HEAD` if offline/no-remote, or explicit `--base <ref>`).
   - Place worktrees at `<git_common_dir>/qwen-worktrees/qwen-<run-id>` on branch `qwen/<run-id>` (keeps `<repo>` working tree 100% clean and avoids breaking on `<ws>/.git` being a file rather than a directory!).
   - **NEVER create `mklink /J` junctions to `<repo>\.venv` or `<repo>\node_modules` inside the worktree** (prevents accidental `pip`/`npm`/`rmtree` corruption of the user's main environment). Instead, pass an augmented `env` dict to `RunCommand` / validation subprocesses injecting `VIRTUAL_ENV=<repo>\.venv`, prepending `<repo>\.venv\Scripts` (or `venv\Scripts`) and `<repo>\node_modules\.bin` to `PATH`, and setting `NODE_PATH=<repo>\node_modules`.
   - When `--no-worktree` is requested: **fail-closed** if `git status --porcelain` is dirty or current branch matches a protected branch (`main`, `master`, `develop`, `release/*`), creating branch `qwen/<run-id>` first before modifying anything.
2. **Windows Process-Tree Termination (`_run_process_tree`):**
   - Never use `subprocess.run(..., capture_output=True, timeout=...)` directly for untrusted commands or `codex.cmd` on Windows (orphaned child `pytest`/`node`/`python` processes hold stdout/stderr pipes open and hang `communicate()` forever!).
   - Spawn with `subprocess.Popen(..., creationflags=subprocess.CREATE_NEW_PROCESS_GROUP, stdout=PIPE, stderr=PIPE)` using reader threads; on timeout, run `taskkill.exe /F /T /PID <pid>` before joining reader threads.
3. **64K Context Sliding-Window Compaction:**
   - In `qwen_agent.run_coding_task()`, track total character length of `messages`. When `total_chars > 140_000` (~40K tokens, safe below `Qwen3.8-Flash-Next`'s `65,536` ceiling), replace older `role == "tool"` message bodies (keeping system prompt, user task, and the 4 most recent tool results intact) with `[compacted earlier tool output — re-read file if needed]`. Also catch `urllib.error.HTTPError` `400` (`exceed_context_size`) and trigger immediate compaction + 1 retry.
4. **Scoped Anti-Reward-Hacking / Test-Cheating Guard:**
   - Inspect `git diff` **scoped strictly to test files** (`test_*`, `*_test.*`, `*.test.*`, `*.spec.*`, `tests/**`).
   - Block newly added skip/disable markers (`@pytest.mark.skip`, `pytest.skip(`, `unittest.skip`, `test.skip(`, `it.skip(`, `describe.skip(`, `xit(`, `xdescribe(`) or test files where all `assert` / `expect(` statements were removed (net assertions in modified test hunks dropped to `0` without replacement), avoiding false positives on `@pytest.mark.parametrize` consolidation or production `src/` edits.
5. **Windows-Safe Atomic File Writes & Atomic GPU Lock:**
   - `atomic_write_json(path, data)`: writes UTF-8 (no BOM) to `path.with_suffix(".tmp.<pid>.<tid>")` and calls `os.replace()` inside a 6-attempt retry loop (`0.03s -> 0.25s` backoff on `PermissionError` / `WinError 5`) so concurrent Web UI readers never crash the orchestrator.
   - `C:\Qwen\.gpu.lock`: acquired exclusively via `os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)` containing JSON `{"pid": pid, "create_time": proc_create_time, "holder": "qwen-team", "run_id": ..., "started_at": ...}`. Stale detection verifies **both** PID liveness AND process creation timestamp (`ctypes` Win32 `OpenProcess` + `GetProcessTimes`, or `Get-CimInstance Win32_Process`) to defeat Windows PID recycling.
   - `qwen_agent.ensure_server_running()` also checks `C:\Qwen\.gpu.lock` (unless `os.getenv("QWEN_TEAM_OWNER_PID") == str(os.getpid())` or `QWEN_TEAM_CHILD == "1"`), raising a clear `RuntimeError("GPU is locked by active qwen-team run ...")` so concurrent MCP `qwen_ask` / `qwen_code_task` calls cannot trigger `llama-swap` VRAM thrashing mid-run!
6. **Worktree & Run Cleanup (`qwen-team.cmd clean`) & Overnight Batch Queue (`qwen-team.cmd queue <tasks.jsonl>`):**
   - `clean`: prunes `<git_common_dir>/qwen-worktrees/qwen-*` and `.qwen-team/runs/*` (`--older-than 7d`, `--keep 10`) safely via `git worktree remove --force` + `git worktree prune` (skipping any active locked `run_id`).
   - `queue`: runs tasks sequentially under a single continuous GPU session (or per-task lock), isolating failures per task and writing `.qwen-team/digest-<timestamp>.md`.

---

## 4. Preflight (`doctor`) & Fallback Matrix

### 4.1 `qwen-team.cmd doctor --cwd <repo>` (Runs once before `run`, NEVER inside 2s UI polling)
1. **GPU, Warm-VRAM, & `PLIM` Contender Check (`nvidia-smi`):**
   - Query free VRAM + per-process GPU usage (or check if `llama-swap` / `llama-server` from `C:\Qwen\bin` currently holds VRAM).
   - Compute `effective_free_mib = free_mib + qwen_managed_vram_mib`. Require `effective_free_mib >= 24500` MiB (so a warm `Qwen4-35B-A3B` holding ~29 GB inside `llama-swap` **passes** `doctor`!).
   - Detect `run_plim_gpu.ps1` / `ollama.exe` (`127.0.0.1:11434`); if holding VRAM such that `effective_free_mib < 24500`, fail with explicit remediation: `Stop the PLIM Ollama supervisor cleanly (or run "C:\Qwen\switch_qwen.cmd vscode" followed by "C:\Qwen\stop-qwen.cmd --quiet") before starting llama-swap.`
2. **Runtime (`127.0.0.1:8080`):** Check `llama-swap` `GET /running` (via no-proxy opener); if down, verify `C:\Qwen\bin\llama-server.exe` + fallback `.ps1` scripts exist.
3. **Model Files (all 3 profiles):** Verify exact shard sizes and absence of `.aria2` partial files (`Qwen4-35B-A3B`, `Qwen3.8-Flash-Next`, `Qwen3.8-27B`; if `Qwen3.8-27B` missing, report warning that Tester will auto-fallback to `Qwen4-35B-A3B`).
4. **Codex CLI & Proxy (`127.0.0.1:8789`):** Verify `%APPDATA%\npm\codex.cmd` exists and TCP connect to `127.0.0.1:8789` succeeds (warn-only in `--local-only` mode).
5. **Git & `gh` Auth:** Reject UNC paths (`\\...`); verify `<repo>` is a git repo, check `origin` remote, and run `gh auth status` (warn-only if `--no-pr`).
6. **GPU Lock (`C:\Qwen\.gpu.lock`):** Inspect lock status (`read_only=True` when called from status inspection; clean stale lock atomically **only** inside `acquire_gpu_lock()` when PID is dead or `create_time` mismatches).

### 4.2 Failure & Fallback Matrix

| Failure Point | Automatic Fallback Behavior |
| :--- | :--- |
| `llama-swap` not running / crashes | Fallback to `qwen_agent.ensure_server_running()` direct `llama-server.exe` swap (`QWEN_TEAM_CHILD=1`). |
| `Qwen3.8-27B` missing / incomplete / OOM | Fallback Tester role to **`Qwen4-35B-A3B`** (`tester_fallback: "qwen4"` recorded in `state.json`). |
| `Qwen3.8-Flash-Next` (125B) OOM / swap failure | Retry pre-warm once after 3s WDDM settle; if still failing -> reset worktree -> `1b. Triage (Qwen4)` -> Codex CLI (or `Qwen4` Coder if `--local-only`). |
| HTTP `400` context-size exceeded in tool loop | Immediately compact older `role: "tool"` messages in `run_coding_task()` and retry turn once. |
| Malformed / empty JSON from Planner/Triage/Reviewer | Strip `<think>` & fences; if invalid, 1 JSON-repair turn (`max_tokens=8192`, `reasoning_effort="off"`); if still invalid -> save raw output & checkpoint pause for `resume`. |
| Codex CLI / Proxy `8789` / `429` failure | Preserve branch + worktree + redacted `codex_handoff.md` + `state.json` -> exit non-zero cleanly for `qwen-team.cmd resume`. |
| `git push` or `gh pr create --draft` fails | Track `publish_state` (`committed_sha`, `pushed`, `pr_url`) in `state.json` -> `resume --run-id <id>` skips `git commit` if already committed and retries only push/PR. |
| Power loss / Ctrl+C / Time budget / `STOP` latch | Atomic checkpoint saved after every stage in `state.json` -> continue via `qwen-team.cmd resume --run-id <id>`. |

---

## 5. Unattended Security & Containment (6 Hardened Layers)

1. **Workspace, UNC Block, & Branch Isolation:**
   - Reject any UNC path (`\\server\share` or `//server/share`) across CLI, MCP, and Web UI to prevent Windows Domain NetNTLMv2 SMB credential leaks.
   - Default `--worktree` runs inside `<git_common_dir>/qwen-worktrees/qwen-<run-id>` on branch `qwen/<run-id>`.
   - Path jail: all `Read`/`Write`/`Edit`/`ListFiles`/`Grep` and `ask_qwen(file_paths=..., workspace_dir=...)` paths must resolve inside `<ws>`.
   - Protected branches (`main`, `master`, `develop`, `release/*`): **never** commit, push, or force-push; PRs are **always** `--draft`.
2. **Unified Shell Command Policy (`C:\Qwen\qwen-team-policy.json`):**
   - **Single Enforcement Gate:** Both `RunCommand` tool calls **AND** `validation_command` in `qwen_agent.run_coding_task()` MUST pass through the exact same `validate_shell_command()` policy check and `audit_hook` before execution!
   - **Metacharacter & Inline-Eval Block (when `shell_allowlist` is active):** Reject command chaining / subexpression operators (`;`, `|`, `&`, `` ` ``, `$(`, `>`, `<`, `\r`, `\n`) and block arbitrary inline script execution flags (`python -c`, `py -c`, `python -m pip`, `python -m http.server`, `node -e`, `node --eval`, `node -p`, `npx -y`, `powershell`, `pwsh`, `cmd /c`, `cmd.exe`).
   - **Hard Blocklist (always rejected):** `Invoke-WebRequest`, `iwr`, `Invoke-RestMethod`, `irm`, `curl`, `wget`, `iex`, `Invoke-Expression`, `Start-Process`, `reg `, `sc.exe`, `schtasks`, `netsh`, `npm publish`, `gh pr merge`, `git push`, `git reset --hard`, `git clean -fdx`, `rm -rf`, `Remove-Item -Recurse`, and any argument referencing `.ssh`, `.aws`, `.codex`, `.gemini`, `.env`, `gateway.key`.
   - **Dev/Test Allowlist (default ON for unattended runs):** Tokenized command argv0 + subcommand match for `pytest`, `python -m pytest`, `python -m unittest`, `python -m py_compile`, `py -m pytest`, `py -m unittest`, `pip list`, `pip show`, `node --check`, `npm test`, `npm run test`, `npm run lint`, `npm run build`, `npx vitest`, `npx jest`, `npx tsc`, `npx eslint`, `git status`, `git diff`, `git log`, `git show`, `go test`, `cargo test`, `cargo check`, `dotnet test`, `dotnet build`, `ruff`, `mypy`. Per-command timeout: `120s` (with `taskkill /F /T` tree kill).
3. **Secret Protection & Scanning:**
   - Precise filename blocklist (blocks actual secret files without false-blocking `test_secrets.py`): `(^|[\\/])\.env($|\.)`, `\.(pem|key|pfx|p12|kdbx|jks)$`, `(^|[\\/])id_(rsa|ed25519|ecdsa)`, `(^|[\\/])(\.npmrc|\.pypirc|\.netrc|\.git-credentials|gateway\.key|auth\.json|token\.json)$`, `(^|[\\/])\.git([\\/]|$)`.
   - Pre-Codex `--no-worktree` Guard: if `--no-worktree` is active and any blocked secret file exists in `<ws>`, refuse cloud Codex escalation (`fail-closed`) so Codex CLI cannot read local `.env` files to the cloud.
   - Pre-Commit & Pre-Codex Content Regex Scanner on `git diff --cached` and `codex_handoff.md`: `sk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}`, `gh[pousr]_[A-Za-z0-9]{30,}`, `github_pat_[A-Za-z0-9_]{30,}`, `glpat-[A-Za-z0-9_-]{20,}`, `hf_[A-Za-z0-9]{25,}`, `AIza[0-9A-Za-z_-]{35}`, `AKIA[0-9A-Z]{16}`, `eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}`, `-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----`, `(?i)(?:AccountKey|SharedAccessSignature|password|pwd|api[_-]?key|client[_-]?secret)\s*[:=]\s*['"]?[^\s'";]{8,}`, `://[^/\s:@]+:[^/\s@]+@`. Abort push on staged match; redact before Codex handoff.
4. **Codex CLI Containment (`codex-cli 0.174.0`):**
   - Run exclusively with: `codex.cmd exec --cd <ws> --sandbox workspace-write --approve-for-me --ephemeral --add-dir <worktree_gitdir> --output-last-message <run_dir>\codex_last.md -` (omit `--add-dir` only when `--no-worktree`), timeout `900s` (with `taskkill /F /T` tree kill), max `1` invocation per run. Never pass `--dangerously-bypass-approvals-and-sandbox` or `--full-auto`.
5. **Web UI & `llama-swap` Localhost/CSRF Security:**
   - `start-llama-swap.cmd` binds `127.0.0.1:8080` by default (passing `--lan` binds `0.0.0.0:8080` only if `QWEN_API_KEY` is set).
   - `qwen_team_ui.py` binds `127.0.0.1:8088` by default and **always** generates a 32-byte random `ui_token` on startup (or uses `--token`), embeds it in the served `GET /` page, and enforces on every `POST`/`DELETE`:
     1. Valid `X-Qwen-Token` (or `Authorization: Bearer`) matching `ui_token` via `hmac.compare_digest`,
     2. `Content-Type` starting with `application/json`,
     3. `Host` / `Origin` matching the bound host:port (blocks drive-by browser CSRF & DNS rebinding RCE!).
6. **Kill-Switch, Blast Radius Guard, & Full Audit Trail:**
   - `--max-minutes` budget (default `45` min) + Emergency STOP Latch `C:\Qwen\STOP` checked before every stage and inside tool loops.
   - Blast Radius Guard: if `git diff --numstat <base_sha>..HEAD` exceeds `2000` changed lines or `> 5` deleted files, skip push/PR and route to `HOLD`.
   - Append structured JSONL events to `<run_dir>/audit.jsonl` (timestamp, stage, model, tool/command, exit_code, files_changed, policy_decision).

---

## 6. Ordered Implementation Steps

### Step 1: Install `llama-swap.exe` & Verify `Qwen3.8-27B` GGUF (`BypassSandbox: true` ONLY for network download if missing)
1. **Download `llama-swap.exe`:**
   - Check if `C:\Qwen\bin\llama-swap.exe` exists; if not, download latest Windows `amd64` zip via `C:\Users\Public\PLIM\tools\gh\bin\gh.exe release download -R mostlygeek/llama-swap -p "*windows*amd64*.zip" -D $env:TEMP` (or `curl.exe -L --ssl-no-revoke -x http://127.0.0.1:8789` against `https://github.com/mostlygeek/llama-swap/releases/latest`) -> extract `llama-swap.exe` to `C:\Qwen\bin\llama-swap.exe` -> run `C:\Qwen\bin\llama-swap.exe --version` and `--help` to confirm supported YAML schema keys.
2. **Verify `Qwen3.8-27B-UD-Q4_K_M.gguf`:**
   - Confirm `C:\Qwen\models\Qwen3.8-27B-GGUF\Qwen3.8-27B-UD-Q4_K_M.gguf` exists (`16564259744` bytes, no `.aria2` file).
   - Create `C:\Qwen\download-qwen38-27b.ps1` (matching `download-qwen38-flash-next.ps1` `aria2c` pattern) as a reproducible helper; only execute it if the file is missing/incomplete.

### Step 2: Unified Serving Config, Stop/Start Scripts, & Policy File (Sandboxed)
1. **`C:\Qwen\llama-swap.yaml`:**
   - Verify exact keys supported by the installed `llama-swap.exe` (`healthCheckTimeout: 300`, `logLevel: info`).
   - `groups.gpu_exclusive`: `swap: true`, `exclusive: true`, `persistent: false`, `members: ["Qwen4-35B-A3B", "Qwen3.8-Flash-Next", "Qwen3.8-27B"]`.
   - `models`:
     - `Qwen4-35B-A3B`: `ttl: 900`, command matching `run-qwen4-server.ps1` (`--host 127.0.0.1 --port ${PORT}` + `-c 262144` + LoRA + mmproj + MTP).
     - `Qwen3.8-Flash-Next`: `ttl: 600`, command matching `run-qwen38-flash-next-server.ps1` (`--host 127.0.0.1 --port ${PORT}` + `-c 65536 -ngl auto --lazy-mode auto --fit on --fit-target 3072`).
     - `Qwen3.8-27B`: `ttl: 600`, `-m C:\Qwen\models\Qwen3.8-27B-GGUF\Qwen3.8-27B-UD-Q4_K_M.gguf --alias Qwen3.8-27B --host 127.0.0.1 --port ${PORT} -c 131072 -ngl 999 --lazy-mode auto --fit on --flash-attn on --jinja -ctk q8_0 -ctv q8_0 --reasoning-effort high`.
2. **Update `C:\Qwen\stop-qwen.cmd` & Create `C:\Qwen\start-llama-swap.cmd`:**
   - Update `stop-qwen.cmd` so it stops **both** `llama-swap` and `llama-server` processes cleanly and waits 2.5s for WDDM VRAM reclamation (preventing `:8080` port collisions!).
   - `start-llama-swap.cmd`: calls `stop-qwen.cmd --quiet`, binds `127.0.0.1:8080` by default (supports `--lan` -> `0.0.0.0:8080` when `QWEN_API_KEY` is defined).
3. **`C:\Qwen\run-qwen38-27b-server.ps1`:**
   - Standalone fallback PowerShell launcher matching `run-qwen4-server.ps1`.
4. **`C:\Qwen\qwen-team-policy.json`:**
   - Stores `escalation_policy` (`max_code_attempts_per_plan: 2`, `max_replan: 1`, `max_review_revisions: 1`, `max_codex_calls: 1`, `max_context_tokens: 48000`, `max_minutes: 45`), blast radius limits (`max_diff_lines: 2000`, `max_deleted_files: 5`), tokenized shell allowlist rules, shell blocklist regexes, test file globs, and secret scan regexes.

### Step 3: Harden & Extend `C:\Qwen\agents\qwen_agent.py` & `C:\Qwen\agents\qwen_mcp.py` (Sandboxed)
1. **`C:\Qwen\agents\qwen_agent.py`:**
   - Add `"qwen3.8-27b"` to `MODEL_PROFILES` (`alias: "Qwen3.8-27B"`, `script: ROOT_DIR / "run-qwen38-27b-server.ps1"`, `required_files: [("Qwen3.8-27B-UD-Q4_K_M.gguf", 16564259744)]`, `min_vram_mib: 18500`, `wait_seconds: 120`).
   - **No-Proxy Localhost Opener:** Update `_http_json()` to use `urllib.request.build_opener(urllib.request.ProxyHandler({}))` whenever the URL host is `127.0.0.1`, `localhost`, or `::1`.
   - **`llama-swap` Integration & Explicit Model Alias Fix:**
     - Add `is_llama_swap_running(base_url)` checking `GET {root}/running` (`timeout=2`).
     - Update `get_status()`: check `is_llama_swap_running()` first; when True, populate `llama_swap = True`, `running_models` from `/running`, `server_running = True`, and `model_alias` of the currently loaded model (if any) without calling `/props` or `/lora-adapters` when 0 models are loaded.
     - Update `ensure_server_running()`: check `C:\Qwen\.gpu.lock` (blocking foreign callers when locked by another PID unless `QWEN_TEAM_CHILD == "1"` or same owner PID). When `is_llama_swap_running()` is True, **never kill `llama-server`**, validate `is_profile_installed(prof)` if `prof != "auto"`, and return `{"server_running": True, "llama_swap": True, "model_alias": MODEL_PROFILES[prof]["alias"] if prof != "auto" else (loaded_alias or DEFAULT_MODEL)}`.
     - In `ask_qwen()` and `run_coding_task()`, when `model_profile != "auto"` and `model is None`, **always** set `active_model = MODEL_PROFILES[model_profile]["alias"]` directly so `llama-swap` receives the exact target model ID in `/v1/chat/completions`!
     - Add `prewarm_model(base_url, model_alias, timeout=300)` (when `llama-swap` is running and `model_alias` is not in `/running`, pause 2s if unloading another model for WDDM VRAM release, then send a `max_tokens=1` chat request with `timeout=timeout`).
     - Update `_call_chat()`: accept optional `response_format: dict | None = None`; retry once (after 3s) **only** on fast transient connection/HTTP `502`/`503` errors (never retry after a multi-minute read timeout!).
   - **Windows Process-Tree Runner & Unified Shell Policy:**
     - Add `_run_process_tree(cmd, cwd, timeout=120, env=None)` using `Popen` + `CREATE_NEW_PROCESS_GROUP` + `taskkill.exe /F /T /PID` on timeout.
     - Add `validate_shell_command(cmd, shell_allowlist=None, extra_blocked_patterns=None)` blocking metacharacters (`; | & ` $( > < \n`), inline eval (`python -c`, `node -e`, etc.), and blocklist regexes.
     - Route **both** `WorkspaceToolbox.execute("RunCommand", ...)` **and** `run_coding_task()`'s `validation_command` through `validate_shell_command()`, `_run_process_tree()`, and `audit_hook`!
   - **Role Scoping, UNC Guard, & 64K History Compaction:**
     - Block UNC paths (`raw_path.startswith("\\\\")` or `raw_path.startswith("//")`) in `_resolve_in_workspace()` and `ask_qwen()`.
     - Add `READONLY_TOOL_SCHEMAS` (`Read`, `ListFiles`, `Grep`, `done`).
     - Extend `WorkspaceToolbox` & `run_coding_task()` with `allowed_file_globs: list[str] | None = None`, `read_only: bool = False`, `system_prompt: str | None = None`, `shell_allowlist: list[str] | None = None`, `extra_blocked_patterns: list[str] | None = None`, `extra_env: dict[str, str] | None = None`, `stop_check: Callable[[], bool] | None = None`, and `audit_hook: Callable[[dict], None] | None = None`.
     - Add sliding-window compaction of older `role == "tool"` outputs when `messages` exceed `140,000` chars + HTTP `400` context-overflow recovery.
   - Update CLI `--profile` choices in `main()` to include `"qwen3.8-27b"`.
2. **`C:\Qwen\agents\qwen_mcp.py`:**
   - Add `"qwen3.8-27b"` to `model_profile` enums on `qwen_status`, `qwen_ask`, `qwen_code_task`.
   - Add `qwen_team_run` tool calling `qwen_team.run_pipeline(...)`.

### Step 4: Implement `C:\Qwen\agents\qwen_team.py` & `C:\Qwen\qwen-team.cmd` (Sandboxed)
Organize `qwen_team.py` into clean, testable units:
- `resolve_python_exe()` & `resolve_gh_exe()` & `resolve_codex_cmd()`
- `atomic_write_json()` (UTF-8 no BOM + `WinError 5` retry backoff)
- `GpuLock` context manager (`C:\Qwen\.gpu.lock` with `O_CREAT | O_EXCL` + Win32 process `create_time` verification)
- `load_policy()` (`C:\Qwen\qwen-team-policy.json`)
- `run_doctor(workspace_dir, check_remote=True, read_only_lock=True)` (Warm-VRAM aware `effective_free_mib >= 24500`, `PLIM` `run_plim_gpu.ps1` detector, shard verifier, proxy check, UNC guard)
- `prepare_worktree(repo_dir, run_id, use_worktree=True, base_ref=None)` (`<git_common_dir>/qwen-worktrees/qwen-<run-id>`, junction-free `extra_env` with `VIRTUAL_ENV`/`PATH`/`NODE_PATH`, dirty/protected-branch guard for `--no-worktree`)
- `reset_worktree_to_base(ctx, tag)` (archives diff -> `git reset --hard <base_sha>` + `git clean -fd`)
- `extract_json_object(text)` (strips `<think>...</think>`, markdown fences, parses balanced JSON object)
- `stage_plan(ctx)` (`Qwen4-35B-A3B` with `READONLY_TOOL_SCHEMAS` exploration + structured `plan.json` output, `max_tokens=8192`, `reasoning_effort="low"` + Python deterministic token size check)
- `stage_code(ctx, attempt)` (`Qwen3.8-Flash-Next` pre-warmed -> `coder_report_attempt_<n>.json` + `changes_attempt_<n>.diff`)
- `stage_test(ctx, attempt)` (`Qwen3.8-27B`, auto-fallback `Qwen4-35B-A3B`, scoped to `test_file_globs` -> `test_report_attempt_<n>.json` with `error_fingerprint` + scoped test-cheating diff check)
- `stage_triage(ctx)` (`Qwen4-35B-A3B` with `READONLY_TOOL_SCHEMAS` -> `triage_attempt_<n>.json`; enforces `max_replan == 1` + canonical structural diff; resets worktree before `REPLAN` or `plan_gap` escalation, keeps usable diff on `implementation_bug` escalation; writes redacted `codex_handoff.md`)
- `stage_codex_escalate(ctx)` (`--no-worktree` secret-file fail-closed check, snapshots diff and resets worktree only if `plan_gap` or `reset_before_codex`, runs `codex.cmd exec --cd <ws> --sandbox workspace-write --approve-for-me --ephemeral --add-dir <worktree_gitdir> --output-last-message <run_dir>\codex_last.md -` via `_run_process_tree(timeout=900)` with UTF-8 stdin & proxy `8789` + `NO_PROXY`, then runs policy-checked `validation_command` + test-cheating scanner)
- `stage_review(ctx, post_codex=False)` (`Qwen4-35B-A3B` with `READONLY_TOOL_SCHEMAS` -> `review.json` + `pr_body.md`; enforces `max_review_revisions = 1` and Post-Codex one-way `APPROVE` vs `HOLD` gate)
- `stage_publish_pr(ctx)` (Secret regex scan + Blast Radius check `<base_sha>..HEAD` + protected-branch check + selective `git add` of verified changed/created non-ignored files + idempotent `committed_sha -> pushed -> pr_url` steps via `gh pr create --draft`)
- `clean_runs(repo_dir, older_than_days=7, keep=10)` & `run_queue(queue_file, repo_dir)`
- `C:\Qwen\qwen-team.cmd`: resolves non-`WindowsApps` Python and forwards subcommands `run`, `resume`, `doctor`, `status`, `clean`, `queue`.

### Step 5: Hardened Local Web GUI (`C:\Qwen\agents\qwen_team_ui.py` + `C:\Qwen\start-qwen-team-ui.cmd`) (Sandboxed)
1. **`C:\Qwen\agents\qwen_team_ui.py`** (`ThreadingHTTPServer`, default bind `127.0.0.1:8088`, mandatory startup `ui_token` + `--token` override):
   - **Security Middleware on Every Request:**
     - Validate `Host` header matches bound host:port; block all UNC paths (`\\...`) in query/body params.
     - On all `POST` / `DELETE` endpoints: enforce `Origin` header match (when present), `Content-Type: application/json`, and `X-Qwen-Token` / `Authorization: Bearer` matching `ui_token` via `hmac.compare_digest`.
     - Guard `POST /api/runs`, `POST /api/runs/<run_id>/resume`, and `POST /api/queue` with an internal `threading.Lock` + `.gpu.lock` check, returning `HTTP 409 Conflict` immediately on double-submit or busy GPU.
   - **REST API Endpoints:**
     - `GET /` — Single-page dark dashboard (injects `ui_token` into JS config; polls lightweight `/api/status` every 3s).
     - `GET /api/status` — **Lightweight & Read-Only** (5s-cached `nvidia-smi`, `llama-swap /running`, read-only `.gpu.lock` state, `C:\Qwen\STOP` state, and recent runs from `C:\Qwen\.qwen-team-recent.json` — **NEVER spawns `gh auth status` or mutates `.gpu.lock`!**).
     - `POST /api/doctor` — Runs full `qwen_team.run_doctor(cwd)` on explicit user click.
     - `GET /api/runs/<run_id>?cwd=<repo>` — Full run detail (`state.json`, `plan.json`, `review.json`, tail of `audit.jsonl`, diffs, `pr_body.md`, Draft PR URL).
     - `POST /api/runs` — Launch background `qwen_team.py run` subprocess and return `run_id` / PID.
     - `POST /api/runs/<run_id>/resume` — Resume paused/failed run.
     - `POST /api/queue` — Launch sequential `qwen_team.py queue` batch run.
     - `POST /api/stop` & `DELETE /api/stop` — Set or clear `C:\Qwen\STOP` latch.
2. **`C:\Qwen\start-qwen-team-ui.cmd`:**
   - Resolves non-`WindowsApps` Python, launches `qwen_team_ui.py --host 127.0.0.1 --port 8088`, prints local URL, and opens browser if `--open` is passed.

### Step 6: Automated Unit & Security Regression Tests (Sandboxed)
1. **`C:\Qwen\agents\test_qwen_team.py`** (`unittest` with mocked LLM HTTP/agent calls, `codex`, and `gh`, using real temporary `git` repos):
   - **Happy Path:** `Plan (Read-Only) -> Code -> Test pass -> Review APPROVE -> Idempotent Draft PR`.
   - **Code-Test Retry:** `Test fail (attempt 1) -> Coder fix -> Test pass (attempt 2) -> Review APPROVE`.
   - **Option B Hardened Replan + Clean Reset:** `Test fail x2 -> Triage (plan_gap + different plan) -> Worktree reset cleans broken unallowed file -> Coder -> Test pass`.
   - **Confirmation-Bias & Loop Caps:**
     - `Triage` with identical plan OR `replan_count >= 1` forces `ESC (Codex CLI)` (verifying `--approve-for-me --ephemeral --add-dir` flags and **no** `--full-auto`).
     - `Reviewer` returning `"REVISE"` twice caps at `max_review_revisions = 1` and routes to `HOLD` (no infinite loop).
     - Post-Codex `Reviewer` returning `"REVISE"` or `"ESCALATE"` routes directly to `HOLD` (never back to Local Coder or second Codex call).
   - **Model Routing & `llama-swap` Safety:**
     - Verify `ask_qwen` / `run_coding_task` with `model_profile="qwen3.8-flash-next"` sends `"model": "Qwen3.8-Flash-Next"` even when `llama-swap` currently has `"Qwen4-35B-A3B"` loaded or `0` models loaded.
     - Verify `ensure_server_running()` does not kill `llama-server` when `llama-swap` is active, and blocks foreign callers when `.gpu.lock` is held by another live PID.
     - Verify `Qwen3.8-27B` fallback -> `Qwen4-35B-A3B` Tester.
     - Verify `doctor` Warm-VRAM math (`free_mib=3500` + `qwen_managed_vram=28500` = `32000 >= 24500` passes!).
   - **Security & Containment Guards:**
     - `validation_command` goes through `validate_shell_command()` (blocks `pytest; iwr ...`, `python -c ...`, `node -e ...`).
     - Secret scanner blocks push & redacts `codex_handoff.md` (including `sk-proj-`, JWT, `AccountKey=`), without false-blocking `test_secrets.py` filename.
     - UNC path (`\\evil\share`) rejected across `_resolve_in_workspace` and Web UI.
     - Scoped test-cheating detector blocks `@pytest.mark.skip` in `tests/test_app.py` while allowing `@pytest.mark.parametrize` consolidation and `src/app.py` edits.
     - `atomic_write_json` survives simulated `PermissionError` (`WinError 5`), and `C:\Qwen\STOP` halts pipeline.
   - **Web GUI (`qwen_team_ui.py`):**
     - Ephemeral port `0`: verify `GET /` & `GET /api/status` succeed without calling `gh auth status`; verify `POST /api/stop` **without** `X-Qwen-Token` or with cross-origin `Origin: https://evil.example` returns `HTTP 403`; verify `POST /api/stop` & `DELETE /api/stop` **with** valid `X-Qwen-Token` + `application/json` succeed.
2. **Run Sandboxed Verification Commands (must exit 0):**
   - `C:\actions-runner\python\python.exe -m py_compile C:\Qwen\agents\qwen_agent.py C:\Qwen\agents\qwen_mcp.py C:\Qwen\agents\qwen_team.py C:\Qwen\agents\qwen_team_ui.py C:\Qwen\agents\test_qwen_team.py`
   - `C:\actions-runner\python\python.exe -m unittest C:\Qwen\agents\test_qwen_team.py -v`

### Step 7: Integration Verification
1. Validate `C:\Qwen\llama-swap.yaml` syntax against `C:\Qwen\bin\llama-swap.exe` config check / YAML validator.
2. Run `C:\Qwen\qwen-team.cmd doctor --cwd C:\Qwen` and inspect JSON + human output (verifying `PLIM` / VRAM / shards / proxy detection).
3. Once PLIM is stopped cleanly (e.g., stopping `run_plim_gpu.ps1` / running `C:\Qwen\switch_qwen.cmd vscode` + `C:\Qwen\stop-qwen.cmd --quiet` so legacy `C:\llamacpp\start-qwen.ps1` does not hold `:8080`), run a live `--no-pr` smoke test on a temporary scratch git repo with `start-llama-swap.cmd` and `start-qwen-team-ui.cmd` (also verify `codex.cmd exec --approve-for-me` flag compatibility on `codex-cli 0.174.0`).
