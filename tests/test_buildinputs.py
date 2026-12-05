# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Build inputs outside path_prefix: extra_directories and the rest."""

from __future__ import annotations

import json
import shlex
import tempfile
from typing import Any

from tests.support import DOCKERFILE, Run, TreeTestCase, run_action

D = DOCKERFILE
DIGEST = "sha256:" + "0" * 64

TREE = {
    "sub/app/Dockerfile": D,
    "sub/inner/x": "",
    "sub/other/Dockerfile": D,
    "lib/x.py": "",
    "shared/y": "",
    "df/Containerfile": D,
    "common/nested/z": "",
}


def listed(run: Run, key: str) -> list[str]:
    return json.loads(run.outputs[key])


def notices(run: Run) -> list[str]:
    return [a for a in run.annotations if a.startswith("::notice::inputs_known: ")]


class BuildInputsTest(TreeTestCase):
    """What the selected builds read beyond path_prefix."""

    def setUp(self) -> None:
        super().setUp()
        self.tree(TREE)

    def run_images(self, *entries: dict[str, Any], **inputs: str) -> Run:
        inputs.setdefault("path_prefix", "sub")
        run = run_action(self.workspace, images=json.dumps(list(entries)), **inputs)
        self.assertEqual(run.status, 0, run.stdout)
        return run

    def assert_known(self, run: Run) -> None:
        self.assertEqual(run.outputs["inputs_known"], "true")
        self.assertEqual(notices(run), [])

    def assert_unknown(self, run: Run, *fragments: str) -> None:
        self.assertEqual(run.outputs["inputs_known"], "false")
        for fragment in fragments:
            self.assertTrue(any(fragment in n for n in notices(run)), notices(run))

    def test_contexts_outside_path_prefix_are_listed(self) -> None:
        run = self.run_images(
            {
                "name": "app",
                "context": "../lib",
                "dockerfile": "app/Dockerfile",
                "build_flags": "--build-context s=../shared --build-context i=inner",
            },
            {"name": "other", "context": "other"},
        )
        self.assertEqual(listed(run, "extra_directories"), ["lib", "shared"])
        self.assert_known(run)

    def test_oci_layout_and_remote_sources(self) -> None:
        flags = (
            f"--build-context o=oci-layout://../shared:tag@{DIGEST} "
            "--build-context d=docker-image://alpine:3 "
            "--build-context u=https://example.org/repo.git "
            "--build-context t=target:base "
            "--build-context g=git@example.org:org/repo.git"
        )
        run = self.run_images({"name": "app", "context": "app", "build_flags": flags})
        self.assertEqual(listed(run, "extra_directories"), ["shared"])
        self.assert_known(run)

    def test_oci_layout_keeps_directory_characters(self) -> None:
        # buildx strips a digest only where one parses, and a tag after
        # the last ':', so neither '@v1' nor 'foo:bar' is a suffix.
        for source, expected in (
            ("../cache@v1", "cache@v1"),
            ("../foo:bar:latest", "foo:bar"),
            ("../layout:v1", "layout"),
            (f"../layout@{DIGEST}", "layout"),
            (f"../foo:bar:v1@{DIGEST}", "foo:bar"),
        ):
            with self.subTest(source=source):
                run = self.run_images(
                    {
                        "name": "app",
                        "context": "app",
                        "build_flags": ["--build-context", f"o=oci-layout://{source}"],
                    }
                )
                self.assertEqual(listed(run, "extra_directories"), [expected])
                self.assert_known(run)

    def test_unclear_oci_layout_makes_inputs_unknown(self) -> None:
        for source in ("../cache@sha256:abc", "../a:b/c", "../x:", "../a@b@" + DIGEST):
            with self.subTest(source=source):
                run = self.run_images(
                    {
                        "name": "app",
                        "context": "app",
                        "build_flags": [
                            "--build-context",
                            f"o=oci-layout://{source}",
                            "--build-context",
                            "s=../shared",
                        ],
                    }
                )
                self.assert_unknown(
                    run,
                    f"app: the --build-context value 'o=oci-layout://{source}' "
                    "names an oci-layout directory this action cannot tell",
                )
                self.assertEqual(listed(run, "extra_directories"), ["shared"])

    def test_list_build_flags_are_an_argument_vector(self) -> None:
        self.tree({"shared files/requirements.txt": ""})
        flags = [
            "--build-context",
            "assets=../shared files",
            "--build-context",
            'q=../it\'s "x"',
            "--build-context=b=../back\\slash",
        ]
        run = self.run_images({"name": "app", "context": "app", "build_flags": flags})
        self.assertEqual(
            listed(run, "extra_directories"),
            ["back\\slash", 'it\'s "x"', "shared files"],
        )
        self.assert_known(run)
        shell = self.run_images(
            {
                "name": "app",
                "context": "app",
                "build_flags": "--build-context 'assets=../shared files'",
            }
        )
        self.assertEqual(listed(shell, "extra_directories"), ["shared files"])

    def test_nested_and_duplicate_entries_collapse(self) -> None:
        run = self.run_images(
            {"name": "a", "context": "app", "build_flags": "--build-context l=../lib"},
            {"name": "b", "context": "..", "dockerfile": "app/Dockerfile"},
            {"name": "c", "context": "../lib", "dockerfile": "app/Dockerfile"},
        )
        self.assertEqual(listed(run, "extra_directories"), ["."])
        run = self.run_images(
            {"name": "a", "context": "../lib", "dockerfile": "app/Dockerfile"},
            {"name": "b", "context": "app", "build_flags": "--build-context l=../lib"},
        )
        self.assertEqual(listed(run, "extra_directories"), ["lib"])

    def test_path_prefix_at_the_root_lists_no_directory(self) -> None:
        run = self.run_images(
            {
                "name": "app",
                "context": "lib",
                "dockerfile": "sub/app/Dockerfile",
                "build_flags": "--build-context s=shared",
            },
            path_prefix=".",
        )
        self.assertEqual(listed(run, "extra_directories"), [])

    def test_paths_ignore_file_and_tag_file_are_not_listed(self) -> None:
        self.tree({"tags/container-tag.yaml": "tag: 1.0.0\n"})
        run = self.run_images(
            {
                "name": "app",
                "context": "app",
                "dockerfile": "../df/Containerfile",
                "paths": ["../common"],
                "tag_file": "../tags/container-tag.yaml",
            },
            tag_files="true",
        )
        self.assertEqual(listed(run, "extra_directories"), [])
        self.assertEqual(listed(run, "named_dockerfiles"), ["df/Containerfile"])
        self.assert_known(run)

    def test_dockerfile_outside_context_and_path_prefix_is_known(self) -> None:
        # inputs_known speaks for directories and named Dockerfiles, not
        # for the Dockerfile's own ignore file.
        run = self.run_images(
            {"name": "app", "context": "app", "dockerfile": "../df/Containerfile"}
        )
        self.assertEqual(listed(run, "extra_directories"), [])
        self.assertEqual(listed(run, "named_dockerfiles"), ["df/Containerfile"])
        self.assert_known(run)

    def test_named_dockerfiles(self) -> None:
        run = self.run_images(
            {"name": "a", "context": "app", "dockerfile": "app/Dockerfile.alt"},
            {"name": "b", "context": "app", "dockerfile": "../df/Containerfile"},
            {"name": "c", "context": "app", "dockerfile": "app/Docker\tfile"},
            {"name": "d", "context": "app", "dockerfile": " app/Dockerfile "},
            {"name": "e", "context": "app", "dockerfile": "./app//Dockerfile"},
            {"name": "f", "context": "app"},
            {"name": "g", "context": "app", "dockerfile": ""},
            {"name": "h", "context": "app", "dockerfile": False},
        )
        self.assertEqual(
            listed(run, "named_dockerfiles"),
            [
                "df/Containerfile",
                "sub/ app/Dockerfile ",
                "sub/app/Docker\tfile",
                "sub/app/Dockerfile",
                "sub/app/Dockerfile.alt",
            ],
        )
        self.assertIn('"sub/app/Docker\\tfile"', run.outputs["named_dockerfiles"])
        self.assert_known(run)

    def test_discovered_images_name_no_dockerfile(self) -> None:
        run = run_action(self.workspace, path_prefix="sub")
        self.assertEqual(run.status, 0, run.stdout)
        self.assertEqual(listed(run, "named_dockerfiles"), [])
        self.assertEqual(listed(run, "extra_directories"), [])
        self.assert_known(run)

    def test_build_command_makes_inputs_unknown(self) -> None:
        run = self.run_images(
            {"name": "app", "context": "../lib", "dockerfile": "app/Dockerfile"},
            build_command="make images",
        )
        self.assert_unknown(run, "build_command 'make images'")
        self.assertEqual(listed(run, "extra_directories"), ["lib"])
        self.assertEqual(listed(run, "named_dockerfiles"), ["sub/app/Dockerfile"])
        empty = run_action(
            self.workspace, path_prefix="lib", build_command="make images"
        )
        self.assertEqual(empty.status, 0, empty.stdout)
        self.assertEqual(empty.outputs["image_count"], "0")
        self.assertEqual(listed(empty, "extra_directories"), [])
        self.assert_unknown(empty, "build_command")

    def test_build_context_outside_the_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as outside:
            run = self.run_images(
                {
                    "name": "app",
                    "context": "app",
                    "build_flags": [
                        f"--build-context=far={outside}",
                        "--build-context",
                        "near=../lib",
                    ],
                }
            )
            self.assert_unknown(run, f"app: build context '{outside}'")
        self.assertEqual(listed(run, "extra_directories"), ["lib"])

    def test_refused_build_context_values(self) -> None:
        # A refused name still reads its source, as the paths key has it.
        for flags, shown, extra in (
            ("--build-context", "'--build-context'", []),
            ("--build-context nopair", "'nopair'", []),
            ("--build-context=", "''", []),
            ("--build-context =../lib", "'=../lib'", ["lib"]),
            ("--build-context name=", "'name='", []),
            ("--build-context o=oci-layout://", "'o=oci-layout://'", []),
            (f"--build-context o=oci-layout://@{DIGEST}", "'o=oci-layout://@", []),
            # buildx takes only an image name, so its case and grammar count.
            ("--build-context LIB=../lib", "'LIB=../lib'", ["lib"]),
            ("--build-context a..b=../lib", "'a..b=../lib'", ["lib"]),
            (f"--build-context {'a' * 64}=../lib", "'aaaa", ["lib"]),
            ("--build-context lib@md5:" + "0" * 32 + "=../lib", "'lib@md5:", ["lib"]),
        ):
            with self.subTest(flags=flags):
                run = self.run_images(
                    {
                        "name": "app",
                        "context": "app",
                        "build_flags": [
                            "--build-context",
                            "s=../shared",
                            *shlex.split(flags),
                        ],
                    }
                )
                self.assert_unknown(
                    run, f"app: buildx refuses the --build-context value {shown}"
                )
                self.assertEqual(listed(run, "extra_directories"), [*extra, "shared"])

    def test_image_names_buildx_takes_are_known(self) -> None:
        for name in (
            "lib:v1",
            "Org/lib",
            "Example.com:5000/lib",
            "localhost/lib",
            f"lib@{DIGEST}",
            "a__b-c.d",
        ):
            with self.subTest(name=name):
                run = self.run_images(
                    {
                        "name": "app",
                        "context": "app",
                        "build_flags": ["--build-context", f"{name}=../lib"],
                    }
                )
                self.assertEqual(listed(run, "extra_directories"), ["lib"])
                self.assert_known(run)

    def test_dotdot_after_a_link_makes_inputs_unknown(self) -> None:
        (self.workspace / "link").symlink_to("common/nested")
        run = self.run_images(
            {"name": "app", "context": "../link/..", "dockerfile": "app/Dockerfile"},
            {"name": "b", "context": "../lib", "dockerfile": "app/Dockerfile"},
        )
        self.assert_unknown(run, "app: context '../link/..'")
        self.assertEqual(listed(run, "extra_directories"), ["lib"])

    def test_path_prefix_with_dotdot_after_a_link(self) -> None:
        (self.workspace / "link").symlink_to("common/nested")
        self.tree({"common/Dockerfile": D})
        run = self.run_images({"name": "app", "context": "."}, path_prefix="link/..")
        self.assert_unknown(run, "path_prefix 'link/..'")
        none = self.run_images(
            {"name": "app", "context": "."},
            path_prefix="link/..",
            select="zzz",
            allow_empty="true",
        )
        self.assertEqual(none.outputs["image_count"], "0")
        self.assert_known(none)

    def test_link_without_dotdot_is_listed_as_written(self) -> None:
        (self.workspace / "link").symlink_to("common/nested")
        run = self.run_images(
            {"name": "app", "context": "../link", "dockerfile": "app/Dockerfile"}
        )
        self.assertEqual(listed(run, "extra_directories"), ["link"])
        self.assert_known(run)

    def test_selection_covers_the_selected_images(self) -> None:
        entries = (
            {"name": "a", "context": "../lib", "dockerfile": "app/Dockerfile"},
            {"name": "b", "context": "../shared", "dockerfile": "../df/Containerfile"},
        )
        run = self.run_images(*entries, select="a")
        self.assertEqual(listed(run, "extra_directories"), ["lib"])
        self.assertEqual(listed(run, "named_dockerfiles"), ["sub/app/Dockerfile"])
        none = self.run_images(*entries, select="zzz", allow_empty="true")
        self.assertEqual(none.outputs["image_count"], "0")
        self.assertEqual(listed(none, "extra_directories"), [])
        self.assertEqual(listed(none, "named_dockerfiles"), [])
        self.assert_known(none)

    def test_link_dropped_by_normalisation_makes_inputs_unknown(self) -> None:
        self.tree({"nested/z": "", "lib/inner/x": ""})
        (self.workspace / "link").symlink_to("nested")
        run = self.run_images(
            {
                "name": "app",
                "context": "../link/../common",
                "dockerfile": "app/Dockerfile",
            }
        )
        self.assertEqual(listed(run, "extra_directories"), ["common"])
        self.assert_unknown(
            run,
            "app: context '../link/../common' follows the symbolic link 'link', "
            "which its normalised form 'common' skips",
        )
        # Inside path_prefix, or inside a listed directory, the link is
        # still no cover: a detector can judge it by what its targets hold.
        (self.workspace / "sub/ln").symlink_to("inner")
        inside = self.run_images({"name": "app", "context": "ln/../app"})
        self.assertEqual(listed(inside, "extra_directories"), [])
        self.assertEqual(listed(inside, "named_dockerfiles"), [])
        self.assert_unknown(
            inside,
            "app: context 'ln/../app' follows the symbolic link 'sub/ln', "
            "which its normalised form 'sub/app' skips",
        )
        (self.workspace / "lib/ln").symlink_to("inner")
        listed_dir = self.run_images(
            {
                "name": "app",
                "context": "../lib",
                "dockerfile": "../lib/ln/../x.py",
            }
        )
        self.assertEqual(listed(listed_dir, "extra_directories"), ["lib"])
        self.assertEqual(listed(listed_dir, "named_dockerfiles"), ["lib/x.py"])
        self.assert_unknown(
            listed_dir,
            "app: dockerfile '../lib/ln/../x.py' follows the symbolic link 'lib/ln'",
        )

    def test_path_prefix_dropping_a_link_makes_inputs_unknown(self) -> None:
        (self.workspace / "sub/ln").symlink_to("inner")
        run = self.run_images(
            {"name": "app", "context": "app"}, path_prefix="sub/ln/.."
        )
        self.assertEqual(listed(run, "extra_directories"), [])
        self.assert_unknown(
            run,
            "path_prefix 'sub/ln/..' follows the symbolic link 'sub/ln', "
            "which its normalised form 'sub' skips",
        )

    def test_notices_escape_control_characters(self) -> None:
        (self.workspace / "sub/l\tn").symlink_to("inner")
        run = self.run_images({"name": "app", "context": "l\tn/../app"})
        self.assert_unknown(run, "context 'l\\x09n/../app'")
        self.assertFalse(any("\t" in n for n in notices(run)), notices(run))

    def test_file_secret_and_ssh_leave_inputs_known(self) -> None:
        run = self.run_images(
            {
                "name": "app",
                "context": "sub/app",
                "build_flags": "--secret id=npm,src=token.txt "
                "--ssh deploy=keys/id --build-context l=lib",
            },
            path_prefix=".",
        )
        self.assertEqual(listed(run, "extra_directories"), [])
        self.assert_known(run)
        outside = self.run_images(
            {
                "name": "app",
                "context": "app",
                "build_flags": "--secret id=config,src=../config/build.conf",
            }
        )
        self.assert_known(outside)

    def test_sources_holding_url_text_are_local(self) -> None:
        # buildx reads a URL or a git reference only from the start of a
        # source, and never from one starting './' or '../'.
        local = [
            "../assets/http://cache",
            "../lib/git@example.org:repo",
            "../github.com/org",
            "web/https://example.org/x.git",
            "HTTP://example.org/ctx",
            "HTTP://[cache",
            "ssh://[cache/../../../shared",
            "git://[cache/../../../vendor",
            "ssh://cache:bad/../../../ports",
            "git://cache%zz/../../../escapes",
            "github.com/org%zz",
            "HTTP://example.org/x%zz.git",
            "git@cache:repo?ref=%zz/../../scpescape",
            "git@cache:repo?a;b/../../scpsemicolon",
        ]
        remote = [
            "HTTP://example.org/repo.git",
            "HTTP://example.org/repo%2Egit",
            "ssh://example.org/repo",
            "ssh://cache:22/repo",
            "git://example.org/repo",
            "user@example.org:repo",
            "user@example.org:repo?ref=main&subdir=a%2Fb",
            "user@example.org:repo#v1?x=%zz",
            "github.com/org/repo",
        ]
        flags: list[str] = []
        for number, source in enumerate(local + remote):
            flags += ["--build-context", f"c{number}={source}"]
        run = self.run_images({"name": "app", "context": "app", "build_flags": flags})
        self.assertEqual(
            listed(run, "extra_directories"),
            [
                "assets/http:/cache",
                "escapes",
                "github.com/org",
                "lib/git@example.org:repo",
                "ports",
                "scpescape",
                "scpsemicolon",
                "shared",
                "vendor",
            ],
        )
        self.assert_known(run)
        self.assertEqual(
            json.loads(run.outputs["images_json"])[0]["paths"],
            [
                "app",
                "app/Dockerfile",
                "../assets/http:/cache",
                "../lib/git@example.org:repo",
                "../github.com/org",
                "web/https:/example.org/x.git",
                "HTTP:/example.org/ctx",
                "HTTP:/[cache",
                "../shared",
                "../vendor",
                "../ports",
                "../escapes",
                "github.com/org%zz",
                "HTTP:/example.org/x%zz.git",
                "../scpescape",
                "../scpsemicolon",
            ],
        )

    def test_github_shorthand_needs_the_exact_host(self) -> None:
        # buildkit takes the 'github.com/org/repo' shorthand only where
        # 'github.com' is the whole text before the first '/'.
        local = [
            "github.com",
            "GitHub.com/org/repo",
            "github.comx/org/repo",
            "github.com.example.org/org/repo",
            "xgithub.com/org/repo",
            "vendor/github.com/org/repo",
        ]
        remote = ["github.com/", "github.com/org/repo", "github.com//org"]
        flags: list[str] = []
        for number, source in enumerate(local + remote):
            flags += ["--build-context", f"c{number}={source}"]
        run = self.run_images({"name": "app", "context": "app", "build_flags": flags})
        self.assertEqual(listed(run, "extra_directories"), [])
        self.assert_known(run)
        self.assertEqual(
            json.loads(run.outputs["images_json"])[0]["paths"],
            ["app", "app/Dockerfile", *local],
        )

    def test_sources_only_some_go_releases_parse_are_unknown(self) -> None:
        # Newer Go releases refuse a bracketed host that is no IPv6
        # address, over http(s) take a port from the first ':', and cap
        # a query at 10,000 parameters.
        bracket = "a=ssh://[cache]/../../../shared"
        colons = "b=HTTP://cache:x:1/repo.git"
        params = "c=git@cache:repo?" + "&" * 10000 + "/../../params"
        run = self.run_images(
            {
                "name": "app",
                "context": "app",
                "build_flags": [
                    "--build-context",
                    bracket,
                    "--build-context",
                    colons,
                    "--build-context",
                    params,
                ],
            }
        )
        self.assertEqual(listed(run, "extra_directories"), ["params", "shared"])
        self.assert_unknown(
            run,
            f"app: the --build-context value '{bracket}' holds a URL only some Go",
            f"'{colons}' holds a URL only some Go",
            f"'{params}' holds a URL only some Go",
        )
