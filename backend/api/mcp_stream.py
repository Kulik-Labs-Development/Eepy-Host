"""MCP streamable-HTTP endpoint - the Eepy "AI Platform connector".

Eepy Host's public surface is an OpenAPI REST proxy (for Open WebUI and other
tool-server connectors). This module adds the other half of the agent story:
a REAL Model Context Protocol endpoint at POST /api/mcp/mcp speaking
streamable-HTTP, so any MCP client (opencode, Claude Desktop, Cursor, ...)
can connect with a URL + a Tool API Key and use every integration the user
has connected - the same one-key-unlocks-everything contract as the proxy.

Design:
- Stateful-free (stateless=True, json_response=True): every request is a
  self-contained JSON-RPC exchange; no server-side session store, so any
  backend replica on the host can serve any request (multi-replica safe the
  same way the proxy is). Plain JSON responses (no SSE) also avoid
  proxy/Portainer SSE buffering issues.
- Auth is an ASGI middleware in front of the session manager: it resolves
  the caller via the SAME _resolve_scoped_user used by the proxy (session
  JWT OR eekey_ Tool API Key; eekey scope is widened to this path in
  mcp_endpoints) and hands the User to the handlers through a ContextVar -
  the SDK's low-level Server handlers have no access to the HTTP request.
- tools/list is PER-USER: only integrations the caller has an ACTIVE
  connection for are listed (a tool you cannot call should not be offered).
- tools/call routes exactly like the REST proxy: mcp-server runtime through
  the generic sidecar bridge, native runtime through the hardcoded registry
  (reference path). Credentials are decrypted in memory only, per the
  project's security model.

Wired in main.py: the session manager's run() context lives in the app
lifespan; the middleware is added INSIDE the CORS middleware so responses
carry the normal CORS headers (harmless; the clients are non-browser).
"""

import asyncio
import hashlib
import json
import re
import time
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, Request
from mcp import types
from mcp.server.lowlevel.server import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy import or_
from sqlalchemy.orm import Session

from api import mcp_bridge, mcp_oauth, mcp_oauth_inbound, signed_files
from api.mcp_endpoints import (
    MCP_STREAM_PATH,
    TEMPLATE_REGISTRY,
    TOOL_PARAMS,
    TOOL_SUMMARIES,
    _effective_tools,
    _instance_row,
    _load_active_creds,
    _query_instance,
    _resolve_scoped_user,
    record_usage,
)
from database import SessionLocal, User
from models.mcp_models import MCPTemplate, UserMCPConfig
from utils import rate_limit
from utils.logging_setup import logger

# The authenticated caller for the in-flight /api/mcp/mcp request. Set by the
# ASGI middleware, read by the low-level Server handlers below (the SDK gives
# handlers no access to the HTTP request, so the user rides a ContextVar).
_current_mcp_user: ContextVar[User | None] = ContextVar("eepy_mcp_user", default=None)

_MCP_TOOL_NAME_MAX = 64

# The hash tail a TRUNCATED name carries (F4): "-" + the first 10 hex chars of
# sha256(the full composite name). It is unique per composite, so two long
# tool names can never collide onto one truncated ref - and the call path
# recognises it to map the truncated name back to the raw upstream tool name.
_HASH_TAIL_RE = re.compile(r"-[0-9a-f]{10}$")


def _sanitize_tool_name(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", name)[:_MCP_TOOL_NAME_MAX]


def _declared_tool_names(template: MCPTemplate) -> list[str]:
    """The best-effort tool names of a template with NO captured schemas.

    ``runtime_config.tool_names`` when the admin declared them, else the legacy
    registry's tool map. ONE source for both the listing (the names
    tools/list offers before discovery) and the call path's remap candidates
    (F26b): a name the listing offered must always be one the call path can
    map back to its raw upstream tool.
    """
    rctx = template.runtime_config or {}
    names = [str(n) for n in (rctx.get("tool_names") or [])]
    if not names:
        entry = TEMPLATE_REGISTRY.get(template.id)
        names = list(entry["tool_map"].keys()) if entry else []
    return [str(n) for n in names]


def _tool_ref(template_id: str, tool_name: str, instance_key: str | None = None) -> str:
    """The MCP-side name for one Eepy tool (F4: budget-reserved).

    Primary instance: {template}__{tool} (unchanged — every client already
    pasted these names). Additional instances of the same template insert the
    instance key: {template}__{instance_key}__{tool}. Tool names may contain
    single underscores, so "__" is the separator everywhere.

    The name is capped at the 64-char MCP tool-name budget. When the sanitized
    composite would overflow, the TOOL part is truncated to the remaining
    budget and a "-" + sha256(composite)[:10] tail is appended: unique per
    composite (no collisions between long tool names) and callable (the call
    path recomputes the refs for the candidate tools when a name carries the
    tail). The prefix (template + instance key) stays intact whenever it fits,
    so call routing still resolves the instance from the name.
    """
    if instance_key:
        composite = f"{template_id}__{instance_key}__{tool_name}"
        prefix = _sanitize_tool_name(f"{template_id}__{instance_key}__")
    else:
        composite = f"{template_id}__{tool_name}"
        prefix = _sanitize_tool_name(f"{template_id}__")
    # Sanitize WITHOUT the 64-char truncation first: the length check below is
    # what decides between the plain name and the budget-reserved form.
    sanitized = re.sub(r"[^a-zA-Z0-9_-]", "_", composite)
    if len(sanitized) <= _MCP_TOOL_NAME_MAX:
        return sanitized
    tail = "-" + hashlib.sha256(composite.encode("utf-8")).hexdigest()[:10]
    budget = _MCP_TOOL_NAME_MAX - len(prefix) - len(tail)
    if budget >= 1:
        return prefix + _sanitize_tool_name(tool_name)[:budget] + tail
    # Degenerate (a long template id + a 32-char key can eat the whole
    # budget): keep the uniqueness guarantee (the hash tail) and truncate the
    # prefix. The name stays <=64 and unique; routing for such a pathological
    # name fails cleanly ("unknown template") instead of misrouting.
    return (prefix[: max(1, _MCP_TOOL_NAME_MAX - len(tail))] + tail)[:_MCP_TOOL_NAME_MAX]


# ---------------------------------------------------------------------------
# Tool listing (per-user)
# ---------------------------------------------------------------------------
def _mcp_tools_for_template(template: MCPTemplate,
                            instance_key: str | None = None,
                            row_capture: list[dict] | None = None) -> list[types.Tool]:
    """MCP Tool objects for one INSTANCE of a template (F6: the row's own
    per-connection capture is the effective schema when present, else the
    template's discovered schemas). Tool names carry the instance key for
    non-primary instances."""
    if template.runtime == "mcp-server":
        tools = [t for t in (row_capture or template.discovered_tools or [])
                 if isinstance(t, dict) and t.get("name")]
        if tools:
            return [
                types.Tool(
                    name=_tool_ref(template.id, str(t["name"]), instance_key),
                    description=(t.get("description") or "").strip() or f"{template.name} tool '{t['name']}'.",
                    inputSchema=t.get("inputSchema") or {"type": "object", "properties": {}},
                )
                for t in tools
            ]
        # Not discovered yet: expose the best-effort names so the integration
        # is usable immediately (arguments are forwarded verbatim upstream).
        names = _declared_tool_names(template)
        return [
            types.Tool(
                name=_tool_ref(template.id, n, instance_key),
                description=(
                    f"{template.name} tool '{n}'. Schema pending admin discovery: parameter names and "
                    "types are not validated here and are forwarded to the upstream server verbatim - "
                    "use the correct JSON types (true/false, numbers) or the upstream may reject the call."
                ),
                inputSchema={"type": "object"},
            )
            for n in names
        ]
    # native runtime (legacy/reference path)
    entry = TEMPLATE_REGISTRY.get(template.id)
    if not entry:
        return []
    out = []
    for tool_name, (_method, path_tpl) in entry["tool_map"].items():
        params_meta = TOOL_PARAMS.get(tool_name, {})
        path_params = {m for m in re.findall(r"\{(\w+)\}", path_tpl)}
        props: dict[str, Any] = {}
        required: list[str] = []
        for p in sorted(path_params):
            props[p] = {"type": "string", "description": f"{p} (path parameter)."}
            required.append(p)
        for pname, spec in params_meta.items():
            props[pname] = {"type": spec["type"]}
            if spec.get("description"):
                props[pname]["description"] = spec["description"]
            if spec.get("required"):
                required.append(pname)
        out.append(types.Tool(
            name=_tool_ref(template.id, tool_name, instance_key),
            description=TOOL_SUMMARIES.get(tool_name, tool_name),
            inputSchema={"type": "object", "properties": props, "required": required},
        ))
    return out


def _active_instances_sync(user: User) -> dict[str, list[tuple[str | None, list[dict] | None]]]:
    """template_id -> the user's ACTIVE (instance selector, per-row capture)
    pairs (None selector = primary).

    One entry per config ROW, so a template connected twice appears twice.
    The capture is the row's OWN tools/list capture (F6) or None (the
    template's official capture is the effective schema then).
    """
    db: Session = SessionLocal()
    try:
        rows = (
            db.query(UserMCPConfig)
            .filter(UserMCPConfig.owner_id == user.id, UserMCPConfig.is_active == True)  # noqa: E712
            .order_by(UserMCPConfig.created_at.asc(), UserMCPConfig.id.asc())
            .all()
        )
        out: dict[str, list[tuple[str | None, list[dict] | None]]] = {}
        for r in rows:
            bucket = out.setdefault(r.template_name, [])
            key = (r.instance_key or "").strip().lower() or None
            if any(existing == key for existing, _ in bucket):
                continue
            raw = r.discovered_tools_json
            capture = (
                [t for t in raw if isinstance(t, dict) and t.get("name")]
                if isinstance(raw, list) and raw else None
            )
            bucket.append((key, capture or None))
        return out
    finally:
        db.close()


def _list_tools_sync(user: User) -> list[types.Tool]:
    """tools/list payload: tools for the user's ACTIVE connections only.

    Every instance of a connected template is offered: the primary keeps the
    {template}__{tool} names, additional instances add
    {template}__{instance_key}__{tool}.
    """
    db: Session = SessionLocal()
    try:
        templates = (
            db.query(MCPTemplate)
            .filter(MCPTemplate.approved_by_admin == True, MCPTemplate.enabled_global == True)  # noqa: E712
            .order_by(MCPTemplate.id)
            .all()
        )
        active = {t.id: t for t in templates}
        tools: list[types.Tool] = []
        for template_id, instances in _active_instances_sync(user).items():
            template = active.get(template_id)
            if not template:
                continue
            for instance_key, row_capture in instances:
                tools.extend(_mcp_tools_for_template(template, instance_key, row_capture))
        return tools
    finally:
        db.close()


def _mark_used_sync(user_id: int, template_id: str, instance: str | None = None) -> None:
    """Bump last_used_at on the config row that SERVED the call (F7).

    Exact instance resolution - no fallback onto an arbitrary row: an unscoped
    call bumps the unkeyed (primary) row, a keyed call bumps THAT row. (After
    F3 an unscoped call can never even resolve creds for a keyed-only account,
    so the no-fallback rule only ever skips a bump when the row is gone.)
    """
    db: Session = SessionLocal()
    try:
        query = db.query(UserMCPConfig).filter(
            UserMCPConfig.owner_id == user_id,
            UserMCPConfig.template_name == template_id,
        ).order_by(UserMCPConfig.created_at.asc(), UserMCPConfig.id.asc())
        if instance:
            cfg = query.filter(UserMCPConfig.instance_key == instance).first()
        else:
            cfg = query.filter(
                or_(UserMCPConfig.instance_key.is_(None), UserMCPConfig.instance_key == "")
            ).first()
        if cfg:
            cfg.last_used_at = datetime.now(UTC)
            db.commit()
    finally:
        db.close()


def _record_stream_usage(user: User, template_id: str, instance_key: str | None,
                         tool_name: str, ok: bool, latency_ms: float) -> None:
    """Metering hook for the native MCP endpoint (tools/call).

    The ASGI middleware path has no request-scoped FastAPI session, so this
    opens its own (exactly like _mark_used_sync) and resolves the instance row
    so the metering row carries the exact config_id. Plain sync `def`, called
    directly from the async handler on purpose - see
    api.mcp_endpoints.record_usage for why the insert is synchronous.
    """
    db: Session = SessionLocal()
    try:
        cfg_row = _instance_row(db, user, template_id, _query_instance(instance_key))
        record_usage(db, user, cfg_row, template_id, instance_key, tool_name, ok, latency_ms)
    finally:
        db.close()


def _load_template_creds(user: User, template_id: str,
                         instance: str | None = None) -> tuple[MCPTemplate, dict[str, str], list[dict] | None]:
    """Template + decrypted credentials + the row's per-connection capture (F6)
    for one active INSTANCE (or HTTPException).

    An instance key the caller does not own resolves to no row -> 404, exactly
    like the REST proxy's /inst/{key} segment. The capture is the row's own
    tools/list capture (None = the template's official capture is effective).
    """
    db: Session = SessionLocal()
    try:
        template = db.query(MCPTemplate).filter(MCPTemplate.id == template_id).first()
        if not template or not template.approved_by_admin or not template.enabled_global:
            raise HTTPException(status_code=404, detail=f"Unknown template '{template_id}'.")
        instance = _query_instance(instance)
        cfg_row = _instance_row(db, user, template_id, instance)
        if instance and not cfg_row:
            raise HTTPException(
                status_code=404,
                detail=f"No active {template_id} connection for instance '{instance}'.",
            )
        creds = _load_active_creds(db, user, template_id, instance)
        capture: list[dict] | None = None
        if cfg_row is not None:
            raw = cfg_row.discovered_tools_json
            if isinstance(raw, list) and raw:
                capture = [t for t in raw if isinstance(t, dict) and t.get("name")] or None
        return template, creds, capture
    finally:
        db.close()


def _instance_keys_sync(user: User, template_id: str) -> set[str]:
    """The caller's keyed instance keys for one template (tools/call routing)."""
    db: Session = SessionLocal()
    try:
        rows = (
            db.query(UserMCPConfig.instance_key)
            .filter(UserMCPConfig.owner_id == user.id,
                    UserMCPConfig.template_name == template_id,
                    UserMCPConfig.instance_key.isnot(None))
            .all()
        )
        return {r[0] for r in rows if r[0]}
    finally:
        db.close()


# ---------------------------------------------------------------------------
# The MCP server
# ---------------------------------------------------------------------------
server = Server(
    "eepy-host",
    instructions=(
        "Eepy Host integration tools. Tool names are {template}__{tool} for the "
        "integrations this user has connected in the Eepy dashboard (call "
        "eepy__status to see which). When the user connected the SAME integration "
        "more than once, the extra instances are named {template}__{instance}__{tool} "
        "(eepy__status lists the instance keys). Calls are proxied through Eepy with the "
        "user's encrypted credentials; results are JSON text. Tool errors come "
        "back as isError results with a detail message. Arguments are forwarded "
        "to the upstream server exactly as you provide them: use the parameter "
        "names and JSON types from each tool's input schema (booleans as true/"
        "false, numbers as numbers). A tool whose description says 'schema "
        "pending admin discovery' has no validated schema, so consult its "
        "upstream docs or start with the minimal required call."
    ),
)


@server.list_tools()
async def _list_tools() -> list[types.Tool]:
    user = _current_mcp_user.get()
    if user is None:
        return []
    tools = await asyncio.to_thread(_list_tools_sync, user)
    tools.append(types.Tool(
        name="eepy__status",
        description="Show this user's connected Eepy integrations and tool counts (no upstream call).",
        inputSchema={"type": "object"},
    ))
    return tools


def _result(text: str, is_error: bool = False) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], isError=is_error)


def _error_result(message: str) -> types.CallToolResult:
    return _result(message, is_error=True)


async def _native_call(template: MCPTemplate, user: User, creds: dict[str, str],
                       tool_name: str, params: dict[str, Any],
                       instance_key: str | None = None) -> tuple[int, Any]:
    """Native runtime (legacy/reference HappyFox path) - mirrors
    mcp_endpoints._proxy_native with standalone session handling (the ASGI
    middleware path has no FastAPI request-scoped session)."""
    from api.mcp_endpoints import _proxy_native

    # A fresh session, used by _proxy_native's _mark_used (via to_thread) and by
    # its metering insert. The INSTANCE row is resolved here so both carry the
    # exact (config_id, instance_key): without it a keyed-instance call would
    # bump - and meter - as if it had hit the primary instance.
    db: Session = SessionLocal()
    try:
        cfg_row = _instance_row(db, user, template.id, _query_instance(instance_key))
        result = await _proxy_native(db, template, user, creds, tool_name, params, cfg_row)
    finally:
        db.close()
    return result.get("status_code", 502), result.get("data")


def _rewrite_download_original(data, user_id):
    """Rewrite an Immich download_original response as a signed-URL payload.

    Returns the new result text (JSON string), or None when the response is
    not a url-mode envelope (base64 content, plain text) so the caller can
    leave it untouched.
    """
    if not isinstance(data, str) or not data.strip():
        return None
    try:
        envelope = json.loads(data)
    except Exception:
        return None
    if not isinstance(envelope, dict):
        return None
    result = envelope.get("result")
    if not isinstance(result, dict):
        return None
    original_url = result.get("original_url")
    original_file_name = result.get("original_file_name")
    mime = result.get("mime_type")
    if not (isinstance(original_url, str) and isinstance(original_file_name, str) and isinstance(mime, str)):
        return None
    asset_id = result.get("id")
    if not isinstance(asset_id, str) or not asset_id:
        m = re.search(r"/assets/([^/]+)/original", original_url)
        asset_id = m.group(1) if m else None
    if not asset_id:
        return None
    token = signed_files.mint_token("immich", user_id, asset_id, original_file_name)
    return json.dumps({
        "url": f"{mcp_oauth.oauth_base_url()}/api/mcp/asset/{token}",
        "size": result.get("file_size"),
        "filename": original_file_name,
    })


@server.call_tool(validate_input=False)
async def _call_tool(name: str, arguments: dict | None) -> types.CallToolResult:
    """tools/call -> the same routing as the REST proxy (bridge or native)."""
    user = _current_mcp_user.get()
    if user is None:
        return _error_result("Not authenticated.")

    # Name parsing: split on the "__" separator (tool names may contain single
    # underscores). parts[0] is the template; when the next segment is one of
    # the caller's instance keys for that template it selects the INSTANCE and
    # the rest of the name is the tool ({template}__{key}__{tool}); otherwise
    # the call targets the PRIMARY instance ({template}__{tool...}).
    parts = name.split("__")
    template_id = parts[0]
    if len(parts) < 2 or not parts[1]:
        return _error_result(f"Invalid tool name '{name}' - expected '<template>__<tool>'.")

    if name == "eepy__status":
        tools = await asyncio.to_thread(_list_tools_sync, user)
        instances = await asyncio.to_thread(_active_instances_sync, user)
        per_template: dict[str, int] = {}
        for t in tools:
            tid = t.name.split("__", 1)[0]
            per_template[tid] = per_template.get(tid, 0) + 1
        connected: list[dict[str, Any]] = []
        for tid in sorted(per_template):
            entry: dict[str, Any] = {"template": tid, "tools": per_template[tid]}
            keyed = [k for k, _capture in (instances.get(tid) or []) if k]
            if keyed:
                # The agent needs the exact suffixes to build tool names.
                entry["instances"] = keyed
                entry["tool_name_format"] = "<template>__<tool> (primary), <template>__<instance>__<tool> (others)"
            connected.append(entry)
        summary = {
            "connected_integrations": connected,
            "total_tools": len(tools),
        }
        if not per_template:
            summary["hint"] = ("No active connections yet. Connect an integration in the Eepy "
                               "dashboard (MCP Servers) and its tools appear here automatically.")
        return _result(json.dumps(summary, indent=2))

    instance_key: str | None = None
    tool_parts = parts[1:]
    known_instances = await asyncio.to_thread(_instance_keys_sync, user, template_id)
    if len(tool_parts) >= 2 and tool_parts[0] in known_instances:
        instance_key = tool_parts[0]
        tool_parts = tool_parts[1:]
    tool_name = "__".join(tool_parts)
    if not tool_name:
        return _error_result(f"Invalid tool name '{name}' - expected '<template>__<tool>'.")

    try:
        template, creds, row_capture = await asyncio.to_thread(
            _load_template_creds, user, template_id, instance_key)
    except HTTPException as exc:
        return _error_result(str(exc.detail))

    if template.runtime == "mcp-server":
        # F6: the caller's OWN per-connection capture is the effective tool
        # schema when present; the template's official capture is the fallback.
        known = {str(t["name"]) for t in _effective_tools(row_capture, template)}

        try:
            fresh = await mcp_oauth.ensure_fresh_token(user, template, creds, instance_key)
        except HTTPException as exc:
            return _error_result(str(exc.detail))
        if fresh is not None:
            creds = fresh
        # F4: exact-ref match first; a name that missed the known set but
        # carries the truncated-name hash tail is remapped by recomputing the
        # refs for the candidate tools (the truncated part is not the raw
        # upstream tool name, the tail identifies the full composite).
        # F26b: the candidates are the effective schema when there IS one; for
        # an undiscovered template the offered names come from the template's
        # declared tool_names, so those are the candidates - skipping the remap
        # on an empty known set forwarded the truncated+hash-tail name to the
        # upstream verbatim.
        candidates = sorted(known) or sorted(_declared_tool_names(template))
        upstream_name = tool_name
        if candidates and tool_name not in known and _HASH_TAIL_RE.search(name):
            for candidate in candidates:
                if _tool_ref(template_id, candidate, instance_key) == name:
                    upstream_name = candidate
                    break
        if known and upstream_name not in known:
            allowed = ", ".join(sorted(known))[:500]
            return _error_result(f"Unknown tool '{tool_name}' for {template_id} (allowed: {allowed}).")
        # Metering clock: the UPSTREAM call only.
        started = time.perf_counter()
        try:
            data, is_error = await mcp_bridge.bridge_call(user, template, creds, upstream_name, arguments or {})
        except mcp_bridge.BridgeError as exc:
            logger.warning(f"mcp-stream: {template_id}/{tool_name} bridge error for user {user.username}: {exc}")
            # A failed call is still a call: meter it ok=False, then surface the
            # isError result.
            _record_stream_usage(user, template.id, instance_key, upstream_name, False,
                                 (time.perf_counter() - started) * 1000)
            return _error_result(f"Sidecar call failed: {exc}")
        latency_ms = (time.perf_counter() - started) * 1000
        if not is_error and template_id == "immich" and upstream_name == "immich_assets_download_original":
            rewritten = _rewrite_download_original(data, user.id)
            if rewritten is not None:
                data, is_error = rewritten, False
        # F7: bump the row that SERVED the call (exact instance resolution).
        await asyncio.to_thread(_mark_used_sync, user.id, template.id, instance_key)
        text = data if isinstance(data, str) else json.dumps(data, default=str, indent=2)
        response = (_result(text or "(upstream error)", is_error=True) if is_error
                    else _result(text or "(no output)"))
        # Metering: post-upstream, pre-response, synchronous on purpose (this is
        # the bridge leg only - the native leg below is metered INSIDE
        # _proxy_native, so it is never counted twice).
        _record_stream_usage(user, template.id, instance_key, upstream_name,
                             not is_error, latency_ms)
        return response

    # native runtime (legacy/reference path)
    try:
        # NOTE (metering): no _record_stream_usage here - _proxy_native meters the
        # call itself (it is the same runtime the REST proxy uses), and a second
        # write would double-count every native call.
        status_code, data = await _native_call(template, user, creds, tool_name,
                                               arguments or {}, instance_key)
    except HTTPException as exc:
        return _error_result(str(exc.detail))
    await asyncio.to_thread(_mark_used_sync, user.id, template.id, instance_key)
    text = data if isinstance(data, str) else json.dumps(data, default=str, indent=2)
    if status_code >= 400:
        return _result(f"HTTP {status_code}: {text[:4000]}", is_error=True)
    return _result(text)


# ---------------------------------------------------------------------------
# Streamable-HTTP session manager (stateless: safe behind any routing layer)
# ---------------------------------------------------------------------------
session_manager = StreamableHTTPSessionManager(
    app=server,
    stateless=True,
    json_response=True,
    # This endpoint authenticates every request with a Bearer token (JWT or
    # Tool API Key) - the same model as the REST proxy - so the SDK's
    # cookie-oriented DNS-rebinding Host/Origin checks are not applicable
    # (and would reject legitimate dials through container IPs/proxies).
    security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


# ---------------------------------------------------------------------------
# Auth middleware: resolve the caller, then hand the request to the manager
# ---------------------------------------------------------------------------
class MCPStreamAuthMiddleware:
    """Intercepts /api/mcp/mcp before FastAPI routing: authenticates via the
    shared scoped-user resolver (JWT OR eekey_), exposes the user to the MCP
    handlers through a ContextVar, and 401s with a JSON error otherwise.
    Everything else passes through untouched."""

    def __init__(self, app: Any, manager: StreamableHTTPSessionManager):
        self.app = app
        self.manager = manager

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if (
            scope["type"] == "http"
            and scope["path"] == MCP_STREAM_PATH
            and scope["method"] in ("POST", "GET", "DELETE")
        ):
            user, status_code, detail = await asyncio.to_thread(self._resolve_user_sync, scope)
            if user is None:
                extra_headers = []
                if status_code == 401:
                    # RFC 9728 discovery for MCP clients: name the resource
                    # metadata in WWW-Authenticate so an OAuth-capable client
                    # (Gemini, Claude Desktop, Cursor) can start the flow from
                    # the bare URL. Non-OAuth clients (tool keys) never see
                    # this - their 401s keep the plain JSON detail.
                    extra_headers = [[b"www-authenticate",
                                      f'Bearer resource_metadata="{mcp_oauth.oauth_base_url()}{mcp_oauth_inbound.PRM_PATH}"'.encode("ascii")]]
                await self._send_json(send, status_code, {"detail": detail}, extra_headers)
                return
            # Same per-user budget as the proxy routes: one shared instance,
            # so a client cannot split the budget across the two MCP
            # surfaces (see utils/rate_limit.py).
            try:
                rate_limit.mcp_tool_call_limiter.hit(user.id)
            except rate_limit.McpRateLimited:
                await self._send_json(send, 429, {
                    "detail": "MCP request budget exceeded. Try again in a minute.",
                })
                return
            token = _current_mcp_user.set(user)
            started = False

            async def tracked_send(message: dict) -> None:
                nonlocal started
                if message.get("type") == "http.response.start":
                    started = True
                await send(message)

            try:
                await self.manager.handle_request(scope, receive, tracked_send)
            except Exception:
                # Never let an SDK/transport explosion surface as a bare ASGI
                # crash; if the response has not started, answer with a clean
                # 500 (once streaming started, the only safe exit is this).
                logger.exception(f"mcp-stream: request handling failed for path {MCP_STREAM_PATH}")
                if not started:
                    await self._send_json(send, 500, {"detail": "MCP endpoint internal error."})
            finally:
                _current_mcp_user.reset(token)
            return
        await self.app(scope, receive, send)

    def _resolve_user_sync(self, scope: dict) -> tuple[User | None, int, str]:
        db: Session = SessionLocal()
        try:
            user = _resolve_scoped_user(Request(scope), db)
            # The eekey path COMMITs (last_used_at bump), which EXPIRES the
            # user instance; once we close the session below, any lazy
            # attribute access would raise "not bound to a Session".
            # Materialize all columns now and detach cleanly.
            db.refresh(user)
            db.expunge(user)
            return user, 0, ""
        except HTTPException as exc:
            return None, exc.status_code, str(exc.detail)
        except Exception:
            logger.exception("mcp-stream: auth resolution failed")
            return None, 500, "MCP endpoint internal error."
        finally:
            db.close()

    @staticmethod
    async def _send_json(send: Any, status_code: int, payload: dict, extra_headers: list | None = None) -> None:
        body = json.dumps(payload).encode("utf-8")
        headers = [
            [b"content-type", b"application/json"],
            [b"content-length", str(len(body)).encode()],
        ]
        headers.extend(extra_headers or [])
        await send({
            "type": "http.response.start",
            "status": status_code,
            "headers": headers,
        })
        await send({"type": "http.response.body", "body": body})
