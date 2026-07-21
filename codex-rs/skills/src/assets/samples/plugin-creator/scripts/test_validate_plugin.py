#!/usr/bin/env python3
"""Synthetic regression tests for validate_plugin.py."""

import copy
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import validate_plugin as validator


ALTERNATE_LAYOUT_MANIFEST = """{
  "name": "portable-layout-plugin",
  "version": "1.2.3+build.4",
  "description": "Synthetic plugin using non-default component directories.",
  "skills": "./components/skills/",
  "hooks": "./components/hooks/hooks.json"
}
"""
ALTERNATE_LAYOUT_SHA256 = "562e13ee3558ce54aaaa240708f63428c38b77317baabfa356a993a37d7827de"
SKILL_NAMES = ("alpha-skill", "beta-skill", "gamma-skill", "delta-skill")


def hook_file(command: str = "true") -> dict:
    return {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "^apply_patch$",
                    "hooks": [{"type": "command", "command": command}],
                }
            ]
        }
    }


class PluginValidatorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory(prefix="plugin-validator-test-")
        self.temp_root = Path(self.temp_dir.name).resolve()
        self.plugin_count = 0

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def new_plugin(self, manifest: dict | None = None) -> Path:
        self.plugin_count += 1
        plugin_root = self.temp_root / f"plugin-{self.plugin_count}"
        if manifest is None:
            manifest = {
                "name": plugin_root.name,
                "version": "1.0.0",
                "description": "Synthetic plugin fixture",
            }
        self.write_json(plugin_root / ".codex-plugin/plugin.json", manifest)
        return plugin_root

    @staticmethod
    def write_json(path: Path, payload: object) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    @staticmethod
    def write_text(path: Path, contents: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf-8")

    def add_skill(self, skills_root: Path, name: str) -> None:
        self.write_text(
            skills_root / name / "SKILL.md",
            f"---\nname: {name}\ndescription: Synthetic skill fixture.\n---\n\nValidate it.\n",
        )

    def assert_valid(self, plugin_root: Path) -> None:
        self.assertEqual(validator.validate_plugin(plugin_root), [])

    def assert_invalid(self, plugin_root: Path, expected: str) -> None:
        self.assertTrue(
            any(expected in error for error in validator.validate_plugin(plugin_root)),
            msg=f"expected error containing {expected!r}",
        )

    def test_official_minimum_and_byte_stable_alternate_layout(self) -> None:
        official = self.new_plugin(
            {
                "name": "my-first-plugin",
                "version": "1.0.0",
                "description": "Reusable greeting workflow",
                "skills": "./skills/",
            }
        )
        self.add_skill(official / "skills", "hello")
        self.assert_valid(official)

        alternate = self.new_plugin()
        alternate_manifest = alternate / ".codex-plugin/plugin.json"
        self.write_text(alternate_manifest, ALTERNATE_LAYOUT_MANIFEST)
        self.assertEqual(
            hashlib.sha256(alternate_manifest.read_bytes()).hexdigest(),
            ALTERNATE_LAYOUT_SHA256,
        )
        for name in SKILL_NAMES:
            self.add_skill(alternate / "components/skills", name)
        self.write_json(alternate / "components/hooks/hooks.json", hook_file())
        self.assert_valid(alternate)

    def test_declared_skills_path_validates_exact_declared_children(self) -> None:
        plugin_root = self.new_plugin(
            {
                "name": "declared-skills",
                "version": "1.0.0",
                "description": "Declared skills fixture",
                "skills": "./codex/skills/",
            }
        )
        for name in SKILL_NAMES:
            self.add_skill(plugin_root / "codex/skills", name)
        (plugin_root / "skills/ignored").mkdir(parents=True)

        seen: list[str] = []
        original = validator.validate_skill_manifest

        def capture(root: Path, skill_root: Path, errors: list[str]) -> None:
            seen.append(skill_root.name)
            original(root, skill_root, errors)

        with mock.patch.object(validator, "validate_skill_manifest", side_effect=capture):
            self.assert_valid(plugin_root)
        self.assertEqual(seen, sorted(SKILL_NAMES))

    def test_declared_hook_path_validates_exact_command_hook(self) -> None:
        plugin_root = self.new_plugin(
            {
                "name": "declared-hook",
                "version": "1.0.0",
                "description": "Declared hook fixture",
                "hooks": "./codex/hooks/hooks.json",
            }
        )
        payload = hook_file()
        self.write_json(plugin_root / "codex/hooks/hooks.json", payload)
        self.assertEqual(list(payload["hooks"]), ["PreToolUse"])
        self.assertEqual(payload["hooks"]["PreToolUse"][0]["matcher"], "^apply_patch$")
        self.assertEqual(
            payload["hooks"]["PreToolUse"][0]["hooks"][0]["type"], "command"
        )
        self.assert_valid(plugin_root)

    def test_all_documented_hook_forms(self) -> None:
        forms = ("path", "paths", "inline", "inline-list")
        for form in forms:
            with self.subTest(form=form):
                plugin_root = self.new_plugin()
                first_path = plugin_root / "hooks/first.json"
                second_path = plugin_root / "hooks/second.json"
                self.write_json(first_path, hook_file())
                if form == "path":
                    hooks: object = "./hooks/first.json"
                elif form == "paths":
                    self.write_json(second_path, hook_file("printf synthetic"))
                    hooks = ["./hooks/first.json", "./hooks/second.json"]
                elif form == "inline":
                    hooks = hook_file()
                else:
                    hooks = [hook_file(), hook_file("printf synthetic")]
                manifest_path = plugin_root / ".codex-plugin/plugin.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest["hooks"] = hooks
                self.write_json(manifest_path, manifest)
                self.assert_valid(plugin_root)

    def test_omitted_fields_preserve_optional_defaults(self) -> None:
        with_defaults = self.new_plugin()
        self.add_skill(with_defaults / "skills", "default-skill")
        self.write_json(with_defaults / "hooks/hooks.json", hook_file())
        self.assert_valid(with_defaults)
        self.assert_valid(self.new_plugin())

    def test_invalid_hook_shapes_fail_closed(self) -> None:
        cases = (
            ("missing", "./hooks/missing.json", None, "existing regular file"),
            ("invalid-json", "./hooks/invalid.json", "{", "valid JSON"),
            (
                "invalid-schema",
                "./hooks/invalid-schema.json",
                {"hooks": {"PreToolUse": "not-an-array"}},
                "must be an array",
            ),
            ("mixed", ["./hooks/one.json", hook_file()], None, "only paths or only"),
            ("unsupported", 42, None, "must be a path"),
        )
        for name, hooks, companion, expected in cases:
            with self.subTest(name=name):
                plugin_root = self.new_plugin()
                manifest_path = plugin_root / ".codex-plugin/plugin.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest["hooks"] = hooks
                self.write_json(manifest_path, manifest)
                if companion is not None:
                    path = plugin_root / str(hooks)[2:]
                    if isinstance(companion, str):
                        self.write_text(path, companion)
                    else:
                        self.write_json(path, companion)
                self.assert_invalid(plugin_root, expected)

        plugin_root = self.new_plugin()
        manifest_path = plugin_root / ".codex-plugin/plugin.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["hooks"] = "./hooks/directory.json"
        self.write_json(manifest_path, manifest)
        (plugin_root / "hooks/directory.json").mkdir(parents=True)
        self.assert_invalid(plugin_root, "regular file")

    def test_hook_paths_reject_absolute_traversal_and_archive_escape(self) -> None:
        unsafe_paths = (
            "/tmp/outside.json",
            r"C:\outside.json",
            "./C:/outside.json",
            "./../outside.json",
            "./hooks/../../outside.json",
            "hooks/hooks.json",
        )
        for raw_path in unsafe_paths:
            with self.subTest(raw_path=raw_path):
                plugin_root = self.new_plugin()
                manifest_path = plugin_root / ".codex-plugin/plugin.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest["hooks"] = raw_path
                self.write_json(manifest_path, manifest)
                expected = "plugin root" if not raw_path.startswith("./") else "archive"
                self.assert_invalid(plugin_root, expected)

        outside_file = self.temp_root / "outside.json"
        self.write_json(outside_file, hook_file())
        for link_kind in ("file", "directory"):
            with self.subTest(link_kind=link_kind):
                plugin_root = self.new_plugin()
                if link_kind == "file":
                    link_path = plugin_root / "hooks/link.json"
                    link_path.parent.mkdir(parents=True)
                    link_path.symlink_to(outside_file)
                    hooks = "./hooks/link.json"
                else:
                    outside_dir = self.temp_root / "outside-hooks"
                    outside_dir.mkdir(exist_ok=True)
                    self.write_json(outside_dir / "hooks.json", hook_file())
                    (plugin_root / "hooks").symlink_to(outside_dir, target_is_directory=True)
                    hooks = "./hooks/hooks.json"
                manifest_path = plugin_root / ".codex-plugin/plugin.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest["hooks"] = hooks
                self.write_json(manifest_path, manifest)
                self.assert_invalid(plugin_root, "plugin archive")

    def test_skills_path_rejects_invalid_destinations_and_escapes(self) -> None:
        cases = (
            ("/tmp/skills", "plugin root"),
            (r"C:\skills", "plugin root"),
            ("./../skills", "plugin archive"),
            ("./not-a-directory", "directory"),
        )
        for raw_path, expected in cases:
            with self.subTest(raw_path=raw_path):
                plugin_root = self.new_plugin()
                if raw_path == "./not-a-directory":
                    self.write_text(plugin_root / "not-a-directory", "fixture")
                manifest_path = plugin_root / ".codex-plugin/plugin.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest["skills"] = raw_path
                self.write_json(manifest_path, manifest)
                self.assert_invalid(plugin_root, expected)

        outside_skills = self.temp_root / "outside-skills"
        self.add_skill(outside_skills, "escaped")
        plugin_root = self.new_plugin()
        (plugin_root / "skills-link").symlink_to(outside_skills, target_is_directory=True)
        manifest_path = plugin_root / ".codex-plugin/plugin.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["skills"] = "./skills-link/"
        self.write_json(manifest_path, manifest)
        self.assert_invalid(plugin_root, "plugin archive")

    def test_optional_author_and_interface_remain_validated_when_present(self) -> None:
        rich = {
            "name": "rich-plugin",
            "version": "1.0.0",
            "description": "Rich fixture",
            "author": {"name": "Fixture team", "url": "https://example.com"},
            "interface": {
                "displayName": "Rich Plugin",
                "shortDescription": "Synthetic plugin",
                "longDescription": "Synthetic rich plugin fixture.",
                "developerName": "Fixture team",
                "category": "Productivity",
                "capabilities": [],
                "defaultPrompt": "Use the synthetic fixture.",
                "websiteURL": "https://example.com",
                "composerIcon": "./assets/icon.svg",
            },
        }
        valid = self.new_plugin(copy.deepcopy(rich))
        self.write_text(valid / "assets/icon.svg", "<svg/>")
        self.assert_valid(valid)

        invalid_cases = (
            ("author-type", lambda value: value.update(author="team"), "author` must be an object"),
            (
                "author-url",
                lambda value: value["author"].update(url="http://example.com"),
                "absolute `https://` URL",
            ),
            (
                "interface-type",
                lambda value: value.update(interface="metadata"),
                "interface` must be an object",
            ),
            (
                "interface-url",
                lambda value: value["interface"].update(websiteURL="http://example.com"),
                "absolute `https://` URL",
            ),
            (
                "interface-asset",
                lambda value: value["interface"].update(composerIcon="./assets/missing.svg"),
                "existing regular file",
            ),
        )
        for name, mutate, expected in invalid_cases:
            with self.subTest(name=name):
                manifest = copy.deepcopy(rich)
                mutate(manifest)
                plugin_root = self.new_plugin(manifest)
                self.write_text(plugin_root / "assets/icon.svg", "<svg/>")
                self.assert_invalid(plugin_root, expected)

    def test_existing_scaffold_variants_remain_valid(self) -> None:
        script = Path(__file__).with_name("create_basic_plugin.py")
        variants = (
            (),
            ("--with-skills",),
            ("--with-hooks",),
            ("--with-mcp",),
            ("--with-apps",),
            (
                "--with-skills",
                "--with-hooks",
                "--with-scripts",
                "--with-assets",
                "--with-mcp",
                "--with-apps",
            ),
        )
        for index, variant in enumerate(variants):
            with self.subTest(variant=variant):
                parent = self.temp_root / f"scaffolds-{index}"
                command = [
                    sys.executable,
                    str(script),
                    "Synthetic Plugin",
                    "--path",
                    str(parent),
                    *variant,
                ]
                subprocess.run(command, check=True, capture_output=True, text=True)
                self.assert_valid(parent / "synthetic-plugin")

    def test_zz_validation_is_confined_to_private_fixture_and_offline(self) -> None:
        plugin_root = self.new_plugin()
        self.add_skill(plugin_root / "skills", "guarded")
        self.write_json(plugin_root / "hooks/hooks.json", hook_file())
        allowed_root = self.temp_root
        events: list[tuple[str, tuple[object, ...]]] = []

        def audit(event: str, args: tuple[object, ...]) -> None:
            if (
                event == "open"
                or event.startswith("os.")
                or event.startswith("socket.")
                or event.startswith("subprocess.")
            ):
                events.append((event, args))

        sys.addaudithook(audit)
        self.assert_valid(plugin_root)
        captured = list(events)
        network_events = [event for event, _ in captured if event.startswith("socket.")]
        self.assertEqual(network_events, [])
        process_events = [event for event, _ in captured if event.startswith("subprocess.")]
        self.assertEqual(process_events, [])
        for event, args in captured:
            if event not in {"open", "os.listdir", "os.scandir"} or not args:
                continue
            raw_path = args[0]
            if not isinstance(raw_path, (str, bytes)):
                continue
            path = Path(raw_path.decode() if isinstance(raw_path, bytes) else raw_path)
            if not path.is_absolute():
                path = Path.cwd() / path
            self.assertTrue(
                path.resolve().is_relative_to(allowed_root),
                msg=f"validator accessed non-fixture path: {path}",
            )


if __name__ == "__main__":
    unittest.main()
