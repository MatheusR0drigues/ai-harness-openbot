"""Declarative MCP catalog loader, validator, trifecta audit, and passive config auditor."""

from __future__ import annotations

import json
import os
import re
import tomllib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import cast
from urllib.parse import urlparse

import check_secrets
import config

CATALOG_REL = Path("harness") / "mcp-catalog.toml"
PACKS_REL = Path("harness") / "packs"

KEBAB_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
NPX_YES_RE = re.compile(r"(?i)\bnpx\s+(?:-y|--yes)\b")
UVX_CMD_RE = re.compile(r"(?i)(?:^|[/\\\s])uvx(?:\s|$)")
UVX_PIN_RE = re.compile(r"(?:==|@[0-9A-Za-z._-]+)")

PROVENANCES = frozenset({"first-party", "third-party"})
MATURITIES = frozenset({"GA", "Beta", "Preview", "Pre-1.0"})
TRANSPORTS = frozenset({"streamable-http", "stdio"})
PINNING_MODES = frozenset({"exact-version", "oci-digest", "remote-tofu-sha256"})
STDIO_PINNING_MODES = frozenset({"exact-version", "oci-digest"})
SCOPES = frozenset({"user", "project"})
LOADING_POLICIES = frozenset({"deferred", "eager-subset"})
MAX_EAGER_TOOLS = 2

PLAYWRIGHT_BLOCKED_TOOLS = frozenset(
    {"browser_run_code", "browser_run_code_unsafe", "browser_evaluate"}
)
BOOLEAN_TRUE_RO_HEADERS = frozenset({"X-MCP-Readonly", "X-MCP-Lockdown"})
ALLOWED_TOP_KEYS = frozenset({"schema_version", "servers"})
REQUIRED_SERVER_KEYS = (
    "id",
    "display_name",
    "maintainer",
    "provenance",
    "maturity",
    "verified_at",
    "official_docs_url",
    "protocol_revision",
    "transport",
    "version_pinning_mode",
    "read_only_enforced",
    "read_only_mechanism",
    "auth_model",
    "required_scopes",
    "required_env_vars",
    "recommended_scope",
    "context_loading_policy",
    "eager_tools",
    "domains",
    "trifecta",
    "snippets",
)
TRIFECTA_KEYS = ("reads_private_data", "ingests_untrusted_content", "external_egress_or_write")
SNIPPET_CLIENTS = ("antigravity", "claude_code", "claude_desktop")


class McpCatalogError(ValueError):
    """Raised when harness/mcp-catalog.toml is missing, malformed, or fails validation."""


@dataclass(frozen=True, slots=True)
class TrifectaFlags:
    reads_private_data: bool
    ingests_untrusted_content: bool
    external_egress_or_write: bool

    def to_dict(self) -> dict[str, bool]:
        return {
            "reads_private_data": self.reads_private_data,
            "ingests_untrusted_content": self.ingests_untrusted_content,
            "external_egress_or_write": self.external_egress_or_write,
        }


@dataclass(frozen=True, slots=True)
class McpServerEntry:
    id: str
    display_name: str
    maintainer: str
    provenance: str
    maturity: str
    verified_at: str
    official_docs_url: str
    protocol_revision: str
    transport: str
    endpoint: str
    pinned_artifact: str
    version_pinning_mode: str
    read_only_enforced: bool
    read_only_mechanism: str
    required_ro_markers: tuple[str, ...]
    auth_model: str
    required_scopes: tuple[str, ...]
    required_env_vars: tuple[str, ...]
    recommended_scope: str
    context_loading_policy: str
    eager_tools: tuple[str, ...]
    domains: tuple[str, ...]
    privacy_notice: str
    trifecta: TrifectaFlags
    snippets: dict[str, dict[str, object]]

    def to_recommendation_dict(self, *, source: str) -> dict[str, object]:
        return {
            "id": self.id,
            "display_name": self.display_name,
            "source": source,
            "provenance": self.provenance,
            "maturity": self.maturity,
            "transport": self.transport,
            "recommended_scope": self.recommended_scope,
            "read_only_enforced": self.read_only_enforced,
            "required_env_vars": list(self.required_env_vars),
            "privacy_notice": self.privacy_notice,
            "trifecta": self.trifecta.to_dict(),
            "snippets": self.snippets,
        }


@dataclass(frozen=True, slots=True)
class McpCatalog:
    schema_version: int
    servers: tuple[McpServerEntry, ...]

    def by_id(self) -> dict[str, McpServerEntry]:
        return {entry.id: entry for entry in self.servers}


@dataclass(frozen=True, slots=True)
class TrifectaAudit:
    reads_private_data: bool
    ingests_untrusted_content: bool
    external_egress_or_write: bool
    lethal_trifecta: bool
    contributors: dict[str, tuple[str, ...]]

    def to_dict(self) -> dict[str, object]:
        return {
            "reads_private_data": self.reads_private_data,
            "ingests_untrusted_content": self.ingests_untrusted_content,
            "external_egress_or_write": self.external_egress_or_write,
            "lethal_trifecta": self.lethal_trifecta,
            "contributors": {k: list(v) for k, v in self.contributors.items()},
        }


@dataclass(frozen=True, slots=True)
class McpAuditFinding:
    category: str
    ok: bool
    path: str
    server_id: str
    message: str
    fix: str = ""


def _is_non_empty_str(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_https_url(value: object) -> bool:
    if not isinstance(value, str) or not value.startswith("https://"):
        return False
    parsed = urlparse(value)
    return parsed.scheme == "https" and bool(parsed.netloc)


def _is_valid_date(value: object) -> bool:
    if not isinstance(value, str) or DATE_RE.fullmatch(value) is None:
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _str_tuple(value: object, field: str, where: str, errors: list[str]) -> tuple[str, ...]:
    if not isinstance(value, list):
        errors.append(f"{where}: `{field}` must be a list of strings")
        return ()
    items = cast(list[object], value)
    if not all(isinstance(item, str) for item in items):
        errors.append(f"{where}: `{field}` must contain only strings")
        return ()
    return tuple(cast(list[str], items))


def _iter_strings(obj: object) -> Iterator[str]:
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, list):
        for item in cast(list[object], obj):
            yield from _iter_strings(item)
    elif isinstance(obj, dict):
        for key, val in cast(dict[object, object], obj).items():
            if isinstance(key, str):
                yield key
            yield from _iter_strings(val)


def _has_pinned_uvx(args: Sequence[str]) -> bool:
    for index, token in enumerate(args):
        if token in ("--from", "-p", "--python"):
            continue
        if token.startswith("-"):
            continue
        if index > 0 and args[index - 1] in ("-p", "--python"):
            continue
        return UVX_PIN_RE.search(token) is not None and not token.lower().endswith("@latest")
    return False


def _check_command_args(config_dict: Mapping[str, object], where: str, errors: list[str]) -> None:
    command = config_dict.get("command")
    args_obj = config_dict.get("args")
    args: list[str] = []
    if isinstance(args_obj, list):
        args = [str(item) for item in cast(list[object], args_obj)]
    if isinstance(command, str):
        cmd_name = Path(command.strip()).name.lower()
        if cmd_name == "npx" and any(arg in ("-y", "--yes") for arg in args):
            errors.append(f"{where}: `npx -y` / `--yes` is forbidden; pin exact artifact")
        if cmd_name == "uvx" and not _has_pinned_uvx(args):
            errors.append(f"{where}: `uvx` requires an exact version pin (`==` or `@<version>`)")
        if cmd_name in ("cmd", "cmd.exe", "powershell", "pwsh", "bash", "sh"):
            joined = " ".join(args)
            if NPX_YES_RE.search(joined) is not None:
                errors.append(f"{where}: `npx -y` / `--yes` is forbidden; pin exact artifact")
            if UVX_CMD_RE.search(joined) is not None and UVX_PIN_RE.search(joined) is None:
                errors.append(
                    f"{where}: `uvx` requires an exact version pin (`==` or `@<version>`)"
                )


def _iter_kv_pairs(obj: object) -> Iterator[tuple[str, str]]:
    if isinstance(obj, dict):
        for key, val in cast(dict[object, object], obj).items():
            if isinstance(key, str) and isinstance(val, str):
                yield key, val
            elif isinstance(val, (dict, list)):
                yield from _iter_kv_pairs(cast(object, val))
    elif isinstance(obj, list):
        for item in cast(list[object], obj):
            if isinstance(item, (dict, list)):
                yield from _iter_kv_pairs(cast(object, item))


def _check_floating_and_insecure(
    obj: object,
    where: str,
    rel_path: str,
    errors: list[str],
) -> None:
    for text in _iter_strings(obj):
        lowered = text.lower()
        if "@latest" in lowered:
            errors.append(f"{where}: floating `@latest` reference is forbidden")
        if ":latest" in lowered:
            errors.append(f"{where}: floating `:latest` tag is forbidden")
        if NPX_YES_RE.search(text) is not None:
            errors.append(f"{where}: `npx -y` is forbidden")
        if UVX_CMD_RE.search(text) is not None and UVX_PIN_RE.search(text) is None:
            errors.append(f"{where}: `uvx` without an exact version pin is forbidden")
        if "http://" in lowered:
            errors.append(f"{where}: insecure `http://` URL without TLS is forbidden")
        for finding in check_secrets.scan_text(text, path=rel_path):
            errors.append(f"{where}: literal secret detected [{finding.rule}] (MCP01)")

    for key, val in _iter_kv_pairs(obj):
        for finding in check_secrets.scan_text(f'{key} = "{val}"', path=rel_path):
            errors.append(f"{where}: literal secret in `{key}` [{finding.rule}] (MCP01)")


def _validate_snippets(
    snippets_obj: object,
    *,
    server_id: str,
    transport: str,
    recommended_scope: str,
    where: str,
    errors: list[str],
) -> dict[str, dict[str, object]]:
    if not isinstance(snippets_obj, dict):
        errors.append(f"{where}: `snippets` must be a table")
        return {}
    snippets = cast(dict[str, object], snippets_obj)
    parsed: dict[str, dict[str, object]] = {}
    for client in SNIPPET_CLIENTS:
        entry = snippets.get(client)
        if not isinstance(entry, dict):
            errors.append(f"{where}: missing `snippets.{client}` table")
            continue
        parsed[client] = cast(dict[str, object], entry)

    ag = parsed.get("antigravity")
    if ag is not None:
        expected_ag_path = (
            "~/.gemini/config/mcp_config.json"
            if recommended_scope == "user"
            else ".agents/mcp_config.json"
        )
        if ag.get("config_path") != expected_ag_path:
            errors.append(f"{where}: snippets.antigravity.config_path must be `{expected_ag_path}`")
        if not _is_non_empty_str(ag.get("server_key")):
            errors.append(f"{where}: snippets.antigravity.server_key must be non-empty")
        ag_cfg = ag.get("config")
        if not isinstance(ag_cfg, dict):
            errors.append(f"{where}: snippets.antigravity.config must be a table")
        else:
            ag_cfg_dict = cast(dict[str, object], ag_cfg)
            _check_command_args(ag_cfg_dict, f"{where} (antigravity)", errors)
            if transport == "streamable-http":
                if "httpUrl" in ag_cfg_dict or "sseUrl" in ag_cfg_dict:
                    errors.append(
                        f"{where}: snippets.antigravity.config must not use `httpUrl` or `sseUrl`"
                    )
                if not _is_https_url(ag_cfg_dict.get("serverUrl")):
                    errors.append(
                        f"{where}: snippets.antigravity.config must declare HTTPS `serverUrl`"
                    )
            tools_obj = ag_cfg_dict.get("tools")
            if isinstance(tools_obj, dict):
                eager_count = 0
                for tool_meta in cast(dict[object, object], tools_obj).values():
                    if isinstance(tool_meta, dict) and bool(
                        cast(dict[str, object], tool_meta).get("eager")
                    ):
                        eager_count += 1
                if eager_count > MAX_EAGER_TOOLS:
                    errors.append(
                        f"{where}: snippets.antigravity tools.*.eager exceeds {MAX_EAGER_TOOLS}"
                    )

    cc = parsed.get("claude_code")
    if cc is not None:
        expected_cc_path = "~/.claude.json" if recommended_scope == "user" else ".mcp.json"
        if cc.get("config_path") != expected_cc_path:
            errors.append(f"{where}: snippets.claude_code.config_path must be `{expected_cc_path}`")
        if not _is_non_empty_str(cc.get("server_key")):
            errors.append(f"{where}: snippets.claude_code.server_key must be non-empty")
        cc_cfg = cc.get("config")
        if not isinstance(cc_cfg, dict):
            errors.append(f"{where}: snippets.claude_code.config must be a table")
        else:
            cc_cfg_dict = cast(dict[str, object], cc_cfg)
            _check_command_args(cc_cfg_dict, f"{where} (claude_code)", errors)
            if transport == "streamable-http":
                if cc_cfg_dict.get("type") != "http":
                    errors.append(
                        f'{where}: snippets.claude_code.config must declare `type = "http"`'
                    )
                if not _is_https_url(cc_cfg_dict.get("url")):
                    errors.append(f"{where}: snippets.claude_code.config must declare HTTPS `url`")

    cd = parsed.get("claude_desktop")
    if cd is not None:
        mode = cd.get("mode")
        if transport == "stdio":
            if mode != "stdio-json":
                errors.append(
                    f"{where}: snippets.claude_desktop.mode must be `stdio-json` for stdio"
                )
            if cd.get("config_path") != "claude_desktop_config.json":
                errors.append(
                    f"{where}: snippets.claude_desktop.config_path must be "
                    "`claude_desktop_config.json`"
                )
            if not _is_non_empty_str(cd.get("server_key")):
                errors.append(f"{where}: snippets.claude_desktop.server_key must be non-empty")
            cd_cfg = cd.get("config")
            if not isinstance(cd_cfg, dict):
                errors.append(f"{where}: snippets.claude_desktop.config must be a table")
            else:
                _check_command_args(
                    cast(dict[str, object], cd_cfg), f"{where} (claude_desktop)", errors
                )
        elif transport == "streamable-http":
            if mode != "custom-connector-ui":
                errors.append(
                    f"{where}: snippets.claude_desktop.mode must be `custom-connector-ui` "
                    "for streamable-http"
                )
            if "config_path" in cd:
                errors.append(
                    f"{where}: snippets.claude_desktop must not declare `config_path` "
                    "for streamable-http"
                )
            instruction = cd.get("instruction")
            if not isinstance(instruction, str) or "Settings > Connectors" not in instruction:
                errors.append(
                    f"{where}: snippets.claude_desktop.instruction must reference "
                    "`Settings > Connectors`"
                )

    if server_id:
        _ = server_id
    return parsed


def _validate_server_specific_rules(
    entry: McpServerEntry,
    where: str,
    errors: list[str],
) -> None:
    if entry.id == "playwright-qa-isolated":
        for client in ("antigravity", "claude_code", "claude_desktop"):
            cfg = entry.snippets.get(client, {}).get("config")
            if not isinstance(cfg, dict):
                continue
            cfg_dict = cast(dict[str, object], cfg)
            raw_args = cfg_dict.get("args", [])
            args = (
                [str(a) for a in cast(list[object], raw_args)] if isinstance(raw_args, list) else []
            )
            for required in ("--headless", "--isolated", "--caps=testing"):
                if required not in args:
                    errors.append(
                        f"{where}: playwright-qa-isolated `{client}` missing `{required}`"
                    )
            if "--caps=vision" in args:
                errors.append(f"{where}: playwright-qa-isolated `{client}` forbids `--caps=vision`")
            joined = " ".join(args)
            for blocked in PLAYWRIGHT_BLOCKED_TOOLS:
                if blocked in joined or blocked in entry.eager_tools:
                    errors.append(f"{where}: playwright-qa-isolated forbids `{blocked}`")

    if entry.id == "terraform-registry-ro":
        if "TFE_TOKEN" in entry.required_env_vars:
            errors.append(f"{where}: terraform-registry-ro must not require `TFE_TOKEN`")
        for client in ("antigravity", "claude_code", "claude_desktop"):
            cfg = entry.snippets.get(client, {}).get("config")
            if not isinstance(cfg, dict):
                continue
            cfg_dict = cast(dict[str, object], cfg)
            raw_args = cfg_dict.get("args", [])
            args = (
                [str(a) for a in cast(list[object], raw_args)] if isinstance(raw_args, list) else []
            )
            if "--toolsets=default" not in args:
                errors.append(
                    f"{where}: terraform-registry-ro `{client}` missing `--toolsets=default`"
                )
            env_obj = cfg_dict.get("env")
            if isinstance(env_obj, dict) and "TFE_TOKEN" in cast(dict[object, object], env_obj):
                errors.append(f"{where}: terraform-registry-ro `{client}` must not set TFE_TOKEN")

    if entry.id == "databricks-unity-gateway":
        if "system.ai.genie_one_mcp" not in entry.endpoint:
            errors.append(
                f"{where}: databricks-unity-gateway endpoint must reference "
                "`system.ai.genie_one_mcp`"
            )
        for text in _iter_strings({"endpoint": entry.endpoint, "snippets": entry.snippets}):
            if "/api/2.0/mcp/" in text:
                errors.append(f"{where}: databricks-unity-gateway must never use `/api/2.0/mcp/`")

    if entry.id == "github-readonly":
        for client in ("antigravity", "claude_code"):
            cfg = entry.snippets.get(client, {}).get("config")
            if not isinstance(cfg, dict):
                continue
            headers = cast(dict[str, object], cfg).get("headers")
            if not isinstance(headers, dict):
                errors.append(f"{where}: github-readonly `{client}` must declare headers")
                continue
            hdrs = cast(dict[str, object], headers)
            if hdrs.get("X-MCP-Readonly") != "true" or hdrs.get("X-MCP-Lockdown") != "true":
                errors.append(
                    f"{where}: github-readonly `{client}` must enforce X-MCP-Readonly and "
                    "X-MCP-Lockdown"
                )
            if not _is_non_empty_str(hdrs.get("X-MCP-Toolsets")):
                errors.append(f"{where}: github-readonly `{client}` must declare X-MCP-Toolsets")


def _parse_and_validate_catalog(
    raw_text: str,
    rel_path: str,
) -> tuple[McpCatalog | None, list[str]]:
    errors: list[str] = []
    for finding in check_secrets.scan_text(raw_text, path=rel_path):
        errors.append(f"{rel_path}:{finding.line}: secret pattern [{finding.rule}] (MCP01)")

    try:
        data = cast(dict[str, object], tomllib.loads(raw_text))
    except tomllib.TOMLDecodeError as exc:
        return None, [*errors, f"{rel_path}: invalid TOML ({exc})"]

    unknown_top = sorted(set(data.keys()) - ALLOWED_TOP_KEYS)
    if unknown_top:
        errors.append(f"{rel_path}: unknown top-level key(s): {', '.join(unknown_top)}")

    schema_version = data.get("schema_version")
    if isinstance(schema_version, bool) or schema_version != 1:
        errors.append(f"{rel_path}: `schema_version` must be integer `1`")

    servers_obj = data.get("servers")
    if not isinstance(servers_obj, list) or not servers_obj:
        errors.append(f"{rel_path}: `[[servers]]` must be a non-empty array of tables")
        return None, errors

    entries: list[McpServerEntry] = []
    seen_ids: set[str] = set()
    for idx, raw_entry in enumerate(cast(list[object], servers_obj)):
        if not isinstance(raw_entry, dict):
            errors.append(f"{rel_path}: servers[{idx}] must be a table")
            continue
        srv = cast(dict[str, object], raw_entry)
        raw_id = srv.get("id")
        srv_label = raw_id if isinstance(raw_id, str) and raw_id else f"servers[{idx}]"
        where = f"{rel_path}: {srv_label}"

        missing = [key for key in REQUIRED_SERVER_KEYS if key not in srv]
        if missing:
            errors.append(f"{where}: missing required field(s): {', '.join(missing)}")
            continue

        if not isinstance(raw_id, str) or KEBAB_RE.fullmatch(raw_id) is None:
            errors.append(f"{where}: `id` must be lowercase kebab-case")
            continue
        if raw_id in seen_ids:
            errors.append(f"{where}: duplicate server id `{raw_id}`")
            continue
        seen_ids.add(raw_id)

        _check_floating_and_insecure(srv, where, rel_path, errors)

        for str_field in (
            "display_name",
            "maintainer",
            "protocol_revision",
            "read_only_mechanism",
            "auth_model",
        ):
            if not _is_non_empty_str(srv.get(str_field)):
                errors.append(f"{where}: `{str_field}` must be a non-empty string")

        provenance = srv.get("provenance")
        if not isinstance(provenance, str) or provenance not in PROVENANCES:
            errors.append(f"{where}: `provenance` must be one of {', '.join(sorted(PROVENANCES))}")
            provenance = ""

        maturity = srv.get("maturity")
        if not isinstance(maturity, str) or maturity not in MATURITIES:
            errors.append(f"{where}: `maturity` must be one of {', '.join(sorted(MATURITIES))}")
            maturity = ""

        verified_at = srv.get("verified_at")
        if not _is_valid_date(verified_at):
            errors.append(f"{where}: `verified_at` must be a valid YYYY-MM-DD date")

        docs_url = srv.get("official_docs_url")
        if not _is_https_url(docs_url):
            errors.append(f"{where}: `official_docs_url` must be an HTTPS URL")

        transport = srv.get("transport")
        if not isinstance(transport, str) or transport not in TRANSPORTS:
            errors.append(f"{where}: `transport` must be one of {', '.join(sorted(TRANSPORTS))}")
            transport = ""

        pin_mode = srv.get("version_pinning_mode")
        if not isinstance(pin_mode, str) or pin_mode not in PINNING_MODES:
            errors.append(
                f"{where}: `version_pinning_mode` must be one of {', '.join(sorted(PINNING_MODES))}"
            )
            pin_mode = ""

        endpoint_val = srv.get("endpoint", "")
        pinned_val = srv.get("pinned_artifact", "")
        if transport == "streamable-http":
            if not _is_https_url(endpoint_val):
                errors.append(f"{where}: `endpoint` must be an HTTPS URL for streamable-http")
        elif transport == "stdio":
            if not _is_non_empty_str(pinned_val):
                errors.append(f"{where}: `pinned_artifact` must be non-empty for stdio")
            if pin_mode and pin_mode not in STDIO_PINNING_MODES:
                errors.append(
                    f"{where}: `version_pinning_mode` for stdio must be exact-version or oci-digest"
                )

        ro_enforced = srv.get("read_only_enforced")
        if not isinstance(ro_enforced, bool):
            errors.append(f"{where}: `read_only_enforced` must be boolean")

        rec_scope = srv.get("recommended_scope")
        if not isinstance(rec_scope, str) or rec_scope not in SCOPES:
            errors.append(f"{where}: `recommended_scope` must be `user` or `project`")
            rec_scope = ""

        loading = srv.get("context_loading_policy")
        if not isinstance(loading, str) or loading not in LOADING_POLICIES:
            errors.append(f"{where}: `context_loading_policy` must be `deferred` or `eager-subset`")
            loading = ""

        req_ro_markers = _str_tuple(
            srv.get("required_ro_markers", []), "required_ro_markers", where, errors
        )
        req_scopes = _str_tuple(srv["required_scopes"], "required_scopes", where, errors)
        req_envs = _str_tuple(srv["required_env_vars"], "required_env_vars", where, errors)
        eager_tools = _str_tuple(srv["eager_tools"], "eager_tools", where, errors)
        if len(eager_tools) > MAX_EAGER_TOOLS:
            errors.append(f"{where}: `eager_tools` cannot exceed {MAX_EAGER_TOOLS} tools")
        domains = _str_tuple(srv["domains"], "domains", where, errors)
        if not domains:
            errors.append(f"{where}: `domains` must contain at least one domain")

        privacy_notice = srv.get("privacy_notice", "")
        if not isinstance(privacy_notice, str):
            errors.append(f"{where}: `privacy_notice` must be a string")
            privacy_notice = ""
        elif provenance == "third-party" and not privacy_notice.strip():
            errors.append(f"{where}: `privacy_notice` must be non-empty for third-party servers")

        trifecta_obj = srv.get("trifecta")
        trifecta_flags: TrifectaFlags | None = None
        if not isinstance(trifecta_obj, dict):
            errors.append(f"{where}: `trifecta` must be a table")
        else:
            trifecta_tbl = cast(dict[str, object], trifecta_obj)
            missing_tri = [k for k in TRIFECTA_KEYS if k not in trifecta_tbl]
            if missing_tri:
                errors.append(f"{where}: trifecta missing key(s): {', '.join(missing_tri)}")
            elif not all(isinstance(trifecta_tbl[k], bool) for k in TRIFECTA_KEYS):
                errors.append(f"{where}: all `trifecta` flags must be booleans")
            else:
                trifecta_flags = TrifectaFlags(
                    reads_private_data=cast(bool, trifecta_tbl["reads_private_data"]),
                    ingests_untrusted_content=cast(bool, trifecta_tbl["ingests_untrusted_content"]),
                    external_egress_or_write=cast(bool, trifecta_tbl["external_egress_or_write"]),
                )

        parsed_snippets = _validate_snippets(
            srv.get("snippets"),
            server_id=raw_id,
            transport=transport,
            recommended_scope=rec_scope,
            where=where,
            errors=errors,
        )

        if trifecta_flags is not None and isinstance(ro_enforced, bool):
            entry = McpServerEntry(
                id=raw_id,
                display_name=str(srv["display_name"]),
                maintainer=str(srv["maintainer"]),
                provenance=provenance,
                maturity=maturity,
                verified_at=str(verified_at),
                official_docs_url=str(docs_url),
                protocol_revision=str(srv["protocol_revision"]),
                transport=transport,
                endpoint=str(endpoint_val) if isinstance(endpoint_val, str) else "",
                pinned_artifact=str(pinned_val) if isinstance(pinned_val, str) else "",
                version_pinning_mode=pin_mode,
                read_only_enforced=ro_enforced,
                read_only_mechanism=str(srv["read_only_mechanism"]),
                required_ro_markers=req_ro_markers,
                auth_model=str(srv["auth_model"]),
                required_scopes=req_scopes,
                required_env_vars=req_envs,
                recommended_scope=rec_scope,
                context_loading_policy=loading,
                eager_tools=eager_tools,
                domains=domains,
                privacy_notice=privacy_notice,
                trifecta=trifecta_flags,
                snippets=parsed_snippets,
            )
            _validate_server_specific_rules(entry, where, errors)
            entries.append(entry)

    if errors:
        return None, errors
    return McpCatalog(schema_version=1, servers=tuple(entries)), []


def _resolve_layout(root: Path, layout: config.Layout | None = None) -> config.Layout:
    return config.detect_layout(root) if layout is None else layout


def load_mcp_catalog(root: Path, *, layout: config.Layout | None = None) -> McpCatalog:
    """Load and strictly validate `<mcp_catalog_rel>` under `root`."""
    active = _resolve_layout(root, layout)
    catalog_rel = active.mcp_catalog_rel
    path = root / catalog_rel
    if not path.is_file():
        raise McpCatalogError(f"{catalog_rel.as_posix()}: file is missing")
    try:
        raw_text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise McpCatalogError(f"{catalog_rel.as_posix()}: cannot read ({exc})") from exc
    catalog, errors = _parse_and_validate_catalog(raw_text, catalog_rel.as_posix())
    if errors or catalog is None:
        raise McpCatalogError("; ".join(errors))
    return catalog


def pack_declares_recommended_mcps(root: Path, *, layout: config.Layout | None = None) -> bool:
    """Return True if any `<packs_rel>/*/pack.toml` declares `recommended_mcps`."""
    active = _resolve_layout(root, layout)
    packs_dir = root / active.packs_rel
    if not packs_dir.is_dir():
        return False
    for manifest in sorted(packs_dir.glob("*/pack.toml")):
        try:
            data = cast(dict[str, object], tomllib.loads(manifest.read_text(encoding="utf-8-sig")))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
            continue
        pack_tbl = data.get("pack")
        if isinstance(pack_tbl, dict) and "recommended_mcps" in cast(dict[str, object], pack_tbl):
            return True
    return False


def _validate_pack_recommended_mcps(
    root: Path, known_ids: frozenset[str], *, layout: config.Layout | None = None
) -> list[str]:
    active = _resolve_layout(root, layout)
    packs_dir = root / active.packs_rel
    catalog_label = active.mcp_catalog_rel.as_posix()
    if not packs_dir.is_dir():
        return []
    errors: list[str] = []
    for manifest in sorted(packs_dir.glob("*/pack.toml")):
        rel_path = manifest.relative_to(root).as_posix()
        try:
            data = cast(dict[str, object], tomllib.loads(manifest.read_text(encoding="utf-8-sig")))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
            continue
        pack_obj = data.get("pack")
        if not isinstance(pack_obj, dict):
            continue
        pack_tbl = cast(dict[str, object], pack_obj)
        if "recommended_mcps" not in pack_tbl:
            continue
        rec_obj = pack_tbl["recommended_mcps"]
        if not isinstance(rec_obj, list):
            errors.append(f"{rel_path}: `pack.recommended_mcps` must be a list of MCP IDs")
            continue
        for item in cast(list[object], rec_obj):
            if not isinstance(item, str) or KEBAB_RE.fullmatch(item) is None:
                errors.append(
                    f"{rel_path}: {item!r}: invalid MCP ID in `recommended_mcps` "
                    "(expected kebab-case)"
                )
            elif item not in known_ids:
                errors.append(
                    f"{rel_path}: {item}: unknown MCP ID in `recommended_mcps` "
                    f"(not declared in {catalog_label})"
                )
    return errors


def validate_mcp_catalog(root: Path, *, layout: config.Layout | None = None) -> list[str]:
    """Validate `<mcp_catalog_rel>`, plugin prohibition, and pack references."""
    active = _resolve_layout(root, layout)
    catalog_rel = active.mcp_catalog_rel
    errors: list[str] = []
    plugin_dir = root / "plugin"
    if plugin_dir.is_dir():
        for forbidden in sorted(plugin_dir.rglob("mcp_config.json")):
            errors.append(
                f"{forbidden.relative_to(root).as_posix()}: mcp_config.json is forbidden in plugin/"
            )

    path = root / catalog_rel
    if not path.is_file():
        errors.append(f"{catalog_rel.as_posix()}: file is missing")
        return errors

    try:
        raw_text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        errors.append(f"{catalog_rel.as_posix()}: cannot read ({exc})")
        return errors

    catalog, parse_errors = _parse_and_validate_catalog(raw_text, catalog_rel.as_posix())
    errors.extend(parse_errors)
    if catalog is not None:
        known_ids = frozenset(entry.id for entry in catalog.servers)
        errors.extend(_validate_pack_recommended_mcps(root, known_ids, layout=active))
    return errors


def compute_trifecta(servers: Sequence[McpServerEntry]) -> TrifectaAudit:
    """Compute the boolean union of Lethal Trifecta capabilities across active servers."""
    priv: list[str] = []
    untrusted: list[str] = []
    egress: list[str] = []
    for entry in servers:
        if entry.trifecta.reads_private_data:
            priv.append(entry.id)
        if entry.trifecta.ingests_untrusted_content:
            untrusted.append(entry.id)
        if entry.trifecta.external_egress_or_write:
            egress.append(entry.id)

    reads_priv = bool(priv)
    ingests_untrusted = bool(untrusted)
    ext_egress = bool(egress)
    return TrifectaAudit(
        reads_private_data=reads_priv,
        ingests_untrusted_content=ingests_untrusted,
        external_egress_or_write=ext_egress,
        lethal_trifecta=reads_priv and ingests_untrusted and ext_egress,
        contributors={
            "reads_private_data": tuple(priv),
            "ingests_untrusted_content": tuple(untrusted),
            "external_egress_or_write": tuple(egress),
        },
    )


def recommend_mcps(
    catalog: McpCatalog,
    pack_mcp_ids: Mapping[str, Sequence[str]],
    *,
    include_core: bool = True,
) -> tuple[tuple[dict[str, object], ...], TrifectaAudit]:
    """Resolve deduplicated MCP recommendations and TrifectaAudit for Core + selected packs."""
    by_id = catalog.by_id()
    ordered_entries: list[McpServerEntry] = []
    recommended_dicts: list[dict[str, object]] = []
    seen: set[str] = set()

    if include_core and "spec-board-mcp" in by_id:
        core_entry = by_id["spec-board-mcp"]
        seen.add(core_entry.id)
        ordered_entries.append(core_entry)
        recommended_dicts.append(core_entry.to_recommendation_dict(source="core"))

    for pack_name, mcp_ids in pack_mcp_ids.items():
        for mcp_id in mcp_ids:
            if mcp_id in seen:
                continue
            entry = by_id.get(mcp_id)
            if entry is None:
                raise McpCatalogError(f"pack `{pack_name}` references unknown MCP `{mcp_id}`")
            seen.add(mcp_id)
            ordered_entries.append(entry)
            recommended_dicts.append(entry.to_recommendation_dict(source=f"pack:{pack_name}"))

    return tuple(recommended_dicts), compute_trifecta(ordered_entries)


def _audit_targets(
    root: Path,
    *,
    include_user: bool,
    home_dir: Path | None,
) -> list[tuple[str, Path, str]]:
    targets: list[tuple[str, Path, str]] = [
        ("antigravity", root / ".agents" / "mcp_config.json", ".agents/mcp_config.json"),
        ("claude_code", root / ".mcp.json", ".mcp.json"),
    ]
    if include_user:
        home = home_dir if home_dir is not None else Path.home()
        targets.extend(
            [
                (
                    "antigravity",
                    home / ".gemini" / "config" / "mcp_config.json",
                    "~/.gemini/config/mcp_config.json",
                ),
                ("claude_code", home / ".claude.json", "~/.claude.json"),
                (
                    "claude_desktop",
                    home / "AppData" / "Roaming" / "Claude" / "claude_desktop_config.json",
                    "~/AppData/Roaming/Claude/claude_desktop_config.json",
                ),
                (
                    "claude_desktop",
                    home / ".config" / "Claude" / "claude_desktop_config.json",
                    "~/.config/Claude/claude_desktop_config.json",
                ),
                (
                    "claude_desktop",
                    home
                    / "Library"
                    / "Application Support"
                    / "Claude"
                    / "claude_desktop_config.json",
                    "~/Library/Application Support/Claude/claude_desktop_config.json",
                ),
            ]
        )
    return targets


def has_mcp_configs(
    root: Path,
    *,
    include_user: bool = False,
    home_dir: Path | None = None,
) -> bool:
    """Return True if any MCP configuration file exists in the inspected scope."""
    return any(
        path.exists() or path.is_symlink() or os.path.islink(path)
        for _, path, _ in _audit_targets(root, include_user=include_user, home_dir=home_dir)
    )


def _extract_server_text(server_cfg: Mapping[str, object]) -> str:
    parts: list[str] = []
    for text in _iter_strings(dict(server_cfg)):
        parts.append(text)
    return " ".join(parts)


def _has_true_boolean_header(server_cfg: Mapping[str, object], header_name: str) -> bool:
    target_lower = header_name.lower()
    headers_obj = server_cfg.get("headers")
    if isinstance(headers_obj, dict):
        for key, val in cast(dict[object, object], headers_obj).items():
            if isinstance(key, str) and key.lower() == target_lower:
                if isinstance(val, bool):
                    return val is True
                if isinstance(val, str):
                    return val.strip().lower() == "true"
                return False
    pattern = re.compile(rf"(?i)\b{re.escape(header_name)}\s*[:=]\s*true\b")
    return any(pattern.search(text) is not None for text in _iter_strings(dict(server_cfg)))


def _audit_server_mcp02(
    entry: McpServerEntry,
    server_cfg: Mapping[str, object],
) -> list[str]:
    issues: list[str] = []
    flat = _extract_server_text(server_cfg)
    lowered_flat = flat.lower()

    for marker in entry.required_ro_markers:
        if marker in BOOLEAN_TRUE_RO_HEADERS:
            if not _has_true_boolean_header(server_cfg, marker):
                issues.append(f"header `{marker}` must be explicitly set to `true`")
        elif marker not in flat:
            issues.append(f"missing read-only marker `{marker}`")

    if entry.id == "github-readonly":
        url_values = [
            str(server_cfg[key])
            for key in ("serverUrl", "url", "httpUrl", "sseUrl")
            if isinstance(server_cfg.get(key), str) and str(server_cfg[key]).strip()
        ]
        if not url_values or any("/readonly" not in url for url in url_values):
            issues.append("endpoint URL must contain `/readonly`")
    elif entry.id == "terraform-registry-ro":
        env_obj = server_cfg.get("env")
        has_tfe_env = isinstance(env_obj, dict) and any(
            isinstance(key, str) and "tfe_token" in key.lower()
            for key in cast(dict[object, object], env_obj)
        )
        if has_tfe_env or "tfe_token" in lowered_flat:
            issues.append("forbidden `TFE_TOKEN` in config/env")
    elif entry.id == "playwright-qa-isolated":
        if "--caps=vision" in lowered_flat:
            issues.append("forbidden `--caps=vision` capability")
        for blocked in sorted(PLAYWRIGHT_BLOCKED_TOOLS):
            if blocked in lowered_flat:
                issues.append(f"forbidden tool `{blocked}`")
    elif entry.id == "databricks-unity-gateway":
        if "/api/2.0/mcp/" in lowered_flat:
            issues.append("forbidden legacy `/api/2.0/mcp/` endpoint")

    return issues


def audit_mcp_configs(
    root: Path,
    catalog: McpCatalog,
    *,
    include_user: bool = False,
    home_dir: Path | None = None,
) -> tuple[McpAuditFinding, ...]:
    """Read-only, offline passive audit of existing MCP config files (never modifies disk)."""
    by_id = catalog.by_id()
    findings: list[McpAuditFinding] = []
    active_cataloged: list[McpServerEntry] = []
    seen_cataloged: set[str] = set()
    root_resolved = root.resolve()

    for client_kind, file_path, label in _audit_targets(
        root, include_user=include_user, home_dir=home_dir
    ):
        if not (file_path.exists() or file_path.is_symlink() or os.path.islink(file_path)):
            continue
        if file_path.is_symlink() or os.path.islink(file_path):
            findings.append(
                McpAuditFinding(
                    category="schema",
                    ok=False,
                    path=label,
                    server_id="",
                    message="refusing to read symlinked MCP configuration file",
                    fix=f"Replace symlink at `{label}` with a regular file.",
                )
            )
            continue
        if not label.startswith("~"):
            try:
                file_path.resolve().relative_to(root_resolved)
            except ValueError:
                findings.append(
                    McpAuditFinding(
                        category="schema",
                        ok=False,
                        path=label,
                        server_id="",
                        message="refusing to read MCP config outside repository root",
                    )
                )
                continue
        if not file_path.is_file():
            continue

        try:
            if file_path.stat().st_size > 1_048_576:
                findings.append(
                    McpAuditFinding(
                        category="schema",
                        ok=False,
                        path=label,
                        server_id="",
                        message="MCP config file exceeds 1 MiB limit",
                        fix=f"Reduce size of `{label}` below 1 MiB.",
                    )
                )
                continue
            raw_bytes = file_path.read_bytes()
            if len(raw_bytes) > 1_048_576:
                findings.append(
                    McpAuditFinding(
                        category="schema",
                        ok=False,
                        path=label,
                        server_id="",
                        message="MCP config file exceeds 1 MiB limit",
                        fix=f"Reduce size of `{label}` below 1 MiB.",
                    )
                )
                continue
            parsed = json.loads(raw_bytes.decode("utf-8-sig"))
        except OSError:
            findings.append(
                McpAuditFinding(
                    category="schema",
                    ok=False,
                    path=label,
                    server_id="",
                    message=f"cannot read MCP config `{label}`",
                    fix=f"Verify read permissions on `{label}`.",
                )
            )
            continue
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            findings.append(
                McpAuditFinding(
                    category="schema",
                    ok=False,
                    path=label,
                    server_id="",
                    message=f"invalid MCP config JSON ({exc})",
                    fix=f"Fix JSON syntax in `{label}`.",
                )
            )
            continue

        if not isinstance(parsed, dict):
            findings.append(
                McpAuditFinding(
                    category="schema",
                    ok=False,
                    path=label,
                    server_id="",
                    message="root JSON value must be an object",
                )
            )
            continue

        parsed_dict = cast(dict[str, object], parsed)
        servers_obj = parsed_dict.get("mcpServers")
        if servers_obj is None:
            continue
        if not isinstance(servers_obj, dict):
            findings.append(
                McpAuditFinding(
                    category="schema",
                    ok=False,
                    path=label,
                    server_id="",
                    message="`mcpServers` must be a JSON object",
                )
            )
            continue

        for srv_name, srv_val in sorted(cast(dict[str, object], servers_obj).items()):
            if not isinstance(srv_val, dict):
                findings.append(
                    McpAuditFinding(
                        category="schema",
                        ok=False,
                        path=label,
                        server_id=srv_name,
                        message=f"server `{srv_name}` entry must be a JSON object",
                    )
                )
                continue

            srv_cfg = cast(dict[str, object], srv_val)
            entry = by_id.get(srv_name)
            if entry is None:
                catalog_label = config.detect_layout(root).mcp_catalog_rel.as_posix()
                findings.append(
                    McpAuditFinding(
                        category="mcp09-info",
                        ok=True,
                        path=label,
                        server_id=srv_name,
                        message=f"server `{srv_name}` is not in {catalog_label} (MCP09)",
                        fix="Verify provenance, pin version/digest and read-only flags manually.",
                    )
                )
            else:
                if entry.id not in seen_cataloged:
                    seen_cataloged.add(entry.id)
                    active_cataloged.append(entry)

            # MCP01: literal secrets (never echo the secret value)
            secret_errors: list[str] = []
            for finding in check_secrets.scan_text(json.dumps(srv_cfg), path=label):
                secret_errors.append(finding.rule)
            for section_key in ("headers", "env"):
                sec_obj = srv_cfg.get(section_key)
                if isinstance(sec_obj, dict):
                    for k, v in cast(dict[object, object], sec_obj).items():
                        if isinstance(k, str) and isinstance(v, str):
                            for finding in check_secrets.scan_text(f'{k} = "{v}"', path=label):
                                secret_errors.append(finding.rule)
            if secret_errors:
                findings.append(
                    McpAuditFinding(
                        category="mcp01",
                        ok=False,
                        path=label,
                        server_id=srv_name,
                        message=(
                            f"literal credential detected in `{srv_name}` "
                            f"({', '.join(sorted(set(secret_errors)))})"
                        ),
                        fix="Replace literal credentials with environment variable placeholders.",
                    )
                )

            # MCP04: floating refs and insecure http://
            mcp04_errors: list[str] = []
            _check_command_args(srv_cfg, label, mcp04_errors)
            for text in _iter_strings(srv_cfg):
                lowered = text.lower()
                if "@latest" in lowered or ":latest" in lowered:
                    mcp04_errors.append("floating @latest/:latest reference")
                if NPX_YES_RE.search(text) is not None:
                    mcp04_errors.append("npx -y auto-install")
                if UVX_CMD_RE.search(text) is not None and UVX_PIN_RE.search(text) is None:
                    mcp04_errors.append("unpinned uvx invocation")
                if "http://" in lowered:
                    mcp04_errors.append("insecure http:// endpoint without TLS")
            if mcp04_errors:
                findings.append(
                    McpAuditFinding(
                        category="mcp04",
                        ok=False,
                        path=label,
                        server_id=srv_name,
                        message=(
                            f"supply-chain/transport issue in `{srv_name}`: "
                            f"{', '.join(sorted(set(mcp04_errors)))}"
                        ),
                        fix="Pin exact versions/digests and enforce https://.",
                    )
                )

            # Schema hygiene by client format
            if client_kind == "antigravity" and ("httpUrl" in srv_cfg or "sseUrl" in srv_cfg):
                findings.append(
                    McpAuditFinding(
                        category="schema",
                        ok=False,
                        path=label,
                        server_id=srv_name,
                        message=(
                            f"`{srv_name}` uses deprecated `httpUrl`/`sseUrl` "
                            "instead of `serverUrl`"
                        ),
                        fix="Replace `httpUrl`/`sseUrl` with `serverUrl`.",
                    )
                )
            if client_kind == "claude_code" and "url" in srv_cfg and srv_cfg.get("type") != "http":
                findings.append(
                    McpAuditFinding(
                        category="schema",
                        ok=False,
                        path=label,
                        server_id=srv_name,
                        message=f'`{srv_name}` remote server missing `"type": "http"`',
                        fix='Add `"type": "http"` to the remote server entry.',
                    )
                )

            # MCP02: read-only markers, boolean header values, and server denylists
            if entry is not None and entry.read_only_enforced:
                mcp02_issues = _audit_server_mcp02(entry, srv_cfg)
                if mcp02_issues:
                    findings.append(
                        McpAuditFinding(
                            category="mcp02",
                            ok=False,
                            path=label,
                            server_id=srv_name,
                            message=(
                                f"`{srv_name}` read-only policy violation: "
                                f"{'; '.join(mcp02_issues)}"
                            ),
                            fix=(
                                "Restore the required read-only flags, headers and denylist rules "
                                "from mcp-catalog.toml."
                            ),
                        )
                    )

    if active_cataloged:
        trifecta = compute_trifecta(active_cataloged)
        if trifecta.lethal_trifecta:
            findings.append(
                McpAuditFinding(
                    category="mcp10",
                    ok=False,
                    path="mcp-context",
                    server_id=",".join(e.id for e in active_cataloged),
                    message=(
                        "Lethal Trifecta detected across active MCP servers "
                        f"(private={list(trifecta.contributors['reads_private_data'])}, "
                        f"untrusted={list(trifecta.contributors['ingests_untrusted_content'])}, "
                        f"egress={list(trifecta.contributors['external_egress_or_write'])})"
                    ),
                    fix=(
                        "Separate untrusted-content or external-egress servers "
                        "from private-data context."
                    ),
                )
            )

    return tuple(findings)
