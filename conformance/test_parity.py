"""The parity gate fails on each thing it exists to catch."""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import parity  # noqa: E402

LEDGER = json.loads(parity.LEDGER.read_text())["modules"]
UTILS = "backends/utils.py"
FS = "middleware/filesystem.py"


def problems(change) -> str:
    ledger = copy.deepcopy(LEDGER)
    change(ledger)
    return "\n".join(parity.check(ledger))


@pytest.mark.parametrize(
    ("change", "want"),
    [
        (lambda m: m[UTILS]["symbols"].pop("validate_path"), "validate_path is missing from the ledger"),
        (lambda m: m.pop(UTILS), "backends/utils.py: missing from the ledger"),
        (lambda m: m[UTILS]["symbols"].update(validate_path="src/backends/paths.blood:gone"), "declares no 'gone'"),
        (lambda m: m[UTILS]["symbols"].update(validate_path="not ported:"), "validate_path needs a reason"),
        (lambda m: m[UTILS]["defaults"].pop("validate_path"), "parameter defaults differ"),
        (lambda m: m[FS].pop("signatures"), "shim signature of FilesystemMiddleware._apply_eviction_and_truncate"),
        (lambda m: m["backends/protocol.py"].pop("absent"), "no Blood literal holds 'ReadResult"),
    ],
)
def test_gate_fails(change, want: str) -> None:
    assert want in problems(change)


def test_blood_literals_are_read_as_their_values() -> None:
    """A literal nested in an interpolation counts too, after the rest."""
    source = '''
const A: str = "one \\"two\\"\\n$$three $name ${a.b("}")} four"
const B: str = "five " +
    "six"
// "in a comment"
const C: str = """
    seven
      eight
    """
test "a { brace" { let x = "only in a test" }
const D: str = r#"nine {"#
'''
    assert parity.blood_strings(source) == ['one "two"\n$three \0 \0 four', "five six", "seven\n  eight", "nine {", "}"]


def moved(module: str, old: str, new: str, monkeypatch) -> str:
    """The gate's output with one piece of an upstream module's source changed, as a moved pin would."""
    trees = parity.modules()
    source = (parity.UPSTREAM / module).read_text()
    assert old in source
    trees[module] = parity.ast.parse(source.replace(old, new, 1))
    monkeypatch.setattr(parity, "modules", lambda: trees)
    return "\n".join(parity.check(LEDGER))


@pytest.mark.parametrize(
    ("module", "old", "new", "want"),
    [
        (
            "middleware/summarization.py",
            'keep: ContextSize = ("messages", _DEFAULT_MESSAGES_TO_KEEP)',
            'keep: ContextSize = ("messages", 999)',
            "parameter defaults differ from the ledger: _DeepAgentsSummarizationMiddleware.__init__",
        ),
        ("backends/filesystem.py", "_DEFAULT_GLOB_TIMEOUT = 5", "_DEFAULT_GLOB_TIMEOUT = 6", "upstream's value changed"),
        ("backends/protocol.py", "DEFAULT_GREP_TIMEOUT: Final = 15", "DEFAULT_GREP_TIMEOUT: Final = 16", "does not define 16"),
    ],
)
def test_gate_sees_a_moved_pin(module: str, old: str, new: str, want: str, monkeypatch) -> None:
    assert want in moved(module, old, new, monkeypatch)


def test_gate_sees_a_changed_blood_default() -> None:
    def change(ledger) -> None:
        ledger["backends/protocol.py"]["blood_defaults"]["src/backends/protocol.blood:BackendProtocol.read"] = "offset: i64 = 7"

    assert "Blood parameter defaults differ" in problems(change)


def test_gate_refuses_a_constant_mapped_to_another_value() -> None:
    def change(ledger) -> None:
        ledger[FS]["symbols"]["_READ_FILE_MEDIA_SOURCE"] = "src/middleware/filesystem.blood:MEDIA_RESULT"

    assert "does not define 'read_file_media'" in problems(change)
