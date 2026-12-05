# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Fuzz harness: Dockerfile references and the variable expander.

scripts.dockerfile.references() finds what a build pulls in so the
action can order builds by it. Its docstring: "Images the build of
``target`` pulls in, excluding its own stages", with a reference that
"cannot be evaluated, or that expands to nothing" reported "as
unresolved rather than guessed, because a wrong guess would reorder
the build". It documents no exception. So for any Dockerfile text,
build arguments, target, platforms and build platform it must:

* not raise;
* return non-empty image strings, none ``scratch`` (in any case,
  as BuildKit reads it), and no image or unresolved entry twice;
* return the same lists in the same order when called again;
* return unresolved entries the action can print on a strict UTF-8
  stream, as it prints each one in a warning.

A planted Dockerfile built from each input names a base image known
by construction, through a global ARG, a stage alias and COPY --from;
references() must give exactly ``[name]``, or ``[]`` for scratch, and
nothing unresolved. A second, whose global ARG has a default that
cannot be evaluated, falls back to ``name`` in FROM; a guess, so
references() must give no image and that FROM word unresolved.

scripts.expand.expand() "Expand[s] ``value``, or return[s] None if any
part is unresolvable", and documents no exception. So it returns a str
or None, never raises, and gives back by construction: a value free
of ``$``, quotes and escape tokens unchanged; ``${V}`` as V's value,
whatever it holds; and ``${U:-word}`` as ``word`` when U is unset.

The build platform is fixed per check, and platform.machine() is
patched, so a verdict never depends on the machine running it.

Run from the repository root: ``python fuzz/fuzz_dockerfile.py``
fuzzes from the seeds below; ``python fuzz/fuzz_dockerfile.py <file>``
replays one input.
"""

from __future__ import annotations

import pathlib
import string
import sys
from typing import Any
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from fuzz import common
from fuzz.common import require
from scripts import platforms
from scripts.dockerfile import References, references
from scripts.expand import expand

# Fields of an input, in order, separated by NUL: the Dockerfile,
# then target, platforms, build platform, and KEY=VALUE build args.
SEPARATOR = "\x00"
# Characters an image reference may hold that no Dockerfile or shell
# lexer treats specially.
_NAME_CHARS = frozenset(string.ascii_letters + string.digits + "._:/@-")
_SPECIAL = frozenset("$'\"\\`")


def _nested(depth: int, prefix: bytes = b"FROM ") -> bytes:
    return prefix + b"${A:-" * depth + b"x" + b"}" * depth + b"\n"


SEEDS: tuple[bytes, ...] = (
    b"FROM alpine:3.22\n",
    b"ARG BASE_IMAGE=base-alpine:verify\n# hadolint ignore=DL3006\nFROM ${BASE_IMAGE}\n",
    b"ARG REG=r.example:5000 NAME=onap/base\nFROM ${REG}/${NAME}:1 AS build\n"
    b"FROM scratch\nCOPY --from=build / /\nCOPY --from=other:1 / /\n"
    b"\x00\x00linux/amd64,linux/arm64\x00linux/amd64\x00REG=x",
    b"FROM --platform=$BUILDPLATFORM golang:1.23 AS b\n"
    b"RUN --mount=type=cache,from=cache:1,target=/c true\nFROM base-${TARGETARCH}\n"
    b"\x00b\x00linux\x00linux/arm/v7",
    b"# escape=`\nFROM a`\n  b\nFROM ${X:?unset}\nFROM ${Y/x/y}\nFROM ${Z#*/}\n",
    b"FROM a\nRUN <<EOF\nFROM inside-heredoc\nEOF\nFROM b\n\x00\x00windows(10.0+f)/amd64",
    b"FROM ${A:-${B:-${C:-deep}}}\nFROM $1\nFROM \"quoted\"\nFROM 'single'\n",
    b"FROM x\x00\x00linux/*\x00bad%zz/amd64",
    b"FROM alpine\n\x00\x00*,*",
    _nested(500),
    _nested(40),
    b"FROM Scratch\nFROM SCRATCH AS s\nFROM s\n",
    b"\xff\xfeFROM \xc3\xa9t\xc3\xa9\n\x00\x00linux/arm64/v8",
    b"FROM a\nCOPY --from=\xc2\xb2 / /\n",
    b"FROM a\nFROM b\nCOPY --from=" + b"9" * 5000 + b" / /\n",
    b"ARG BASE=${X:?}\nARG B2=${BASE}\nFROM ${B2:-fb} AS a\nFROM b\n\x00a",
)


def check_references(found: References, again: References) -> None:
    """The properties of every references() result."""
    for field in (found.images, found.unresolved):
        require(type(field) is list, f"not a list: {field!r}")
        require(all(type(item) is str for item in field), f"not strings: {field!r}")
        require(len(set(field)) == len(field), f"duplicate entries: {field!r}")
    require(all(found.images), f"empty image reference: {found.images!r}")
    require(
        all(image.lower() != "scratch" for image in found.images),
        f"scratch reported as an image: {found.images!r}",
    )
    require(
        (found.images, found.unresolved) == (again.images, again.unresolved),
        f"not deterministic: {found!r} then {again!r}",
    )
    for raw in found.unresolved:
        common.emit("warning", f"cannot resolve '{raw}'")


def planted_dockerfile(name: str) -> str:
    """A Dockerfile whose only pulled image is ``name``."""
    return f"ARG V={name}\nFROM ${{V}} AS build\nFROM build\nCOPY --from={name} / /\n"


def check_planted_references(name: str, found: References) -> None:
    """references(planted_dockerfile(name)) gives exactly ``name``."""
    expected = [] if name.lower() == "scratch" else [name]
    require(
        (found.images, found.unresolved) == (expected, []),
        f"planted {name!r} gave {found!r}",
    )


def tainted_dockerfile(name: str) -> str:
    """A Dockerfile whose FROM falls back to ``name`` past a bad ARG."""
    return f"ARG V=${{U:?}}\nFROM ${{V:-{name}}}\n"


def check_tainted_references(name: str, found: References) -> None:
    """references(tainted_dockerfile(name)) guesses no image."""
    expected: tuple[list[str], list[str]] = ([], [f"${{V:-{name}}}"])
    require(
        (found.images, found.unresolved) == expected,
        f"tainted {name!r} gave {found!r}",
    )


def check_expand(result: object) -> None:
    """expand() gives a str or None, nothing else."""
    require(result is None or type(result) is str, f"expand returned {result!r}")


def check_planted_expand(expected: str, result: object) -> None:
    """A value known by construction comes back exactly."""
    require(
        type(result) is str and result == expected,
        f"expected {expected!r}, expand gave {result!r}",
    )


def _fields(text: str) -> tuple[str, str, str, str, dict[str, str]]:
    parts = text.split(SEPARATOR)
    parts += [""] * (4 - len(parts))
    build_args = {}
    for pair in parts[4:]:
        key, sep, value = pair.partition("=")
        if sep:
            build_args[key] = value
    return parts[0], parts[1], parts[2], parts[3], build_args


def check(data: bytes) -> None:
    """The fuzz target: one input, every property above."""
    # The action reads a Dockerfile as UTF-8 with errors="replace".
    text = data.decode("utf-8", errors="replace")
    dockerfile, target, specs, builder, build_args = _fields(text)
    escape = "`" if data[:1] == b"`" else "\\"
    with mock.patch.object(platforms._host, "machine", return_value="x86_64"):
        found = references(dockerfile, build_args, target, specs, builder)
        again = references(dockerfile, build_args, target, specs, builder)
    check_references(found, again)

    name = "".join(char for char in text if char in _NAME_CHARS) or "base"
    check_planted_references(
        name, references(planted_dockerfile(name), {}, "", "linux/amd64", "linux/amd64")
    )
    check_tainted_references(
        name, references(tainted_dockerfile(name), {}, "", "linux/amd64", "linux/amd64")
    )

    check_expand(expand(dockerfile, build_args, escape))
    literal = "".join(char for char in text if char not in _SPECIAL)
    check_planted_expand(literal, expand(literal, {}, escape))
    check_planted_expand(dockerfile, expand("${V}", {"V": dockerfile}, escape))
    word = literal.replace("}", "")
    check_planted_expand(word, expand("${U:-" + word + "}", {}, escape))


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
