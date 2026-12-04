# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Whether Go's ``net/url.Parse`` takes a URL, as buildkit relies on it.

buildkit hands a git reference to ``url.Parse`` and, where Go refuses
it, buildx reads the source as a path. Python's ``urlsplit`` takes far
more than Go does, such as a port that is not a number or a ``%`` with
no two hex digits after it, so this module repeats Go's checks.

Two of them changed between Go releases: a bracketed host must hold an
IPv6 address, with no ``[`` past its start, and an http(s) host takes
its port from the first ``:`` rather than the last. A URL whose fate
turns on either parses in some releases and not in others. The same
holds for ``url.ParseQuery``, which newer releases cap at 10,000
parameters.
"""

from __future__ import annotations

import ipaddress
import re
import string
from itertools import product
from typing import NamedTuple
from urllib.parse import unquote

_ALNUM = string.ascii_letters + string.digits
_HOST = frozenset(_ALNUM + "-_.~!$&'()*+,;=:[]<>\"")
_USERINFO = frozenset(_ALNUM + "-._:~!$&'()*+,;=%@")
_HEX = frozenset(string.hexdigits)
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")
_PORT = re.compile(r"(:[0-9]*)?")
_MAX_PARAMS = 10000


class Parsed(NamedTuple):
    """``parses``: True in every Go release, False in none, None in some.

    ``path`` is the unescaped path Go reports when it parses.
    """

    parses: bool | None
    path: str


def _escapes(text: str, mode: str = "") -> bool:
    """Go's ``unescape`` check: well-formed escapes, and a host's characters."""
    position = 0
    while position < len(text):
        char = text[position]
        if char == "%":
            triple = text[position : position + 3]
            if len(triple) < 3 or not set(triple[1:]) <= _HEX:
                return False
            value = int(triple[1:], 16)
            if triple != "%25" and (
                (mode == "host" and value < 0x80)
                or (mode == "zone" and value != 0x20 and chr(value) not in _HOST)
            ):
                return False
            position += 3
            continue
        if mode and ord(char) < 0x80 and char not in _HOST:
            return False
        position += 1
    return True


def _ipv6(text: str) -> bool:
    try:
        ipaddress.IPv6Address(text)
    except ValueError:
        return False
    return True


def _bracketed(host: str, check_address: bool) -> bool:
    close = host.rfind("]")
    if close < 0 or not _PORT.fullmatch(host[close + 1 :]):
        return False
    inside = host[1:close]
    zone = inside.find("%25")
    if zone < 0:
        if not _escapes(inside, "host"):
            return False
    elif not (_escapes(inside[:zone], "host") and _escapes(inside[zone:], "zone")):
        return False
    return not check_address or _ipv6(unquote(inside))


def _host(scheme: str, host: str, strict_brackets: bool, strict_colons: bool) -> bool:
    """Go's ``parseHost``, under the newer or the older rule for each change."""
    bracket = host.rfind("[") if strict_brackets else (0 if host[:1] == "[" else -1)
    if bracket > 0:
        return False
    if bracket == 0:
        return _bracketed(host, strict_brackets)
    if ":" in host:
        colon = host.rfind(":")
        if strict_colons and scheme in ("http", "https"):
            colon = host.find(":")
        if not _PORT.fullmatch(host[colon:]):
            return False
    return _escapes(host, "host")


def _authority(scheme: str, authority: str) -> bool | None:
    userinfo, at, host = authority.rpartition("@")
    if at and not (set(userinfo) <= _USERINFO and _escapes(userinfo)):
        return False
    verdicts = {
        _host(scheme, host, brackets, colons)
        for brackets, colons in product((True, False), repeat=2)
    }
    return verdicts.pop() if len(verdicts) == 1 else None


def parse(raw: str) -> Parsed:
    """How Go's ``url.Parse`` judges ``raw``."""
    refused = Parsed(False, "")
    raw, _, fragment = raw.partition("#")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in raw):
        return refused
    if raw.startswith(":") or not _escapes(fragment):
        return refused
    scheme = _SCHEME.match(raw)
    rest = raw[scheme.end() :] if scheme else raw
    name = scheme.group()[:-1].lower() if scheme else ""
    rest = rest.partition("?")[0]
    if not rest.startswith("/"):
        if name:
            return Parsed(True, "")
        if ":" in rest.partition("/")[0]:
            return refused
    parses: bool | None = True
    if rest.startswith("//"):
        authority, slash, path = rest[2:].partition("/")
        rest = slash + path
        parses = _authority(name, authority)
    if parses is False or not _escapes(rest):
        return refused
    return Parsed(parses, unquote(rest, errors="surrogateescape"))


def query(raw: str) -> bool | None:
    """How Go's ``url.ParseQuery`` judges ``raw``, as ``Parsed.parses``.

    It refuses a parameter holding a ';' or a bad '%' escape. Only the
    releases that cap the parameter count refuse one past the cap.
    """
    if any(";" in part or not _escapes(part) for part in raw.split("&")):
        return False
    return None if raw.count("&") + 1 > _MAX_PARAMS else True
