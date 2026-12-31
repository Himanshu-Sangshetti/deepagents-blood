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
    assert parity.blood_strings(source) == ['one "two"\n$three \0 \0 four', "five six", "seven\n  eight", "nine {"]
