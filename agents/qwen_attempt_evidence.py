"""Immutable, local Git snapshots of the exact candidate presented to QA."""
from __future__ import annotations

import dataclasses
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import tempfile
import threading

_MAX_LIST = 16 * 1024 * 1024
_MAX_FILE = 32 * 1024 * 1024
_MAX_PATCH = 8 * 1024 * 1024
_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}\Z")
_CACHE = {
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".cache",
    "node_modules", ".venv", "venv", ".next", ".turbo",
}
_RUNTIME = {".qwen-team", "stop", ".gpu.lock"}
_PROTECTED_NAME = {
    ".envrc", ".npmrc", ".netrc", ".pypirc", ".pgpass", ".htpasswd",
    ".git-credentials", "auth.json", "token.json", "gateway.key",
    "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa",
}
_PROTECTED_SUFFIX = {".pem", ".key", ".pfx", ".p12", ".kdbx", ".jks", ".ppk", ".p8"}


class EvidenceError(ValueError):
    """The candidate was not safe to capture or cannot be verified."""


@dataclasses.dataclass(frozen=True)
class AttemptEvidence:
    run_id: str
    attempt: int
    base: str
    checkpoint: str
    ref: str
    tree: str
    diff_sha256: str
    changed_paths: tuple[str, ...]

    def to_dict(self) -> dict:
        data = dataclasses.asdict(self)
        data["changed_paths"] = list(self.changed_paths)
        return data


def _git(repo: Path, args: list[str], *, index: Path | None = None,
         data: bytes | None = None, limit: int = _MAX_LIST, attr_source: str | None = None) -> bytes:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0",
               GIT_ALLOW_PROTOCOL="", GIT_NO_REPLACE_OBJECTS="1",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_AUTHOR_NAME="Qwen local evidence", GIT_AUTHOR_EMAIL="evidence@qwen.invalid",
               GIT_COMMITTER_NAME="Qwen local evidence", GIT_COMMITTER_EMAIL="evidence@qwen.invalid")
    # Read exactly one benign setting using the same global/system values as
    # the live Git index. All write/attribute/diff operations stay isolated.
    if args == ["config", "--default", "false", "--get", "core.autocrlf"]:
        env.pop("GIT_CONFIG_NOSYSTEM", None)
        env.pop("GIT_CONFIG_GLOBAL", None)
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    if attr_source is not None:
        env["GIT_ATTR_SOURCE"] = attr_source
    command = ["git", "--no-pager", "-c", "core.fsmonitor=false", "-c", "core.splitIndex=false",
               "-c", "gc.auto=0", "-c", f"core.hooksPath={os.devnull}", "-c", "commit.gpgSign=false",
               "-c", "protocol.allow=never", *args]
    try:
        with tempfile.TemporaryFile() as stdin:
            if data is not None:
                stdin.write(data)
                stdin.seek(0)
            with subprocess.Popen(command, cwd=repo, env=env, stdin=stdin, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
                timer = threading.Timer(20, proc.kill)
                timer.daemon = True
                timer.start()
                try:
                    output = proc.stdout.read(limit + 1)
                    if len(output) > limit:
                        proc.kill()
                        raise EvidenceError(f"Git {args[0]} exceeds the evidence size limit.")
                    if proc.wait() != 0:
                        raise EvidenceError(f"Git {args[0]} could not safely capture or verify evidence.")
                    return output
                finally:
                    timer.cancel()
    except OSError as exc:
        raise EvidenceError(f"Unable to run Git {args[0]}.") from exc


def _repo(repo: Path) -> Path:
    repo = Path(repo)
    if not repo.is_absolute() or repo.resolve() != repo or not repo.is_dir():
        raise EvidenceError("Attempt evidence needs a local, non-linked checkout directory.")
    if str(repo).startswith(("//", "\\\\")):
        raise EvidenceError("Network checkouts are not supported for attempt evidence.")
    root = _git(repo, ["rev-parse", "--show-toplevel"], limit=4096)
    if Path(os.fsdecode(root.rstrip(b"\r\n"))).resolve() != repo:
        raise EvidenceError("Attempt evidence must be captured at the checkout root.")
    return repo


def _commit_id(repo: Path, sha: str) -> str:
    if not isinstance(sha, str) or not _OID.fullmatch(sha):
        raise EvidenceError("An exact Git commit ID is required.")
    actual = _git(repo, ["rev-parse", "--verify", f"{sha}^{{commit}}"], limit=256).strip()
    if actual != sha.encode("ascii"):
        raise EvidenceError("The recorded Git ID is not the exact commit.")
    return sha


def _classify(raw_path: bytes) -> tuple[Path, str]:
    path = PurePosixPath(os.fsdecode(raw_path))
    parts = path.parts
    if (not parts or path.is_absolute() or any(
            p in {"", ".", ".."} or "\\" in p or ":" in p or p.rstrip(" .") != p
            or any(ord(c) < 32 for c in p)
            for p in parts)):
        raise EvidenceError("A candidate pathname is not safe for cross-platform snapshots.")
    names = [p.casefold() for p in parts]
    leaf = names[-1]
    if any(n in {".git", ".ssh", ".aws"} or n.startswith("git~") for n in names):
        raise EvidenceError("A protected Git or credential directory appeared in the candidate.")
    if any(n in _RUNTIME or n.startswith(".qwen-team-recent") for n in names):
        kind = "runtime"
    elif any(n in _CACHE for n in names) or leaf.endswith((".pyc", ".pyo", ".tmp", ".log")):
        kind = "cache"
    elif (leaf in _PROTECTED_NAME or leaf == ".env" or leaf.startswith(".env.")
          or path.suffix.casefold() in _PROTECTED_SUFFIX):
        kind = "protected"
    else:
        kind = "source"
    return Path(*parts), kind


def _unsafe(st: os.stat_result) -> bool:
    return (stat.S_ISLNK(st.st_mode)
            or bool(getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def _file_state(repo: Path, rel: Path) -> tuple[bytes, int] | None:
    path = repo
    try:
        for i, part in enumerate(rel.parts):
            path /= part
            before = path.lstat()
            if _unsafe(before):
                raise EvidenceError(f"Linked path is not supported in attempt evidence: {rel.as_posix()}.")
            if i < len(rel.parts) - 1 and not stat.S_ISDIR(before.st_mode):
                # A real regular file replacing a directory makes old children absent.
                if stat.S_ISREG(before.st_mode):
                    return None
                raise EvidenceError(f"Unsupported parent path in attempt evidence: {rel.as_posix()}.")
        if stat.S_ISDIR(before.st_mode):
            return None  # A real directory is not a file at this path.
        if not stat.S_ISREG(before.st_mode) or before.st_size > _MAX_FILE:
            raise EvidenceError(f"File is unsupported or exceeds the evidence size limit: {rel.as_posix()}.")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            start = os.fstat(stream.fileno())
            raw = stream.read(_MAX_FILE + 1)
            end = os.fstat(stream.fileno())
        after = path.lstat()
        identity = lambda s: (s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns)
        if (path.resolve() != path or len(raw) > _MAX_FILE
                or not identity(before) == identity(start) == identity(end) == identity(after)):
            raise EvidenceError(f"File changed while capturing attempt evidence: {rel.as_posix()}.")
        return raw, after.st_mode
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise EvidenceError(f"Could not safely read candidate path: {rel.as_posix()}.") from exc


def _entries(raw: bytes, *, tree: bool) -> dict[bytes, tuple[bytes, bytes]]:
    entries = {}
    for record in raw.rstrip(b"\0").split(b"\0") if raw else ():
        header, path = record.split(b"\t", 1)
        mode, second, third = header.split(b" ")
        if not tree and third != b"0":
            raise EvidenceError("Resolve Git index conflicts before capturing attempt evidence.")
        entries[path] = (mode, third if tree else second)
    return entries


def _snapshot_tree(repo: Path, base: str, index: Path) -> tuple[str, tuple[str, ...]]:
    base_entries = _entries(_git(repo, ["ls-tree", "-r", "-z", base]), tree=True)
    index_entries = _entries(_git(repo, ["ls-files", "--stage", "-z"]), tree=False)
    untracked = _git(repo, ["ls-files", "--others", "--exclude-standard", "-z"])
    paths = base_entries.keys() | index_entries.keys() | set(untracked.rstrip(b"\0").split(b"\0"))
    paths.discard(b"")
    if len(paths) > 100_000:
        raise EvidenceError("Too many candidate paths for attempt evidence.")
    # --eol would read candidate paths before we have rejected symlinks and junctions.
    # Read Git's text attributes from the live index only; this does not run filters.
    attr_raw = _git(repo, ["check-attr", "--cached", "-z", "--stdin", "text", "eol"],
                    data=b"".join(path + b"\0" for path in sorted(paths)))
    attr_parts = attr_raw.split(b"\0")
    attrs = {(path, attr): value for path, attr, value in
             zip(attr_parts[0:-1:3], attr_parts[1:-1:3], attr_parts[2:-1:3])}
    auto_crlf = _git(repo, ["config", "--default", "false", "--get", "core.autocrlf"],
                    limit=256).strip().lower() in {b"true", b"input", b"yes", b"on", b"1"}
    blob_algo = "sha1" if len(base) == 40 else "sha256"
    changes = []
    entries = []
    seen = set()
    for raw_path in sorted(paths):
        rel, kind = _classify(raw_path)
        folded = rel.as_posix().casefold() if os.name == "nt" else rel.as_posix()
        if folded in seen:
            raise EvidenceError("Case-colliding candidate paths cannot be safely captured.")
        seen.add(folded)
        old = base_entries.get(raw_path)
        current = index_entries.get(raw_path)
        if not old and not current and kind in {"runtime", "cache"}:
            continue
        if not old and kind == "protected":
            raise EvidenceError(f"Protected candidate path is not allowed: {rel.as_posix()}.")
        if any(item and item[0] not in {b"100644", b"100755"} for item in (old, current)):
            raise EvidenceError(f"Links or submodules are not supported in evidence: {rel.as_posix()}.")
        # ls-files lists embedded working trees with a trailing slash rather than their files.
        if raw_path.endswith(b"/"):
            raise EvidenceError(f"Nested Git checkout is not supported in evidence: {rel.as_posix()}.")
        file = _file_state(repo, rel)
        if file is None:
            new = None
        else:
            payload, file_mode = file
            mode = ((current or old or (b"100644",))[0] if os.name == "nt"
                    else (b"100755" if file_mode & stat.S_IXUSR else b"100644"))
            text_attr = attrs.get((raw_path, b"text"))
            eol_attr = attrs.get((raw_path, b"eol"))
            if text_attr != b"unset" and b"\0" not in payload and b"\r\n" in payload:
                normalized = payload.replace(b"\r\n", b"\n")
                norm_oid = hashlib.new(blob_algo, b"blob %d\0" % len(normalized) + normalized).hexdigest().encode("ascii")
                looks_text = (b"\r" not in normalized
                              and not any(n < 32 and n not in (8, 9, 10, 12, 27) for n in normalized[:8000]))
                if (text_attr == b"set" or eol_attr in {b"lf", b"crlf"}
                    or ((auto_crlf or text_attr == b"auto") and looks_text)
                    or any(item and item[1] == norm_oid for item in (old, current))):
                    payload = normalized
            oid = hashlib.new(blob_algo, b"blob %d\0" % len(payload) + payload).hexdigest().encode("ascii")
            new = (mode, oid)
        if new == old:
            if new is not None:
                entries.append(new[0] + b" " + new[1] + b"\t" + raw_path + b"\0")
            continue
        if kind != "source":
            raise EvidenceError(f"Protected runtime or credential path changed: {rel.as_posix()}.")
        changes.append(rel.as_posix())
        if new is not None:
            if old is None or new[1] != old[1]:
                written = _git(repo, ["hash-object", "-w", "--no-filters", "--stdin"],
                               data=payload, limit=256).strip()
                if written != new[1]:
                    raise EvidenceError("Git failed to verify a captured blob.")
            entries.append(new[0] + b" " + new[1] + b"\t" + raw_path + b"\0")
    if entries:
        _git(repo, ["update-index", "-z", "--index-info"], index=index, data=b"".join(entries))
    else:
        _git(repo, ["read-tree", "--empty"], index=index)
    tree = _git(repo, ["write-tree"], index=index, limit=256).decode("ascii").strip()
    return tree, tuple(changes)


def _patch(repo: Path, base: str, tree: str) -> bytes:
    return _git(repo, ["-c", "core.quotePath=true", "diff", "--binary", "--full-index",
                       "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames",
                       "--no-relative", "--no-indent-heuristic", "--diff-algorithm=myers",
                       "--ignore-submodules=none", "--src-prefix=a/", "--dst-prefix=b/",
                       "--unified=3", base, tree, "--"], limit=_MAX_PATCH, attr_source=tree)


def _identity(base: str, tree: str, patch: bytes) -> str:
    return hashlib.sha256(base.encode("ascii") + b"\0" + tree.encode("ascii") + b"\0" + patch).hexdigest()


def _capture(repo: Path, base: str) -> tuple[str, tuple[str, ...], str]:
    with tempfile.TemporaryDirectory(prefix="qwen-evidence-") as tmp:
        tree, paths = _snapshot_tree(repo, base, Path(tmp) / "index")
    return tree, paths, _identity(base, tree, _patch(repo, base, tree))


def _ref(run_id: str, attempt: int) -> str:
    if (not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id) or ".." in run_id
            or run_id.endswith((".", ".lock")) or type(attempt) is not int or not 1 <= attempt <= 9999):
        raise EvidenceError("Invalid run ID or attempt number for evidence.")
    return f"refs/qwen-attempts/{run_id}/{attempt}"


def checkpoint_attempt(repo: Path, *, run_id: str, attempt: int, base: str) -> AttemptEvidence:
    """Capture and pin an attempt without touching the public branch or live index."""
    ref = _ref(run_id, attempt)
    repo = _repo(repo)
    base = _commit_id(repo, base)
    tree, paths, digest = _capture(repo, base)
    message = f"Qwen attempt evidence\n\nRun: {run_id}\nAttempt: {attempt}\nDiff-SHA256: {digest}\n"
    checkpoint = _git(repo, ["commit-tree", tree, "-p", base],
                      data=message.encode("ascii"), limit=256).decode("ascii").strip()
    _git(repo, ["update-ref", ref, checkpoint, "0" * len(base)])
    return AttemptEvidence(run_id, attempt, base, checkpoint, ref, tree, digest, paths)


def fingerprint_attempt(repo: Path, *, base: str) -> str:
    """Return the current candidate fingerprint, writing no refs or live index."""
    repo = _repo(repo)
    return _capture(repo, _commit_id(repo, base))[2]


def attempt_diff(repo: Path, evidence: AttemptEvidence | dict) -> str:
    """Review the exact immutable checkpoint (including newly created files)."""
    if isinstance(evidence, dict):
        try:
            evidence = AttemptEvidence(**evidence)
        except TypeError as exc:
            raise EvidenceError("Malformed attempt evidence.") from exc
    repo = _repo(repo)
    if evidence.ref != _ref(evidence.run_id, evidence.attempt):
        raise EvidenceError("Attempt evidence ref does not match its run and attempt.")
    base = _commit_id(repo, evidence.base)
    checkpoint = _commit_id(repo, evidence.checkpoint)
    ref_oid = _git(repo, ["rev-parse", "--verify", evidence.ref], limit=256).decode("ascii").strip()
    meta = _git(repo, ["rev-list", "--parents", "--max-count=1", checkpoint], limit=512).decode("ascii").split()
    tree = _git(repo, ["rev-parse", f"{checkpoint}^{{tree}}"], limit=256).decode("ascii").strip()
    if ref_oid != checkpoint or meta != [checkpoint, base] or tree != evidence.tree:
        raise EvidenceError("Attempt evidence no longer matches its pinned checkpoint.")
    patch = _patch(repo, base, tree)
    if _identity(base, tree, patch) != evidence.diff_sha256:
        raise EvidenceError("Attempt evidence hash did not match its pinned checkpoint.")
    return patch.decode("utf-8", errors="replace")


def log_excerpt(text: str | bytes, *, limit: int = 4096) -> str:
    """Return up to limit characters from a log, emphasizing the end on truncation."""
    if type(limit) is not int or not 1 <= limit <= 65_536:
        raise ValueError("Invalid log excerpt limit.")
    if isinstance(text, bytes):
        text = text[-(limit * 4 + 1):].decode("utf-8", errors="replace")
    truncated = len(text) > limit
    text = "".join(ch if ch in "\n\t" or (ch >= " " and ch != "\x7f") else " " for ch in text[-limit:])
    if not truncated:
        return text
    prefix = "… truncated …\n"
    if limit <= len(prefix):
        return text[-limit:]
    return prefix + text[-(limit - len(prefix)):]
