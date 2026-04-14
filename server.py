#!/usr/bin/env python3
"""
TeamCity MCP Server
-------------------
Exposes TeamCity pipeline data to Claude via the Model Context Protocol.

Per-project configuration is read from .tc-config.json in the project
directory (or any parent). The TC_ACCESS_TOKEN env var supplies the
Bearer token (never put it in .tc-config.json).

Usage (stdio transport, for Claude Desktop / VS Code MCP extension):
    TC_ACCESS_TOKEN=xxx python server.py [--project-dir /path/to/project]

Or install via pyproject.toml and run:
    TC_ACCESS_TOKEN=xxx tc-mcp [--project-dir /path/to/project]
"""

import argparse
import sys
import textwrap
import json

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import Tool, TextContent

from tc_client import TCClient, TCError
from tc_config import TCConfig


# ------------------------------------------------------------------ #
# Bootstrap
# ------------------------------------------------------------------ #

def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="TeamCity MCP Server")
    p.add_argument(
        "--project-dir",
        default=None,
        help="Path to the project directory that contains .tc-config.json "
             "(defaults to cwd)",
    )
    return p.parse_args()


def _build_client(cfg: TCConfig) -> TCClient:
    if not cfg.token:
        print(
            "ERROR: TC_ACCESS_TOKEN environment variable is not set.",
            file=sys.stderr,
        )
        sys.exit(1)
    return TCClient(cfg.tc_url, cfg.token)


# ------------------------------------------------------------------ #
# Tool definitions
# ------------------------------------------------------------------ #

TOOLS: list[Tool] = [
    Tool(
        name="tc_get_config",
        description=(
            "Return the current TeamCity configuration for this project "
            "(TC URL, project ID, default branch). Useful to confirm the "
            "MCP server is pointed at the right project before doing anything else."
        ),
        inputSchema={"type": "object", "properties": {}, "required": []},
    ),
    Tool(
        name="tc_get_project",
        description=(
            "Fetch metadata for a TeamCity project: its name, description, "
            "direct sub-projects, and build configurations."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {
                    "type": "string",
                    "description": "TeamCity project ID. Omit to use the project configured in .tc-config.json.",
                }
            },
            "required": [],
        },
    ),
    Tool(
        name="tc_get_subprojects",
        description="List direct sub-projects of a TeamCity project.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {
                    "type": "string",
                    "description": "Parent project ID. Omit to use the configured project.",
                }
            },
            "required": [],
        },
    ),
    Tool(
        name="tc_get_build_types",
        description=(
            "List all build configurations (build types) in a project. "
            "Returns their IDs and names — you need the ID to query builds."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {
                    "type": "string",
                    "description": "Project ID. Omit to use the configured project.",
                }
            },
            "required": [],
        },
    ),
    Tool(
        name="tc_get_branches",
        description="List branches that have at least one build in a project.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {
                    "type": "string",
                    "description": "Project ID. Omit to use the configured project.",
                }
            },
            "required": [],
        },
    ),
    Tool(
        name="tc_get_builds",
        description=(
            "Query recent builds for a project or specific build configuration, "
            "optionally filtered by branch and/or status."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {
                    "type": "string",
                    "description": "Project ID to search across all its build types. "
                                   "Omit to use the configured project.",
                },
                "build_type_id": {
                    "type": "string",
                    "description": "Narrow results to a specific build configuration ID.",
                },
                "branch": {
                    "type": "string",
                    "description": "Filter by branch name (e.g. 'main', 'feature/foo').",
                },
                "status": {
                    "type": "string",
                    "enum": ["SUCCESS", "FAILURE", "ERROR", "UNKNOWN"],
                    "description": "Filter by build status.",
                },
                "count": {
                    "type": "integer",
                    "default": 10,
                    "description": "Maximum number of builds to return (default 10, max 100).",
                },
            },
            "required": [],
        },
    ),
    Tool(
        name="tc_get_latest_build",
        description=(
            "Return the single most-recent build on a given branch. "
            "Handy to quickly check whether the last push passed or failed."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "branch": {
                    "type": "string",
                    "description": "Branch name. Omit to use the default branch from .tc-config.json.",
                },
                "build_type_id": {
                    "type": "string",
                    "description": "Limit to a specific build configuration. "
                                   "Omit to search across the whole project.",
                },
                "project_id": {
                    "type": "string",
                    "description": "Project ID. Omit to use the configured project.",
                },
            },
            "required": [],
        },
    ),
    Tool(
        name="tc_get_build_detail",
        description="Fetch full detail for a single build by its numeric ID.",
        inputSchema={
            "type": "object",
            "properties": {
                "build_id": {
                    "type": ["integer", "string"],
                    "description": "The numeric build ID (e.g. 123456).",
                }
            },
            "required": ["build_id"],
        },
    ),
    Tool(
        name="tc_get_build_log",
        description=(
            "Download the full plain-text build log for a build. "
            "WARNING: logs can be very large. Prefer tc_get_build_log_tail for "
            "failed builds unless you need the complete output."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "build_id": {
                    "type": ["integer", "string"],
                    "description": "The numeric build ID.",
                }
            },
            "required": ["build_id"],
        },
    ),
    Tool(
        name="tc_get_build_log_tail",
        description=(
            "Return the last N lines of a build log. "
            "Much cheaper than downloading the full log — "
            "good first step when a build fails."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "build_id": {
                    "type": ["integer", "string"],
                    "description": "The numeric build ID.",
                },
                "lines": {
                    "type": "integer",
                    "default": 200,
                    "description": "How many tail lines to return (default 200).",
                },
            },
            "required": ["build_id"],
        },
    ),
    Tool(
        name="tc_get_build_problems",
        description=(
            "Return the structured list of build problems (failure reasons) "
            "reported by TeamCity for a build. Faster than reading the full log."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "build_id": {
                    "type": ["integer", "string"],
                    "description": "The numeric build ID.",
                }
            },
            "required": ["build_id"],
        },
    ),
    Tool(
        name="tc_get_build_test_failures",
        description=(
            "Return the list of failed test occurrences for a build, "
            "including test name and failure details."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "build_id": {
                    "type": ["integer", "string"],
                    "description": "The numeric build ID.",
                }
            },
            "required": ["build_id"],
        },
    ),
    Tool(
        name="tc_get_build_statistics",
        description=(
            "Return numeric statistics for a build: duration, queue wait time, "
            "artifact size, etc."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "build_id": {
                    "type": ["integer", "string"],
                    "description": "The numeric build ID.",
                }
            },
            "required": ["build_id"],
        },
    ),
    Tool(
        name="tc_get_build_status",
        description=(
            "Lightweight status check for a single build: state (queued/running/finished), "
            "status (SUCCESS/FAILURE), percent complete, and elapsed time. "
            "Use this when polling a running build — much cheaper than fetching full detail."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "build_id": {
                    "type": ["integer", "string"],
                    "description": "The numeric build ID.",
                }
            },
            "required": ["build_id"],
        },
    ),
    Tool(
        name="tc_wait_for_build",
        description=(
            "Block and wait until a build finishes, then return its final status. "
            "The server polls TeamCity internally using the build's estimated finish time "
            "so it wakes up at the right moment — no manual polling needed. "
            "Use this after pushing code or triggering a build. "
            "When it returns, call tc_diagnose_failure if status is FAILURE, "
            "or tc_rerun_build if agent_failure was detected."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "build_id": {
                    "type": ["integer", "string"],
                    "description": "The numeric build ID to wait for.",
                },
                "timeout_minutes": {
                    "type": "integer",
                    "default": 60,
                    "description": "Give up after this many minutes (default 60).",
                },
            },
            "required": ["build_id"],
        },
    ),
    Tool(
        name="tc_get_build_changes",
        description=(
            "Return the VCS commits included in a build: author, timestamp, commit message. "
            "Useful for identifying who introduced a failure."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "build_id": {
                    "type": ["integer", "string"],
                    "description": "The numeric build ID.",
                }
            },
            "required": ["build_id"],
        },
    ),
    Tool(
        name="tc_trigger_build",
        description=(
            "Trigger a new build by adding it to the TeamCity build queue. "
            "Use this when an agent failure was detected and a plain retry is needed, "
            "or to manually kick off a build on a specific branch."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "build_type_id": {
                    "type": "string",
                    "description": "The build configuration ID to run (e.g. 'MyProject_Build').",
                },
                "branch": {
                    "type": "string",
                    "description": "Branch to build. Omit to use the build type's default branch.",
                },
                "comment": {
                    "type": "string",
                    "description": "Optional comment shown in the TC build history.",
                },
                "parameters": {
                    "type": "object",
                    "description": "Optional build parameters as key-value pairs.",
                    "additionalProperties": {"type": "string"},
                },
            },
            "required": ["build_type_id"],
        },
    ),
    Tool(
        name="tc_rerun_build",
        description=(
            "Retrigger a build using the same build configuration and branch as an existing build. "
            "The go-to tool when tc_diagnose_failure reports agent_failure=true."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "build_id": {
                    "type": ["integer", "string"],
                    "description": "ID of the build to rerun.",
                },
                "comment": {
                    "type": "string",
                    "description": "Optional comment for the new build.",
                },
            },
            "required": ["build_id"],
        },
    ),
    Tool(
        name="tc_diagnose_failure",
        description=(
            "One-shot failure diagnosis: fetches build problems, test failures, "
            "and the last 300 lines of the build log for a failed build. "
            "Use this as the first tool when investigating a broken build."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "build_id": {
                    "type": ["integer", "string"],
                    "description": "The numeric build ID.",
                }
            },
            "required": ["build_id"],
        },
    ),
]


# ------------------------------------------------------------------ #
# Tool handler
# ------------------------------------------------------------------ #

# Agent-failure keywords found in TC problem types or log output
_AGENT_FAILURE_PROBLEM_TYPES = {
    "FAILED_TO_START",
    "AGENT_DISCONNECTED",
}
_AGENT_FAILURE_LOG_PATTERNS = [
    "agent disconnected",
    "build agent became not available",
    "agent has disconnected",
    "failed to start",
    "infrastructure problem",
    "no available and compatible agents",
    "could not reserve an agent",
    "agent is not responding",
    "lost connection to agent",
]


def _is_agent_failure(problems: list[dict], log_tail: str) -> bool:
    """Return True if the failure looks like a TC agent/infra issue rather than a code problem."""
    for p in problems:
        if p.get("type", "") in _AGENT_FAILURE_PROBLEM_TYPES:
            return True
        details = p.get("details", "").lower()
        if any(kw in details for kw in _AGENT_FAILURE_LOG_PATTERNS):
            return True
    log_lower = log_tail.lower()
    return any(kw in log_lower for kw in _AGENT_FAILURE_LOG_PATTERNS)


def _json_text(data) -> list[TextContent]:
    return [TextContent(type="text", text=json.dumps(data, indent=2, default=str))]


def _text(msg: str) -> list[TextContent]:
    return [TextContent(type="text", text=msg)]


def make_handler(cfg: TCConfig, client: TCClient):
    async def call_tool(name: str, arguments: dict):
        try:
            return await _dispatch(name, arguments, cfg, client)
        except TCError as e:
            return _text(f"TeamCity API error: {e}")
        except Exception as e:
            return _text(f"Unexpected error: {e}")

    return call_tool


async def _dispatch(name: str, args: dict, cfg: TCConfig, client: TCClient):
    def project_id() -> str:
        pid = args.get("project_id") or cfg.project_id
        if not pid:
            raise ValueError(
                "No project_id provided and none configured in .tc-config.json. "
                "Either pass project_id or create .tc-config.json with 'project_id'."
            )
        return pid

    if name == "tc_get_config":
        return _json_text(cfg.as_dict())

    elif name == "tc_get_project":
        return _json_text(client.get_project(project_id()))

    elif name == "tc_get_subprojects":
        subs = client.get_subprojects(project_id())
        return _json_text(subs)

    elif name == "tc_get_build_types":
        bts = client.get_build_types(project_id())
        return _json_text(bts)

    elif name == "tc_get_branches":
        branches = client.get_branches(project_id())
        return _json_text(branches)

    elif name == "tc_get_builds":
        count = min(int(args.get("count", 10)), 100)
        builds = client.get_builds(
            project_id=args.get("project_id") or cfg.project_id,
            build_type_id=args.get("build_type_id"),
            branch=args.get("branch"),
            count=count,
            status=args.get("status"),
        )
        return _json_text(builds)

    elif name == "tc_get_latest_build":
        branch = args.get("branch") or cfg.default_branch
        build = client.get_latest_build_on_branch(
            project_id=args.get("project_id") or cfg.project_id or "",
            branch=branch,
            build_type_id=args.get("build_type_id"),
        )
        if build is None:
            return _text(f"No builds found on branch '{branch}'.")
        return _json_text(build)

    elif name == "tc_get_build_detail":
        return _json_text(client.get_build(args["build_id"]))

    elif name == "tc_get_build_log":
        log = client.get_build_log(args["build_id"])
        return _text(log)

    elif name == "tc_get_build_log_tail":
        lines = int(args.get("lines", 200))
        tail = client.get_build_log_tail(args["build_id"], lines)
        return _text(tail)

    elif name == "tc_get_build_problems":
        problems = client.get_build_problems(args["build_id"])
        if not problems:
            return _text("No build problems recorded for this build.")
        return _json_text(problems)

    elif name == "tc_get_build_test_failures":
        failures = client.get_build_test_failures(args["build_id"])
        if not failures:
            return _text("No test failures recorded for this build.")
        return _json_text(failures)

    elif name == "tc_get_build_statistics":
        stats = client.get_build_statistics(args["build_id"])
        return _json_text(stats)

    elif name == "tc_get_build_status":
        data = client.get_build_status(args["build_id"])
        state = data.get("state", "unknown")
        status = data.get("status", "")
        pct = data.get("percentageComplete")
        progress = f" ({pct}% complete)" if pct and state == "running" else ""
        summary = (
            f"Build #{data.get('number')} | state={state}{progress} | "
            f"status={status or '(in progress)'} | "
            f"config={data.get('buildTypeId')} | branch={data.get('branchName')}\n"
            f"URL: {data.get('webUrl')}"
        )
        return _text(summary)

    elif name == "tc_wait_for_build":
        timeout_seconds = int(args.get("timeout_minutes", 60)) * 60
        build_id = args["build_id"]
        try:
            final = client.wait_for_build(build_id, timeout_seconds=timeout_seconds)
        except TimeoutError as e:
            return _text(str(e))
        state = final.get("state")
        status = final.get("status", "")
        elapsed = final.get("elapsedSeconds") or 0
        mins, secs = divmod(int(elapsed), 60)
        duration = f"{mins}m {secs}s" if mins else f"{secs}s"
        summary = (
            f"Build #{final.get('number')} finished.\n"
            f"Status: {status} | Duration: {duration}\n"
            f"Branch: {final.get('branchName')} | Config: {final.get('buildTypeId')}\n"
            f"URL: {final.get('webUrl')}\n"
        )
        if status == "FAILURE":
            summary += "\nBuild FAILED. Run tc_diagnose_failure to find out why."
        elif status == "SUCCESS":
            summary += "\nBuild passed."
        return _text(summary)

    elif name == "tc_get_build_changes":
        changes = client.get_build_changes(args["build_id"])
        if not changes:
            return _text("No VCS changes found for this build.")
        lines = []
        for c in changes:
            comment = (c.get("comment") or "").strip().splitlines()[0][:120]
            lines.append(
                f"  {c.get('version', '')[:10]}  {c.get('username')}  "
                f"{c.get('date', '')}  {comment}"
            )
        return _text(f"Changes in build ({len(changes)}):\n" + "\n".join(lines))

    elif name == "tc_trigger_build":
        queued = client.trigger_build(
            build_type_id=args["build_type_id"],
            branch=args.get("branch"),
            parameters=args.get("parameters"),
            comment=args.get("comment"),
        )
        build_id = queued.get("id")
        web_url = queued.get("webUrl", "")
        return _text(
            f"Build queued successfully.\n"
            f"Build ID: {build_id}\n"
            f"Config: {queued.get('buildTypeId', {}).get('id') if isinstance(queued.get('buildTypeId'), dict) else queued.get('buildTypeId')}\n"
            f"Branch: {queued.get('branchName')}\n"
            f"URL: {web_url}\n\n"
            f"Use tc_get_build_status(build_id={build_id}) to monitor progress."
        )

    elif name == "tc_rerun_build":
        queued = client.rerun_build(
            build_id=args["build_id"],
            comment=args.get("comment"),
        )
        build_id = queued.get("id")
        return _text(
            f"Build requeued successfully.\n"
            f"New Build ID: {build_id}\n"
            f"URL: {queued.get('webUrl')}\n\n"
            f"Use tc_get_build_status(build_id={build_id}) to monitor progress."
        )

    elif name == "tc_diagnose_failure":
        build_id = args["build_id"]
        result: dict = {}

        # Build overview
        try:
            detail = client.get_build(build_id)
            result["build"] = {
                "id": detail.get("id"),
                "number": detail.get("number"),
                "status": detail.get("status"),
                "statusText": detail.get("statusText"),
                "state": detail.get("state"),
                "branchName": detail.get("branchName"),
                "buildTypeId": detail.get("buildTypeId"),
                "startDate": detail.get("startDate"),
                "finishDate": detail.get("finishDate"),
                "webUrl": detail.get("webUrl"),
            }
        except TCError as e:
            result["build_error"] = str(e)

        # Build problems
        try:
            result["problems"] = client.get_build_problems(build_id)
        except TCError as e:
            result["problems_error"] = str(e)

        # Test failures
        try:
            result["test_failures"] = client.get_build_test_failures(build_id)
        except TCError as e:
            result["test_failures_error"] = str(e)

        # Log tail
        try:
            result["log_tail_300_lines"] = client.get_build_log_tail(build_id, 300)
        except TCError as e:
            result["log_tail_error"] = str(e)

        # Detect agent-related failures
        agent_failure = _is_agent_failure(
            result.get("problems", []),
            result.get("log_tail_300_lines", ""),
        )
        result["agent_failure"] = agent_failure

        # Format as readable text
        text_parts = []
        b = result.get("build", {})
        if b:
            text_parts.append(
                f"Build #{b.get('number')} | Status: {b.get('status')} | "
                f"Branch: {b.get('branchName')} | Config: {b.get('buildTypeId')}\n"
                f"Status text: {b.get('statusText')}\n"
                f"URL: {b.get('webUrl')}"
            )

        if agent_failure:
            text_parts.append(
                "\n⚠️  AGENT FAILURE DETECTED — this looks like an infrastructure/agent "
                "issue, not a code problem. Use tc_rerun_build to retry."
            )

        problems = result.get("problems", [])
        if problems:
            text_parts.append("\n=== BUILD PROBLEMS ===")
            for p in problems:
                text_parts.append(f"  [{p.get('type')}] {p.get('details', '')[:500]}")

        test_failures = result.get("test_failures", [])
        if test_failures:
            text_parts.append(f"\n=== TEST FAILURES ({len(test_failures)}) ===")
            for t in test_failures[:20]:
                text_parts.append(
                    f"  FAIL: {t.get('name')}\n"
                    f"        {str(t.get('details', ''))[:300]}"
                )
            if len(test_failures) > 20:
                text_parts.append(f"  ... and {len(test_failures) - 20} more")

        log_tail = result.get("log_tail_300_lines", "")
        if log_tail:
            text_parts.append("\n=== LAST 300 LINES OF BUILD LOG ===")
            text_parts.append(log_tail)

        return _text("\n".join(text_parts))

    else:
        return _text(f"Unknown tool: {name}")


# ------------------------------------------------------------------ #
# Entry point
# ------------------------------------------------------------------ #

async def _run(project_dir: str | None):
    cfg = TCConfig(project_dir)
    client = _build_client(cfg)

    app = Server("teamcity-mcp")

    @app.list_tools()
    async def list_tools():
        return TOOLS if cfg.project_id else []

    @app.call_tool()
    async def call_tool(name: str, arguments: dict):
        handler = make_handler(cfg, client)
        return await handler(name, arguments)

    async with stdio_server() as (read_stream, write_stream):
        await app.run(read_stream, write_stream, app.create_initialization_options())


def main():
    import asyncio
    args = _parse_args()
    asyncio.run(_run(args.project_dir))


if __name__ == "__main__":
    main()
