# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""What the selected images' builds read from the checkout beyond path_prefix.

A change detector that watches path_prefix also needs the directories
the builds take files from outside it, and the Dockerfiles the caller
named, which may not look like Dockerfiles. Paths are relative to the
repository root, lexically normalised, with symbolic links as written.
Where something the builds read cannot be listed, the result says so.
"""

from __future__ import annotations

import os
import posixpath
from typing import NamedTuple

from scripts import buildcontexts, gha, linkpaths
from scripts.paths import within
from scripts.spec import Image

Messages = list[tuple[str, str]]


class BuildInputs(NamedTuple):
    """The three step outputs, before rendering."""

    extra_directories: list[str]
    named_dockerfiles: list[str]
    known: bool


def _real(path: str) -> str | None:
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return None


def _repository_path(path: str, prefix: str, workspace: str) -> str:
    """A path relative to path_prefix, re-expressed from the repository root."""
    if os.path.isabs(path):
        return linkpaths.lexical(path, workspace, workspace)
    return posixpath.normpath(posixpath.join(prefix, path))


def _moved(read: str, listed: str, workspace: str) -> bool:
    """Whether the normalised form leads somewhere the build does not read.

    ``read`` is the path as the build joins it. Collapsing 'link/..' as
    text names the link's directory, where the build reads the parent
    of the link's target, so the two are compared where they resolve.
    """
    if listed == ".." or listed.startswith("../"):
        return True
    return _real(read) != _real(os.path.join(workspace, listed))


def _dropped(read: str, listed: str, workspace: str) -> list[str]:
    """The symbolic links the build follows that the normalised form skips.

    'link/../x' can lead where 'x' does, yet retargeting the link moves
    the build and git reports that as a change to the link alone. A
    detector watching 'x' misses it, and one watching a directory that
    holds the link can miss it too: it may judge the link by what its
    targets hold.
    """
    kept = set(linkpaths.links(listed, workspace, workspace))
    return [
        link for link in linkpaths.links(read, workspace, workspace) if link not in kept
    ]


def _covers(base: str, path: str) -> bool:
    return base == "." or path == base or path.startswith(base + "/")


def _outermost(paths: list[str]) -> list[str]:
    """Sorted, without duplicates or entries beneath another entry."""
    unique = sorted(set(paths))
    return [
        path
        for path in unique
        if not any(other != path and _covers(other, path) for other in unique)
    ]


def collect(
    images: list[Image],
    path_prefix: str,
    explicit: bool,
    build_command: str,
    workspace: str,
    messages: Messages,
) -> BuildInputs:
    """The build inputs of ``images`` outside path_prefix, and whether known."""
    root = os.path.join(workspace, path_prefix or ".")
    prefix = posixpath.normpath(path_prefix or ".")
    reasons: list[str] = []
    if build_command:
        reasons.append(
            f"build_command '{build_command}' builds the images itself; "
            "the image list does not say what it reads"
        )
    # With no image selected the builds read nothing, path_prefix included.
    if images and _moved(root, prefix, workspace):
        reasons.append(
            f"path_prefix '{path_prefix}' leads elsewhere than its "
            f"normalised form '{prefix}'"
        )
    elif images:
        reasons += [
            f"path_prefix '{path_prefix}' follows the symbolic link '{link}', "
            f"which its normalised form '{prefix}' skips"
            for link in _dropped(root, prefix, workspace)
        ]
    directories: list[str] = []
    dockerfiles: list[str] = []
    for image in images:
        name = image["name"]
        contexts = buildcontexts.build_contexts(image)
        reasons += [
            f"{name}: buildx refuses the --build-context value '{value}'"
            for value in contexts.refused
        ]
        reasons += [
            f"{name}: the --build-context value '{value}' names an oci-layout "
            "directory this action cannot tell from its tag or digest"
            for value in contexts.unclear
        ]
        reasons += [
            f"{name}: the --build-context value '{value}' holds a URL only "
            "some Go releases parse, so buildx may fetch it or read a directory"
            for value in contexts.undecided
        ]
        candidates = [("context", image["context"], directories)]
        candidates += [("build context", path, directories) for path in contexts.paths]
        dockerfile = image.get("dockerfile")
        if explicit and isinstance(dockerfile, str) and dockerfile:
            candidates.append(("dockerfile", dockerfile, dockerfiles))
        for field, path, into in candidates:
            read = os.path.join(root, path)
            if not within(workspace, read):
                reasons.append(
                    f"{name}: {field} '{path}' resolves outside the workspace"
                )
                continue
            listed = _repository_path(path, prefix, workspace)
            if _moved(read, listed, workspace):
                reasons.append(
                    f"{name}: {field} '{path}' leads elsewhere than its "
                    f"normalised form '{listed}'"
                )
                continue
            into.append(listed)
            reasons += [
                f"{name}: {field} '{path}' follows the symbolic link '{link}', "
                f"which its normalised form '{listed}' skips"
                for link in _dropped(read, listed, workspace)
            ]
    messages.extend(
        ("notice", f"inputs_known: {gha.visible(reason)}") for reason in reasons
    )
    return BuildInputs(
        extra_directories=_outermost(
            [path for path in directories if not _covers(prefix, path)]
        ),
        named_dockerfiles=sorted(set(dockerfiles)),
        known=not reasons,
    )
