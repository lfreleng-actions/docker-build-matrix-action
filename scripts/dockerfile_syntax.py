# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Lex Dockerfile instructions, continuations and heredocs."""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Iterator
from dataclasses import dataclass
from typing import cast

# Parser directives lead the file, before any comment, blank line or
# instruction; only 'escape' changes how the rest is read.
_DIRECTIVE = re.compile(r"#\s*([A-Za-z][A-Za-z0-9]*)\s*=\s*(.*?)\s*")
# A heredoc opener word, quotes still in place: an optional file
# descriptor, '<<' or '<<-', then a delimiter with no '<' in it. The
# last rule is what keeps a shell here-string (<<<EOF) from opening one.
_HEREDOC = re.compile(r"(\d*)<<(-?)([^<]*)", re.DOTALL)
_BARE_OPENER = re.compile(r"\d*<<-?")
_INSTRUCTION = re.compile(r"([A-Za-z]+)(?:\s+(.*))?", re.DOTALL)
_HEREDOC_KEYWORDS = frozenset({"RUN", "COPY", "ADD"})


@dataclass(frozen=True)
class _Heredoc:
    delimiter: str
    strip_tabs: bool

    def ends_at(self, line: str) -> bool:
        """Terminators match exactly; only ``<<-`` strips leading tabs."""
        line = line.rstrip("\r\n")
        return (line.lstrip("\t") if self.strip_tabs else line) == self.delimiter


def words(arguments: str) -> list[str]:
    try:
        return shlex.split(arguments)
    except ValueError:
        return arguments.split()


def raw_words(line: str, escape: str = "\\") -> list[str]:
    """Split on unquoted whitespace, keeping quotes and escapes in place.

    A port of BuildKit's parseWords: the escape token keeps the next
    character with it (except inside single quotes, where it is
    literal), and one at the very end of the line is dropped.
    """
    result: list[str] = []
    current: list[str] = []
    quote = ""
    escaped = False
    for position, char in enumerate(line):
        if escaped:
            current.append(char)
            escaped = False
        elif char == escape and quote != "'":
            if position == len(line) - 1:
                break
            current.append(char)
            escaped = True
        elif quote:
            current.append(char)
            if char == quote:
                quote = ""
        elif char in "'\"":
            current.append(char)
            quote = char
        elif char.isspace():
            if current:
                result.append("".join(current))
                current = []
        else:
            current.append(char)
    if current:
        result.append("".join(current))
    return result


def _heredocs(arguments: str) -> list[_Heredoc]:
    """Heredocs a RUN, COPY or ADD argument string opens, in order."""
    tokens = raw_words(arguments)
    found: list[_Heredoc] = []
    for position, token in enumerate(tokens):
        if not token.startswith(("<", *"0123456789")):
            continue
        bare = _BARE_OPENER.fullmatch(token)
        if bare:
            # docker build accepts a space after the operator (RUN << EOF).
            # The operator word alone decides '-': in RUN << -EOF the
            # delimiter is '-EOF', with no tab stripping.
            if position + 1 >= len(tokens):
                continue
            strip_tabs, rest = token.endswith("-"), tokens[position + 1]
            if "<" in rest:
                continue
        else:
            match = _HEREDOC.fullmatch(token)
            if not match or not match.group(3):
                continue
            strip_tabs, rest = match.group(2) == "-", match.group(3)
        delimiter = words(rest)
        if len(delimiter) == 1:
            found.append(_Heredoc(delimiter[0], strip_tabs))
    return found


def _is_json_form(arguments: str) -> bool:
    if not arguments.startswith("["):
        return False
    try:
        value: object = json.loads(arguments)
    except ValueError:
        return False
    return isinstance(value, list) and all(
        isinstance(item, str) for item in cast(list[object], value)
    )


def _opened_heredocs(keyword: str, arguments: str) -> list[_Heredoc]:
    """Heredocs an instruction opens, looking through ONBUILD."""
    if keyword == "ONBUILD":
        match = _INSTRUCTION.fullmatch(arguments)
        if not match:
            return []
        keyword, arguments = match.group(1).upper(), (match.group(2) or "").strip()
    if keyword not in _HEREDOC_KEYWORDS or "<<" not in arguments:
        return []
    if _is_json_form(arguments):
        return []
    return _heredocs(arguments)


def escape_token(lines: list[str]) -> str:
    for line in lines:
        match = _DIRECTIVE.fullmatch(line.strip())
        if not match:
            break
        if match.group(1).lower() == "escape" and match.group(2) in ("\\", "`"):
            return match.group(2)
    return "\\"


def instructions(lines: list[str], escape_token: str) -> Iterator[tuple[str, str]]:
    """Yield (KEYWORD, arguments) for each logical instruction.

    Joins continuations on the file's escape token, drops comment and
    blank lines (including inside a continuation, as BuildKit does) and
    skips heredoc bodies, whose lines could otherwise pass for
    instructions.
    """
    escape = re.escape(escape_token)
    continuation = re.compile(rf"(?:(?<=[^{escape}])|^){escape}[ \t]*$")
    pending: str | None = None
    heredocs: list[_Heredoc] = []
    for line in lines:
        if heredocs:
            if heredocs[0].ends_at(line):
                heredocs.pop(0)
            continue
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        piece = line.lstrip() if pending is None else line
        joined, continues = continuation.subn("", piece)
        pending = (pending or "") + joined
        if continues:
            continue
        parsed = _parse_logical(pending)
        pending = None
        if parsed:
            heredocs = _opened_heredocs(*parsed)
            yield parsed
    # docker build still parses a continuation left open at the end of
    # the file (verified), so the last instruction is not dropped.
    if pending is not None:
        parsed = _parse_logical(pending)
        if parsed:
            yield parsed


def _parse_logical(logical: str) -> tuple[str, str] | None:
    match = _INSTRUCTION.fullmatch(logical.strip())
    if not match:
        return None
    return match.group(1).upper(), (match.group(2) or "").strip()


def arg_declarations(arguments: str, escape: str) -> Iterator[tuple[str, str | None]]:
    # Words keep their quotes and escapes; expanding the default with
    # the file's escape token removes them, as BuildKit does.
    for token in raw_words(arguments, escape):
        name, sep, default = token.partition("=")
        yield name, (default if sep else None)
