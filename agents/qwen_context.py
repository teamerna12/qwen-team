"""Deterministic, local-only model context helpers."""
import json
import re
import urllib.parse

INPUT_BUDGETS = {"planner": 24576, "coder": 32768, "tester": 8192, "reviewer": 24576}


class ContextBudgetError(ValueError):
    """A required prompt cannot safely fit; never silently drop it."""


def byte_budget(value):
    return len(value.encode("utf-8"))


def evidence_excerpt(text, limit=2600):
    lines = str(text).splitlines()
    chosen = set()
    pattern = re.compile(r"(?i)\b(fail(?:ed|ure)?|error|assert(?:ion\w*)?|expected|received|timeout|traceback|blocked|unverified)\b|^\s*[E>]\s+")
    for i, line in enumerate(lines):
        if pattern.search(line) and not re.match(r"(?i)^\s*.*\b0 failed\b", line):
            chosen.update(j for j in range(max(0, i - 1), min(len(lines), i + 3)))
    frames = re.compile(r'^\s*File "|^\s+at ')
    selected = [line for i, line in enumerate(lines) if (i in chosen or frames.search(line))
                and not (frames.search(line) and re.search(r"(?i)site-packages|node_modules|importlib", line))]
    if not selected:
        selected = lines[-10:]
    if len(selected) > 100:
        selected = selected[:50] + ["[additional matching log lines omitted]"] + selected[-49:]
    result = "\n".join(selected)
    if len(result) > limit:
        half = (limit - 29) // 2
        result = result[:half] + "\n[excerpt clipped]\n" + result[-half:]
    return result


def chunks_for_review(diff, limit=14000, max_parts=12):
    # Keep complete file patches, not just a sample of the first and last file.
    files = re.split(r"(?m)(?=^diff --git )", diff)
    parts = []
    current = ""
    for block in filter(None, files):
        if byte_budget(block) > limit:
            raise ContextBudgetError("One file diff is too large for review; split the change into smaller tasks.")
        if current and byte_budget(current + block) > limit:
            parts.append(current)
            current = ""
        current += block
    if current:
        parts.append(current)
    if len(parts) > max_parts:
        raise ContextBudgetError("Too many review groups; split the change into smaller tasks.")
    return parts or ["(no changes)"]


def prompt_guard(request, root, role, local, call, active_slot=None):
    budget = INPUT_BUDGETS[role]
    serialization = json.dumps({"messages": request["messages"], "tools": request.get("tools", [])},
                               ensure_ascii=False)
    estimated = byte_budget(serialization) + 256
    output = request["max_tokens"]
    metrics = {"action": "context_budget", "role": role,
               "configured_input_tokens": budget, "output_reserve": output,
               "slot_context": None, "count_source": "utf8_bytes_estimate"}
    count = estimated
    if local and active_slot:
        endpoint, n_ctx = active_slot
        metrics["slot_context"] = n_ctx
        budget = min(budget, max(0, n_ctx - output - 128))
        try:
            templated = call(endpoint + "/apply-template", payload={k: request[k] for k in
                             ("messages", "tools", "reasoning_effort") if k in request}, timeout=4)
            prompt = templated.get("prompt")
            if isinstance(prompt, str) and prompt:
                tokens = call(endpoint + "/tokenize", payload={"content": prompt, "add_special": False,
                              "parse_special": True}, timeout=4).get("tokens")
                if isinstance(tokens, list):
                    count = len(tokens)
                    metrics["count_source"] = "runtime_template_tokenizer"
        except (ValueError, OSError, KeyError, TypeError, AttributeError):
            pass
    metrics.update(input_budget=budget, input_count=count, fits=count <= budget)
    return metrics


def locate_running_slot(root, model, call):
    mirror = root
    try:
        running = call(root + "/running", timeout=2).get("running")
        if running is not None:
            row = next((m for m in running if isinstance(m, dict)
                        and m.get("model") == model and m.get("state") == "ready"), None)
            if row is None:
                return None
            target = urllib.parse.urlsplit(row.get("proxy") or "")
            if (target.scheme == "http" and target.hostname in {"localhost", "127.0.0.1", "::1"}
                    and target.port and not target.username and not target.password
                    and target.path in ("", "/") and not target.query and not target.fragment):
                mirror = f"http://127.0.0.1:{target.port}" if target.hostname != "::1" else f"http://[::1]:{target.port}"
            elif target.netloc:
                return None
            else:
                mirror = root + "/upstream/" + urllib.parse.quote(model, safe="")
    except (ValueError, OSError, AttributeError, TypeError):
        pass
    try:
        props = call(mirror + "/props", timeout=2)
        size = props.get("default_generation_settings", {}).get("n_ctx")
        alias = props.get("model_alias")
        if isinstance(size, int) and size > 0 and (alias == model or "/upstream/" in mirror and not alias):
            return mirror, size
    except (ValueError, OSError, AttributeError, TypeError):
        pass
    return None
