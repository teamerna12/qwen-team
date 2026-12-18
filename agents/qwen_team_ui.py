#!/usr/bin/env python3
"""
qwen_team_ui.py - Hardened local Web Dashboard for qwen-team (default: 127.0.0.1:8088).

Security controls:
  - Binds 127.0.0.1 by default (Windows Firewall is disabled on this host).
  - Generates a 32-byte random ui_token on startup (or uses --token).
  - Enforces Host header check on all requests, and Origin + Content-Type: application/json
    + X-Qwen-Token / Bearer auth (hmac.compare_digest) on all POST / DELETE requests.
  - Rejects UNC paths (\\... / //...) in all query and body parameters.
  - GET /api/status is strictly lightweight & read-only (5s-cached VRAM, never calls gh auth).
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qwen_agent  # noqa: E402
import qwen_team  # noqa: E402


DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>qwen-team Dashboard</title>
<style>
  :root { --bg:#f8fafc; --card:#ffffff; --border:#e2e8f0; --text:#0f172a; --muted:#64748b; --accent:#0284c7; --accent-hover:#0369a1; --ok:#16a34a; --warn:#d97706; --err:#dc2626; }
  * { box-sizing:border-box; }
  body { margin:0; font-family:system-ui,-apple-system,Segoe UI,sans-serif; background:var(--bg); color:var(--text); }
  header { padding:14px 20px; background:#ffffff; border-bottom:1px solid var(--border); display:flex; justify-content:space-between; align-items:center; }
  h1 { margin:0; font-size:18px; letter-spacing:0.3px; color:var(--text); }
  main { padding:18px 20px; max-width:1260px; margin:0 auto; display:grid; grid-template-columns:1fr 1fr; gap:16px; }
  .card { background:var(--card); border:1px solid var(--border); border-radius:10px; padding:14px; box-shadow:0 1px 2px rgba(15,23,42,0.04); }
  .full { grid-column:1 / -1; }
  .row { display:flex; gap:10px; align-items:center; flex-wrap:wrap; margin-top:8px; }
  label { font-size:12px; color:var(--muted); display:block; margin-top:8px; font-weight:500; }
  input, textarea, select { width:100%; background:#ffffff; color:var(--text); border:1px solid #cbd5e1; border-radius:6px; padding:8px; font-family:inherit; }
  input:focus, textarea:focus, select:focus { outline:2px solid #bae6fd; border-color:var(--accent); }
  button { background:var(--accent); color:#ffffff; border:none; border-radius:6px; padding:8px 14px; font-weight:600; cursor:pointer; }
  button:hover { background:var(--accent-hover); }
  button.danger { background:var(--err); color:#ffffff; }
  button.danger:hover { background:#b91c1c; }
  button.secondary { background:#f1f5f9; color:#334155; border:1px solid #cbd5e1; }
  button.secondary:hover { background:#e2e8f0; }
  .pill { display:inline-block; padding:3px 10px; border-radius:999px; font-size:12px; font-weight:600; background:#f1f5f9; color:#475569; }
  .pill.ok { background:#dcfce7; color:#166534; }
  .pill.err { background:#fee2e2; color:#991b1b; }
  .pill.warn { background:#fef3c7; color:#92400e; }
  pre { background:#f8fafc; color:#1e293b; padding:10px; border-radius:6px; overflow:auto; max-height:280px; font-size:12px; border:1px solid var(--border); }
  table { width:100%; border-collapse:collapse; font-size:13px; }
  th { color:var(--muted); font-weight:600; background:#f8fafc; }
  th, td { text-align:left; padding:8px; border-bottom:1px solid var(--border); }
  a { color:var(--accent); }
</style>
</head>
<body>
<header>
  <h1>qwen-team Local Control Panel</h1>
  <div class="row" style="margin:0">
    <span id="stopBadge" class="pill">STOP: OFF</span>
    <button class="danger" onclick="setStop(true)">Emergency STOP</button>
    <button class="secondary" onclick="setStop(false)">Clear STOP</button>
  </div>
</header>
<main>
  <section class="card">
    <h3 style="margin:0 0 8px 0">Runtime &amp; GPU Status</h3>
    <div id="statusBox" style="font-size:13px;color:var(--muted)">Loading...</div>
    <div class="row">
      <button class="secondary" onclick="runDoctor()">Run Preflight Doctor</button>
      <button id="btnSandboxOs" class="secondary" onclick="setSandboxRunner('os')">Sandbox: OS</button>
      <button id="btnSandboxDocker" class="secondary" onclick="setSandboxRunner('docker')">Sandbox: Docker</button>
    </div>
    <form id="sandboxForm">
      <label for="sandboxImage">Approved local Docker image</label>
      <div class="row">
        <input id="sandboxImage" type="text" placeholder="mcr.microsoft.com/devcontainers/python:3.12" required spellcheck="false" />
        <button id="btnSandboxSave" class="secondary" type="submit">Save Docker image</button>
      </div>
    </form>
    <div id="sandboxMsg" role="status" style="margin-top:6px;font-size:12px;color:var(--muted)"></div>
    <pre id="doctorOut" style="display:none;margin-top:10px"></pre>
  </section>

  <section class="card">
    <h3 style="margin:0 0 8px 0">Launch New Run</h3>
    <label>Repository Path (local path only)</label>
    <input id="cwdInput" value="C:\\Qwen" />
    <label>Task Prompt</label>
    <textarea id="taskInput" rows="3" placeholder="Describe the feature or bug fix..."></textarea>
    <fieldset style="border:1px solid var(--border);border-radius:8px;margin:10px 0;padding:8px">
      <legend>Local Qwen models</legend>
      <div style="display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px">
        <div><label for="qwenPlanner">Planner (and Triage)</label><select id="qwenPlanner"></select></div>
        <div><label for="qwenCoder">Coder</label><select id="qwenCoder"></select></div>
        <div><label for="qwenTester">Tester</label><select id="qwenTester"></select></div>
        <div><label for="qwenReviewer">Reviewer</label><select id="qwenReviewer"></select></div>
      </div>
      <div id="qwenModelsInfo" role="status" style="margin-top:6px;color:var(--muted);font-size:11px">
        Models switch when each role starts. Choosing one does not load it now.
      </div>
    </fieldset>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
      <div>
        <label>Codex Model</label>
        <select id="codexModelInput">
          <option value="">Default (config.toml)</option>
          __CODEX_MODEL_OPTIONS__
        </select>
      </div>
      <div>
        <label>Codex Reasoning Effort</label>
        <select id="codexEffortSelect">
          <option value="">Default (config.toml)</option>
          <option value="low">low</option>
          <option value="medium">medium</option>
          <option value="high">high</option>
          <option value="xhigh">xhigh</option>
        </select>
      </div>
    </div>
    <div class="row">
      <label style="margin:0"><input type="checkbox" id="enableCodexChk" style="width:auto" /> Enable Cloud Codex</label>
      <label style="margin:0"><input type="checkbox" id="enablePrChk" style="width:auto" /> Enable GitHub push / Draft PR</label>
      <button onclick="launchRun()">Start Pipeline</button>
    </div>
    <div style="margin-top:4px;font-size:11px;color:var(--muted)">Default: Local-only + No PR (opt in above to allow Cloud Codex or GitHub push/Draft PR).</div>
    <div id="launchMsg" style="margin-top:8px;font-size:12px;color:var(--muted)"></div>
  </section>

  <section class="card full">
    <h3 style="margin:0 0 8px 0">Recent Runs</h3>
    <table>
      <thead><tr><th>Run ID</th><th>Status</th><th>Stage</th><th>Branch</th><th>Task</th><th>Actions</th></tr></thead>
      <tbody id="runsBody"><tr><td colspan="6" style="color:var(--muted)">No runs yet</td></tr></tbody>
    </table>
  </section>

  <section class="card full" id="detailCard" style="display:none">
    <h3 style="margin:0 0 8px 0">Run Detail: <span id="detailTitle"></span></h3>
    <pre id="detailOut"></pre>
  </section>
</main>
<script>
const QWEN_TOKEN = __QWEN_TOKEN_JSON__;
async function api(method, path, body) {
  const opts = { method, headers: { 'X-Qwen-Token': QWEN_TOKEN } };
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  const r = await fetch(path, opts);
  const txt = await r.text();
  let data = {};
  try { data = JSON.parse(txt); } catch { data = { raw: txt }; }
  if (!r.ok) throw new Error(data.error || ('HTTP ' + r.status));
  return data;
}
async function pollStatus() {
  try {
    const s = await api('GET', '/api/status');
    const v = s.vram || {};
    const swap = s.llama_swap_running ? ('RUNNING (' + (s.running_models || []).join(', ') + ')') : 'STOPPED';
    const lock = s.gpu_lock && s.gpu_lock.locked ? ('LOCKED by ' + s.gpu_lock.run_id + ' (PID ' + s.gpu_lock.pid + ')') : 'FREE';
    const sbx = s.sandbox || {};
    const sbxRunner = (sbx.runner || 'os').toLowerCase();
    const isOsRunner = sbxRunner === 'os' || sbxRunner === 'win32_job';
    const sbxLabel = sbxRunner === 'docker'
      ? (sbx.docker_image ? 'Docker (' + sbx.docker_image + ')' : 'Docker (image not configured)')
      : (isOsRunner ? 'OS (Windows Job)' : ('Unsupported (' + sbxRunner + ')'));
    const box = document.getElementById('statusBox');
    box.textContent = '';
    const rows = [
      ['GPU: ', `${v.gpu || 'n/a'} — ${v.used_mib || 0} / ${v.total_mib || 0} MiB (free ${v.free_mib || 0} MiB)`],
      ['llama-swap: ', swap],
      ['GPU Lock: ', lock],
      ['Sandbox: ', sbxLabel],
    ];
    for (const [label, val] of rows) {
      const div = document.createElement('div');
      div.appendChild(document.createTextNode(label));
      const b = document.createElement('b');
      b.textContent = val;
      div.appendChild(b);
      box.appendChild(div);
    }
    const btnOs = document.getElementById('btnSandboxOs');
    const btnDocker = document.getElementById('btnSandboxDocker');
    if (btnOs && btnDocker) {
      btnOs.className = isOsRunner ? '' : 'secondary';
      btnDocker.className = sbxRunner === 'docker' ? '' : 'secondary';
    }
    const image = document.getElementById('sandboxImage');
    if (document.activeElement !== image && image.value === image.defaultValue) {
      image.defaultValue = sbx.docker_image || '';
      image.value = image.defaultValue;
    }
    const sb = document.getElementById('stopBadge');
    sb.textContent = s.stop_latch ? 'STOP: ACTIVE' : 'STOP: OFF';
    sb.className = 'pill ' + (s.stop_latch ? 'err' : 'ok');

    const tbody = document.getElementById('runsBody');
    tbody.textContent = '';
    const runs = s.recent_runs || [];
    if (!runs.length) {
      const tr = document.createElement('tr');
      const td = document.createElement('td');
      td.colSpan = 6;
      td.style.color = 'var(--muted)';
      td.textContent = 'No runs yet';
      tr.appendChild(td);
      tbody.appendChild(tr);
    } else {
      for (const r of runs) {
        const tr = document.createElement('tr');

        const tdId = document.createElement('td');
        const codeId = document.createElement('code');
        codeId.textContent = r.run_id || '';
        tdId.appendChild(codeId);
        tr.appendChild(tdId);

        const tdSt = document.createElement('td');
        const pill = document.createElement('span');
        const st = (r.status || '').toLowerCase();
        const stClass = st === 'completed' ? 'ok' : (st === 'failed' ? 'err' : ((st === 'held' || st === 'paused' || st === 'stopped' || st === 'unverified') ? 'warn' : ''));
        pill.className = 'pill ' + stClass;
        pill.textContent = r.status || '';
        tdSt.appendChild(pill);
        if (r.error) {
          const errDiv = document.createElement('div');
          errDiv.style.fontSize = '11px';
          errDiv.style.marginTop = '4px';
          errDiv.style.color = st === 'failed' ? 'var(--err)' : 'var(--muted)';
          errDiv.textContent = r.error;
          tdSt.appendChild(errDiv);
        }
        tr.appendChild(tdSt);

        const tdStage = document.createElement('td');
        tdStage.textContent = r.stage || '';
        tr.appendChild(tdStage);

        const tdBr = document.createElement('td');
        const codeBr = document.createElement('code');
        codeBr.textContent = r.branch || '';
        tdBr.appendChild(codeBr);
        tr.appendChild(tdBr);

        const tdTask = document.createElement('td');
        tdTask.textContent = r.task || '';
        tr.appendChild(tdTask);

        const tdAct = document.createElement('td');
        const btnInsp = document.createElement('button');
        btnInsp.className = 'secondary';
        btnInsp.textContent = 'Inspect';
        btnInsp.addEventListener('click', () => inspectRun(r.run_id || '', r.repo_dir || ''));
        const btnRes = document.createElement('button');
        btnRes.className = 'secondary';
        btnRes.style.marginLeft = '6px';
        btnRes.textContent = 'Resume';
        btnRes.addEventListener('click', () => resumeRun(r.run_id || '', r.repo_dir || ''));
        tdAct.appendChild(btnInsp);
        tdAct.appendChild(btnRes);
        tr.appendChild(tdAct);

        tbody.appendChild(tr);
      }
    }
  } catch (e) {
    document.getElementById('statusBox').textContent = 'Status error: ' + e.message;
  }
}
async function setStop(active) {
  try {
    await api(active ? 'POST' : 'DELETE', '/api/stop', {});
    pollStatus();
  } catch (e) { alert(e.message); }
}
function setSandboxBusy(busy) {
  for (const id of ['btnSandboxOs', 'btnSandboxDocker', 'btnSandboxSave', 'sandboxImage']) {
    const el = document.getElementById(id);
    if (el) el.disabled = busy;
  }
}
async function setSandboxRunner(runner) {
  const msg = document.getElementById('sandboxMsg');
  const image = document.getElementById('sandboxImage');
  const payload = { runner };
  if (runner === 'docker' && image && image.value.trim()) {
    payload.docker_image = image.value.trim();
  }
  setSandboxBusy(true);
  try {
    const res = await api('POST', '/api/sandbox', payload);
    const sbx = res.sandbox || {};
    if (runner === 'docker' && image && sbx.docker_image !== undefined) {
      image.defaultValue = sbx.docker_image || '';
      image.value = image.defaultValue;
    }
    document.getElementById('doctorOut').style.display = 'none';
    msg.style.color = 'var(--ok)';
    msg.textContent = 'Switched sandbox runner to ' + (sbx.runner || runner).toUpperCase();
    pollStatus();
  } catch (e) {
    msg.style.color = 'var(--err)';
    msg.textContent = 'Error: ' + e.message;
  } finally {
    setSandboxBusy(false);
  }
}
document.getElementById('sandboxForm').addEventListener('submit', async (event) => {
  event.preventDefault();
  const msg = document.getElementById('sandboxMsg');
  const image = document.getElementById('sandboxImage');
  setSandboxBusy(true);
  try {
    const res = await api('POST', '/api/sandbox', { runner: 'docker', docker_image: image.value.trim() });
    image.defaultValue = res.sandbox.docker_image;
    image.value = image.defaultValue;
    document.getElementById('doctorOut').style.display = 'none';
    msg.style.color = 'var(--ok)';
    msg.textContent = 'Docker image saved & switched to DOCKER. Run Preflight Doctor before launching.';
    pollStatus();
  } catch (e) {
    msg.style.color = 'var(--err)';
    msg.textContent = 'Error: ' + e.message;
  } finally {
    setSandboxBusy(false);
  }
});
async function runDoctor() {
  const cwd = document.getElementById('cwdInput').value.trim();
  const enable_codex = document.getElementById('enableCodexChk').checked;
  const enable_pr = document.getElementById('enablePrChk').checked;
  const out = document.getElementById('doctorOut');
  out.style.display = 'block';
  out.textContent = 'Running doctor...';
  try {
    const res = await api('POST', '/api/doctor', { cwd, enable_codex, enable_pr, local_only: !enable_codex, no_pr: !enable_pr });
    out.textContent = JSON.stringify(res, null, 2);
  } catch (e) { out.textContent = 'Error: ' + e.message; }
}
const localRoles = { planner: 'qwenPlanner', coder: 'qwenCoder', tester: 'qwenTester', reviewer: 'qwenReviewer' };
async function loadQwenModels() {
  try {
    const data = await api('GET', '/api/qwen-models');
    for (const [role, id] of Object.entries(localRoles)) {
      const select = document.getElementById(id);
      select.replaceChildren(new Option('Default: ' + data.defaults[role], ''));
      for (const model of data.models) {
        const option = new Option(model.name + (model.installed ? '' : ' (not installed)'), model.id);
        option.disabled = !model.installed;
        select.appendChild(option);
      }
    }
  } catch (e) {
    document.getElementById('qwenModelsInfo').textContent = 'Could not list local models. Starting a run will use defaults.';
  }
}
async function launchRun() {
  const cwd = document.getElementById('cwdInput').value.trim();
  const task = document.getElementById('taskInput').value.trim();
  const enable_codex = document.getElementById('enableCodexChk').checked;
  const enable_pr = document.getElementById('enablePrChk').checked;
  const codex_model = document.getElementById('codexModelInput').value.trim();
  const codex_reasoning_effort = document.getElementById('codexEffortSelect').value.trim();
  const msg = document.getElementById('launchMsg');
  const qwen_models = {};
  for (const [role, id] of Object.entries(localRoles)) {
    const profile = document.getElementById(id).value;
    if (profile) qwen_models[role] = profile;
  }
  try {
    const res = await api('POST', '/api/runs', {
      cwd,
      task,
      enable_codex,
      enable_pr,
      local_only: !enable_codex,
      no_pr: !enable_pr,
      codex_model,
      codex_reasoning_effort,
      qwen_models,
    });
    msg.textContent = 'Started run ' + res.run_id + ' (PID ' + res.pid + ')';
    pollStatus();
  } catch (e) { msg.textContent = 'Error: ' + e.message; }
}
async function inspectRun(runId, cwd) {
  document.getElementById('detailCard').style.display = 'block';
  document.getElementById('detailTitle').textContent = runId;
  try {
    const res = await api('GET', '/api/runs/' + encodeURIComponent(runId) + '?cwd=' + encodeURIComponent(cwd));
    document.getElementById('detailOut').textContent = JSON.stringify(res, null, 2);
  } catch (e) { document.getElementById('detailOut').textContent = 'Error: ' + e.message; }
}
async function resumeRun(runId, cwd) {
  try {
    const res = await api('POST', '/api/runs/' + encodeURIComponent(runId) + '/resume', { cwd });
    alert('Resumed ' + runId + ' (PID ' + res.pid + ')');
    pollStatus();
  } catch (e) { alert(e.message); }
}
pollStatus();
setInterval(pollStatus, 3000);
loadQwenModels();
</script>
</body>
</html>
"""


class QwenTeamUIServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        ui_token: str,
        base_url: str = qwen_agent.DEFAULT_BASE_URL,
        lock_path: Path = qwen_team.GPU_LOCK_PATH,
        stop_latch_path: Path = qwen_team.STOP_LATCH_PATH,
        recent_runs_path: Path = qwen_team.RECENT_RUNS_PATH,
        policy_path: Path = qwen_team.POLICY_PATH,
    ):
        self.bound_host = server_address[0]
        self.ui_token = ui_token
        self.base_url = base_url
        self.lock_path = lock_path
        self.stop_latch_path = stop_latch_path
        self.recent_runs_path = recent_runs_path
        self.policy_path = policy_path
        self.launch_lock = threading.Lock()
        self.policy_lock = threading.Lock()
        self.active_proc: subprocess.Popen[Any] | None = None
        self._vram_cache: tuple[float, dict[str, Any]] = (0.0, {})
        super().__init__(server_address, QwenTeamUIHandler)

    def get_cached_vram(self) -> dict[str, Any]:
        now = time.monotonic()
        ts, val = self._vram_cache
        if now - ts < 5.0 and val:
            return val
        fresh = qwen_agent._query_gpu_vram()
        self._vram_cache = (now, fresh)
        return fresh


class QwenTeamUIHandler(BaseHTTPRequestHandler):
    server: QwenTeamUIServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _allowed_hosts(self) -> set[str]:
        port = self.server.server_address[1]
        host = self.server.bound_host
        hosts = {f"{host}:{port}"}
        if host == "127.0.0.1":
            hosts.add(f"localhost:{port}")
        return hosts

    def _allowed_origins(self) -> set[str]:
        return {f"http://{h}" for h in self._allowed_hosts()}

    def _send_json(self, code: int, obj: Any) -> None:
        raw = (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send_html(self, code: int, html: str) -> None:
        raw = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _check_host_header(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in {h.lower() for h in self._allowed_hosts()}:
            self._send_json(403, {"error": f"Forbidden Host header: {host}"})
            return False
        return True

    def _has_valid_token(self) -> bool:
        token = (self.headers.get("X-Qwen-Token") or "").strip()
        if not token:
            auth = (self.headers.get("Authorization") or "").strip()
            if auth.lower().startswith("bearer "):
                token = auth[7:].strip()
        return bool(token and hmac.compare_digest(token, self.server.ui_token))

    def _check_mutation_security(self) -> tuple[bool, dict[str, Any]]:
        if not self._check_host_header():
            return False, {}

        origin = (self.headers.get("Origin") or "").strip()
        if origin and origin.lower() not in {o.lower() for o in self._allowed_origins()}:
            self._send_json(403, {"error": f"Forbidden Origin: {origin}"})
            return False, {}

        if not self._has_valid_token():
            self._send_json(403, {"error": "Invalid or missing X-Qwen-Token"})
            return False, {}

        ctype = (self.headers.get("Content-Type") or "").strip().lower()
        if not ctype.startswith("application/json"):
            self._send_json(415, {"error": "Content-Type must be application/json"})
            return False, {}

        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send_json(400, {"error": "Invalid Content-Length"})
            return False, {}
        if length < 0 or length > 1_048_576:
            self._send_json(413, {"error": "Request body too large or invalid Content-Length"})
            return False, {}
        body_raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(body_raw.decode("utf-8") or "{}")
            if not isinstance(body, dict):
                raise ValueError("JSON body must be an object")
        except Exception as exc:
            self._send_json(400, {"error": f"Invalid JSON body: {exc}"})
            return False, {}

        for k, v in body.items():
            if isinstance(v, str) and qwen_agent.is_unc_path(v):
                self._send_json(400, {"error": f"UNC path blocked in field '{k}'"})
                return False, {}

        return True, body

    def _resolve_opt_in_flags(self, body: dict[str, Any]) -> tuple[bool, bool]:
        """Resolve (local_only, no_pr) with safe defaults: Local-only=True, No-PR=True."""
        if "enable_codex" in body:
            enable_codex = bool(body.get("enable_codex"))
        elif "local_only" in body:
            enable_codex = not bool(body.get("local_only"))
        else:
            enable_codex = False

        if "enable_pr" in body:
            enable_pr = bool(body.get("enable_pr"))
        elif "no_pr" in body:
            enable_pr = not bool(body.get("no_pr"))
        else:
            enable_pr = False

        return (not enable_codex), (not enable_pr)

    def _watch_launched_run(
        self,
        proc: subprocess.Popen[Any],
        run_id: str,
        cwd: str,
        task: str,
        recent_path: Path,
    ) -> None:
        """Record a Failed entry with reason in Recent Runs if the launched process exits non-zero (e.g. preflight failure)."""
        try:
            out_bytes, err_bytes = proc.communicate()
        except Exception as exc:
            out_bytes, err_bytes = b"", str(exc).encode("utf-8", errors="replace")
        rc = proc.returncode if proc.returncode is not None else -1
        if rc == 0:
            return

        # Extract structured error from stdout JSON or stderr text
        err_msg = ""
        out_text = (out_bytes or b"").decode("utf-8", errors="replace").strip()
        err_text = (err_bytes or b"").decode("utf-8", errors="replace").strip()
        if out_text:
            try:
                parsed = json.loads(out_text)
                if isinstance(parsed, dict) and parsed.get("error"):
                    err_msg = str(parsed["error"])
            except Exception:
                pass
        if not err_msg:
            err_msg = (err_text or out_text or f"Process exited with code {rc}").splitlines()[-1][:400]

        # Check if recent_path already has a terminal entry with an error for this run_id
        already_recorded = False
        if recent_path.exists():
            try:
                items = json.loads(recent_path.read_text(encoding="utf-8"))
                if isinstance(items, list):
                    for item in items:
                        if item.get("run_id") == run_id and item.get("status") == "failed" and item.get("error"):
                            already_recorded = True
                            break
            except Exception:
                pass
        if not already_recorded:
            qwen_team._update_recent_runs(
                {
                    "run_id": run_id,
                    "repo_dir": str(Path(cwd).resolve()) if cwd else "",
                    "workspace_dir": str(Path(cwd).resolve()) if cwd else "",
                    "branch": "",
                    "status": "failed",
                    "stage": "preflight",
                    "task": task[:160],
                    "pr_url": None,
                    "verification_status": "",
                    "error": err_msg,
                    "updated_at": qwen_team._utc_now(),
                },
                recent_path=recent_path,
            )

    def _is_busy(self) -> bool:
        if self.server.active_proc is not None and self.server.active_proc.poll() is None:
            return True
        lock_info = qwen_agent.inspect_gpu_lock(self.server.lock_path)
        return bool(lock_info.get("locked"))

    def do_GET(self) -> None:  # noqa: N802
        if not self._check_host_header():
            return

        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        for k, vals in qs.items():
            for v in vals:
                if qwen_agent.is_unc_path(v):
                    self._send_json(400, {"error": f"UNC path blocked in query param '{k}'"})
                    return

        if parsed.path == "/":
            model_opts = "\n          ".join(
                f'<option value="{slug}">{label}</option>' for slug, label in qwen_team.RECOMMENDED_CODEX_MODELS
            )
            # Only embed ui_token automatically on loopback; remote binds must supply token out-of-band
            embed_token = self.server.ui_token if self.server.bound_host in ("127.0.0.1", "localhost", "::1") else ""
            safe_token_json = json.dumps(embed_token).replace("</", "<\\/")
            html = DASHBOARD_HTML.replace("__QWEN_TOKEN_JSON__", safe_token_json).replace(
                "__CODEX_MODEL_OPTIONS__", model_opts
            )
            self._send_html(200, html)
            return

        if parsed.path == "/api/qwen-models":
            self._send_json(200, {
                "defaults": {
                    role: qwen_agent.MODEL_PROFILES[profile]["alias"]
                    for role, profile in qwen_team.QWEN_ROLE_DEFAULTS.items()
                },
                "models": [
                    {"id": profile, "name": model["alias"], "installed": qwen_agent.is_profile_installed(profile)}
                    for profile, model in qwen_agent.MODEL_PROFILES.items()
                ],
            })
            return

        if parsed.path == "/api/status":
            swap_models = qwen_agent.get_llama_swap_running_models(self.server.base_url, timeout=1)
            recent: list[dict[str, Any]] = []
            if self.server.recent_runs_path.exists():
                try:
                    loaded = json.loads(self.server.recent_runs_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, list):
                        recent = loaded[:20]
                except Exception:
                    pass
            with self.server.policy_lock:
                policy = qwen_team.load_policy(self.server.policy_path)
            sbx = policy.get("sandbox") if isinstance(policy.get("sandbox"), dict) else {}
            self._send_json(
                200,
                {
                    "vram": self.server.get_cached_vram(),
                    "llama_swap_running": swap_models is not None,
                    "running_models": swap_models or [],
                    "gpu_lock": qwen_agent.inspect_gpu_lock(self.server.lock_path),
                    "stop_latch": self.server.stop_latch_path.exists(),
                    "sandbox": {
                        "runner": str(sbx.get("runner") or "os").strip().lower(),
                        "docker_image": str(sbx.get("docker_image") or "").strip(),
                    },
                    "recent_runs": recent,
                },
            )
            return

        if parsed.path.startswith("/api/runs/"):
            if not self._has_valid_token():
                self._send_json(403, {"error": "Invalid or missing X-Qwen-Token"})
                return
            raw_run_id = urllib.parse.unquote(parsed.path[len("/api/runs/") :]).strip("/")
            try:
                run_id = qwen_team.validate_run_id(raw_run_id)
            except ValueError:
                self._send_json(400, {"error": "Invalid run_id"})
                return
            cwd = (qs.get("cwd") or [""])[0].strip()
            if not cwd:
                self._send_json(400, {"error": "Missing cwd query parameter"})
                return
            run_dir = Path(cwd).resolve() / ".qwen-team" / "runs" / run_id
            if not run_dir.exists():
                self._send_json(404, {"error": f"Run not found: {run_id}"})
                return
            detail: dict[str, Any] = {"run_id": run_id, "run_dir": str(run_dir)}
            for name in ("state.json", "plan.json", "review.json", "codex_result.json"):
                p = run_dir / name
                if p.exists():
                    try:
                        detail[name[:-5]] = json.loads(p.read_text(encoding="utf-8"))
                    except Exception:
                        pass
            pr_body = run_dir / "pr_body.md"
            if pr_body.exists():
                detail["pr_body"] = pr_body.read_text(encoding="utf-8", errors="replace")
            audit = run_dir / "audit.jsonl"
            if audit.exists():
                lines = audit.read_text(encoding="utf-8", errors="replace").splitlines()[-50:]
                detail["audit_tail"] = [json.loads(x) for x in lines if x.strip()]
            diffs = sorted(p.name for p in run_dir.glob("*.diff"))
            detail["diffs"] = diffs
            self._send_json(200, detail)
            return

        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:  # noqa: N802
        ok, body = self._check_mutation_security()
        if not ok:
            return
        parsed = urllib.parse.urlparse(self.path)

        if parsed.path == "/api/stop":
            qwen_team.atomic_write_text(self.server.stop_latch_path, f"STOP set via UI at {qwen_team._utc_now()}\n")
            self._send_json(200, {"stop_latch": True})
            return

        if parsed.path == "/api/sandbox":
            raw_runner = body.get("runner")
            runner = raw_runner.strip().lower() if isinstance(raw_runner, str) else ""
            if runner not in ("os", "docker"):
                self._send_json(400, {"error": "sandbox.runner must be 'os' or 'docker'"})
                return
            img_clean: str | None = None
            if "docker_image" in body:
                image = body.get("docker_image")
                if not isinstance(image, str):
                    self._send_json(400, {"error": "sandbox.docker_image must be a string"})
                    return
                img_clean = image.strip()
                if not img_clean or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@-]*", img_clean):
                    self._send_json(400, {"error": "sandbox.docker_image must name an approved local image"})
                    return
            with self.server.policy_lock:
                policy = qwen_team.load_policy(self.server.policy_path)
                current = policy.get("sandbox")
                candidate = dict(current) if isinstance(current, dict) else {}
            if img_clean is not None:
                candidate["docker_image"] = img_clean
            candidate["runner"] = runner
            if runner == "docker":
                if not str(candidate.get("docker_image") or "").strip():
                    self._send_json(400, {"error": "sandbox.docker_image must name an approved local image"})
                    return
                # Probe Docker readiness outside policy_lock so GET /api/status polls never stall.
                readiness = qwen_agent.check_docker_sandbox(candidate)
                if not readiness["ok"]:
                    self._send_json(400, {"error": readiness["error"]})
                    return
            with self.server.policy_lock:
                policy = qwen_team.load_policy(self.server.policy_path)
                current = policy.get("sandbox")
                sbx = dict(current) if isinstance(current, dict) else {}
                if img_clean is not None:
                    sbx["docker_image"] = img_clean
                sbx["runner"] = runner
                policy["sandbox"] = sbx
                try:
                    qwen_team.atomic_write_json(self.server.policy_path, policy)
                except OSError:
                    self._send_json(500, {"error": "Could not write the local sandbox policy"})
                    return
            self._send_json(200, {"sandbox": sbx})
            return

        if parsed.path == "/api/doctor":
            cwd = str(body.get("cwd") or "").strip()
            if not cwd:
                self._send_json(400, {"error": "Missing cwd"})
                return
            local_only, no_pr = self._resolve_opt_in_flags(body)
            with self.server.policy_lock:
                effective_policy = qwen_team.load_policy(self.server.policy_path)
            res = qwen_team.run_doctor(
                cwd,
                check_remote=not no_pr,
                read_only_lock=True,
                base_url=self.server.base_url,
                local_only=local_only,
                no_pr=no_pr,
                lock_path=self.server.lock_path,
                policy=effective_policy,
            )
            self._send_json(200, res)
            return

        if parsed.path == "/api/runs":
            cwd = str(body.get("cwd") or "").strip()
            task = str(body.get("task") or "").strip()
            if not cwd or not task:
                self._send_json(400, {"error": "Both cwd and task are required"})
                return
            local_only, no_pr = self._resolve_opt_in_flags(body)
            if body.get("start_codex") and local_only:
                self._send_json(400, {"error": "start_codex requires enable_codex=true (local_only=false)"})
                return
            try:
                codex_model = qwen_team.validate_codex_model(body.get("codex_model"))
                codex_effort = qwen_team.validate_codex_effort(body.get("codex_reasoning_effort"))
                qwen_models = qwen_team.validate_qwen_models(body.get("qwen_models"), require_installed=True)
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
                return
            with self.server.launch_lock:
                if self._is_busy():
                    self._send_json(409, {"error": "GPU or pipeline is currently busy"})
                    return
                py = qwen_team.resolve_python_exe()
                rid = time.strftime("%Y%m%d-%H%M%S") + "-" + hashlib.sha1(task.encode("utf-8")).hexdigest()[:6]
                cmd = [py, str(Path(__file__).resolve().parent / "qwen_team.py"), "run", "--run-id", rid, "-p", task, "--cwd", cwd]
                if not local_only:
                    cmd.append("--enable-codex")
                else:
                    cmd.append("--local-only")
                if not no_pr:
                    cmd.append("--enable-pr")
                else:
                    cmd.append("--no-pr")
                if body.get("start_codex"):
                    cmd.append("--start-codex")
                if body.get("no_worktree"):
                    cmd.append("--no-worktree")
                if codex_model:
                    cmd += ["--codex-model", codex_model]
                if codex_effort:
                    cmd += ["--codex-reasoning", codex_effort]
                if qwen_models:
                    cmd += ["--qwen-models", json.dumps(qwen_models, separators=(",", ":"))]
                qwen_team._update_recent_runs(
                    {
                        "run_id": rid,
                        "repo_dir": str(Path(cwd).resolve()),
                        "workspace_dir": str(Path(cwd).resolve()),
                        "branch": "",
                        "status": "starting",
                        "stage": "preflight",
                        "task": task[:160],
                        "pr_url": None,
                        "verification_status": "",
                        "error": "",
                        "updated_at": qwen_team._utc_now(),
                    },
                    recent_path=self.server.recent_runs_path,
                )
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
                self.server.active_proc = proc
                threading.Thread(
                    target=self._watch_launched_run,
                    args=(proc, rid, cwd, task, self.server.recent_runs_path),
                    daemon=True,
                ).start()
                self._send_json(
                    202,
                    {
                        "run_id": rid,
                        "pid": proc.pid,
                        "status": "launched",
                        "local_only": local_only,
                        "no_pr": no_pr,
                        "qwen_models": qwen_models,
                    },
                )
            return

        if parsed.path.startswith("/api/runs/") and parsed.path.endswith("/resume"):
            raw_run_id = urllib.parse.unquote(parsed.path[len("/api/runs/") : -len("/resume")]).strip("/")
            cwd = str(body.get("cwd") or "").strip()
            try:
                run_id = qwen_team.validate_run_id(raw_run_id)
            except ValueError:
                self._send_json(400, {"error": "Invalid run_id"})
                return
            if not cwd:
                self._send_json(400, {"error": "run_id and cwd are required"})
                return
            with self.server.launch_lock:
                if self._is_busy():
                    self._send_json(409, {"error": "GPU or pipeline is currently busy"})
                    return
                py = qwen_team.resolve_python_exe()
                cmd = [py, str(Path(__file__).resolve().parent / "qwen_team.py"), "resume", "--run-id", run_id, "--cwd", cwd]
                proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
                self.server.active_proc = proc
                self._send_json(202, {"run_id": run_id, "pid": proc.pid, "status": "resumed"})
            return

        if parsed.path == "/api/queue":
            cwd = str(body.get("cwd") or "").strip()
            queue_file = str(body.get("queue_file") or "").strip()
            if not cwd or not queue_file or queue_file.startswith("-"):
                self._send_json(400, {"error": "Valid cwd and queue_file are required"})
                return
            with self.server.launch_lock:
                if self._is_busy():
                    self._send_json(409, {"error": "GPU or pipeline is currently busy"})
                    return
                py = qwen_team.resolve_python_exe()
                local_only, no_pr = self._resolve_opt_in_flags(body)
                cmd = [py, str(Path(__file__).resolve().parent / "qwen_team.py"), "queue", queue_file, "--cwd", cwd]
                if not local_only:
                    cmd.append("--enable-codex")
                else:
                    cmd.append("--local-only")
                if not no_pr:
                    cmd.append("--enable-pr")
                else:
                    cmd.append("--no-pr")
                proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
                self.server.active_proc = proc
                self._send_json(202, {"pid": proc.pid, "status": "queue_launched"})
            return

        self._send_json(404, {"error": "Not found"})

    def do_DELETE(self) -> None:  # noqa: N802
        ok, _ = self._check_mutation_security()
        if not ok:
            return
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/stop":
            try:
                self.server.stop_latch_path.unlink(missing_ok=True)
            except OSError:
                pass
            self._send_json(200, {"stop_latch": False})
            return
        self._send_json(404, {"error": "Not found"})


def create_server(
    host: str = "127.0.0.1",
    port: int = 8088,
    token: str | None = None,
    base_url: str = qwen_agent.DEFAULT_BASE_URL,
    lock_path: Path = qwen_team.GPU_LOCK_PATH,
    stop_latch_path: Path = qwen_team.STOP_LATCH_PATH,
    recent_runs_path: Path = qwen_team.RECENT_RUNS_PATH,
    policy_path: Path = qwen_team.POLICY_PATH,
) -> QwenTeamUIServer:
    ui_token = token or secrets.token_hex(32)
    return QwenTeamUIServer(
        (host, port),
        ui_token=ui_token,
        base_url=base_url,
        lock_path=lock_path,
        stop_latch_path=stop_latch_path,
        recent_runs_path=recent_runs_path,
        policy_path=policy_path,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Hardened local Web UI for qwen-team")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8088)
    parser.add_argument("--token", default=None)
    parser.add_argument("--allow-remote", action="store_true", help="Explicitly allow non-loopback --host bind")
    parser.add_argument("--open", action="store_true", dest="open_browser")
    args = parser.parse_args()

    if args.host not in ("127.0.0.1", "localhost", "::1") and not args.allow_remote:
        raise SystemExit("Refusing to bind non-loopback host without --allow-remote (Windows Firewall is disabled).")

    srv = create_server(host=args.host, port=args.port, token=args.token)
    actual_port = srv.server_address[1]
    url = f"http://{args.host}:{actual_port}/"
    print(f"qwen-team Web UI listening on {url}")
    print(f"UI Token: {srv.ui_token}")
    if args.open_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
