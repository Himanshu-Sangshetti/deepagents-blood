"""Writes src/unicode_tables.blood from the Unicode data of the Python the tests run on.

    .upstream/venvs/code/bin/python libs/code/scripts/gen_unicode_tables.py
"""

import stringprep
import sys
import textwrap
import unicodedata
from pathlib import Path

OLD = unicodedata.ucd_3_2_0
EVERY = [cp for cp in range(sys.maxunicode + 1) if not 0xD800 <= cp <= 0xDFFF]
SCRIPTS = ["Fullwidth", "Latin", "Cyrillic", "Greek", "Armenian", "EastAsian", "Inherited", "Common"]
EAST_ASIAN = ("CJK", "HIRAGANA", "KATAKANA", "HANGUL", "BOPOMOFO", "IDEOGRAPHIC")


def runs(values):
    """`(first, last, value)` for every run of one value; `values` maps code points in order."""
    out = []
    for cp, value in values:
        if out and out[-1][1] == cp - 1 and out[-1][2] == value:
            out[-1][1] = cp
        else:
            out.append([cp, cp, value])
    return out


def ranges(test):
    return [n for first, last, _ in runs((cp, 1) for cp in range(sys.maxunicode + 1) if test(cp)) for n in (first, last)]


def script(c):
    name, category = unicodedata.name(c, ""), unicodedata.category(c)
    for token, found in (("FULLWIDTH LATIN", "Fullwidth"), ("LATIN", "Latin"), ("CYRILLIC", "Cyrillic"), ("GREEK", "Greek"), ("ARMENIAN", "Armenian")):
        if token in name:
            return found
    if any(token in name for token in EAST_ASIAN):
        return "EastAsian"
    if category.startswith("M"):
        return "Inherited"
    return "Common" if category[0] in "NPSZC" else "Other"


def cased(cp):
    """Whether `str.lower` sees a cased letter before a final sigma."""
    return (chr(cp) + "Σ").lower()[-1] == "ς"


def case_ignorable(cp):
    """Whether `str.lower` looks past this character for a cased letter."""
    return not cased(cp) and ("A" + chr(cp) + "Σ").lower()[-1] == "ς"


def unstable(cp):
    """Whether IDNA's nameprep changes this character on its own."""
    c = chr(cp)
    return stringprep.in_table_b1(c) or OLD.normalize("NFKC", stringprep.map_table_b2(c)) != c


PROHIBITED = ["c12", "c22", "c3", "c4", "c5", "c6", "c7", "c8", "c9"]


def decompositions():
    """Every character `ucd_3_2_0` decomposes, with what it decomposes to. Hangul is left to arithmetic."""
    for cp in EVERY:
        full = OLD.normalize("NFD", chr(cp))
        if full != chr(cp) and not 0xAC00 <= cp <= 0xD7A3:
            yield cp, [ord(c) for c in full]


def compositions():
    """Every pair `ucd_3_2_0` joins. Its normalizer reads today's tables with 3.2's exceptions, so it is asked."""
    for cp in EVERY:
        parts = unicodedata.decomposition(chr(cp))
        if parts and not parts.startswith("<") and len(parts.split()) == 2:
            first, second = (int(part, 16) for part in parts.split())
            joined = OLD.normalize("NFC", chr(first) + chr(second))
            if len(joined) == 1:
                yield first, second, ord(joined)


def table(name, doc, numbers):
    body = textwrap.fill(" ".join(f"{n}," for n in numbers), width=118, initial_indent="    ", subsequent_indent="    ")
    return "\n".join([f"/// {doc}", f"const {name}: [u32; {len(numbers)}] = [", body, "]", ""])


def main():
    scripts = [(cp, script(chr(cp))) for cp in range(sys.maxunicode + 1)]
    flat_scripts = [n for first, last, found in runs((cp, s) for cp, s in scripts if s != "Other") for n in (first, last, SCRIPTS.index(found))]
    # The 3.2 normalizer reorders marks by today's combining classes, not the ones `OLD.combining` answers.
    ccc = [n for first, last, value in runs((cp, unicodedata.combining(chr(cp))) for cp in EVERY if unicodedata.combining(chr(cp))) for n in (first, last, value)]
    decomposed = [n for cp, to in decompositions() for n in (cp, *to, *[0] * (4 - len(to)))]
    trip = [cp for cp in EVERY if cp > 127 and set("/?#@:") & set(unicodedata.normalize("NFKC", chr(cp)))]
    joins = [n for join in sorted(compositions()) for n in join]
    parts = [
        "/// Unicode data for unicode_security.blood. Written by libs/code/scripts/gen_unicode_tables.py; do not edit.\n"
        f"/// General categories, names and NFKC are Unicode {unicodedata.unidata_version}; the IDNA tables are Unicode 3.2, as RFC 3490 is.\n"
        "namespace deepagents_code\n",
        table("OTHER_CATEGORY", "First and last of each run whose general category starts with C.", ranges(lambda cp: unicodedata.category(chr(cp))[0] == "C")),
        table("SCRIPT_RUNS", f"First, last and script of each run: {', '.join(f'{i} {s}' for i, s in enumerate(SCRIPTS))}.", flat_scripts),
        table("CASED", "Runs of cased characters, as `str.lower` reads a final sigma.", ranges(cased)),
        table("CASE_IGNORABLE", "Runs of characters `str.lower` looks past around a sigma.", ranges(case_ignorable)),
        table("NETLOC_DELIMITER_LOOKALIKES", "Characters whose NFKC form holds `/`, `?`, `#`, `@` or `:`.", trip),
        table("IDNA_UNSTABLE", "Runs of characters nameprep changes.", ranges(unstable)),
        table("IDNA_PROHIBITED", "Runs of characters nameprep refuses.", ranges(lambda cp: any(getattr(stringprep, f"in_table_{t}")(chr(cp)) for t in PROHIBITED))),
        table("IDNA_RIGHT_TO_LEFT", "Runs of RandALCat characters (RFC 3454 table D.1).", ranges(lambda cp: stringprep.in_table_d1(chr(cp)))),
        table("IDNA_LEFT_TO_RIGHT", "Runs of LCat characters (table D.2).", ranges(lambda cp: stringprep.in_table_d2(chr(cp)))),
        table("COMBINING_CLASSES", "First, last and canonical combining class of each run where it is not zero.", ccc),
        table("DECOMPOSITIONS", "A character and the up to four it decomposes to, padded with zeros; sorted.", decomposed),
        table("COMPOSITIONS", "First, second and the character NFC joins them into, sorted.", joins),
    ]
    (Path(__file__).parents[1] / "src/unicode_tables.blood").write_text("\n".join(parts))


main()
