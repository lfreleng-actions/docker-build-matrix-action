# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""The image names buildx takes as ``--build-context`` names.

buildx parses each name with ParseNormalizedNamed from the
distribution/reference Go module and refuses the build when it fails.
This repeats that parser's checks, its grammar included.
"""

from __future__ import annotations

import re

_COMPONENT = r"[a-z0-9]+(?:(?:[._]|__|[-]+)[a-z0-9]+)*"
_REMOTE_NAME = rf"{_COMPONENT}(?:/{_COMPONENT})*"
_DOMAIN_PART = r"(?:[a-zA-Z0-9]|[a-zA-Z0-9][a-zA-Z0-9-]*[a-zA-Z0-9])"
_DOMAIN = rf"(?:{_DOMAIN_PART}(?:\.{_DOMAIN_PART})*|\[(?:[a-fA-F0-9:]+)\])(?::[0-9]+)?"
_DIGEST_FORM = r"[A-Za-z][A-Za-z0-9]*(?:[-_+.][A-Za-z][A-Za-z0-9]*)*:[0-9A-Fa-f]{32,}"
_REFERENCE = re.compile(
    rf"((?:{_DOMAIN}/)?{_REMOTE_NAME})(?::[\w][\w.-]{{0,127}})?(?:@({_DIGEST_FORM}))?",
    re.ASCII,
)
_NAME = re.compile(rf"(?:({_DOMAIN})/)?({_REMOTE_NAME})", re.ASCII)
_IDENTIFIER = re.compile(r"[a-f0-9]{64}")
# The digests go-digest validates with the algorithms buildx links in.
_DIGEST = re.compile(r"sha256:[a-f0-9]{64}|sha384:[a-f0-9]{96}|sha512:[a-f0-9]{128}")
_PATH_MAX = 255


def _split_domain(name: str) -> tuple[str, str]:
    """splitDockerDomain: the registry and the rest, Docker Hub's by default."""
    head, slash, rest = name.partition("/")
    if not slash:
        return "docker.io", f"library/{name}"
    if head == "index.docker.io":
        domain, remote = "docker.io", rest
    elif head == "localhost" or "." in head or ":" in head or head.lower() != head:
        domain, remote = head, rest
    else:
        domain, remote = "docker.io", name
    if domain == "docker.io" and "/" not in remote:
        remote = f"library/{remote}"
    return domain, remote


def valid(name: str) -> bool:
    """Whether ParseNormalizedNamed takes ``name``, as buildx requires.

    So 'lib', 'lib:v1', 'Example.com/lib' and 'Org/lib' are names, and
    'LIB', 'a..b' and '' are not. A digest counts only for sha256,
    sha384 or sha512, the algorithms go-digest can check here.
    """
    if _IDENTIFIER.fullmatch(name):
        return False
    domain, remainder = _split_domain(name)
    remote = remainder.partition(":")[0]
    if remote.lower() != remote:
        return False
    match = _REFERENCE.fullmatch(f"{domain}/{remainder}")
    if match is None:
        return False
    if match.group(2) is not None and not _DIGEST.fullmatch(match.group(2)):
        return False
    path = _NAME.fullmatch(match.group(1))
    return path is not None and len(path.group(2)) <= _PATH_MAX
