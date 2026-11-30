"""MCP server exposing read-only Azure DevOps tools to Claude Code, Kiro, Copilot or any MCP client."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from functools import lru_cache

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from . import __version__
from .client import AdoClient, AdoConfig
from .diagnose import diagnose, health

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)

mcp = MCPServer(
    "ado-pipelines",
    version=__version__,
    instructions=(
        "Read-only access to Azure DevOps pipelines, builds and pull requests. "
        "To explain a failed build, call diagnose_build: it returns the failing step, the error lines "
        "and any known failure pattern. Base your explanation on that evidence and quote the error lines."
    ),
)


@lru_cache(maxsize=1)
def _client() -> AdoClient:
    return AdoClient(AdoConfig.from_env())


def _slim_build(b: dict) -> dict:
    return {
        "id": b["id"],
        "pipeline": (b.get("definition") or {}).get("name"),
        "number": b.get("buildNumber"),
        "status": b.get("status"),
        "result": b.get("result"),
        "branch": b.get("sourceBranch"),
        "requested_for": (b.get("requestedFor") or {}).get("displayName"),
        "finished": b.get("finishTime"),
        "url": ((b.get("_links") or {}).get("web") or {}).get("href"),
    }


@mcp.tool(annotations=READ_ONLY)
def list_pipelines() -> list[dict]:
    """List the pipelines in the project, with their ids."""
    return [{"id": p["id"], "name": p["name"], "folder": p.get("folder")} for p in _client().list_pipelines()]


@mcp.tool(annotations=READ_ONLY)
def recent_builds(pipeline_id: int | None = None, top: int = 10, result: str | None = None) -> list[dict]:
    """Most recent builds, newest first. Optionally filter by pipeline id and by result
    ("succeeded", "failed", "partiallySucceeded", "canceled")."""
    top = max(1, min(top, 50))
    return [_slim_build(b) for b in _client().list_builds(pipeline_id, top=top, result=result)]


@mcp.tool(annotations=READ_ONLY)
def diagnose_build(build_id: int) -> dict:
    """Explain why a build failed: the failing stage, job and task, the relevant error lines from its log,
    and any known failure pattern with a likely cause and suggested fix."""
    client = _client()
    build = client.get_build(build_id)
    timeline = client.get_timeline(build_id)
    logs = {}
    for record in timeline:
        log_id = (record.get("log") or {}).get("id")
        if record.get("type") == "Task" and record.get("result") == "failed" and log_id is not None:
            logs[log_id] = client.get_log(build_id, log_id)
    return diagnose(build, timeline, logs).to_dict()


@mcp.tool(annotations=READ_ONLY)
def pipeline_health(pipeline_id: int, days: int = 14) -> dict:
    """Success rate, median and slowest duration, and failed build ids for a pipeline over the last N days."""
    since = (datetime.now(UTC) - timedelta(days=max(1, min(days, 90)))).isoformat()
    builds = _client().list_builds(pipeline_id, top=200, min_time=since)
    return {"pipeline_id": pipeline_id, "days": days, **health(builds)}


@mcp.tool(annotations=READ_ONLY)
def active_pull_requests(repository: str | None = None, top: int = 20) -> list[dict]:
    """Open pull requests, optionally for one repository, with author, target branch and reviewer votes."""
    vote_names = {10: "approved", 5: "approved with suggestions", 0: "no vote", -5: "waiting", -10: "rejected"}
    prs = _client().list_pull_requests(repository, top=max(1, min(top, 50)))
    return [
        {
            "id": pr["pullRequestId"],
            "title": pr.get("title"),
            "repository": (pr.get("repository") or {}).get("name"),
            "author": (pr.get("createdBy") or {}).get("displayName"),
            "source": pr.get("sourceRefName"),
            "target": pr.get("targetRefName"),
            "created": pr.get("creationDate"),
            "is_draft": pr.get("isDraft", False),
            "reviewers": [
                {"name": r.get("displayName"), "vote": vote_names.get(r.get("vote"), r.get("vote"))}
                for r in pr.get("reviewers") or []
            ],
        }
        for pr in prs
    ]


def main() -> None:
    mcp.run("stdio")


if __name__ == "__main__":
    main()
