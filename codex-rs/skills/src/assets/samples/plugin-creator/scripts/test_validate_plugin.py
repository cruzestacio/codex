#!/usr/bin/env python3
"""Synthetic tests for validate_plugin.py; no user or project state is read."""

import hashlib
import importlib.util
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock


SCRIPT_DIR = Path(__file__).resolve().parent


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"unable to load {path.name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


validator = load_module("plugin_creator_validator", SCRIPT_DIR / "validate_plugin.py")


HOOKS_FILE = {
    "hooks": {
        "PreToolUse": [
            {
                "matcher": "^apply_patch$",
                "hooks": [{"type": "command", "command": "check-patch"}],
            }
        ]
    }
}

DEV_IA_MANIFEST = """{
  "name": "dev-ia",
  "version": "0.1.5+codex.20260720003845",
  "description": "Adapter Codex do dev-ia para KBs read-only e especifica\\u00e7\\u00f5es t\\u00e9cnicas revis\\u00e1veis.",
  "skills": "./codex/skills/",
  "hooks": "./codex/hooks/hooks.json"
}
"""


class PluginValidatorTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name) / "synthetic-plugin"
        (self.root / ".codex-plugin").mkdir(parents=True)

    def write_manifest(self, payload) -> None:
        path = self.root / ".codex-plugin" / "plugin.json"
        if isinstance(payload, str):
            path.write_text(payload, encoding="utf-8")
        else:
            path.write_text(json.dumps(payload), encoding="utf-8")

    def write_skill(self, name: str, parent: str = "skills") -> None:
        skill_root = self.root / parent / name
        skill_root.mkdir(parents=True, exist_ok=True)
        (skill_root / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Synthetic {name} skill.\n---\n",
            encoding="utf-8",
        )

    def write_hooks(self, relative_path: str = "hooks/hooks.json", payload=None) -> None:
        path = self.root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload or HOOKS_FILE), encoding="utf-8")

    def errors(self) -> list[str]:
        return validator.validate_plugin(self.root)

    def assert_valid(self) -> None:
        self.assertEqual(self.errors(), [])

    def assert_invalid(self, fragment: str) -> None:
        errors = self.errors()
        self.assertTrue(any(fragment in error for error in errors), errors)

    def test_official_minimum_omits_author_and_interface(self) -> None:
        self.write_manifest(
            {
                "name": "minimum-plugin",
                "version": "1.0.0",
                "description": "Minimum official manifest.",
                "skills": "./skills/",
            }
        )
        self.write_skill("minimum-skill")
        self.assert_valid()

    def test_dev_ia_fixture_is_byte_equivalent_and_uses_declared_paths(self) -> None:
        self.assertEqual(len(DEV_IA_MANIFEST.encode()), 257)
        self.assertEqual(
            hashlib.sha256(DEV_IA_MANIFEST.encode()).hexdigest(),
            "e7d6f195b7b8222b0487f70b5f691fab116123e82b9e024c4ba90e9b0b25ec08",
        )
        self.write_manifest(DEV_IA_MANIFEST)
        for name in ("consultar-kb", "corrigir", "escopo", "minhas-tarefas"):
            self.write_skill(name, "codex/skills")
        self.write_hooks("codex/hooks/hooks.json")
        self.write_skill("must-not-be-discovered")

        visited = []
        original = validator.validate_skill_manifest

        def recording_validate(plugin_root, skill_root, errors):
            visited.append(skill_root.name)
            return original(plugin_root, skill_root, errors)

        with mock.patch.object(validator, "validate_skill_manifest", recording_validate):
            self.assert_valid()
        self.assertEqual(
            visited, ["consultar-kb", "corrigir", "escopo", "minhas-tarefas"]
        )

    def test_all_documented_hook_forms(self) -> None:
        forms = (
            ("path", "./hooks/one.json"),
            ("path array", ["./hooks/one.json", "./hooks/two.json"]),
            ("inline", HOOKS_FILE),
            ("inline array", [HOOKS_FILE, HOOKS_FILE]),
        )
        for label, hooks in forms:
            with self.subTest(label=label):
                self.write_manifest(
                    {
                        "name": "hooks-plugin",
                        "version": "1.0.0",
                        "description": "Hook forms.",
                        "hooks": hooks,
                    }
                )
                self.write_hooks("hooks/one.json")
                self.write_hooks("hooks/two.json")
                self.assert_valid()

    def test_default_discovery_is_optional_and_validated_when_present(self) -> None:
        manifest = {
            "name": "defaults-plugin",
            "version": "1.0.0",
            "description": "Default discovery.",
        }
        self.write_manifest(manifest)
        self.assert_valid()
        self.write_skill("default-skill")
        self.write_hooks()
        self.assert_valid()

    def test_invalid_hook_companions_and_shapes_fail_closed(self) -> None:
        manifest = {
            "name": "bad-hooks",
            "version": "1.0.0",
            "description": "Invalid hooks.",
            "hooks": "./hooks/hooks.json",
        }
        self.write_manifest(manifest)
        self.assert_invalid("missing hook file")
        hook_path = self.root / "hooks" / "hooks.json"
        hook_path.parent.mkdir(parents=True)
        hook_path.write_text("{ not-json", encoding="utf-8")
        self.assert_invalid("valid JSON")
        self.write_hooks(payload={"hooks": {"PreToolUse": "not-an-array"}})
        self.assert_invalid("must be an array")
        hook_path.unlink()
        hook_path.mkdir()
        self.assert_invalid("regular hook file")
        hook_path.rmdir()
        self.write_hooks()

        for value, fragment in (
            (["./hooks/hooks.json", HOOKS_FILE], "must not mix"),
            (42, "must be a path"),
            ([], "must be a path"),
        ):
            with self.subTest(value=value):
                manifest["hooks"] = value
                self.write_manifest(manifest)
                self.assert_invalid(fragment)

    def test_hook_paths_reject_absolute_and_normalized_traversal(self) -> None:
        manifest = {
            "name": "path-plugin",
            "version": "1.0.0",
            "description": "Unsafe paths.",
        }
        for raw_path in (
            "/tmp/hooks.json",
            r"C:\\temp\\hooks.json",
            "./hooks/../outside.json",
            "./hooks/nested/../../outside.json",
        ):
            with self.subTest(raw_path=raw_path):
                manifest["hooks"] = raw_path
                self.write_manifest(manifest)
                self.assert_invalid("plugin root" if not raw_path.startswith("./") else "archive")

    def test_symlink_and_archive_escapes_fail_closed(self) -> None:
        manifest = {
            "name": "escape-plugin",
            "version": "1.0.0",
            "description": "Archive escapes.",
        }
        outside = Path(self.tempdir.name) / "outside.json"
        outside.write_text(json.dumps(HOOKS_FILE), encoding="utf-8")
        (self.root / "hooks").mkdir(exist_ok=True)
        try:
            (self.root / "hooks" / "linked.json").symlink_to(outside)
        except OSError as error:
            self.skipTest(f"symlinks unavailable: {error}")
        manifest["hooks"] = "./hooks/linked.json"
        self.write_manifest(manifest)
        self.assert_invalid("archive")

        outside_skills = Path(self.tempdir.name) / "outside-skills"
        outside_skills.mkdir()
        (self.root / "archive-member").symlink_to(outside_skills, target_is_directory=True)
        manifest.pop("hooks")
        manifest["skills"] = "./archive-member/"
        self.write_manifest(manifest)
        self.assert_invalid("archive")

    def test_declared_skill_destination_must_exist_and_stay_inside_archive(self) -> None:
        manifest = {
            "name": "skills-plugin",
            "version": "1.0.0",
            "description": "Declared skills.",
            "skills": "./custom/skills/",
        }
        self.write_manifest(manifest)
        self.assert_invalid("missing skill destination")
        self.write_skill("custom-skill", "custom/skills")
        self.assert_valid()

    def test_optional_rich_metadata_is_still_validated_when_present(self) -> None:
        rich = {
            "name": "rich-plugin",
            "version": "1.0.0",
            "description": "Rich metadata.",
            "author": {"name": "OpenAI", "url": "https://openai.com"},
            "interface": {
                "displayName": "Rich Plugin",
                "shortDescription": "Rich plugin.",
                "longDescription": "Rich plugin metadata.",
                "developerName": "OpenAI",
                "category": "Productivity",
                "capabilities": [],
                "defaultPrompt": "Use Rich Plugin.",
            },
        }
        self.write_manifest(rich)
        self.assert_valid()
        rich["author"] = "invalid"
        self.write_manifest(rich)
        self.assert_invalid("`author` must be an object")
        rich["author"] = None
        self.write_manifest(rich)
        self.assert_invalid("`author` must be an object")
        rich["author"] = {"name": "OpenAI"}
        rich["interface"] = {"displayName": "Incomplete"}
        self.write_manifest(rich)
        self.assert_invalid("interface.shortDescription")

    def test_existing_scaffold_manifests_remain_valid(self) -> None:
        with mock.patch.object(Path, "home", return_value=self.root):
            scaffold = load_module(
                "plugin_creator_scaffold", SCRIPT_DIR / "create_basic_plugin.py"
            )
        for with_mcp in (False, True):
            for with_apps in (False, True):
                with self.subTest(with_mcp=with_mcp, with_apps=with_apps):
                    payload = scaffold.build_plugin_json(
                        "scaffold-plugin", with_mcp=with_mcp, with_apps=with_apps
                    )
                    self.write_manifest(payload)
                    (self.root / "skills").mkdir(exist_ok=True)
                    if with_mcp:
                        (self.root / ".mcp.json").write_text(
                            '{"mcpServers": {}}', encoding="utf-8"
                        )
                    if with_apps:
                        (self.root / ".app.json").write_text(
                            '{"apps": {}}', encoding="utf-8"
                        )
                    self.assert_valid()

    def test_validation_reads_only_the_synthetic_plugin(self) -> None:
        self.write_manifest(
            {
                "name": "guard-plugin",
                "version": "1.0.0",
                "description": "State access guard.",
            }
        )
        original_read_text = Path.read_text
        accessed = []

        def guarded_read_text(path, *args, **kwargs):
            resolved = path.resolve()
            self.assertTrue(resolved.is_relative_to(self.root.resolve()), resolved)
            accessed.append(resolved)
            return original_read_text(path, *args, **kwargs)

        with (
            mock.patch.object(Path, "home", side_effect=AssertionError("home access")),
            mock.patch.object(socket, "create_connection", side_effect=AssertionError("network")),
            mock.patch.object(Path, "read_text", guarded_read_text),
        ):
            self.assert_valid()
        self.assertEqual(accessed, [self.root / ".codex-plugin" / "plugin.json"])


if __name__ == "__main__":
    unittest.main()
