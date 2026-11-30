import asyncio
import json
from pathlib import Path

import httpx
import pytest

from ado_mcp import server
from ado_mcp.client import AdoClient, AdoConfig, AdoError
from ado_mcp.diagnose import diagnose, error_excerpt, failed_steps, health, match_patterns

FIXTURES = Path(__file__).parent / "fixtures"
LOG = (FIXTURES / "failed_build_log.txt").read_text()

TIMELINE = [
    {"id": "s1", "type": "Stage", "name": "Build", "parentId": None, "result": "failed"},
    {"id": "j1", "type": "Job", "name": "Maven", "parentId": "s1", "result": "failed"},
    {"id": "t0", "type": "Task", "name": "Checkout", "parentId": "j1", "result": "succeeded", "log": {"id": 3}},
    {
        "id": "t1",
        "type": "Task",
        "name": "Maven build",
        "parentId": "j1",
        "result": "failed",
        "log": {"id": 7},
        "issues": [{"type": "error", "message": "Process completed with exit code 1."}],
    },
]
BUILD = {
    "id": 4521,
    "result": "failed",
    "status": "completed",
    "sourceBranch": "refs/heads/feature/hero-cta",
    "definition": {"id": 12, "name": "site-core-ci"},
}


def test_failed_steps_walks_up_to_stage_and_job():
    steps = failed_steps(TIMELINE)
    assert len(steps) == 1
    assert (steps[0].stage, steps[0].job, steps[0].task, steps[0].log_id) == ("Build", "Maven", "Maven build", 7)


def test_error_excerpt_keeps_errors_and_strips_timestamps():
    excerpt = error_excerpt(LOG)
    assert any("HeroModelTest.shouldRenderCtaLink:48" in line for line in excerpt)
    assert not any(line.startswith("2026-") for line in excerpt)
    assert "[INFO] Scanning for projects..." not in excerpt


def test_patterns():
    assert [p["pattern"] for p in match_patterns(LOG)] == ["test_failures"]
    assert match_patterns("##[error]No agent found in pool Default")[0]["pattern"] == "no_agent"
    assert match_patterns("Container killed: OOMKilled")[0]["pattern"] == "out_of_memory"
    assert match_patterns("all good") == []


def test_diagnose_summary():
    result = diagnose(BUILD, TIMELINE, {7: LOG}).to_dict()
    assert result["summary"].startswith("Failed at Build > Maven > Maven build.")
    assert "tests failed" in result["summary"].lower()
    assert result["pipeline"] == "site-core-ci"


def test_health():
    builds = [
        {"id": 1, "status": "completed", "result": "succeeded", "startTime": "2026-11-01T10:00:00Z",
         "finishTime": "2026-11-01T10:10:00Z"},
        {"id": 2, "status": "completed", "result": "failed", "startTime": "2026-11-02T10:00:00Z",
         "finishTime": "2026-11-02T10:30:00Z"},
        {"id": 3, "status": "inProgress"},
    ]  # fmt: skip
    h = health(builds)
    assert h["builds"] == 2 and h["success_rate"] == 0.5
    assert h["slowest_duration_min"] == 30.0 and h["failed_build_ids"] == [2]


# ---- client + MCP tools against a fake Azure DevOps ----


def fake_ado(request: httpx.Request) -> httpx.Response:
    assert request.url.params["api-version"] == "7.1"
    assert request.headers["authorization"].startswith("Basic ")
    path = request.url.path
    if path.endswith("/_apis/build/builds/4521"):
        return httpx.Response(200, json=BUILD)
    if path.endswith("/_apis/build/builds/4521/timeline"):
        return httpx.Response(200, json={"records": TIMELINE})
    if path.endswith("/_apis/build/builds/4521/logs/7"):
        return httpx.Response(200, text=LOG)
    if path.endswith("/_apis/build/builds"):
        return httpx.Response(200, json={"value": [{**BUILD, "buildNumber": "20261120.3"}]})
    if path.endswith("/_apis/pipelines"):
        return httpx.Response(200, json={"value": [{"id": 12, "name": "site-core-ci", "folder": "\\"}]})
    if path.endswith("/_apis/git/pullrequests"):
        return httpx.Response(
            200,
            json={
                "value": [{"pullRequestId": 88, "title": "Hero CTA", "reviewers": [{"displayName": "A", "vote": 10}]}]
            },
        )
    if path.endswith("/_apis/build/builds/999"):
        return httpx.Response(203, text="<html>sign in</html>")
    return httpx.Response(404)


@pytest.fixture
def fake_client(monkeypatch):
    client = AdoClient(AdoConfig("https://dev.azure.com/acme", "web", "pat"), transport=httpx.MockTransport(fake_ado))
    monkeypatch.setattr(server, "_client", lambda: client)
    return client


def call(tool: str, args: dict):
    result = asyncio.run(server.mcp.call_tool(tool, args))
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


def test_tools_are_registered_read_only():
    tools = asyncio.run(server.mcp.list_tools())
    names = {t.name for t in tools}
    assert names == {"list_pipelines", "recent_builds", "diagnose_build", "pipeline_health", "active_pull_requests"}
    assert all(t.annotations.read_only_hint for t in tools)


def test_diagnose_build_tool(fake_client):
    result = call("diagnose_build", {"build_id": 4521})
    assert result["matched_patterns"][0]["pattern"] == "test_failures"
    assert result["failed_steps"][0]["task"] == "Maven build"


def call_list(tool: str, args: dict) -> list[dict]:
    result = asyncio.run(server.mcp.call_tool(tool, args))
    assert not result.is_error, result.content
    return result.structured_content["result"]


def test_list_and_recent_and_prs(fake_client):
    assert call_list("list_pipelines", {}) == [{"id": 12, "name": "site-core-ci", "folder": "\\"}]
    builds = call_list("recent_builds", {"pipeline_id": 12})
    assert builds[0]["number"] == "20261120.3" and builds[0]["result"] == "failed"
    prs = call_list("active_pull_requests", {})
    assert prs[0]["reviewers"] == [{"name": "A", "vote": "approved"}]


def test_bad_pat_gives_clear_error(fake_client):
    with pytest.raises(AdoError, match="PAT"):
        fake_client.get_build(999)


def test_missing_env(monkeypatch):
    for name in ("ADO_ORG_URL", "ADO_PROJECT", "ADO_PAT"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(AdoError, match="ADO_ORG_URL"):
        AdoConfig.from_env()
