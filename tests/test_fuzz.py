# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Replay the fuzz harnesses' seeds, and prove each oracle can fail.

The harnesses under fuzz/ need Atheris to fuzz, but not to check one
input, so this suite runs every seed through each check() on every
interpreter the tests run on. Each oracle also gets inputs it must
reject, so a check that can never fire does not pass unnoticed.
"""

from __future__ import annotations

import functools
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest
from collections.abc import Callable
from typing import Any

from fuzz import common, fuzz_dockerfile, fuzz_inputs, fuzz_tagfile
from fuzz.common import Finding
from scripts.dockerfile import References
from scripts.gha import ActionError

ROOT = pathlib.Path(__file__).resolve().parents[1]
HARNESSES = (fuzz_tagfile, fuzz_dockerfile, fuzz_inputs)


class SeedTest(unittest.TestCase):
    def test_every_seed_passes(self) -> None:
        for harness in HARNESSES:
            for index, seed in enumerate(harness.SEEDS):
                with self.subTest(harness=harness.__name__, seed=index):
                    harness.check(seed)

    def test_harnesses_are_the_fuzzer_importers(self) -> None:
        # Built, so that this file does not match its own search.
        needle = "import " + "atheris"
        try:
            listed = subprocess.run(
                ["git", "ls-files", "-z", "*.py"],
                cwd=ROOT,
                capture_output=True,
                check=True,
            ).stdout.decode()
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("needs a git checkout")
        found = {
            path
            for path in listed.split("\0")
            if path and needle in (ROOT / path).read_text(encoding="utf-8")
        }
        expected = {f"fuzz/{h.__name__.rpartition('.')[2]}.py" for h in HARNESSES}
        self.assertEqual(found, expected)


class ArgumentsTest(unittest.TestCase):
    def test_a_named_file_is_replayed_alone(self) -> None:
        with tempfile.NamedTemporaryFile(delete=False) as handle:
            name = handle.name
        try:
            argv = ["harness.py", "-runs=1", name]
            self.assertEqual(common.arguments(argv, [b"x"]), argv)
        finally:
            os.unlink(name)

    def test_seeds_follow_the_arguments(self) -> None:
        args = common.arguments(["harness.py", "-runs=0"], [b"a", b"b"])
        self.addCleanup(shutil.rmtree, args[-1])
        self.assertEqual(args[:2], ["harness.py", "-runs=0"])
        seeds = sorted(pathlib.Path(args[2]).iterdir())
        self.assertEqual([path.read_bytes() for path in seeds], [b"a", b"b"])


class OracleTestCase(unittest.TestCase):
    def fires(self, call: Callable[[], object]) -> None:
        with self.assertRaises(Finding):
            call()


class TagfileOracleTest(OracleTestCase):
    def test_outcome(self) -> None:
        check = fuzz_tagfile.check_outcome
        check("tag: v1\n", "v1")
        self.fires(lambda: check("tag: -x\n", "-x"))
        self.fires(lambda: check("tag: v1\n", "v2"))
        self.fires(lambda: check("tag: v1\n", ActionError("no tag in the file")))

    def test_planted(self) -> None:
        check = fuzz_tagfile.check_planted
        check("null", "single", "null")
        check("null", "plain", ActionError("x"))
        self.fires(lambda: check("v1", "plain", ActionError("refused")))
        self.fires(lambda: check("null", "plain", "null"))
        self.fires(lambda: check("a" * 129, "double", "a" * 129))


class DockerfileOracleTest(OracleTestCase):
    def test_references(self) -> None:
        check = fuzz_dockerfile.check_references
        good = References(["a"], ["${U}"])
        check(good, References(["a"], ["${U}"]))
        for bad in (
            References(["a", "a"], []),
            References([""], []),
            References(["Scratch"], []),
            References([], ["${U}", "${U}"]),
        ):
            with self.subTest(bad=bad):
                self.fires(functools.partial(check, bad, bad))
        self.fires(lambda: check(good, References(["b"], ["${U}"])))
        self.assertRaises(UnicodeEncodeError, check, *[References([], ["\ud800"])] * 2)

    def test_planted_references(self) -> None:
        check = fuzz_dockerfile.check_planted_references
        check("base", References(["base"], []))
        check("SCRATCH", References([], []))
        self.fires(lambda: check("base", References(["base", "base"], [])))
        self.fires(lambda: check("base", References(["base"], ["${V}"])))

    def test_tainted_references(self) -> None:
        check = fuzz_dockerfile.check_tainted_references
        check("base", References([], ["${V:-base}"]))
        self.fires(lambda: check("base", References(["base"], [])))
        self.fires(lambda: check("base", References([], [])))
        self.fires(lambda: check("base", References([], ["${V:-other}"])))
        self.fires(lambda: check("base", References(["x"], ["${V:-base}"])))

    def test_expand(self) -> None:
        fuzz_dockerfile.check_expand(None)
        self.fires(lambda: fuzz_dockerfile.check_expand(42))
        check = fuzz_dockerfile.check_planted_expand
        check("a", "a")
        self.fires(lambda: check("a", None))
        self.fires(lambda: check("a", "b"))


class InputsOracleTest(OracleTestCase):
    def test_changed_files(self) -> None:
        check = fuzz_inputs.check_changed_files
        check("", None)
        check('["a"]', ("a",))
        check('["a"]', ActionError("refused"))
        for bad in (("/a",), ("a", "a"), ("a//b",), ("a/..",), ("a\x85",), ("",)):
            with self.subTest(bad=bad):
                self.fires(functools.partial(check, "[]", bad))
        self.fires(lambda: check('["a"]', None))
        self.fires(lambda: check(" ", ()))
        self.fires(lambda: check("[]", ["a"]))  # type: ignore[arg-type]
        self.fires(lambda: check("[]", ("a\udc80",)))

    def test_planted_changed_files(self) -> None:
        check = fuzz_inputs.check_planted_changed_files
        check(["./a/", "a", "b//c"], ("a", "b/c"))
        check(["a", "\x00"], ActionError("refused"))
        check(["a", "\ud800"], ActionError("refused"))
        self.fires(lambda: check(["a/./b"], ("a/./b",)))
        self.fires(lambda: check(["b", "a"], ("a", "b")))
        self.fires(lambda: check(["a/../b"], ("b",)))

    def test_explicit(self) -> None:
        check = fuzz_inputs.check_explicit
        check([{"name": "a", "context": "a"}])
        check([{"name": "a", "context": "a", "dockerfile": False, "target": None}])
        check(ActionError("refused"))
        bad: tuple[Any, ...] = (
            [],
            [{"name": 1, "context": "a"}],
            [{"name": "a"}],
            ["a"],
            [{"name": "a", "context": "a", "x": "\ud800"}],
            [{"name": "a", "context": "a", "dockerfile": []}],
            [{"name": "a", "context": "a", "target": 0}],
            [{"name": "a", "context": "a", "build_args": "K=V"}],
            [{"name": "a", "context": "a", "build_args": ["K=V", 1]}],
        )
        for result in bad:
            with self.subTest(result=result):
                self.fires(functools.partial(check, result))

    def test_planted_explicit(self) -> None:
        check = fuzz_inputs.check_planted_explicit
        entry = [{"name": "a", "context": "a", "dockerfile": False}]
        check(entry, True, [{"name": "a", "context": "a", "dockerfile": False}])
        check(entry, False, ActionError("refused"))
        self.fires(
            lambda: check(entry, True, [{"name": "a", "context": "a", "dockerfile": 0}])
        )
        self.fires(lambda: check(entry, True, ActionError("refused")))
        self.fires(lambda: check(entry, False, entry))

    def test_planted_entries(self) -> None:
        plant = fuzz_inputs.planted_entries
        self.assertEqual(plant(["n", "c"], 0), ([{"name": "n", "context": "c"}], True))
        self.assertFalse(plant(["n\ud800", "c"], 0)[1])
        self.assertFalse(plant(["n", "c"], 5)[1])


if __name__ == "__main__":
    unittest.main()
