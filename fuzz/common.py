# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Helpers the harnesses share; none of them imports the fuzzer.

Each harness imports the fuzzer itself, inside its own ``main``, so
that a harness module imports anywhere and the replay test can run its
checks without the fuzzer installed.
"""

from __future__ import annotations

import contextlib
import io
import os
import tempfile
from collections.abc import Callable, Iterable, Sequence
from typing import TypeVar

from scripts import gha
from scripts.gha import ActionError

T = TypeVar("T")


class Finding(AssertionError):
    """An input broke the contract a harness checks."""


def require(condition: bool, message: str) -> None:
    """Raise a Finding unless ``condition`` holds; unlike assert, never stripped."""
    if not condition:
        raise Finding(message)


def outcome(call: Callable[[], T]) -> T | ActionError:
    """The call's result, or the ActionError it documents raising."""
    try:
        return call()
    except ActionError as err:
        return err


def emit(level: str, message: str) -> None:
    """Emit ``message`` as the action does, onto a strict UTF-8 stream.

    The action prints annotations to the runner's stdout, which encodes
    UTF-8 strictly; a buffer that took any str would hide a message the
    action cannot print.
    """
    stream = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors="strict")
    with contextlib.redirect_stdout(stream):
        gha.annotate(level, message)
    stream.flush()


def same(left: object, right: object) -> bool:
    """Equality that also requires equal types, so False is not 0."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict) and isinstance(right, dict):
        return list(left) == list(right) and all(
            same(left[key], right[key]) for key in left
        )
    if isinstance(left, list | tuple) and isinstance(right, list | tuple):
        return len(left) == len(right) and all(map(same, left, right))
    return left == right


def arguments(argv: Sequence[str], seeds: Iterable[bytes]) -> list[str]:
    """libFuzzer arguments, with a seed directory appended.

    When an argument names an existing file, libFuzzer runs the named
    inputs once and exits, so no seeds are added. Otherwise the seeds
    are written to a temporary directory placed after any directories
    given, so libFuzzer keeps new inputs in the first one named.
    """
    args = list(argv)
    if any(os.path.isfile(arg) for arg in args[1:]):
        return args
    directory = tempfile.mkdtemp(prefix="fuzz-seeds-")
    for index, seed in enumerate(seeds):
        with open(os.path.join(directory, f"seed-{index:03d}"), "wb") as handle:
            handle.write(seed)
    return [*args, directory]
