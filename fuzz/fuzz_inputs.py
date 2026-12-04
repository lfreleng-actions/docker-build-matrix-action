# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Fuzz harness: the caller's JSON inputs, changed_files and images.

scripts.changes.parse_changed_files() reads "The changed_files input,
normalised; None when it is unset", refusing with ActionError anything
that is not "a JSON array of strings: paths relative to the repository
root", an empty path, a control character, an absolute path or a
'..' segment. So for any input it either:

* returns None, exactly when the input is blank;
* raises ActionError, with a message the action can print on its
  strict UTF-8 stdout; or
* returns a tuple of unique, normalised, relative paths, none empty,
  none with a '..' segment or a control character, each one the
  action can print, since it names paths in notices.

A planted list of paths, serialised here, must give exactly the paths
normalised by the rules above, in order, each once, or be refused when
any path breaks them.

scripts.spec.parse_explicit() "Parse[s] and schema-check[s] the
caller's explicit ``images`` input": a "non-empty JSON array of
objects with string 'name' and 'context' keys; optional
'dockerfile'/'target' take strings and 'build_args' a list of
KEY=VALUE strings", where, as in jq's ``//``, null and false count as
absent. "The outputs re-serialise this, so it must survive as JSON
text", and a lone surrogate is refused. So it either raises
ActionError or returns a non-empty list of such objects whose
jqjson.dumps() text encodes as UTF-8 and re-parses to the same text.
A planted entry list must come back exactly, types included, or be
refused where the schema or the encoding refuses it.

Run from the repository root: ``python fuzz/fuzz_inputs.py`` fuzzes
from the seeds below; ``python fuzz/fuzz_inputs.py <file>`` replays
one input.
"""

from __future__ import annotations

import json
import pathlib
import sys
from typing import Any

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from fuzz import common
from fuzz.common import require
from scripts import jqjson
from scripts.changes import parse_changed_files
from scripts.gha import ActionError
from scripts.spec import parse_explicit

# Planted fields are separated by this character.
SEPARATOR = "\x01"


def _deep(depth: int) -> bytes:
    return b"[" * depth + b"]" * depth


SEEDS: tuple[bytes, ...] = (
    b'["a/Dockerfile", "./b/", "a//c/./d", "a/Dockerfile"]',
    b'["/etc/passwd"]',
    b'["a/../b"]',
    b'["a\\u0007b"]',
    b'["a\\u0085b"]',
    b'[""]',
    b'["a\\ud800b"]',
    b'["\\ud83d\\ude00"]',
    b"[\xed\xa0\x80]",
    b"  \n",
    b"[]",
    b'{"a": 1}',
    b"[1, NaN]",
    b'[{"name":"a","context":"a"}]',
    b'[{"name":"a","context":"a","dockerfile":false,"target":null,"build_args":["K=V"]}]',
    b'[{"name":"a","context":"a","dockerfile":0}]',
    b'[{"name":"a","context":"a","dockerfile":[],"target":{}}]',
    b'[{"name":"a","context":"a","x":[1e-7,1.50,-0,12345678901234567890]}]',
    b'[{"name":"a","context":"a","x":1e9999999999999999999}]',
    b'[{"name":"a","context":"a","custom":"\\ud800"}]',
    b'[{"name":"a\\u007f","context":"\\u2028"}]',
    _deep(1000),
    _deep(100000),
    b'[{"name":"a","context":"a","x":' + _deep(1000) + b"}]",
    b"\x02name\x01ctx\x01K=V",
    b"\x04na\xedme\x01ctx",
)


def _control(char: str) -> bool:
    # Unicode category Cc: C0 controls, DEL and C1 controls.
    return ord(char) < 0x20 or 0x7F <= ord(char) <= 0x9F


def _encodable(text: str) -> bool:
    return not any(0xD800 <= ord(char) <= 0xDFFF for char in text)


def _normal(path: str) -> bool:
    """Whether a path is in normal form: no empty or '.' segment."""
    segments = path.split("/")
    return path == "." or all(segment not in ("", ".") for segment in segments)


def check_changed_files(raw: str, result: tuple[str, ...] | ActionError | None) -> None:
    """The properties of every parse_changed_files() result."""
    require((result is None) == (not raw.strip()), f"None/blank mismatch: {result!r}")
    if result is None:
        return
    if isinstance(result, ActionError):
        common.emit("error", str(result))
        return
    require(type(result) is tuple, f"not a tuple: {result!r}")
    require(len(set(result)) == len(result), f"duplicate paths: {result!r}")
    for path in result:
        require(type(path) is str and path != "", f"empty or non-str path {path!r}")
        require(not path.startswith("/"), f"absolute path {path!r}")
        require(".." not in path.split("/"), f"'..' segment in {path!r}")
        require(not any(map(_control, path)), f"control character in {path!r}")
        require(_encodable(path), f"unencodable path {path!r}")
        require(_normal(path), f"path not normalised: {path!r}")
        common.emit("notice", f"changed_files: '{path}'")


def expected_changed_files(paths: list[str]) -> tuple[str, ...] | None:
    """What a planted list must give; None where it must be refused."""
    # A dict keeps first-seen order with a linear membership test.
    found: dict[str, None] = {}
    for path in paths:
        if (
            not path
            or path.startswith("/")
            or ".." in path.split("/")
            or any(map(_control, path))
            or not _encodable(path)
        ):
            return None
        kept = [segment for segment in path.split("/") if segment not in ("", ".")]
        normal = "/".join(kept) or "."
        found.setdefault(normal)
    return tuple(found)


def check_planted_changed_files(
    paths: list[str], result: tuple[str, ...] | ActionError | None
) -> None:
    """parse_changed_files(json.dumps(paths)) gives exactly the expected."""
    expected = expected_changed_files(paths)
    if expected is None:
        require(isinstance(result, ActionError), f"{paths!r} accepted as {result!r}")
    else:
        require(common.same(result, expected), f"{paths!r} gave {result!r}")


def _absent(value: object) -> bool:
    # As jq's //, which falls through only on null and false.
    return value is None or value is False


def check_explicit(result: list[Any] | ActionError) -> None:
    """The properties of every parse_explicit() result."""
    if isinstance(result, ActionError):
        common.emit("error", str(result))
        return
    require(
        type(result) is list and len(result) > 0, f"not a non-empty list: {result!r}"
    )
    for entry in result:
        require(type(entry) is dict, f"entry not an object: {entry!r}")
        for key in ("name", "context"):
            require(type(entry.get(key)) is str, f"{key} not a string: {entry!r}")
        for key in ("dockerfile", "target"):
            value = entry.get(key)
            require(
                _absent(value) or type(value) is str, f"{key} not a string: {entry!r}"
            )
        build_args = entry.get("build_args")
        require(
            _absent(build_args)
            or (
                type(build_args) is list and all(type(arg) is str for arg in build_args)
            ),
            f"build_args not a list of strings: {entry!r}",
        )
    text = jqjson.dumps(result)
    require(_encodable(text), f"output not encodable as UTF-8: {text!r}")
    require(jqjson.dumps(jqjson.loads(text)) == text, f"no round trip for {text!r}")


# Planted entries: the extra keys, and whether the schema accepts them.
VARIANTS: tuple[tuple[dict[str, Any], bool], ...] = (
    ({}, True),
    ({"dockerfile": False, "target": None}, True),
    ({"dockerfile": "Dockerfile.x", "target": "t"}, True),
    ({"build_args": ["K=V"]}, True),
    ({"custom": "kept"}, True),
    ({"dockerfile": 0}, False),
    ({"target": True}, False),
    ({"build_args": "K=V"}, False),
    ({"build_args": ["K=V", 1]}, False),
    ({"name": 1}, False),
    ({"dockerfile": []}, False),
    ({"target": {}}, False),
    ({"dockerfile": "Dockerfile", "target": ["t"]}, False),
)


def planted_entries(fields: list[str], variant: int) -> tuple[list[Any], bool]:
    """A planted images input and whether it must be accepted."""
    extra, valid = VARIANTS[variant % len(VARIANTS)]
    entry: dict[str, Any] = {"name": fields[0], "context": fields[-1], **extra}
    if "build_args" in extra and valid:
        entry["build_args"] = fields
    strings = [entry["name"], entry["context"], *entry.get("build_args", [])]
    texts = [value for value in strings if isinstance(value, str)]
    return [entry], valid and all(map(_encodable, texts))


def check_planted_explicit(
    planted: list[Any], valid: bool, result: list[Any] | ActionError
) -> None:
    """parse_explicit(json.dumps(planted)) returns exactly ``planted``."""
    if valid:
        require(common.same(result, planted), f"{planted!r} gave {result!r}")
    else:
        require(isinstance(result, ActionError), f"{planted!r} accepted as {result!r}")


def check(data: bytes) -> None:
    """The fuzz target: one input, every property above."""
    # Inputs arrive through the environment, which Python decodes with
    # surrogateescape, so undecodable bytes reach the parsers as lone
    # surrogates.
    text = data.decode("utf-8", errors="surrogateescape")
    check_changed_files(text, common.outcome(lambda: parse_changed_files(text)))
    check_explicit(common.outcome(lambda: parse_explicit(text)))

    fields = text.split(SEPARATOR)
    raw = json.dumps(fields)
    check_planted_changed_files(
        fields, common.outcome(lambda: parse_changed_files(raw))
    )
    planted, valid = planted_entries(fields, data[0] if data else 0)
    raw = json.dumps(planted)
    check_planted_explicit(planted, valid, common.outcome(lambda: parse_explicit(raw)))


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
