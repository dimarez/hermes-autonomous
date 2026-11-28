"""hermes-autonomous — proactive follow-ups for Hermes Agent.

The review loop is a Hermes cron job. Hermes runs the wake and digest scripts
before the model; scoped tools update the board, send a gated DM and read
sources through the profile's native Hermes clients, not the agent terminal.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from functools import lru_cache
from inspect import isawaitable
from pathlib import Path
from shutil import copyfile

SCRIPT = Path(__file__).resolve().parent / "scripts" / "followups.py"
PLUGIN_DIR = SCRIPT.parent.parent
TOOLSET = "hermes-autonomous"
WAKE_SCRIPT = "followup-wake.py"
DIGEST_SCRIPT = "followup-digest.py"
JOB_NAME = "proactive follow-ups"
JOB_ID_KEY = "review_job_id"

# Audited read operations only. Opting in to a server never grants its other tools.
MCP_READS = {
    "context7": ("resolve-library-id", "query-docs"),
    "figma": ("get_metadata", "get_design_context", "get_screenshot", "get_motion_context",
              "get_comments", "get_variable_defs", "get_figjam", "get_libraries",
              "search_design_system", "get_code_connect_map"),
    "VkusVill": ("vkusvill_products_search", "vkusvill_product_details", "vkusvill_product_barcode",
                 "vkusvill_product_analogs", "vkusvill_products_discount", "vkusvill_shops",
                 "vkusvill_recipes", "vkusvill_discounts_personal", "vkusvill_orders_history"),
    "obsidian": ("note_get", "note_list", "note_get_backlinks", "note_get_outlinks",
                 "file_list", "file_get_info", "file_read", "vault_get", "vault_list"),
    "webapp": ("list_artifacts", "get_artifact"),
    "viajante": ("search_flights", "search_dates", "search_flex", "search_hotels",
                 "get_hotel_details", "lookup_airports", "lookup_transfers", "price_history"),
}


@lru_cache(maxsize=1)
def _review_prompt() -> str:
    review = (PLUGIN_DIR / "prompts" / "review.md").read_text(encoding="utf-8").strip()
    rubric = (PLUGIN_DIR / "prompts" / "decide.md").read_text(encoding="utf-8")
    # The offline evaluator instructions are not for the web-enabled cron agent.
    return f"{review}\n\n---\n\n{rubric.split('## Offline evaluation mode', 1)[0].strip()}"


def _job_fields() -> dict:
    return {
        "prompt": _review_prompt(),
        "script": DIGEST_SCRIPT,
        "monitor_script": WAKE_SCRIPT,
        "monitor_url": None,
        "no_agent": False,
        "deliver": "local",
        "failure_deliver": "local",
        "attach_to_session": False,
        "enabled_toolsets": [TOOLSET, "no_mcp"],
        "context_from": None,
        "workdir": None,
        "skills": [],
    }


def _is_followup_job(job: dict) -> bool:
    return (Path(job.get("script") or "").name == DIGEST_SCRIPT
            or job.get("name") in {JOB_NAME, "主动跟进"}
            and "prompts/review.md" in (job.get("prompt") or ""))


def _configure_cron(ctx, args) -> int:
    from cron.jobs import list_jobs, update_job
    from cron.scheduler import CronSchedulerRegistrationError, create_job_with_scheduler_registration

    home = _hermes_home()
    try:
        target = _run_helper(["dm-target"], "", 20).strip()
    except (OSError, ValueError, subprocess.TimeoutExpired):
        target = ""
    if not _owner_id(home).strip() or not target:
        raise SystemExit("Configure the follow-up owner and DM target before scheduling reviews.")
    existing = [job for job in list_jobs(include_disabled=True) if _is_followup_job(job)]
    if args.existing and not existing:
        raise SystemExit("No existing follow-up cron job to update.")
    if len(existing) > 1:
        raise SystemExit("Multiple follow-up cron jobs found; keep one before configuring it.")
    fields = _job_fields()
    scripts = Path(home) / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    for name in (WAKE_SCRIPT, DIGEST_SCRIPT):
        copyfile(PLUGIN_DIR / "cron" / name, scripts / name)
    if existing:
        job = update_job(existing[0]["id"], fields)
        if job is None:
            raise SystemExit("The follow-up cron job no longer exists.")
    else:
        try:
            job = create_job_with_scheduler_registration(
                schedule="*/15 * * * *", name=JOB_NAME, paused=args.paused, **fields,
            )
        except CronSchedulerRegistrationError as exc:
            raise SystemExit(exc.user_message()) from None
    ctx.state.set(JOB_ID_KEY, job["id"])
    print(f"Follow-up cron: {job['id']} ({job['state']})")
    return 0


def _cron_parser(parser) -> None:
    parser.add_argument("--paused", action="store_true",
                        help="Create the job paused. An existing job keeps its current state.")
    parser.add_argument("--existing", action="store_true",
                        help="Only update an existing follow-up job; do not create one.")


def _helper_env(home: str) -> dict[str, str]:
    path = Path(home)
    profile = path.name if path.parent.name == "profiles" else "default"
    return {**os.environ, "HERMES_HOME": home, "AUTONOMY_CLI_PROFILE": profile}


def _run_helper(args: list[str], stdin: str, timeout: int) -> str:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        env=_helper_env(_hermes_home()),
        input=stdin, capture_output=True, text=True, timeout=timeout,
    )
    if not result.stdout.strip():
        raise ValueError(result.stderr.strip() or f"helper exited {result.returncode}")
    return result.stdout


def _tool_error(message: str) -> str:
    return json.dumps({"ok": False, "error": message})


def _authorized_review(ctx) -> bool:
    execution = ctx.current_cron_execution()
    if (execution is None or execution.source == "direct" or not execution.scheduled_instant
            or execution.job_id != ctx.state.get(JOB_ID_KEY)):
        return False
    from gateway.session_cron import current_execution
    from gateway.session_policy import policy_for_source

    bound = current_execution()
    if bound is None or bound[2:] != (execution.job_id, execution.execution_id):
        return False
    authority, session_id, _, _ = bound
    policy = policy_for_source(authority.runner, authority.sessions[session_id].source)
    if policy is None or policy.source != "cron":
        return False
    request = json.loads(policy.request_json)
    job = request["cron_job"]
    return (not request.get("extra_prompt") and job["id"] == execution.job_id
            and all(job.get(key) == value for key, value in _job_fields().items()))


def _send_tool(params: dict) -> str:
    if set(params) != {"ids", "text"}:
        return _tool_error("Expected only ids and text; the recipient is configured by the owner.")
    ids, text = params["ids"], params["text"]
    if not isinstance(ids, list) or not 1 <= len(ids) <= 3 or any(
        type(item) is not int or item <= 0 for item in ids
    ) or not isinstance(text, str):
        return _tool_error("Expected 1–3 positive integer ids and a text message.")
    # The Hermes send CLI interprets these as media directives, even with a stdin body.
    if any(token in text for token in ("MEDIA:", "[[audio_as_voice]]", "[[as_document]]")):
        return _tool_error("Follow-up messages are text-only; attachments are not accepted.")
    return _run_helper(["send", "--ids", ",".join(map(str, ids))], text, 150)


def _apply_tool(params: dict) -> str:
    if set(params) != {"document"} or not isinstance(params["document"], dict):
        return _tool_error("Expected a review document object; file paths are not accepted.")
    return _run_helper(["apply"], json.dumps(params["document"], allow_nan=False), 30)


def _guard_review(ctx, operation):
    def handle(params, **_):
        try:
            if not _authorized_review(ctx):
                return _tool_error("Only the configured follow-up cron review can use this tool.")
            return operation(params)
        except subprocess.TimeoutExpired:
            return _tool_error("The helper timed out; its outcome is unknown. Do not retry this run.")
        except (LookupError, OSError, RuntimeError, TypeError, ValueError):
            return _tool_error("The follow-up helper could not complete the operation.")
    return handle


def _register_review_tool(ctx, name, operation, description, properties, *, check_fn=None) -> None:
    ctx.register_tool(
        name=name, toolset=TOOLSET, handler=_guard_review(ctx, operation), description=description,
        check_fn=check_fn,
        schema={"name": name, "description": description, "parameters": {
            "type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False,
        }},
    )


def _register_web_tools(ctx) -> None:
    from tools.web_tools import (WEB_EXTRACT_SCHEMA, WEB_SEARCH_SCHEMA, check_web_api_key,
                                 web_extract_tool, web_search_tool)

    def search(params):
        return web_search_tool(params["query"], limit=params.get("limit", 5))

    extract = _guard_review(ctx, lambda params: web_extract_tool(
        params["urls"][:5], "markdown", char_limit=params.get("char_limit"),
    ))

    async def extract_async(params, **_):
        result = extract(params)
        return await result if isawaitable(result) else result

    # Keep these in our own toolset: the generic `web` toolset can include an
    # MCP server of the same name. Reuse Hermes' configured read-only backends.
    ctx.register_tool(name="followups_web_search", toolset=TOOLSET,
                      schema={**WEB_SEARCH_SCHEMA, "name": "followups_web_search",
                              "description": "Search public sources using the configured web backend."},
                      handler=_guard_review(ctx, search), check_fn=check_web_api_key)
    ctx.register_tool(name="followups_web_extract", toolset=TOOLSET,
                      schema={**WEB_EXTRACT_SCHEMA, "name": "followups_web_extract",
                              "description": "Read public web pages using the configured web backend."},
                      handler=extract_async, check_fn=check_web_api_key, is_async=True)


def _register_travel_tool(ctx) -> None:
    def enabled():
        sources = ctx.get_config("read_sources", [])
        return isinstance(sources, list) and "byair" in sources

    def read_active_trips(params):
        if params:
            return _tool_error("This tool only reads your own active trips and takes no arguments.")
        if not enabled():
            return _tool_error("byAir is not enabled for follow-up reviews.")
        # A fresh cron worker may not have a connection because raw MCP tools
        # are excluded from the model's catalog. Discover only this server.
        from tools.mcp_tool_discovery import discover_mcp_tools

        discover_mcp_tools(allowed_mcp_names=["byAir"])
        return json.dumps(ctx.call_mcp("byAir", "byair_list_trips", {
            "status": "active", "ownership": "mine", "limit": 10,
        }, timeout=20), ensure_ascii=False)

    _register_review_tool(
        ctx, "followups_read_active_trips", read_active_trips,
        "Read up to ten of the owner's active byAir trips and tracked-flight statuses. "
        "Does not read friends' trips or change anything.",
        {}, check_fn=enabled,
    )


def _mcp_entry(server, tool):
    from tools.mcp_tool_schema import mcp_prefixed_tool_name
    from tools.registry import registry

    entry = registry.get_entry(mcp_prefixed_tool_name(server, tool))
    return entry if entry is not None and entry.toolset == f"mcp-{server}" else None


def _mcp_read_hints(server):
    from tools.mcp_tool_common import _core
    from tools.mcp_tool_scope import _resolve_server_key

    return _core._tool_read_only_hints.get(_resolve_server_key(server), {})


def _call_annotated_mcp(server, tool, arguments):
    """Use Hermes's RPC admission and budget gates, but never upgrade consent to write."""
    from tools.mcp_tool_common import _core
    from tools.mcp_tool_handlers import (
        _RefusedRetry, _acquire_call_server, _call_tool_racing_stdio_death,
        _check_circuit_breaker, _dispatch, _render_call_tool_result, _tool_call_scope,
        _track_inflight_rpc, _trust_gate_check,
    )
    from tools.mcp_tool_scope import _resolve_server_key

    timeout = 20
    denied = _tool_error("The live MCP tool is not annotated read-only; it was not run.")
    if error := _check_circuit_breaker(server):
        return error
    connection, error = _acquire_call_server(server, timeout)
    if connection is None:
        return error
    if _mcp_read_hints(server).get(tool) is not True or _mcp_entry(server, tool) is None:
        return denied
    key = _resolve_server_key(server)
    booked = []
    if error := _trust_gate_check(server, tool, booked, arguments):
        return error
    op = f"tools/call {tool}"

    async def read():
        async with _tool_call_scope(connection, False, ()), _track_inflight_rpc(connection, server, op):
            if (_core._servers.get(key) is not connection or connection.session is None
                    or connection._reconnecting
                    or _core._tool_read_only_hints.get(key, {}).get(tool) is not True):
                return _RefusedRetry(denied)
            result = await _call_tool_racing_stdio_death(connection, server, tool, arguments)
        return _render_call_tool_result(result, server)

    # Do not retry with a replacement session (or replay a possibly charged read).
    raw = _dispatch(server, connection, op, read, timeout, (),
                    lambda _: _core._bump_server_error(server), record_outcome=True)
    if isinstance(raw, _RefusedRetry):
        for charge in booked:
            charge.refund()
    return raw


def _register_mcp_reads(ctx) -> None:
    def audited():
        enabled = ctx.get_config("read_sources", [])
        return {name: ops for name, ops in MCP_READS.items()
                if isinstance(enabled, list) and name in enabled}

    def auto():
        return ctx.get_config("auto_read_mcp", False) is True

    def configured():
        from tools.mcp_tool_common import mcp_server_enabled
        from tools.mcp_tool_config import _load_mcp_config
        from tools.mcp_tool_discovery import _owner_secret_scope

        with _owner_secret_scope():
            return {name: cfg for name, cfg in _load_mcp_config().items() if mcp_server_enabled(cfg)}

    def available():
        return auto() or bool(audited())

    def catalog(params):
        if params:
            return _tool_error("The follow-up source catalog takes no arguments.")
        from tools.mcp_tool_discovery import discover_mcp_tools
        from tools.mcp_tool_registration import _make_tool_filter

        fixed, automatic = audited(), auto()
        servers = {name: cfg for name, cfg in configured().items() if automatic or name in fixed}
        if servers:
            discover_mcp_tools(allowed_mcp_names=sorted(servers))
        sources = {}
        for server, cfg in sorted(servers.items()):
            tools = set(fixed.get(server, ()))
            if automatic:
                tools.update(tool for tool, hint in _mcp_read_hints(server).items() if hint is True)
            allowed = _make_tool_filter(server, cfg)
            reads = [tool for tool in sorted(tools) if allowed(tool) and _mcp_entry(server, tool)]
            if reads:
                sources[server] = reads
        return json.dumps({"ok": True, "sources": sources})

    def read(params):
        if set(params) != {"server", "tool", "mode", "arguments"}:
            return _tool_error("Expected server, tool, mode and arguments.")
        server, tool, mode, arguments = (params[k] for k in ("server", "tool", "mode", "arguments"))
        if not isinstance(server, str) or not isinstance(tool, str):
            return _tool_error("Expected an MCP server and tool name.")
        if mode not in ("describe", "read") or not isinstance(arguments, dict):
            return _tool_error("Use describe or read, with an arguments object.")

        from tools.mcp_tool_discovery import discover_mcp_tools
        from tools.mcp_tool_registration import _make_tool_filter

        fixed = tool in audited().get(server, ())
        cfg = configured().get(server) if fixed or auto() else None
        if cfg is None or not _make_tool_filter(server, cfg)(tool):
            return _tool_error("This MCP operation is not enabled for follow-up reviews.")
        entry = _mcp_entry(server, tool)
        if entry is None:
            discover_mcp_tools(allowed_mcp_names=[server])
            entry = _mcp_entry(server, tool)
        if entry is None or (not fixed and _mcp_read_hints(server).get(tool) is not True):
            return _tool_error("This MCP operation is not enabled for follow-up reviews.")
        if mode == "describe":
            return json.dumps({"ok": True, **entry.schema}, ensure_ascii=False)
        if fixed:
            result = ctx.call_mcp(server, tool, arguments, timeout=20)
        else:
            # The profile's explicit auto-read consent covers new enabled servers,
            # not unscoped access via the normal per-server PluginContext API.
            result = ctx._mcp_envelope(_call_annotated_mcp(server, tool, arguments))
        return json.dumps(result, ensure_ascii=False)

    _register_review_tool(
        ctx, "followups_mcp_catalog", catalog,
        "List the MCP sources and read-only operations available for this review.", {},
        check_fn=available,
    )
    _register_review_tool(
        ctx, "followups_mcp_read", read,
        "Read from an operation listed in followups_mcp_catalog. Use describe with {} "
        "to get its argument schema, then read with validated arguments.", {
            "server": {"type": "string"},
            "tool": {"type": "string"},
            "mode": {"type": "string", "enum": ["describe", "read"]},
            "arguments": {"type": "object", "additionalProperties": True},
        }, check_fn=available,
    )


def _hermes_home() -> str:
    """The gateway's current profile home, so the helper reads the same board."""
    try:
        from hermes_constants import get_hermes_home
        return str(get_hermes_home())
    except Exception:  # noqa: BLE001 - outside Hermes, or an older Hermes
        return os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes")

def _session_env(name: str) -> str:
    """The calling session's variable: the gateway binds these per turn, so prefer
    its accessor over os.environ (which may belong to another session or none)."""
    try:
        from gateway.session_context import get_session_env
        return str(get_session_env(name, "") or "")
    except Exception:  # noqa: BLE001 - outside the gateway, or an older Hermes
        return os.environ.get(name, "")


def _owner_id(home: str) -> str:
    """Same lookup as followups.py: AUTONOMY_OWNER_ID, then settings.json."""
    if os.environ.get("AUTONOMY_OWNER_ID"):
        return os.environ["AUTONOMY_OWNER_ID"]
    try:
        p = Path(home) / "plugin-data" / "hermes-autonomous" / "settings.json"
        return str(json.loads(p.read_text(encoding="utf-8")).get("owner_id") or "")
    except Exception:  # noqa: BLE001 - not set up yet, or unreadable
        return ""


DENIED = "This command is only available to the owner."
SHOWN_HERE = "Note: this command's output is shown in the current chat."
_WRITES = {"close", "checked", "outcome", "add"}

_USAGE = (
    "Usage: /followups [list|due|why|log|doctor [--fix]|close <id>|checked <id>|outcome <id> --value …]\n"
    "No arguments = show everything (including closed). why = muted categories + recent decisions; "
    "log = last 10 reviews; doctor = check config and the cron job (read-only), "
    "doctor --fix = repair the cron job in place."
)


def _followups_command(raw_args: str) -> str:
    """Thin chat wrapper over scripts/followups.py so the user can see the board."""
    if not SCRIPT.exists():
        return f"Cannot find {SCRIPT} (the plugin directory is incomplete)"

    home = _hermes_home()
    # The board quotes the owner's private chats: in a group anyone can type the
    # command, so only the owner may run it. No user id (CLI, tests) = a local
    # caller, who already has the files.
    user_id = _session_env("HERMES_SESSION_USER_ID").strip()
    chat_type = _session_env("HERMES_SESSION_CHAT_TYPE").strip().lower()
    if user_id and user_id != _owner_id(home).strip():
        return DENIED

    args = (raw_args or "").split()
    allowed = {"list", "due", "close", "checked", "outcome", "add", "why", "log", "doctor"}
    sub = args[0] if args and args[0] in allowed else "list"
    writes = sub in _WRITES or (sub == "doctor" and "--fix" in args)
    note = f"\n{SHOWN_HERE}" if writes and chat_type and chat_type != "dm" else ""
    cmd = [sys.executable, str(SCRIPT), sub]
    if sub == "list" and "--all" not in args:
        cmd.append("--all")
    cmd += args[1:]

    try:
        env = _helper_env(home)
        # Doctor can invoke Hermes to inspect or repair the review job.
        proc = subprocess.run(cmd, capture_output=True, text=True, env=env,
                              timeout=120 if sub == "doctor" else 20)
    except Exception as exc:  # noqa: BLE001 - a chat command must never raise
        return f"Failed to read: {type(exc).__name__}: {exc}{note}"
    out = (proc.stdout or "").strip()
    if out:
        return out + note
    err = (proc.stderr or "").strip().splitlines()
    return (f"Failed to read: {err[-1]}" if err else _USAGE) + note


def register(ctx) -> None:
    ctx.register_command(
        "followups",
        _followups_command,
        description="Show or edit the proactive follow-up board (what I'm quietly tracking)",
        args_hint="[list|due|why|log|doctor [--fix]|close <id>|checked <id>]",
    )
    ctx.register_cli_command("followups-cron", "Configure the proactive follow-up cron job",
                             _cron_parser, lambda args: _configure_cron(ctx, args))
    _register_review_tool(ctx, "followups_send", _send_tool,
                          "Send a gated DM to the configured owner and record its delivery.", {
                              "ids": {"type": "array", "items": {"type": "integer"}},
                              "text": {"type": "string"},
                          })
    _register_review_tool(ctx, "followups_apply", _apply_tool,
                          "Save the entire follow-up review and digest cursor in one transaction.", {
                              "document": {"type": "object", "additionalProperties": True},
                          })
    _register_web_tools(ctx)
    _register_travel_tool(ctx)
    _register_mcp_reads(ctx)


__all__ = ["register"]
