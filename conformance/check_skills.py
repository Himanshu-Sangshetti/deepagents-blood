"""Compare skill loading and the skills prompt with upstream on the same inputs.

The child process runs once against upstream and once against the Blood shim; the parent asserts they answer
identically. YAML error texts are the parsers' own, so only that a skill was refused as invalid YAML is compared.

    .venv/bin/python conformance/check_skills.py
"""

from __future__ import annotations

import datetime
import json
import logging
import math
import os
import random
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
UPSTREAM = REPO / ".upstream/repo/libs/deepagents"
SHIM = HERE / "shim"

RAISED = ("year ", "month ", "day ", "hour ", "minute ", "second ", "offset ", "invalid literal")

SCALARS = [
    "", "~", "null", "Null", "NULL", "nULL", "true", "True", "TRUE", "tRue", "yes", "No", "on", "OFF", "y", "n",
    "0", "-0", "+1", "12", "1_000", "007", "08", "0x1F", "0b101", "0o17", "1:30", "190:20:30", "1:60", "1.0", "-1.50",
    "1.", ".5", "+.5", "1e5", "1.0e5", "1.0e+5", "1.0E-7", "6.8523015e+5", ".inf", "-.Inf", ".nan", ".NaN", "100000000000000000.0",
    "0.00001", "12345678901234567890123", "2024-01-31", "2024-1-3", "2024-01-31T10:20:30Z", "2024-01-31 10:20:30.5 +05:30",
    "2024-01-31t1:02:03-7", "2024-13-01", "2023-02-29", "0000-01-01", "2024-01-01T25:00:00", "'quoted'", '"dq \\u00e9"',
    "plain text", "a: b", "[a, b]", "{a: 1}", "[1, true, null, 'x', 1.5]", "{k: [2024-01-01]}", "|\n  block\n  text",
    ">\n  folded\n  text", "!!str 12", "!!int '12'", "!!python/name:os.system", "&a x", "*missing", "é café", "- x",
    "tab\there", "@bad", "`bad", "key:value", "#comment", "x # comment", "=", "<<",
]

FRONTMATTERS = [
    "name: s\ndescription: d",
    "name: s\ndescription: d\nname: t",
    "base: &b {license: MIT, compatibility: py}\nname: s\ndescription: d\n<<: *b",
    "name: s\ndescription: d\nlicense: A\n<<: {license: B, compatibility: C}",
    "- name: s",
    "just text",
    "",
    "name: s\ndescription: d\n---x: 1",
    "name: s\ndescription: d\n...\nmore: 1",
    "? [a]\n: b\nname: s\ndescription: d",
    "name: s\ndescription: d\nmetadata:\n  1: a\n  '1': b\n  true: c\n  null: d\n  nested: {a: [1, 'b']}",
    "name: s\ndescription: d\nmetadata: [a]",
    "name: s\ndescription: d\nmetadata: text",
    "name: s\ndescription: d\nmetadata: {include_tools: [a, b]}",
    "name: s\ndescription: d\nmetadata: {include_tools: 'a, b'}",
    "name: s\ndescription: d\nallowed-tools: a,  b\tc,,d",
    "name: s\ndescription: d\nallowed-tools: [' a ', 1, '', b]",
    "name: s\ndescription: d\nallowed-tools: {a: 1}",
    "name: s\ndescription: d\nallowed-tools: 2024-01-01",
    "name: Bad--Name\ndescription: d",
    "name: '  s  '\ndescription: \"  d\\n  \"",
    "name: s\ndescription: " + "é" * 1100,
    "name: s\ndescription: d\ncompatibility: " + "x" * 600,
    "\tname: s",
    "name: s\n\tdescription: d",
    "name: s\ndescription: d: e",
    "name: s\ndescription: 'unclosed",
    'name: s\ndescription: "a long one\nthat wraps"',
    "name: s\ndescription: d\nallowed-tools: [\n  Read,\n  Write\n]",
    "name: s\r\ndescription: d\r\nallowed-tools: [\r\n  Read,\r\n  Write\r\n]",
    "name: s\ndescription: d\nmetadata: {\n  include_tools: a b\n}",
    "name: s\ndescription: d\n!!str <<: {allowed-tools: Bash}",
    "name: s\ndescription: d\nmetadata:\n  include_tools: deploy\t",
    "name: s\ndescription: d\nallowed-tools: Read  \t",
    "name: s\ndescription: d\nallowed-tools:\tRead",
    "name: s\ndescription: d\nx: y\u2028allowed-tools: Bash",
    "name: s\ndescription: d\nx: y\u2029allowed-tools: Bash",
    "name: s\ndescription: d\nx: y\x85allowed-tools: Bash",
    "name: s\ndescription: d\n# c\u2028allowed-tools: Bash",
    "name: s\ndescription: d\nmetadata:\n  k: -0.0",
    "name: s\ndescription: d\nmetadata:\n" + "".join(f"  k{i}: v\n" for i in range(3000)),
    "name: s\ndescription: d\n" + "---x\n" * 3000,
    "...",
    "0x1F\u2029.inf",
    "name: s\ndescription: d\nmetadata: {k: 0b1é, j: 1é.5}",
    "name: s\ndescription: d\nlicense: !!int 1:30x",
    "name: s\ndescription: d\nlicense: !!int -0.0",
    "name: s\ndescription: d\nlicense: !!int ''",
    "name: s\ndescription: d\nlicense: !!bool maybe",
    "name: s\ndescription: d\nlicense: !!float x",
    "name: s\ndescription: d\nlicense: !!timestamp x",
    "name: s\ndescription: !!float ' 1 '",
    "name: s\ndescription: !!float '1:30'",
    "name: s\ndescription: !!float ''",
    'name: s\ndescription: !!float -.5e3',
    'name: s\ndescription: !!float Infinity',
    'name: s\ndescription: !!float 1.2.3',
    'name: s\ndescription: !!int 0o17',
    'name: s\ndescription: !!int _1',
    "name: s\ndescription: !!int ' 007 '",
    'name: s\ndescription: !!int -0x_1F',
    'name: s\ndescription: !!int --1',
    'name: s\ndescription: !!int 1:99',
    'name: s\ndescription: !!int 08',
    "name: s\ndescription: !!int '+'",
    'name: s\ndescription: !!value hi',
    'name: s\ndescription: !!timestamp 2024-1-3',
    'name: s\ndescription: 2024-01-31T10:20:30+05:60',
    'name: s\ndescription: 2024-01-31T10:20:30-00:90',
    'name: s\ndescription: 1:30:30:30:30:30:30:30:30:30:30:30:0.5',
    'name: s\ndescription: 1:30:30:30:30:30:30:30:30:30:30:30:60',
    'name: s\ndescription: 1:30:15.25',
    'name: s\ndescription: -190:20:30.15',
    "name: s\ndescription: d\nmetadata: {k: !!int 0o17, !!value j: a}",
    "name: s\ndescription: d\nmetadata: {0: a, -0.0: b}",
    'name: s\ndescription: !!timestamp 2024-6-15t7:12:23+25:73',
    'name: s\ndescription: 2024-8-27 24:32:58-24:00',
    'name: s\ndescription: 2024-13-04 20:61:15+16:45',
    "name: s\ndescription: !!float ':inft'",
    'name: s\ndescription: !!float 1:x',
]

WRAPPERS = [
    "---\n{}\n---\nbody",
    "--- \t\n{}\n---  \n",
    "---\n\n\n{}\n---\n\nbody",
    "---\n{}\n---",
    "\ufeff---\n{}\n---\n",
    "---\r\n{}\r\n---\r\nbody",
    "---\n{}\n--- x\n---\nbody",
    "----\n{}\n---\n",
]

PATHS = [
    "/skills/user/", "/skills/user", "skills", "/skills", "/", "", "~/.claude/skills", "/a/my_team-x/skills/", "/a/built_in_skills",
    "/a/BUILT_IN_SKILLS/", "C:\\x\\y\\skills", "/x/éCOLE", "/x/o'neil's_2nd/skills", "/straße/skills", "/ßeta/skills", "/x/ǳ", "/x/ﬀ", "/x/İSTANBUL", "/ΟΔΟΣ_ΟΔΟΣ/skills", "/x/ΟΔΟΣ.", "/ახალი/skills", "/x/ᾳΣ'", "./skills", "../skills", "a//b/./c/",
]

NAMES = ["a", "a-b", "-a", "a-", "a--b", "A", "é", "über-tool", "漢", "🎉", "ß", "²", "１", "ǅ", "ª", "a_b", "a b", "x" * 64, "x" * 65, ""]


class Logs(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[list[str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        text = record.getMessage()
        if text.startswith("Invalid YAML in "):
            text = text.split(": ", 1)[0]
        self.lines.append([record.levelname, text])


def outcome(call: Any) -> Any:
    try:
        return call()
    except Exception as error:  # noqa: BLE001
        return {"raised": type(error).__name__, "message": str(error)}


def frontmatters() -> list[str]:
    fields = ["name", "description", "license", "compatibility", "allowed-tools", "metadata"]
    out = list(FRONTMATTERS)
    for scalar in SCALARS:
        for field in fields:
            base = {"name": "s", "description": "d"}
            base[field] = scalar
            out.append("\n".join(f"{k}: {v}" for k, v in base.items()))
        out.append(f"name: s\ndescription: d\nmetadata:\n  k: {scalar}")
    rng = random.Random(7)
    alphabet = "0123456789._:+-eExbTtZ "
    for _ in range(1500):
        scalar = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 12))).strip()
        out.append(f"name: s\ndescription: d\nmetadata:\n  k: {scalar}")
    return out


def documents() -> list[str]:
    """Whole documents for `yaml_safe_load`, which reads any YAML and not only a skill's mapping."""
    out = [*SCALARS, *FRONTMATTERS, *(f"k: {s}" for s in SCALARS), *(f"- {s}\n- {{{s}: 1}}" for s in SCALARS)]
    out += ["{true: a, 1: b, 1.0: c, '1': d, ~: e, 'null': f}", "[1.5, 100000000000000000.0, 1.0e-7, -0.0]", "\ufeffa: 1"]
    return out + [front.split("k: ", 1)[1] for front in frontmatters()[-1500:]]


def as_json(value: Any) -> Any:
    """What `yaml_safe_load` gives for a value of `yaml.safe_load`."""
    if isinstance(value, datetime.datetime):
        return {"$datetime": str(value)}
    if isinstance(value, datetime.date):
        return {"$date": str(value)}
    if isinstance(value, float) and not math.isfinite(value):
        return {"$float": str(value)}
    if isinstance(value, list):
        return [as_json(item) for item in value]
    if isinstance(value, dict):
        return {json_key(key): as_json(item) for key, item in value.items()}
    return value


def json_key(key: Any) -> str:
    if isinstance(key, datetime.date):
        return str(key)
    return key if isinstance(key, str) else json.dumps(key)


def loaded(module: Any, text: str) -> Any:
    """Parser messages differ, so of a `YAMLError` only that there was one is compared."""
    call = getattr(module, "_call", None)
    if call is not None:
        reply = call("safe_load", text=text)
        if "error" in reply:
            return {"error": reply["error"] if reply["error"].startswith(RAISED) else "yaml"}
        return reply
    try:
        return {"value": as_json(yaml.safe_load(text))}
    except yaml.YAMLError:
        return {"error": "yaml"}
    except Exception as error:  # noqa: BLE001
        return {"error": str(error) if str(error).startswith(RAISED) else "yaml"}


def offloaded() -> list[str]:
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    from deepagents.backends import FilesystemBackend
    from deepagents.graph import create_deep_agent

    class Model(GenericFakeChatModel):
        def bind_tools(self, *args: Any, **kwargs: Any) -> Any:
            return self

    with tempfile.TemporaryDirectory() as root:
        replies = iter([AIMessage("SUMMARY"), AIMessage("done"), AIMessage("done")])
        model = Model(messages=replies, profile={"max_input_tokens": 40000})
        agent = create_deep_agent(model=model, backend=FilesystemBackend(root_dir=root, virtual_mode=True))
        agent.invoke({"messages": [("user", "x " * 60000), ("assistant", "y " * 20000), ("user", "hi")]})
        return [path.parent.name for path in Path(root).rglob("*") if path.is_file()]


def child() -> None:
    from langchain.agents.middleware.types import ModelRequest
    from langchain_core.messages import SystemMessage

    from deepagents.backends.state import StateBackend
    from deepagents.middleware import skills as module
    from tests_stub import fake_model

    handler = Logs()
    log = logging.getLogger("deepagents.middleware.skills")
    log.addHandler(handler)
    log.setLevel(logging.DEBUG)
    log.propagate = False

    def logged(call: Any) -> Any:
        handler.lines = []
        return [outcome(call), handler.lines]

    results: dict[str, Any] = {}
    for at, text in enumerate(documents()):
        results[f"load {at} {text[:80]!r}"] = loaded(module, text)
    for at, front in enumerate(frontmatters()):
        results[f"front {at} {front[:80]!r}"] = logged(lambda: module._parse_skill_metadata(f"---\n{front}\n---\n", "/s/s/SKILL.md", "s"))
    for at, wrapper in enumerate(WRAPPERS):
        content = wrapper.replace("{}", "name: s\ndescription: d")
        results[f"wrapper {at}"] = logged(lambda: module._parse_skill_metadata(content, "/s/s/SKILL.md", "s"))
    for name in NAMES:
        results[f"name {name!r}"] = outcome(lambda: list(module._validate_skill_name(name, name)))

    listed = [
        {"name": "a", "description": "d", "path": "/p/a/SKILL.md", "license": "MIT", "compatibility": "py", "allowed_tools": ["x", "y"], "metadata": {}},
        {"name": "b<", "description": "{brace}", "path": "/p/'b'/SKILL.md", "license": None, "compatibility": "", "allowed_tools": [], "metadata": {}},
    ]
    errors = ["Cannot load skills from '/bad': <&>\"' é 🎉 \x7f\n", "x" * 1200, *[f"e{i}" for i in range(22)]]
    templates = [None, "{skills_locations}|{skills_load_warnings}|{skills_list}|{skill_script_usage}|{{literal}}", "{skills_locations}{skills_load_warnings}{skills_list}"]
    for path in PATHS:
        for sources in ([path], [path, (path, "Label")]):
            for template in templates:

                def section() -> Any:
                    keep = {} if template is None else {"system_prompt": template}
                    middleware = module.SkillsMiddleware(backend=StateBackend(), sources=sources, **keep)
                    out = [middleware.sources, middleware.source_labels, middleware.format_skills_list([])]
                    for state in ({}, {"skills_metadata": listed, "skills_load_errors": errors}, {"skills_load_errors": errors[:1]}):
                        request = ModelRequest(model=fake_model(), messages=[], system_message=SystemMessage("base"), state={"messages": [], **state})
                        out.append(middleware.modify_request(request).system_message.content_blocks)
                    return out

                results[f"section {path!r} {len(sources)} {template!r:.20}"] = outcome(section)
    for bad in [("a",), ("a", 1), (1, "a"), ("a", "b", "c")]:
        results[f"source {bad!r}"] = outcome(lambda: module.SkillsMiddleware(backend=StateBackend(), sources=[bad]) and None)
    for template in [1, "{skills_list}", "{skills_locations}{skills_load_warnings}{skills_list}{other}", "{skills_locations}{skills_load_warnings}{skills_list}}"]:
        def build() -> Any:
            middleware = module.SkillsMiddleware(backend=StateBackend(), sources=["/s"], system_prompt=template)
            request = ModelRequest(model=fake_model(), messages=[], state={"messages": []})
            return middleware.modify_request(request).system_message.content_blocks

        results[f"template {template!r}"] = outcome(build)
    results["history offload goes to the caller's backend"] = outcome(offloaded)
    json.dump(results, sys.stdout, default=repr)


def run(package: Path) -> dict[str, Any]:
    stub = HERE / "out"
    stub.mkdir(exist_ok=True)
    (stub / "tests_stub.py").write_text(
        "from langchain_core.language_models.fake_chat_models import FakeListChatModel\n"
        "def fake_model():\n    return FakeListChatModel(responses=['x'])\n"
    )
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(package), str(stub)]), "PYTHONDONTWRITEBYTECODE": "1"}
    done = subprocess.run([sys.executable, __file__, "--child"], env=env, capture_output=True, text=True, check=False)
    if done.returncode:
        sys.exit(f"check_skills: {package.name} failed:\n{done.stderr[-3000:]}")
    return json.loads(done.stdout)


def main() -> None:
    upstream, blood = run(UPSTREAM), run(SHIM)
    differ = [key for key in upstream if upstream[key] != blood.get(key)]
    for key in differ[:15]:
        print(key, "\n  upstream", json.dumps(upstream[key])[:300], "\n  blood   ", json.dumps(blood.get(key))[:300])
    if differ or upstream.keys() != blood.keys():
        sys.exit(f"check_skills: {len(differ)} of {len(upstream)} answers differ")
    print(f"check_skills: {len(upstream)} answers match upstream")


if __name__ == "__main__":
    child() if "--child" in sys.argv else main()
