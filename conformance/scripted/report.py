"""Compare what two agents sent to the model, and write the side-by-side report of a head-to-head run."""

from __future__ import annotations

import hashlib
import json
import statistics

EXCERPT = 90


def text(value: object) -> str:
    return value if isinstance(value, str) else json.dumps(value, sort_keys=True, ensure_ascii=False)


def opening(request: dict) -> str:
    return next((text(m.get("content")) for m in request.get("messages", request.get("input", [])) if m.get("role") == "user"), "")


def canonical(requests: list[dict]) -> list[dict]:
    """Requests in an order that does not depend on which parallel subagent was faster."""
    if not requests:
        return []
    main, seen, keyed = opening(requests[0]), 0, []
    counts: dict[str, int] = {}
    for request in requests:
        name = opening(request)
        if name == main:
            seen += 1
        counts[name] = counts.get(name, 0) + 1
        keyed.append(((seen, name != main, "" if name == main else name, counts[name]), request))
    return [request for _, request in sorted(keyed, key=lambda pair: pair[0])]


def difference(want: object, got: object, path: str = "") -> tuple[str, object, object] | None:
    """The first place where two JSON values differ."""
    if type(want) is type(got) and isinstance(want, dict):
        for key in [*want, *(k for k in got if k not in want)]:
            if found := difference(want.get(key), got.get(key), f"{path}.{key}" if path else key):
                return found
        return None
    if type(want) is type(got) and isinstance(want, list):
        for i in range(max(len(want), len(got))):
            pair = (want[i] if i < len(want) else None, got[i] if i < len(got) else None)
            if found := difference(*pair, f"{path}[{i}]"):
                return found
        return None
    return None if want == got else (path, want, got)


def excerpt(value: object, at: int) -> str:
    if value is None:
        return "nothing"
    shown = text(value)
    start = max(0, at - 20)
    cut = shown[start : start + EXCERPT]
    return json.dumps(("…" if start else "") + cut + ("…" if start + EXCERPT < len(shown) else ""), ensure_ascii=False)


def divergence(python: list[dict], blood: list[dict]) -> str:
    """Where Blood's requests first leave Python's, in words. Empty if every request is the same."""
    want, got = canonical(python), canonical(blood)
    for i in range(max(len(want), len(got))):
        if i >= len(got) or i >= len(want):
            longer = "Python" if i < len(want) else "Blood"
            return f"{longer} sends {abs(len(want) - len(got))} more, from request {i + 1}"
        for key in ["messages", "tools", *sorted({*want[i], *got[i]} - {"messages", "tools"})]:
            if found := difference(want[i].get(key), got[i].get(key), key):
                path, a, b = found
                left, right = text(a), text(b)
                at = next((n for n, (x, y) in enumerate(zip(left, right)) if x != y), min(len(left), len(right)))
                return f"request {i + 1}, {path}: Python {excerpt(a, at)}, Blood {excerpt(b, at)}"
    return ""


def store(value: object, blobs: dict[str, object]) -> str:
    key = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:16]
    blobs[key] = value
    return key


def pack(requests: list[dict], blobs: dict[str, object]) -> list[dict]:
    """Requests with each message and tool list stored once, by hash."""
    packed = []
    for request in requests:
        entry = {**request, "messages": [store(m, blobs) for m in request["messages"]]}
        if "tools" in entry:
            entry["tools"] = store(entry["tools"], blobs)
        packed.append(entry)
    return packed


def unpack(packed: list[dict], blobs: dict[str, object]) -> list[dict]:
    requests = []
    for entry in packed:
        request = {**entry, "messages": [blobs[key] for key in entry["messages"]]}
        if "tools" in entry:
            request["tools"] = blobs[entry["tools"]]
        requests.append(request)
    return requests


def ms(value: float) -> str:
    return f"{value / 1000:.2f} s" if value >= 1000 else f"{value:.0f} ms"


def cell(samples: list[dict], key: str, form) -> str:
    if not samples:
        return "not run"
    return form(statistics.median(sample["cost"][key] for sample in samples))


def verdict(samples: list[dict], blocked: str, refused: str = "") -> str:
    """One word or line for a side: every sample has to pass."""
    if refused:
        return f"**refused**: {refused}"
    passed = sum(not sample["failed"] for sample in samples)
    if blocked:
        return f"**unblocked, still marked {blocked}**" if passed else f"blocked: {blocked}"
    if not samples:
        return "not run"
    if passed == len(samples):
        return "pass" if passed == 1 else f"pass {passed}/{passed}"
    reasons = sorted({reason for sample in samples for reason in sample["failed"]})
    return f"**FAIL** {passed}/{len(samples)}: {'; '.join(reasons)}"


def count(value: float) -> str:
    return f"{value:,.0f}"


COLUMNS = {
    "tool_calls": count,
    "turns": count,
    "tokens": count,
    "startup_ms": ms,
    "work_ms": ms,
    "teardown_ms": ms,
    "wall_ms": ms,
    "cpu_ms": ms,
    "rss_mb": lambda value: f"{value:.1f} MB",
}


def capabilities(tasks: dict[str, dict]) -> list[str]:
    """What each missing capability holds back, the one that blocks most first."""
    held: dict[str, list[str]] = {}
    for name, task in tasks.items():
        for need in task["missing"]:
            held.setdefault(need, []).append(name)
    lines = ["| missing capability | tasks that need it | unblocked by it alone |", "|---|---|---|"]
    for need, names in sorted(held.items(), key=lambda item: -len(item[1])):
        alone = [name for name in names if tasks[name]["missing"] == [need]]
        lines.append(f"| {need} | {len(names)}: {', '.join(names)} | {', '.join(alone) or 'none'} |")
    return lines if held else ["Nothing is blocked."]


def render(data: dict) -> str:
    """The side-by-side report, from nothing but the raw results."""
    lines = [
        f"# End-to-end tasks, Python against Blood: {data['name']}",
        "",
        f"Mode: {data['mode']}. Model: `{data['model']}`. {data['repeat']} run(s) of each task on each side, alternating; "
        "numbers are medians.",
        f"Upstream deepagents {data['upstream'][:12]} against this repo at {data['commit'][:12]}. "
        f"Machine: {data['machine']['platform']}, {data['machine']['cpus']} CPUs, Python {data['machine']['python']}.",
        "",
        *([f"**Stopped early:** {data['stopped']}.", ""] if data["stopped"] else []),
        "Each cell reads Python / Blood. The numbers of a blocked or failed task are not a comparison: Blood did less work.",
        "Startup is the sum over the run's agent processes of process start to ready, before any model call is "
        "answered; work is the rest of the run up to the last model reply (tools, request handling and waiting for "
        "the model reply); teardown is the rest until every agent process exits; total is startup plus work plus "
        "teardown.",
        data["token_note"],
        "",
        "| task | Python | Blood | tool calls | model turns | tokens | startup | work | teardown | total | CPU | peak memory |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, task in data["tasks"].items():
        sides = task["python"], task["blood"]
        refused = task.get("refused", "")
        cells = [verdict(task["python"], "", refused), verdict(task["blood"], ", ".join(task["missing"]), refused)]
        for key, form in COLUMNS.items():
            cells.append(" / ".join(cell(side, key, form) for side in sides))
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    lines += ["", "## What is missing", "", *capabilities(data["tasks"])]
    lines += ["", "## First point where the two diverge", "", data["divergence_note"], ""]
    for name, task in data["tasks"].items():
        if not (task["python"] and task["blood"]):
            where = "not compared"
        else:
            where = task["divergence"] or "nowhere; every request to the model is the same"
        lines.append(f"- **{name}:** {where}")
    return "\n".join(lines) + "\n"
