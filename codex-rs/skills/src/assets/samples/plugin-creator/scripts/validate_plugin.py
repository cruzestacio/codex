#!/usr/bin/env python3
"""Validate a generated plugin against the plugin ingestion contract."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlparse

import yaml


TODO_MARKER = "[TODO:"
SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\."
    r"(0|[1-9]\d*)\."
    r"(0|[1-9]\d*)"
    r"(?:-(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\."
    r"(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)
HEX_COLOR_RE = re.compile(r"^#[0-9A-F]{6}$", re.IGNORECASE)
WINDOWS_ABSOLUTE_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")
HOOK_EVENT_NAMES = {
    "PreToolUse",
    "PermissionRequest",
    "PostToolUse",
    "PreCompact",
    "PostCompact",
    "SessionStart",
    "SessionEnd",
    "UserPromptSubmit",
    "SubagentStart",
    "SubagentStop",
    "Stop",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Validate a local Codex plugin.")
    parser.add_argument("plugin_path", help="Path to the plugin root directory")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    plugin_root = Path(args.plugin_path).expanduser().resolve()
    errors = validate_plugin(plugin_root)
    if errors:
        print("Plugin validation failed:")
        for error in errors:
            print(f"- {error}")
        raise SystemExit(1)
    print(f"Plugin validation passed: {plugin_root}")


def validate_plugin(plugin_root: Path) -> list[str]:
    errors: list[str] = []
    manifest_path = plugin_root / ".codex-plugin" / "plugin.json"
    manifest = load_json_object(manifest_path, errors)
    if manifest is None:
        return errors

    reject_todo_markers(manifest, "$", errors)
    validate_manifest_shape(plugin_root, manifest, errors)
    return errors


def load_json_object(path: Path, errors: list[str]) -> dict[str, Any] | None:
    if not path.is_file():
        errors.append("missing `.codex-plugin/plugin.json`")
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        errors.append("unable to read `.codex-plugin/plugin.json`")
        return None
    except json.JSONDecodeError:
        errors.append("`.codex-plugin/plugin.json` must be valid JSON")
        return None
    if not isinstance(payload, dict):
        errors.append("`.codex-plugin/plugin.json` must contain a JSON object")
        return None
    return payload


def reject_todo_markers(value: Any, path: str, errors: list[str]) -> None:
    if isinstance(value, str):
        if TODO_MARKER in value:
            errors.append(f"{path} still contains a `[TODO: ...]` placeholder")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            reject_todo_markers(item, f"{path}[{index}]", errors)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            reject_todo_markers(item, f"{path}.{key}", errors)


def validate_manifest_shape(
    plugin_root: Path,
    manifest: dict[str, Any],
    errors: list[str],
) -> None:
    allowed_keys = {
        "id",
        "name",
        "version",
        "description",
        "skills",
        "hooks",
        "apps",
        "mcpServers",
        "interface",
        "author",
        "homepage",
        "repository",
        "license",
        "keywords",
    }
    for key in sorted(set(manifest) - allowed_keys):
        errors.append(f"plugin.json field `{key}` is not accepted by plugin validation")

    validate_optional_non_empty_string(manifest, "id", errors)
    require_non_empty_string(manifest, "name", errors)
    version = require_non_empty_string(manifest, "version", errors)
    if version is not None and SEMVER_RE.fullmatch(version) is None:
        errors.append("plugin.json field `version` must be strict semver")
    require_non_empty_string(manifest, "description", errors)

    author = validate_optional_object(manifest, "author", errors)
    if author is not None:
        reject_unknown_fields(author, {"name", "email", "url"}, "author", errors)
        require_non_empty_string(author, "name", errors, prefix="author")
        validate_optional_non_empty_string(author, "email", errors, prefix="author")
        validate_optional_https_url(author, "url", errors, prefix="author")

    validate_manifest_skills(plugin_root, manifest, errors)
    validate_manifest_hooks(plugin_root, manifest, errors)
    validate_optional_contract_path(manifest, "apps", ".app.json", errors)
    validate_manifest_mcp_servers(plugin_root, manifest, errors)

    if manifest.get("apps") is not None:
        validate_app_manifest(
            plugin_root / ".app.json",
            errors,
        )
    interface = validate_optional_object(manifest, "interface", errors)
    if interface is None:
        return
    reject_unknown_fields(
        interface,
        {
            "displayName",
            "shortDescription",
            "longDescription",
            "developerName",
            "category",
            "capabilities",
            "websiteURL",
            "privacyPolicyURL",
            "termsOfServiceURL",
            "brandColor",
            "composerIcon",
            "logo",
            "logoDark",
            "screenshots",
            "defaultPrompt",
            "default_prompt",
        },
        "interface",
        errors,
    )
    for field in (
        "displayName",
        "shortDescription",
        "longDescription",
        "developerName",
        "category",
    ):
        require_non_empty_string(interface, field, errors, prefix="interface")
    if "defaultPrompt" not in interface and "default_prompt" not in interface:
        errors.append(
            "plugin.json field `interface.defaultPrompt` or `interface.default_prompt` is required"
        )
    capabilities = interface.get("capabilities")
    if not isinstance(capabilities, list) or not all(
        isinstance(value, str) and value.strip() for value in capabilities
    ):
        errors.append("plugin.json field `interface.capabilities` must be an array of strings")
    for field in ("websiteURL", "privacyPolicyURL", "termsOfServiceURL"):
        validate_optional_https_url(interface, field, errors, prefix="interface")
    brand_color = interface.get("brandColor")
    if brand_color is not None and (
        not isinstance(brand_color, str) or HEX_COLOR_RE.fullmatch(brand_color) is None
    ):
        errors.append("plugin.json field `interface.brandColor` must use `#RRGGBB`")
    for field in ("composerIcon", "logo", "logoDark"):
        validate_optional_asset_path(plugin_root, plugin_root, interface, field, errors)
    screenshots = interface.get("screenshots", [])
    if not isinstance(screenshots, list):
        errors.append("plugin.json field `interface.screenshots` must be an array")
    else:
        for index, raw_path in enumerate(screenshots):
            validate_asset_path(
                plugin_root,
                plugin_root,
                raw_path,
                f"interface.screenshots[{index}]",
                errors,
            )


def validate_optional_object(
    payload: dict[str, Any],
    key: str,
    errors: list[str],
) -> dict[str, Any] | None:
    if key not in payload:
        return None
    value = payload[key]
    if not isinstance(value, dict):
        errors.append(f"plugin.json field `{key}` must be an object")
        return None
    return value


def require_non_empty_string(
    payload: dict[str, Any],
    key: str,
    errors: list[str],
    *,
    prefix: str | None = None,
) -> str | None:
    value = payload.get(key)
    field = f"{prefix}.{key}" if prefix is not None else key
    if not isinstance(value, str) or not value.strip():
        errors.append(f"plugin.json field `{field}` must be a non-empty string")
        return None
    return value


def validate_optional_non_empty_string(
    payload: dict[str, Any],
    key: str,
    errors: list[str],
    *,
    prefix: str | None = None,
) -> None:
    value = payload.get(key)
    if value is None:
        return
    field = f"{prefix}.{key}" if prefix is not None else key
    if not isinstance(value, str) or not value.strip():
        errors.append(f"plugin.json field `{field}` must be a non-empty string")


def reject_unknown_fields(
    payload: dict[str, Any],
    allowed_keys: set[str],
    prefix: str,
    errors: list[str],
) -> None:
    for key in sorted(set(payload) - allowed_keys):
        errors.append(f"plugin.json field `{prefix}.{key}` is not accepted by plugin validation")


def validate_optional_https_url(
    payload: dict[str, Any],
    key: str,
    errors: list[str],
    *,
    prefix: str,
) -> None:
    value = payload.get(key)
    if value is None:
        return
    parsed = urlparse(value) if isinstance(value, str) else None
    if parsed is None or parsed.scheme != "https" or not parsed.netloc:
        errors.append(f"plugin.json field `{prefix}.{key}` must be an absolute `https://` URL")


def validate_optional_contract_path(
    payload: dict[str, Any],
    key: str,
    expected: str,
    errors: list[str],
) -> None:
    value = payload.get(key)
    if value is None:
        return
    normalized = normalize_contract_path(value) if isinstance(value, str) else None
    if normalized != expected:
        errors.append(f"plugin.json field `{key}` must resolve to `{expected}`")


def validate_manifest_mcp_servers(
    plugin_root: Path,
    manifest: dict[str, Any],
    errors: list[str],
) -> None:
    value = manifest.get("mcpServers")
    if value is None:
        return
    if isinstance(value, str):
        validate_optional_contract_path(manifest, "mcpServers", ".mcp.json", errors)
        validate_mcp_manifest(
            plugin_root / ".mcp.json",
            errors,
        )
        return
    if isinstance(value, dict):
        validate_mcp_server_entries(
            value,
            "plugin.json field `mcpServers`",
            "plugin.json field `mcpServers`",
            errors,
        )
        return
    errors.append("plugin.json field `mcpServers` must be a string path or object")


def normalize_contract_path(raw_path: str) -> str | None:
    path = Path(raw_path)
    if path.is_absolute():
        return None
    normalized = path.as_posix().rstrip("/")
    return normalized or None


def resolve_archive_member(
    base_dir: Path,
    archive_root: Path,
    raw_path: Any,
    label: str,
    errors: list[str],
    *,
    expected: str,
) -> Path | None:
    if not isinstance(raw_path, str) or not raw_path.strip():
        errors.append(f"{label} must be a non-empty `./`-prefixed path")
        return None
    if not raw_path.startswith("./"):
        errors.append(f"{label} must start with `./` relative to the plugin root")
        return None

    portable_path = raw_path.replace("\\", "/")
    relative_path = portable_path[2:]
    if (
        not relative_path
        or relative_path.startswith("/")
        or WINDOWS_ABSOLUTE_PATH_RE.match(relative_path)
    ):
        errors.append(f"{label} must stay inside the plugin archive")
        return None

    components = relative_path.split("/")
    if any(component == ".." for component in components):
        errors.append(f"{label} must stay inside the plugin archive")
        return None
    if any(not component for component in components[:-1]):
        errors.append(f"{label} must be a normalized relative path")
        return None
    if expected == "file" and not components[-1]:
        errors.append(f"{label} must point to a regular file")
        return None

    normalized_path = PurePosixPath(relative_path).as_posix()
    archive_root_resolved = archive_root.resolve()
    resolved_path = (base_dir / normalized_path).resolve()
    if not resolved_path.is_relative_to(archive_root_resolved):
        errors.append(f"{label} must stay inside the plugin archive")
        return None
    if expected == "file" and not resolved_path.is_file():
        errors.append(f"{label} must point to an existing regular file")
        return None
    if expected == "directory" and not resolved_path.is_dir():
        errors.append(f"{label} must point to an existing directory")
        return None
    return resolved_path


def validate_app_manifest(path: Path, errors: list[str]) -> None:
    payload = load_companion_json_object(path, "`.app.json`", errors)
    if payload is None:
        return
    reject_companion_unknown_fields(payload, {"apps"}, "`.app.json`", errors)
    apps = payload.get("apps")
    if not isinstance(apps, dict):
        errors.append("`.app.json` field `apps` must be an object")
        return
    for key, value in apps.items():
        if not isinstance(value, dict):
            errors.append(f"`.app.json` app `{key}` must be an object")
            continue
        reject_companion_unknown_fields(
            value, {"id", "category"}, f"`.app.json` app `{key}`", errors
        )
        app_id = value.get("id")
        if not isinstance(app_id, str) or not app_id.strip():
            errors.append(f"`.app.json` app `{key}` field `id` must be a non-empty string")
        category = value.get("category")
        if category is not None and (not isinstance(category, str) or not category.strip()):
            errors.append(
                f"`.app.json` app `{key}` field `category` must be a non-empty string"
            )


def validate_mcp_manifest(path: Path, errors: list[str]) -> None:
    payload = load_companion_json_object(path, "`.mcp.json`", errors)
    if payload is None:
        return
    reject_companion_unknown_fields(payload, {"mcpServers"}, "`.mcp.json`", errors)
    servers = payload.get("mcpServers")
    validate_mcp_server_entries(
        servers,
        "`.mcp.json`",
        "`.mcp.json` field `mcpServers`",
        errors,
    )


def validate_mcp_server_entries(
    servers: Any,
    source_label: str,
    field_label: str,
    errors: list[str],
) -> None:
    if not isinstance(servers, dict):
        errors.append(f"{field_label} must be an object")
        return
    for key, value in servers.items():
        if not isinstance(key, str) or not key.strip():
            errors.append(f"{source_label} server names must be non-empty strings")
        if not isinstance(value, dict):
            errors.append(f"{source_label} server `{key}` must be an object")


def load_companion_json_object(
    path: Path,
    label: str,
    errors: list[str],
) -> dict[str, Any] | None:
    if not path.is_file():
        errors.append(f"{label} is required when its plugin.json field is present")
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        errors.append(f"{label} must contain valid JSON")
        return None
    if not isinstance(payload, dict):
        errors.append(f"{label} must contain a JSON object")
        return None
    return payload


def reject_companion_unknown_fields(
    payload: dict[str, Any],
    allowed_keys: set[str],
    prefix: str,
    errors: list[str],
) -> None:
    for key in sorted(set(payload) - allowed_keys):
        errors.append(f"{prefix} field `{key}` is not accepted by plugin validation")


def validate_manifest_hooks(
    plugin_root: Path,
    manifest: dict[str, Any],
    errors: list[str],
) -> None:
    if "hooks" not in manifest:
        default_path = plugin_root / "hooks" / "hooks.json"
        if not default_path.exists() and not default_path.is_symlink():
            return
        resolved_path = resolve_archive_member(
            plugin_root,
            plugin_root,
            "./hooks/hooks.json",
            "default `hooks/hooks.json`",
            errors,
            expected="file",
        )
        if resolved_path is not None:
            validate_hook_companion(resolved_path, "default `hooks/hooks.json`", errors)
        return

    hooks = manifest["hooks"]
    if isinstance(hooks, str):
        validate_hook_path(plugin_root, hooks, "plugin.json field `hooks`", errors)
        return
    if isinstance(hooks, dict):
        validate_hook_file(hooks, "plugin.json field `hooks`", errors)
        return
    if not isinstance(hooks, list) or not hooks:
        errors.append(
            "plugin.json field `hooks` must be a path, array of paths, inline object, "
            "or array of inline objects"
        )
        return
    if all(isinstance(item, str) for item in hooks):
        for index, raw_path in enumerate(hooks):
            validate_hook_path(
                plugin_root,
                raw_path,
                f"plugin.json field `hooks[{index}]`",
                errors,
            )
        return
    if all(isinstance(item, dict) for item in hooks):
        for index, hook_file in enumerate(hooks):
            validate_hook_file(
                hook_file,
                f"plugin.json field `hooks[{index}]`",
                errors,
            )
        return
    errors.append(
        "plugin.json field `hooks` arrays must contain only paths or only inline objects"
    )


def validate_hook_path(
    plugin_root: Path,
    raw_path: Any,
    label: str,
    errors: list[str],
) -> None:
    resolved_path = resolve_archive_member(
        plugin_root,
        plugin_root,
        raw_path,
        label,
        errors,
        expected="file",
    )
    if resolved_path is not None:
        validate_hook_companion(resolved_path, label, errors)


def validate_hook_companion(path: Path, label: str, errors: list[str]) -> None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        errors.append(f"{label} must contain valid JSON")
        return
    if not isinstance(payload, dict):
        errors.append(f"{label} must contain a JSON object")
        return
    validate_hook_file(payload, label, errors)


def validate_hook_file(
    payload: dict[str, Any],
    label: str,
    errors: list[str],
) -> None:
    reject_hook_unknown_fields(payload, {"description", "hooks"}, label, errors)
    description = payload.get("description")
    if description is not None and not isinstance(description, str):
        errors.append(f"{label} field `description` must be a string")
    events = payload.get("hooks", {})
    if not isinstance(events, dict):
        errors.append(f"{label} field `hooks` must be an object")
        return
    for event, matcher_groups in events.items():
        event_label = f"{label} field `hooks.{event}`"
        if event not in HOOK_EVENT_NAMES:
            errors.append(f"{event_label} is not a supported hook event")
            continue
        if not isinstance(matcher_groups, list):
            errors.append(f"{event_label} must be an array")
            continue
        for group_index, matcher_group in enumerate(matcher_groups):
            validate_hook_matcher_group(
                matcher_group,
                f"{event_label}[{group_index}]",
                errors,
            )


def validate_hook_matcher_group(value: Any, label: str, errors: list[str]) -> None:
    if not isinstance(value, dict):
        errors.append(f"{label} must be an object")
        return
    reject_hook_unknown_fields(value, {"matcher", "hooks"}, label, errors)
    matcher = value.get("matcher")
    if matcher is not None:
        if not isinstance(matcher, str):
            errors.append(f"{label} field `matcher` must be a string")
        elif matcher not in {"", "*"}:
            try:
                re.compile(matcher)
            except re.error:
                errors.append(f"{label} field `matcher` must be a valid regex")
    handlers = value.get("hooks", [])
    if not isinstance(handlers, list):
        errors.append(f"{label} field `hooks` must be an array")
        return
    for handler_index, handler in enumerate(handlers):
        validate_hook_handler(handler, f"{label} field `hooks[{handler_index}]`", errors)


def validate_hook_handler(value: Any, label: str, errors: list[str]) -> None:
    if not isinstance(value, dict):
        errors.append(f"{label} must be an object")
        return
    handler_type = value.get("type")
    if handler_type not in {"command", "prompt", "agent"}:
        errors.append(f"{label} field `type` must be `command`, `prompt`, or `agent`")
        return
    if handler_type != "command":
        reject_hook_unknown_fields(value, {"type"}, label, errors)
        return

    allowed_fields = {
        "type",
        "command",
        "commandWindows",
        "command_windows",
        "timeout",
        "async",
        "statusMessage",
        "additionalContextLimit",
    }
    reject_hook_unknown_fields(value, allowed_fields, label, errors)
    command = value.get("command")
    if not isinstance(command, str) or not command.strip():
        errors.append(f"{label} field `command` must be a non-empty string")
    if "commandWindows" in value and "command_windows" in value:
        errors.append(f"{label} must not define both command Windows aliases")
    for field in ("commandWindows", "command_windows", "statusMessage"):
        field_value = value.get(field)
        if field_value is not None and (
            not isinstance(field_value, str) or not field_value.strip()
        ):
            errors.append(f"{label} field `{field}` must be a non-empty string")
    for field in ("timeout", "additionalContextLimit"):
        field_value = value.get(field)
        if field_value is not None and (
            isinstance(field_value, bool)
            or not isinstance(field_value, int)
            or field_value < 0
        ):
            errors.append(f"{label} field `{field}` must be a non-negative integer")
    async_value = value.get("async")
    if async_value is not None and not isinstance(async_value, bool):
        errors.append(f"{label} field `async` must be a boolean")


def reject_hook_unknown_fields(
    payload: dict[str, Any],
    allowed_fields: set[str],
    label: str,
    errors: list[str],
) -> None:
    for key in sorted(set(payload) - allowed_fields):
        errors.append(f"{label} field `{key}` is not accepted by hook validation")


def validate_manifest_skills(
    plugin_root: Path,
    manifest: dict[str, Any],
    errors: list[str],
) -> None:
    if "skills" in manifest:
        skills_root = resolve_archive_member(
            plugin_root,
            plugin_root,
            manifest["skills"],
            "plugin.json field `skills`",
            errors,
            expected="directory",
        )
        if skills_root is None:
            return
    else:
        default_path = plugin_root / "skills"
        if not default_path.exists() and not default_path.is_symlink():
            return
        skills_root = resolve_archive_member(
            plugin_root,
            plugin_root,
            "./skills/",
            "default `skills/`",
            errors,
            expected="directory",
        )
        if skills_root is None:
            return

    if (skills_root / "SKILL.md").is_file():
        validate_skill_manifest(plugin_root, skills_root, errors)
        return
    for skill_root in sorted(skills_root.iterdir(), key=lambda path: path.name):
        if skill_root.name.startswith("."):
            continue
        resolved_skill_root = skill_root.resolve()
        if not resolved_skill_root.is_relative_to(plugin_root.resolve()):
            errors.append(f"skill `{skill_root.name}` must stay inside the plugin archive")
            continue
        if not resolved_skill_root.is_dir():
            continue
        validate_skill_manifest(plugin_root, resolved_skill_root, errors)


def validate_skill_manifest(
    plugin_root: Path,
    skill_root: Path,
    errors: list[str],
) -> None:
    skill_md_path = skill_root / "SKILL.md"
    if not skill_md_path.is_file():
        errors.append(f"skill `{skill_root.name}` is missing `SKILL.md`")
        return
    try:
        contents = skill_md_path.read_text(encoding="utf-8")
    except OSError:
        errors.append(f"unable to read skill `{skill_root.name}`")
        return
    if not contents.startswith("---\n"):
        errors.append(f"skill `{skill_root.name}` must start with YAML frontmatter")
        return
    frontmatter_end = contents.find("\n---", 4)
    if frontmatter_end == -1:
        errors.append(f"skill `{skill_root.name}` frontmatter is not closed")
        return
    try:
        frontmatter = yaml.safe_load(contents[4:frontmatter_end])
    except yaml.YAMLError:
        errors.append(f"skill `{skill_root.name}` frontmatter must be valid YAML")
        return
    if not isinstance(frontmatter, dict):
        errors.append(f"skill `{skill_root.name}` frontmatter must be an object")
        return
    skill_name = frontmatter.get("name")
    if not isinstance(skill_name, str) or not skill_name.strip():
        errors.append(f"skill `{skill_root.name}` frontmatter field `name` must be non-empty")
    description = frontmatter.get("description")
    if not isinstance(description, str) or not description.strip():
        errors.append(
            f"skill `{skill_root.name}` frontmatter field `description` must be non-empty"
        )
    disable_model_invocation = frontmatter.get("disable-model-invocation")
    if disable_model_invocation is None:
        disable_model_invocation = frontmatter.get("disable_model_invocation")
    if disable_model_invocation not in (None, False):
        errors.append(
            f"skill `{skill_root.name}` frontmatter field `disable-model-invocation` must be false"
        )
    agent_yaml_path = skill_root / "agents" / "openai.yaml"
    if agent_yaml_path.is_file():
        validate_skill_agent_manifest(
            plugin_root=plugin_root,
            skill_root=skill_root,
            agent_yaml_path=agent_yaml_path,
            errors=errors,
        )


def validate_skill_agent_manifest(
    *,
    plugin_root: Path,
    skill_root: Path,
    agent_yaml_path: Path,
    errors: list[str],
) -> None:
    try:
        payload = yaml.safe_load(agent_yaml_path.read_text(encoding="utf-8"))
    except OSError:
        errors.append(f"unable to read skill `{skill_root.name}` agent YAML")
        return
    except yaml.YAMLError:
        errors.append(f"skill `{skill_root.name}` agent YAML must be valid YAML")
        return
    if not isinstance(payload, dict):
        errors.append(f"skill `{skill_root.name}` agent YAML must be an object")
        return

    reject_skill_agent_unknown_fields(
        payload,
        {"interface", "policy", "dependencies"},
        skill_root,
        errors,
    )
    interface = payload.get("interface")
    if not isinstance(interface, dict):
        errors.append(f"skill `{skill_root.name}` agent field `interface` must be an object")
        return
    reject_skill_agent_unknown_fields(
        interface,
        {
            "display_name",
            "short_description",
            "icon_small",
            "icon_large",
            "brand_color",
            "default_prompt",
        },
        skill_root,
        errors,
        prefix="interface",
    )
    for field in ("display_name", "short_description"):
        value = interface.get(field)
        if not isinstance(value, str) or not value.strip():
            errors.append(
                f"skill `{skill_root.name}` agent field `interface.{field}` must be non-empty"
            )
    for field in ("icon_small", "icon_large"):
        validate_optional_asset_path(
            skill_root,
            plugin_root,
            interface,
            field,
            errors,
            prefix=f"skill `{skill_root.name}` agent field `interface",
        )
    brand_color = interface.get("brand_color")
    if brand_color is not None and (
        not isinstance(brand_color, str) or HEX_COLOR_RE.fullmatch(brand_color) is None
    ):
        errors.append(
            f"skill `{skill_root.name}` agent field `interface.brand_color` must use `#RRGGBB`"
        )
    default_prompt = interface.get("default_prompt")
    if default_prompt is not None and (
        not isinstance(default_prompt, str) or not default_prompt.strip()
    ):
        errors.append(
            f"skill `{skill_root.name}` agent field `interface.default_prompt` must be non-empty"
        )

    policy = payload.get("policy")
    if policy is not None:
        if not isinstance(policy, dict):
            errors.append(f"skill `{skill_root.name}` agent field `policy` must be an object")
        else:
            reject_skill_agent_unknown_fields(
                policy,
                {"allow_implicit_invocation"},
                skill_root,
                errors,
                prefix="policy",
            )
            allow_implicit_invocation = policy.get("allow_implicit_invocation")
            if allow_implicit_invocation is not None and not isinstance(
                allow_implicit_invocation,
                bool,
            ):
                errors.append(
                    f"skill `{skill_root.name}` agent field "
                    "`policy.allow_implicit_invocation` must be a boolean"
                )

    dependencies = payload.get("dependencies")
    if dependencies is not None:
        if not isinstance(dependencies, dict):
            errors.append(
                f"skill `{skill_root.name}` agent field `dependencies` must be an object"
            )
        else:
            reject_skill_agent_unknown_fields(
                dependencies,
                {"tools"},
                skill_root,
                errors,
                prefix="dependencies",
            )


def reject_skill_agent_unknown_fields(
    payload: dict[str, Any],
    allowed_keys: set[str],
    skill_root: Path,
    errors: list[str],
    *,
    prefix: str | None = None,
) -> None:
    for key in sorted(set(payload) - allowed_keys):
        field = f"{prefix}.{key}" if prefix is not None else key
        errors.append(
            f"skill `{skill_root.name}` agent field `{field}` is not accepted by plugin validation"
        )


def validate_optional_asset_path(
    base_dir: Path,
    allowed_root: Path,
    payload: dict[str, Any],
    key: str,
    errors: list[str],
    *,
    prefix: str = "interface",
) -> None:
    raw_path = payload.get(key)
    if raw_path is None:
        return
    validate_asset_path(base_dir, allowed_root, raw_path, f"{prefix}.{key}", errors)


def validate_asset_path(
    base_dir: Path,
    allowed_root: Path,
    raw_path: Any,
    field: str,
    errors: list[str],
) -> None:
    label = field if field.startswith("skill `") else f"plugin.json field `{field}`"
    resolve_archive_member(
        base_dir,
        allowed_root,
        raw_path,
        label,
        errors,
        expected="file",
    )


if __name__ == "__main__":
    main()
