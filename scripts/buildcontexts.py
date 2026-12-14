# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""The ``--build-context`` values an image's ``build_flags`` gives buildx.

Change-scoped selection and the build input outputs both read them
here, so the two agree on which sources are local directories.
"""

from __future__ import annotations

import re
import shlex
from typing import NamedTuple, cast

from scripts import gourl, imagename
from scripts.spec import Image

_OCI_LAYOUT = "oci-layout://"
# The digests go-digest parses, and the tags an image reference allows.
_DIGEST = re.compile(r"sha256:[a-f0-9]{64}|sha384:[a-f0-9]{96}|sha512:[a-f0-9]{128}")
_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
# Sources buildx resolves remotely whatever they hold after the prefix.
_REMOTE_PREFIXES = ("http://", "https://", "docker-image://", "target:")
# What buildkit's git reference parser takes: a scheme at the very
# start, or an SCP-style 'user@host:path' whose rest holds no newline.
_SCHEME = re.compile(r"([A-Za-z0-9]+)://")
_SCP_STYLE = re.compile(r"[A-Za-z0-9_-]+@[A-Za-z0-9.-]+:([^\n]*)")


def _tokens(flags: object) -> list[str]:
    """``build_flags`` as arguments, the way the build passes them on.

    A string is split as a shell would split it. A list is an argument
    vector already: each element is one argument, its spaces, quotes
    and backslashes kept.
    """
    if isinstance(flags, str):
        try:
            return shlex.split(flags)
        except ValueError:
            return flags.split()
    if not isinstance(flags, list):
        return []
    return [item for item in cast(list[object], flags) if isinstance(item, str)]


def _layout_directory(reference: str) -> str | None:
    """The directory an ``oci-layout://`` reference reads, None if unclear.

    buildx takes a digest from after the last '@' only where one parses
    there, then a tag from after the last ':'. So '../cache@v1' is a
    directory as written, and '../foo:bar:latest' reads '../foo:bar'.
    Where the reading turns on a detail this action does not model, a
    suffix that looks like a digest but is none or a tag that is not
    valid (one holding a '/' included), the answer is None, not a guess.
    """
    path, at, digest = reference.rpartition("@")
    if at and _DIGEST.fullmatch(digest) and "@" not in path:
        reference = path
    elif at and ":" in digest:
        return None
    head, colon, tag = reference.rpartition(":")
    if not colon:
        return reference
    return head if _TAG.fullmatch(tag) else None


def _scp_reference(source: str) -> bool | None:
    """Whether buildkit's SCP-style parser takes 'user@host:path?query#ref'.

    The query runs from the first '?' to the first '#', where the '?'
    comes first, and Go's url.ParseQuery must take it, so
    'git@cache:repo?ref=%zz' is a path.
    """
    match = _SCP_STYLE.fullmatch(source)
    if match is None:
        return False
    head = match.group(1).partition("#")[0]
    _, question, query = head.partition("?")
    return gourl.query(query) if question else True


def _git_reference(source: str) -> bool | None:
    """Whether buildkit's git reference parser accepts the source.

    It refuses a source starting './' or '../' outright, whatever URL
    text follows, and reads a scheme only at the very start, so
    '../assets/http://cache' and 'assets/http://cache' are directories.
    Over http(s) it wants a '.git' path; '../common.git' is a directory.
    The deprecated 'github.com/org/repo' shorthand it takes only where
    the text before the first '/' is 'github.com' exactly, so
    'GitHub.com/org' and 'github.com.example.org/org' are directories.
    A URL Go's url.Parse refuses, such as 'HTTP://[cache',
    'ssh://cache:bad/repo' or 'git://cache%zz/repo', it refuses too,
    as it does an SCP-style source with a query Go refuses (see
    _scp_reference). None where that turns on the Go release buildx
    was built with.
    """
    if source.startswith(("./", "../")):
        return False
    host, slash, _ = source.partition("/")
    if slash and host == "github.com":
        return gourl.parse(source).parses
    scheme = _SCHEME.match(source)
    if scheme is None:
        return _scp_reference(source)
    name = scheme.group(1).lower()
    if name not in ("http", "https", "git", "ssh"):
        return False
    parsed = gourl.parse(source)
    if name in ("http", "https") and not parsed.path.endswith(".git"):
        return False
    return parsed.parses


def _remote(source: str) -> bool | None:
    """Whether buildx fetches the source rather than reading a path.

    buildx fetches an http(s) URL, an image, another target and a git
    reference; it reads anything else as a path, as written. None where
    the answer depends on how buildx was built (see _git_reference).
    """
    if source.startswith(_REMOTE_PREFIXES):
        return True
    return _git_reference(source)


class BuildContexts(NamedTuple):
    """The ``--build-context`` values in ``build_flags``, sorted out.

    ``paths`` holds the directories local sources read; ``refused``
    the values buildx refuses: a flag with nothing after it (shown as
    the flag alone), a value with no ``name=source`` pair, a name that
    is not an image name (see imagename.valid), an empty source, or an
    ``oci-layout://`` source with no path; ``unclear`` the
    ``oci-layout://`` values whose directory this action cannot tell
    from their tag or digest (see _layout_directory); ``undecided``
    the values whose source is a URL only some Go releases parse, so
    buildx may fetch it or read it as a path. ``paths`` keeps these.
    """

    paths: list[str]
    refused: list[str]
    unclear: list[str]
    undecided: list[str]


def _flag_values(tokens: list[str], flag: str) -> list[str | None]:
    """Each value given to ``flag``, None for the flag with nothing after it."""
    values: list[str | None] = []
    for position, token in enumerate(tokens):
        if token == flag:
            values.append(tokens[position + 1] if position + 1 < len(tokens) else None)
        elif token.startswith(f"{flag}="):
            values.append(token[len(flag) + 1 :])
    return values


def build_contexts(image: Image) -> BuildContexts:
    """Every ``--build-context`` value in ``build_flags``, read once."""
    values = _flag_values(_tokens(image.get("build_flags")), "--build-context")
    found = BuildContexts([], [], [], [])
    for value in values:
        if value is None:
            found.refused.append("--build-context")
            continue
        name, sep, source = value.partition("=")
        if source.startswith(_OCI_LAYOUT):
            local = _layout_directory(source[len(_OCI_LAYOUT) :])
            if local is None:
                found.unclear.append(value)
        else:
            remote = _remote(source) if sep else True
            if remote is None:
                found.undecided.append(value)
            local = None if remote else source
        if local:
            found.paths.append(local)
        if not sep or not imagename.valid(name) or local == "":
            found.refused.append(value)
    return found


def build_context_paths(image: Image) -> list[str]:
    """Local ``--build-context name=path`` sources in ``build_flags``."""
    return build_contexts(image).paths
