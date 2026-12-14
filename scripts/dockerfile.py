# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Extract the image references a Dockerfile builds from.

Only what ordering needs is modelled: ``FROM`` bases, and ``COPY
--from`` and ``RUN --mount=...,from=`` sources, after substituting
global ``ARG`` values where BuildKit does. An unset
variable expands to an empty string, as in BuildKit. A reference that
cannot be evaluated, or that expands to nothing, is reported as
unresolved rather than guessed, because a wrong guess would reorder
the build.

Line handling follows BuildKit's parser (frontend/dockerfile/parser):
the ``escape`` directive, continuation joining, comment and blank line
skipping, and heredoc bodies. Where BuildKit's behaviour and a reading
of its source might differ, the tests pin what docker build does.
"""

from __future__ import annotations

import csv
from collections.abc import Mapping
from dataclasses import dataclass, field

from scripts.dockerfile_syntax import (
    arg_declarations,
    escape_token,
    instructions,
    raw_words,
    words,
)
from scripts.expand import expand
from scripts.platforms import automatic_arguments, targets
from scripts.platforms import resolve as resolve_platform


@dataclass
class References:
    """What a Dockerfile pulls in, split by whether it resolved."""

    images: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)


def build_arg_values(build_args: list[str]) -> dict[str, str]:
    """``KEY=VALUE`` strings as a mapping; bare ``KEY`` is skipped."""
    values: dict[str, str] = {}
    for arg in build_args:
        key, sep, value = arg.partition("=")
        if sep:
            values[key] = value
    return values


@dataclass
class _Stage:
    """One build stage: the stages it uses and the images it pulls."""

    parents: list[int] = field(default_factory=list)
    images: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)


def _stages(
    text: str, build_args: Mapping[str, str], seed: Mapping[str, str]
) -> tuple[list[_Stage], dict[str, int]]:
    """Split a Dockerfile into stages, with names mapped to indices."""
    stages: list[_Stage] = []
    names: dict[str, int] = {}
    variables: dict[str, str] = dict(seed)
    unknown: set[str] = set()  # ARGs with a default docker build rejects
    # BuildKit's scanner splits physical lines on LF alone and trims
    # trailing CRs; splitlines() would also split on VT, FF, NEL and
    # U+2028, turning argument text into fake instructions.
    lines = [line.rstrip("\r") for line in text.removeprefix("\ufeff").split("\n")]
    escape = escape_token(lines)

    def classify(
        raw: str, stage: _Stage, *, expands: bool = True, numeric_stage: bool = False
    ) -> None:
        """Record ``raw`` as an earlier stage, an image, or unresolved.

        FROM expands variables. COPY --from and RUN --mount from= do
        not: docker build rejects expansion there, so such a value is
        unresolved. A number names a stage only in COPY --from; in a
        mount, docker build pulls it as an image.
        """
        if expands:
            image = expand(raw, variables, escape, unknown)
        else:
            image = None if "$" in raw else raw
        # An empty result (FROM ${UNSET}) cannot be built, so it is
        # reported with the unevaluable ones rather than dropped.
        if not image:
            stage.unresolved.append(raw)
            return
        lowered = image.lower()
        # Like Go's strconv.Atoi, only ASCII digits make a number: "²"
        # passes isdigit() yet names an image. int() refuses over 4,300
        # digits, so compare lengths first; so long an index is out of
        # range anyway.
        if numeric_stage and image.isascii() and image.isdigit():
            index = image.lstrip("0") or "0"
            if len(index) <= len(str(len(stages))) and int(index) < len(stages) - 1:
                stage.parents.append(int(index))
        elif lowered in names:
            stage.parents.append(names[lowered])
        elif lowered != "scratch":
            stage.images.append(image)

    for keyword, arguments in instructions(lines, escape):
        if keyword == "ARG" and not stages:
            # Only global ARGs (before the first FROM) reach FROM lines.
            for name, default in arg_declarations(arguments, escape):
                if name in build_args:
                    variables[name] = build_args[name]
                    unknown.discard(name)
                elif default is not None:
                    resolved = expand(default, variables, escape, unknown)
                    if resolved is None:
                        unknown.add(name)
                    else:
                        variables[name] = resolved
                        unknown.discard(name)
        elif keyword == "FROM":
            tokens = arguments.split()
            while tokens and tokens[0].startswith("--"):
                tokens.pop(0)
            if not tokens:
                continue
            stage = _Stage()
            stages.append(stage)
            # FROM names only earlier stages; its own alias, registered
            # below, cannot refer to itself (FROM x AS x pulls image x).
            classify(tokens[0], stage)
            if len(tokens) >= 3 and tokens[1].lower() == "as":
                names[tokens[2].lower()] = len(stages) - 1
        elif keyword in {"COPY", "ADD"} and stages:
            for source in _flag_values(_leading_flags(arguments, escape), "from"):
                classify(source, stages[-1], expands=False, numeric_stage=True)
        elif keyword == "RUN" and stages:
            for mount in _flag_values(_leading_flags(arguments, escape), "mount"):
                for source in _mount_sources(mount):
                    classify(source, stages[-1], expands=False)
    return stages, names


def _leading_flags(arguments: str, escape: str) -> list[str]:
    """The ``--flag`` words before the first other word, unquoted.

    docker build reads flags only there: a later '--from=x' or
    '--mount=...' is an ordinary argument (verified: neither pulls x).
    """
    flags: list[str] = []
    for word in raw_words(arguments, escape):
        if not word.startswith("--"):
            break
        flags.append("".join(words(word)) or word)
    return flags


def _flag_values(flags: list[str], name: str) -> list[str]:
    prefix = f"--{name}="
    return [flag[len(prefix) :] for flag in flags if flag.startswith(prefix)]


def _mount_sources(value: str) -> list[str]:
    """The ``from=`` fields of a CSV ``--mount`` value."""
    try:
        empty_fields: list[str] = []
        fields = next(csv.reader([value]), empty_fields)
    except csv.Error:
        return []
    sources: list[str] = []
    for item in fields:
        key, sep, source = item.partition("=")
        if sep and key.strip().lower() == "from":
            sources.append(source.strip())
    return sources


def references(
    text: str,
    build_args: Mapping[str, str],
    target: str = "",
    platforms: str = "",
    build_platform: str = "",
) -> References:
    """Images the build of ``target`` pulls in, excluding its own stages.

    As in BuildKit, only stages the target (or, without one, the final
    stage) depends on are built, so references in other stages cannot
    order the build. An unknown target leaves every stage in scope:
    the build will fail regardless, and hiding references would not
    help diagnose it.

    BuildKit's automatic arguments are seeded for each target platform
    (the host's when ``platforms`` is empty), and the result is the
    union, since FROM base-${TARGETARCH} can need a different sibling
    per platform. A platform containerd cannot parse is reported as
    unresolved, since the build itself would fail on it.
    """
    found = References()
    stage = _target_stage(text, target)
    builder = resolve_platform(build_platform) if build_platform else None
    for spec in targets(platforms, builder):
        platform = resolve_platform(spec)
        if platform is None:
            if f"platform {spec}" not in found.unresolved:
                found.unresolved.append(f"platform {spec}")
            continue
        automatic = automatic_arguments(platform, stage, builder)
        # docker build: an explicit build arg overrides an automatic
        # one even undeclared; a declared global default does too,
        # which _stages applies.
        seed = {**automatic, **{k: v for k, v in build_args.items() if k in automatic}}
        images, unresolved = _references_for(text, build_args, target, seed)
        # Each reference once, in first-seen order, across stages and
        # platforms alike.
        found.images += [i for i in dict.fromkeys(images) if i not in found.images]
        found.unresolved += [
            raw for raw in dict.fromkeys(unresolved) if raw not in found.unresolved
        ]
    return found


def _target_stage(text: str, target: str) -> str:
    """TARGETSTAGE: the target, else the final stage's name, else 'default'.

    Observed with docker build: a named final stage gives its name, an
    unnamed one 'default'. Stage names are literal, so a scan with no
    variables finds them.
    """
    if target:
        return target
    stages, names = _stages(text, {}, {})
    final = len(stages) - 1
    return next((name for name, index in names.items() if index == final), "default")


def _references_for(
    text: str, build_args: Mapping[str, str], target: str, seed: Mapping[str, str]
) -> tuple[list[str], list[str]]:
    stages, names = _stages(text, build_args, seed)
    if target and target.lower() not in names:
        roots = list(range(len(stages)))
    elif target:
        roots = [names[target.lower()]]
    else:
        roots = [len(stages) - 1] if stages else []
    reachable: set[int] = set()
    pending = list(roots)
    while pending:
        current = pending.pop()
        if current not in reachable:
            reachable.add(current)
            pending.extend(stages[current].parents)
    ordered = sorted(reachable)
    return (
        [item for position in ordered for item in stages[position].images],
        [item for position in ordered for item in stages[position].unresolved],
    )
