"""Opt-in, manual, read-only destinations for qwen-team's Tools page.

Only discovery is appropriate for model callers. A lookup receives user-entered
arguments after an explicit confirmation; it is not exposed to coding agents.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


GITHUB_ENDPOINT = "https://api.githubcopilot.com/mcp/readonly"
GITHUB_TOKEN_ENV = "QWEN_GITHUB_MCP_TOKEN"
GITHUB_ENABLED_ENV = "QWEN_GITHUB_MCP_ENABLED"
WEB_ENDPOINT = "http://127.0.0.1:8888/search"
WEB_ENABLED_ENV = "QWEN_SEARXNG_ENABLED"
TIMEOUT = 15
MAX_WEB_RESPONSE = 384_000
KNOWN_ROLES = ("planner", "coder", "tester", "reviewer")
_GITHUB_TOOLS = {
    "github.issue": ("issue_read", "issue_number"),
    "github.pull_request": ("pull_request_read", "pullNumber"),
}
_META = (
    ("github.issue", "GitHub Issue", "Read one GitHub issue by owner, repository, and issue number.",
     ("issue", "issues", "github", "bug", "triage")),
    ("github.pull_request", "GitHub Pull Request", "Read one GitHub pull request by owner, repository, and PR number.",
     ("pull", "request", "pr", "review", "github")),
    ("web.search", "Public web search", "Search the public web through a local SearXNG service.",
     ("web", "internet", "search", "searxng", "documentation")),
)


class IntegrationError(RuntimeError):
    """An operator-safe message that does not include credentials or raw exceptions."""


def _configured(adapter: str) -> tuple[bool, str]:
    if adapter == "web.search":
        if os.environ.get(WEB_ENABLED_ENV) != "1":
            return False, "Off. Requires approved local SearXNG and QWEN_SEARXNG_ENABLED=1."
        return True, "Configured. Requires SearXNG JSON on 127.0.0.1:8888."
    if os.environ.get(GITHUB_ENABLED_ENV) != "1":
        return False, "Off. Set QWEN_GITHUB_MCP_ENABLED=1 only after local approval."
    if not os.environ.get(GITHUB_TOKEN_ENV, "").strip():
        return False, "Set a fine-grained read-only token in QWEN_GITHUB_MCP_TOKEN."
    try:
        installed = importlib.util.find_spec("mcp") is not None
    except (ImportError, ValueError):
        installed = False
    if not installed:
        return False, "Install the optional MCP Python SDK using requirements-mcp.txt."
    return True, "Configured. Requires a GitHub token limited to approved repositories."


def catalog() -> list[dict[str, Any]]:
    """No network, subprocesses, or environment secret values in the response."""
    rows = []
    for ident, title, description, _tags in _META:
        available, setup = _configured(ident)
        web = ident == "web.search"
        fields = (
            [{"name": "query", "label": "Public query", "type": "text", "required": True, "max_length": 240}]
            if web else [
                {"name": "owner", "label": "Owner", "type": "text", "required": True, "max_length": 39},
                {"name": "repo", "label": "Repository", "type": "text", "required": True, "max_length": 100},
                {"name": "number", "label": "Issue / PR number", "type": "number", "required": True},
            ]
        )
        rows.append({
            "id": ident, "title": title, "description": description, "available": available,
            "setup": setup, "manual_only": True, "requires_confirmation": True,
            "destination": ("Local SearXNG ? external search engines" if web else "Official GitHub MCP"),
            "fields": fields,
        })
    return rows


def discover_tools(query: str, *, roles: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
    """Search only local descriptors. No schemas for automatically invoking adapters."""
    if not isinstance(query, str) or len(query) > 160:
        raise IntegrationError("Tool discovery requires a short search string (up to 160 characters).")
    if roles is not None and (not roles or set(roles) - set(KNOWN_ROLES)):
        return []
    query = query.strip().casefold()
    words = re.findall(r"\w+", query)
    if query and not words:
        return []
    catalog_rows = {item["id"]: item for item in catalog()}
    ranked = []
    for index, (ident, title, description, tags) in enumerate(_META):
        text = f"{ident} {title} {description} {' '.join(tags)}".casefold()
        if words and not any(word in text for word in words):
            continue
        row = catalog_rows[ident]
        ranked.append(((-int(query == ident), -sum(word in text for word in words), index), {
            "id": ident, "title": title, "description": description, "manual_only": True,
            "available": row["available"],
        }))
    return [row for _, row in sorted(ranked, key=lambda item: item[0])]


def _github_arguments(tool_id: str, arguments: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    if set(arguments) != {"owner", "repo", "number"}:
        raise IntegrationError("Provide only owner, repository, and issue / PR number.")
    owner, repo, number = (arguments[key] for key in ("owner", "repo", "number"))
    if not isinstance(owner, str) or not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", owner):
        raise IntegrationError("Invalid GitHub repository owner.")
    if not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", repo) or repo in {".", ".."}:
        raise IntegrationError("Invalid GitHub repository name.")
    if type(number) is not int or not 1 <= number <= 2_147_483_647:
        raise IntegrationError("Issue / PR number must be a positive integer.")
    name, number_key = _GITHUB_TOOLS[tool_id]
    return name, {"owner": owner, "repo": repo, number_key: number, "method": "get"}


async def _github_call(name: str, args: dict[str, Any], token: str) -> str:
    # Official SDK v1.30's transport accepts an explicitly configured HTTPX client.
    # Never inherit system proxy settings or forward authorization to redirects.
    from httpx import AsyncClient
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    headers = {
        "Authorization": "Bearer " + token,
        "X-MCP-Readonly": "true",
        "X-MCP-Tools": name,
    }
    async with AsyncClient(headers=headers, follow_redirects=False, trust_env=False, timeout=TIMEOUT) as http:
        async with streamable_http_client(GITHUB_ENDPOINT, http_client=http) as (reader, writer, _):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                result = await session.call_tool(name, args)
                if result.isError:
                    raise IntegrationError("GitHub MCP declined the lookup. Check read permissions and repository access.")
                chunks = (block.text for block in result.content if getattr(block, "type", None) == "text")
                text = "\n".join(chunks)
                if not text:
                    raise IntegrationError("GitHub MCP returned no text for this item.")
                return text.replace(token, "[redacted]")[:10_000]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str,
                         headers: Any, newurl: str) -> None:
        return None


def _searxng_search(query: str) -> list[dict[str, str]]:
    params = urllib.parse.urlencode({"q": query, "format": "json"})
    req = urllib.request.Request(f"{WEB_ENDPOINT}?{params}", headers={"Accept": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    with opener.open(req, timeout=TIMEOUT) as response:
        data = response.read(MAX_WEB_RESPONSE + 1)
    if len(data) > MAX_WEB_RESPONSE:
        raise IntegrationError("SearXNG returned too much data; narrow the search.")
    payload = json.loads(data)
    rows = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise IntegrationError("SearXNG did not return results in JSON; check its local configuration.")
    results = []
    for row in rows[:30]:
        if not isinstance(row, dict):
            continue
        url = row.get("url")
        if not isinstance(url, str) or len(url) > 1_200 or any(ord(char) < 32 for char in url):
            continue
        try:
            parsed = urllib.parse.urlsplit(url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None:
                continue
        except ValueError:
            continue
        results.append({"title": str(row.get("title") or "")[:180], "url": url,
                        "snippet": str(row.get("content") or "")[:500]})
        if len(results) == 8:
            break
    return results


def run_lookup(tool_id: str, arguments: dict[str, Any], *, confirmed: bool = False) -> dict[str, Any]:
    """Only call from a manual, authenticated operator flow, never from a model."""
    if not isinstance(tool_id, str) or tool_id not in {*_GITHUB_TOOLS, "web.search"}:
        raise IntegrationError("Unknown or unsupported read-only tool.")
    if confirmed is not True:
        raise IntegrationError("Confirm the named destination and the exact arguments before sending.")
    if not isinstance(arguments, dict):
        raise IntegrationError("Invalid lookup arguments.")
    if tool_id in _GITHUB_TOOLS:
        name, args = _github_arguments(tool_id, arguments)
        available, setup = _configured(tool_id)
        if not available:
            raise IntegrationError(setup)
        token = os.environ.get(GITHUB_TOKEN_ENV, "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]{10,1024}", token):
            raise IntegrationError("Invalid GitHub MCP token configuration.")
        async def request() -> str:
            return await asyncio.wait_for(_github_call(name, args, token), timeout=TIMEOUT)
        try:
            text = asyncio.run(request())
        except IntegrationError:
            raise
        except Exception:
            # Never reflect nested HTTP, SDK or credential errors back to the browser.
            raise IntegrationError("GitHub MCP lookup failed. Check network, SDK and repository permissions.") from None
        return {"tool": tool_id, "source": "Official GitHub MCP", "untrusted": True, "text": text}

    query = arguments.get("query")
    if set(arguments) != {"query"} or not isinstance(query, str) or any(ord(char) < 32 for char in query):
        raise IntegrationError("Provide one line of public search terms; do not paste code or logs.")
    query = query.strip()
    if not 1 <= len(query) <= 240:
        raise IntegrationError("Enter a public search query between 1 and 240 characters.")
    available, setup = _configured(tool_id)
    if not available:
        raise IntegrationError(setup)
    try:
        results = _searxng_search(query)
    except IntegrationError:
        raise
    except (OSError, ValueError):
        raise IntegrationError("Local SearXNG is unavailable or not serving JSON on 127.0.0.1:8888.") from None
    return {"tool": tool_id, "source": "Local SearXNG", "untrusted": True, "results": results}
