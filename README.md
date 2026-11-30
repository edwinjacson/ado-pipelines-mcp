# ado-pipelines-mcp

An MCP server that lets AI assistants such as Claude Code, Kiro, GitHub Copilot and Claude Desktop read Azure DevOps pipelines, builds and pull requests. The most useful thing it does is explain why a build failed.

Ask your assistant "why did the last site-core build fail?" and it calls `diagnose_build`. The tool returns the failing stage, job and task, just the error lines from that task's log (not 5,000 lines of Maven output), and any known failure pattern with a likely cause and fix. The assistant explains the failure from that evidence, and you don't have to open the pipeline UI and scroll the logs.

## Tools

| Tool | What it returns |
|---|---|
| `list_pipelines` | Pipelines in the project with their ids |
| `recent_builds` | Latest builds, filterable by pipeline and result |
| `diagnose_build` | Failing stage > job > task, error excerpt, matched failure patterns, one-line summary |
| `pipeline_health` | Success rate, median and slowest duration, failed build ids over N days |
| `active_pull_requests` | Open PRs with author, branches and reviewer votes |

**Read-only by design.** Every tool is marked read-only, and the PAT only needs **Build (Read)** and **Code (Read)** scopes. An agent using this server can look, but it cannot queue, cancel or approve anything.

## Failure patterns

`ado_mcp/diagnose.py` recognises the failures that come up most on Java, AEM and container pipelines: no agent in the pool, out of memory (OOMKilled, Java heap, Node heap), dependency resolution, test failures, Java version mismatch, Terraform state lock, certificate and TLS errors, permission denied and timeouts. Adding a pattern takes one line: a regex, a likely cause and a fix.

The pattern matching gives the assistant a strong starting point. The assistant still reads the actual error lines, so it also handles failures no pattern covers.

## Set up

```bash
pip install -e ".[dev]"
pytest
```

Create a PAT in Azure DevOps (User settings → Personal access tokens) with **Build: Read** and **Code: Read**.

**Claude Code**

```bash
claude mcp add ado-pipelines \
  -e ADO_ORG_URL=https://dev.azure.com/your-org -e ADO_PROJECT=your-project -e ADO_PAT=your-pat \
  -- ado-pipelines-mcp
```

**Kiro / Claude Desktop / any MCP client** (`mcp.json`):

```json
{
  "mcpServers": {
    "ado-pipelines": {
      "command": "ado-pipelines-mcp",
      "env": {
        "ADO_ORG_URL": "https://dev.azure.com/your-org",
        "ADO_PROJECT": "your-project",
        "ADO_PAT": "your-pat"
      }
    }
  }
}
```

Then ask things like:
- "Why did the last failed build on site-core-ci fail?"
- "How healthy has the microservices pipeline been over the last 30 days?"
- "Which open PRs are still waiting for a reviewer?"

## Tests

The tests run against a fake Azure DevOps API (`httpx.MockTransport`) with a realistic failed Maven build log, so they need no ADO access. They cover timeline parsing, error extraction, pattern matching, health stats, every MCP tool, read-only annotations, and the error you get with a bad PAT.

## Next

- Compare a failed build's log with the last green build on the same branch.
- Add `flaky_tests`: tests that fail and pass on the same commit.
- Add a release-pipeline view for deployment approvals.
