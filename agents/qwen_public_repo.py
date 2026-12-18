"""One credential-free public GitHub repository search for an approved run."""
from __future__ import annotations
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from qwen_integrations import _NoRedirect

ENDPOINT = "https://api.github.com/search/repositories"
MAX_RESPONSE = 512_000
PUBLIC_REPO_SCHEMA = {
    "type": "function",
    "function": {
        "name": "SearchPublicGitHub",
        "description": "When useful for this task, search GitHub public repository metadata once using the exact user-approved public keywords. No arguments. Does not open, download, or run any repository.",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    },
}


def validate_public_query(value: Any) -> str:
    if value is None or value == "":
        return ""
    if not isinstance(value, str):
        raise ValueError("Enter one line of public GitHub keywords.")
    query = value.strip(" ")
    query = re.sub(" +", " ", query)
    if not 1 <= len(query) <= 100 or not re.fullmatch(r"[\w.+ -]+", query) or not any(c.isalnum() for c in query):
        raise ValueError("Use 1–100 characters of public GitHub keywords only: words, spaces, dots, plus signs or hyphens.")
    return query


def search_public_repositories(query: str) -> list[dict[str, Any]]:
    query = validate_public_query(query)
    if not query:
        raise ValueError("Public GitHub search is not approved for this run.")
    params = urllib.parse.urlencode({"q": query + " is:public", "per_page": 5})
    req = urllib.request.Request(ENDPOINT + "?" + params, headers={
        "Accept": "application/vnd.github+json", "User-Agent": "qwen-team-public-repository-search"
    })
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(req, timeout=10) as response:
            raw = response.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            raise ValueError("GitHub returned too much data. Try a more specific public query.")
        payload = json.loads(raw)
    except urllib.error.HTTPError as exc:
        limited = exc.code == 429 or (exc.code == 403 and exc.headers.get("X-RateLimit-Remaining") == "0")
        raise ValueError("GitHub public search limit reached. Try again later." if limited
                         else "GitHub rejected or could not complete this public search.") from None
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ValueError("GitHub public search is unavailable from this computer.") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise ValueError("GitHub did not return public repository results.")
    rows = []
    for item in payload["items"][:5]:
        if not isinstance(item, dict) or item.get("private") is not False:
            continue
        name = item.get("full_name")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}", name):
            continue
        license_data = item.get("license")
        spdx = license_data.get("spdx_id") if isinstance(license_data, dict) else None
        language = item.get("language")
        stars = item.get("stargazers_count")
        rows.append({
            "repo": name, "url": "https://github.com/" + name,
            "language": language if isinstance(language, str) and re.fullmatch(r"[\w+# .-]{1,30}", language) else None,
            "stars": stars if type(stars) is int and stars >= 0 else None,
            "license_hint": spdx if isinstance(spdx, str) and re.fullmatch(r"[A-Za-z0-9-.+]{1,40}", spdx) else None,
        })
    return rows


def approved_lookup(query: str, on_lookup: Callable[[str, int], None]) -> Callable[[], dict[str, Any]]:
    """Bind only operator-written keywords. Repeated requests reuse the first response."""
    query = validate_public_query(query)
    cached: dict[str, Any] | None = None

    def lookup() -> dict[str, Any]:
        nonlocal cached
        if cached is None:
            try:
                rows = search_public_repositories(query)
                cached = {"source": "GitHub public search", "repositories": rows}
                on_lookup("ok", len(rows))
            except ValueError as error:
                cached = {"source": "GitHub public search", "error": str(error)}
                on_lookup("unavailable", 0)
        return cached

    return lookup
