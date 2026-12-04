# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Fuzz harness: the container-tag.yaml reader, scripts.tagfile.parse.

The contract, in scripts/tagfile.py's own words: the tag "is
repository-controlled and reaches ``docker tag`` and ``crane``, so it
is parsed strictly rather than passed through". The file is "a
deliberate subset of YAML" in which "``tag`` must hold a string", and
anything else "fails, naming the file". parse() raises ActionError for
that failure. So every input either:

* raises ActionError, whose message names the file and prints on the
  runner's strict UTF-8 stdout; or
* returns a string that fully matches Docker's tag grammar (at most
  128 characters; checked by an independent copy of the grammar
  below), appears verbatim in the file, and re-parses unchanged from
  a minimal ``tag: '<value>'`` file, and from ``tag: <value>`` where
  YAML would not read that plain value as null.

A planted file built from each input carries a tag known by
construction, plain, single- or double-quoted. parse() must return
exactly that tag, or refuse it where the tag grammar or YAML's null
words refuse it. No other exception may escape.

Run from the repository root: ``python fuzz/fuzz_tagfile.py`` fuzzes
from the seeds below; ``python fuzz/fuzz_tagfile.py <file>`` replays
one input.
"""

from __future__ import annotations

import functools
import pathlib
import string
import sys
from typing import Any

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from fuzz import common
from fuzz.common import require
from scripts.gha import ActionError
from scripts.tagfile import parse

LABEL = "fuzz/container-tag.yaml"

# Docker's reference.TagRegexp: [\w][\w.-]{0,127}, ASCII \w.
_TAG_FIRST = frozenset(string.ascii_letters + string.digits + "_")
_TAG_REST = _TAG_FIRST | frozenset(".-")
# YAML 1.2 core schema null words; a plain empty value is null too.
_YAML_NULLS = frozenset({"", "null", "Null", "NULL", "~"})
STYLES = ("plain", "single", "double")

SEEDS: tuple[bytes, ...] = (
    b"tag: 1.2.3\n",
    b"---\n# Release tag\ntag: 1.2.3\n",
    b"\xef\xbb\xbfname: x\r\ntag: 'v1.0'  # comment\r\n",
    b'tag: "latest"\nother: ~\n',
    b"tag: null\n",
    b"tag: 'null'\n",
    b"tag: 1.0\ntag: 2.0\n",
    b"tag:\n  nested: 1\n",
    b"tag: [a, b]\n",
    b"tag: &a x\n",
    b"tag: |\n  x\n",
    b'tag: "a\\tb"\n',
    b"other: {a: 1}\ntag: x\n",
    b"tag: -x\n",
    b"tag: x\n---\ntag: y\n",
    b"\x00tag: " + b"a" * 128 + b"\n",
    b"\x01tag: " + b"a" * 129 + b"\n",
    b"\x02" + b"_" * 128,
    b"tag: \xc3\xa9t\xc3\xa9\n",
    b"tag: \xff\xfe\n",
)


def docker_tag(value: str) -> bool:
    """Whether ``value`` is a Docker tag, by the grammar itself."""
    return (
        0 < len(value) <= 128
        and value[0] in _TAG_FIRST
        and all(char in _TAG_REST for char in value)
    )


def check_outcome(text: str, result: str | ActionError) -> None:
    """The properties every parse of ``text`` must have."""
    if isinstance(result, ActionError):
        message = str(result)
        require(LABEL in message, f"error does not name the file: {message!r}")
        common.emit("error", message)
        return
    require(type(result) is str, f"tag is not a string: {result!r}")
    require(docker_tag(result), f"accepted a tag Docker refuses: {result!r}")
    require(result in text, f"tag {result!r} does not appear in the file")
    forms = [f"tag: '{result}'\n"]
    if result not in _YAML_NULLS:
        forms.append(f"tag: {result}\n")
    for form in forms:
        again = common.outcome(functools.partial(parse, form, LABEL))
        require(again == result, f"{form!r} re-parsed as {again!r}, not {result!r}")


def planted(candidate: str, style: str) -> str:
    """A tag file whose tag is ``candidate`` written in ``style``."""
    value = {"plain": candidate, "single": f"'{candidate}'"}.get(
        style, f'"{candidate}"'
    )
    return f"---\n# planted\nname: x\ntag: {value}\n"


def expected_tag(candidate: str, style: str) -> str | None:
    """The tag a planted file must give, or None where it must fail."""
    if style == "plain" and candidate in _YAML_NULLS:
        return None
    return candidate if docker_tag(candidate) else None


def check_planted(candidate: str, style: str, result: str | ActionError) -> None:
    """parse() of planted(candidate, style) returns exactly the tag."""
    expected = expected_tag(candidate, style)
    if expected is None:
        require(
            isinstance(result, ActionError),
            f"planted {style} {candidate!r} was accepted as {result!r}",
        )
    else:
        require(
            result == expected,
            f"planted {style} {candidate!r} gave {result!r}",
        )


def decode(data: bytes) -> str:
    """The file's text: UTF-8, as tagfile.read() requires.

    read() refuses invalid UTF-8 before parse() sees it, so such input
    is read as Latin-1 instead of being skipped: every byte still
    reaches the parser as a character it could meet.
    """
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def check(data: bytes) -> None:
    """The fuzz target: one input, every property above."""
    text = decode(data)
    check_outcome(text, common.outcome(lambda: parse(text, LABEL)))
    style = STYLES[data[0] % len(STYLES)] if data else "plain"
    candidate = "".join(char for char in text if char in _TAG_REST)
    check_planted(
        candidate,
        style,
        common.outcome(lambda: parse(planted(candidate, style), LABEL)),
    )


def main() -> None:
    """Fuzz check() under Atheris, from the seeds unless given a file."""
    # The fuzz job supplies Atheris; the project does not depend on it.
    # aislop-ignore-next-line ai-slop/hallucinated-import
    import atheris

    # Atheris ships no type information.
    fuzzer: Any = atheris
    fuzzer.instrument_all()
    fuzzer.Setup(common.arguments(sys.argv, SEEDS), check)
    fuzzer.Fuzz()


if __name__ == "__main__":
    main()
