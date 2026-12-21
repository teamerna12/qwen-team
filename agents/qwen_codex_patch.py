"""Bounded, shell-free application of Codex proposals to an authorized worktree."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import tempfile
from typing import NamedTuple

import qwen_agent

MAX_FILES = 8
MAX_FILE_BYTES = 12288
MAX_PROMPT_BYTES = 65536
MAX_RESPONSE_BYTES = 65536

RESPONSE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["summary", "edits"],
    "properties": {
        "summary": {"type": "string"},
        "edits": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["path", "content"],
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
        }},
    },
}


class Snapshot(NamedTuple):
    data: bytes
    text: str
    digest: str


def _path(root, name):
    if not isinstance(name, str) or len(name) > 240 or not re.fullmatch(r"[A-Za-z0-9_. /-]+", name):
        raise ValueError("Codex patch paths must be plain relative paths.")
    parts = PurePosixPath(name).parts
    if (not parts or "/".join(parts) != name
            or any(part in {".", ".."} or part.endswith((" ", ".")) for part in parts)):
        raise ValueError("Codex patch paths must be canonical relative file paths.")
    if parts[0].lower() == ".qwen-team" or name.lower() == ".qwen-team.json":
        raise ValueError("Codex patches cannot change Qwen run or validation settings.")
    expected = root.joinpath(*parts)
    if expected.resolve() != expected or any(parent.is_symlink() for parent in [expected, *expected.parents] if parent != root):
        raise ValueError("Codex patches cannot use linked paths.")
    return qwen_agent._resolve_in_workspace(name, root)


def snapshots(root, allowed, tracked, secret_filename, has_secret):
    if not isinstance(allowed, list) or not allowed or len(allowed) > MAX_FILES:
        raise ValueError(f"Codex needs an exact plan allowlist of 1-{MAX_FILES} tracked text files.")
    result = {}
    total = 0
    for raw in allowed:
        name = raw.replace("\\", "/") if isinstance(raw, str) else raw
        target = _path(root, name)
        if name in result or name not in tracked or not target.is_file() or target.stat().st_nlink != 1:
            raise ValueError("Codex requires unique, existing tracked files; no new files or links.")
        if secret_filename(name):
            raise ValueError("Codex scope includes a protected or secret-bearing filename.")
        with target.open("rb") as live:
            data = live.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES or b"\0" in data:
            raise ValueError("Codex scope contains a binary or oversized file.")
        try:
            raw_text = data.decode("utf-8")
        except UnicodeError as exc:
            raise ValueError("Codex only receives UTF-8 text files.") from exc
        if raw_text.startswith("\ufeff") or "\r" in raw_text.replace("\r\n", ""):
            raise ValueError("Unsupported text encoding or newlines for the Codex patch.")
        if b"\r\n" in data and b"\n" in data.replace(b"\r\n", b""):
            raise ValueError("Codex patch cannot change a file with mixed line endings.")
        text = raw_text.replace("\r\n", "\n")
        if has_secret(text):
            raise ValueError("Potential secret found; no file content was sent to Codex.")
        total += len(data)
        if total > 36000:
            raise ValueError("Codex scoped files exceed the handoff size limit.")
        result[name] = Snapshot(data, text, hashlib.sha256(data).hexdigest())
    return result


def _write(path, content):
    fd, tmp = tempfile.mkstemp(prefix=".qwen-patch-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(content)
        os.chmod(tmp, path.stat().st_mode & 0o777)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def apply(root, proposed, frozen, has_secret):
    if not isinstance(proposed, dict) or set(proposed) != {"summary", "edits"} or not isinstance(proposed["summary"], str):
        raise ValueError("Codex response does not match the patch schema.")
    edits = proposed["edits"]
    if not isinstance(edits, list) or not 1 <= len(edits) <= len(frozen):
        raise ValueError("Codex returned no usable patch or too many edits.")
    prepared = {}
    for edit in edits:
        if not isinstance(edit, dict) or set(edit) != {"path", "content"}:
            raise ValueError("Each Codex edit needs an exact path and replacement text.")
        name, content = edit["path"], edit["content"]
        target = _path(root, name)
        if name in prepared or name not in frozen:
            raise ValueError("Codex edited a duplicate or non-allowlisted file.")
        if not isinstance(content, str) or not content.strip() or "\0" in content or "\r" in content or has_secret(content):
            raise ValueError("Codex returned unsafe or invalid replacement text.")
        encoded = content.encode("utf-8")
        prior = frozen[name]
        if len(encoded) > MAX_FILE_BYTES or not target.is_file() or target.stat().st_nlink != 1:
            raise ValueError("The Codex replacement is too large or its target no longer qualifies.")
        if b"\r\n" in prior.data:
            encoded = encoded.replace(b"\n", b"\r\n")
        if encoded != prior.data:
            prepared[name] = (encoded, prior)
    if not prepared:
        raise ValueError("Codex returned an unchanged patch.")
    for name, (_, prior) in prepared.items():
        target = _path(root, name)
        with target.open("rb") as handle:
            current = handle.read(MAX_FILE_BYTES + 1)
        if hashlib.sha256(current).hexdigest() != prior.digest:
            raise ValueError("A target changed since Codex received its snapshot; patch was not applied.")
    written = []
    try:
        for name, (data, _) in prepared.items():
            _write(_path(root, name), data)
            written.append(name)
    except OSError as exc:
        for name in reversed(written):
            _write(_path(root, name), prepared[name][1].data)
        raise ValueError("Could not apply the patch; changes were rolled back.") from exc
    return written


def read_response(path):
    with path.open("rb") as handle:
        raw = handle.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("Codex response exceeded the patch size limit.")
    try:
        return json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise ValueError("Codex did not return a valid patch response.") from exc

