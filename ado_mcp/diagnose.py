"""Turn a failed build's timeline and logs into a short, structured diagnosis.

The assistant calling the tool does the final reasoning. This module's job is to hand it the right
evidence: which step failed, the error lines (not 5,000 lines of log), and any known failure pattern.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime

# Known failure patterns seen on AEM, Java and container pipelines.
# Each one: (name, regex, likely cause, suggested fix).
KNOWN_PATTERNS: list[tuple[str, re.Pattern[str], str, str]] = [
    (
        "no_agent",
        re.compile(r"No agent found in pool|could not find any agents|agent.*offline", re.I),
        "No available build agent in the pool.",
        "Check for offline or stopped agents and run the agent clean-up pipeline.",
    ),
    (
        "out_of_memory",
        re.compile(r"OOMKilled|java\.lang\.OutOfMemoryError|JavaScript heap out of memory|exit code 137", re.I),
        "The build ran out of memory.",
        "Raise the agent pod memory limit or set MAVEN_OPTS / NODE_OPTIONS max heap.",
    ),
    (
        "dependency_resolution",
        re.compile(r"Could not resolve dependencies|Could not transfer artifact|npm ERR! (404|code E)", re.I),
        "A dependency could not be downloaded.",
        "Check the artifact feed is reachable and the version exists; retry if the feed was briefly down.",
    ),
    (
        "test_failures",
        re.compile(r"Tests run:.*Failures: [1-9]|There are test failures|\d+ failed, \d+ passed|FAILED tests?", re.I),
        "Unit or integration tests failed.",
        "Open the test results tab for the failing tests; check whether they fail on main too.",
    ),
    (
        "java_version",
        re.compile(r"invalid target release|class file has wrong version|UnsupportedClassVersionError", re.I),
        "Java version mismatch between the build agent and the project.",
        "Check the JDK on the agent image matches the project's release version.",
    ),
    (
        "terraform_lock",
        re.compile(r"Error acquiring the state lock", re.I),
        "Terraform state is locked by another run.",
        "Check no other apply is running; if the lock is stale, release it with terraform force-unlock.",
    ),
    (
        "expired_certificate",
        re.compile(r"certificate has expired|x509: certificate|PKIX path building failed|SSL.*handshake", re.I),
        "TLS or certificate problem calling an external endpoint.",
        "Check the target's certificate expiry and the agent's trust store.",
    ),
    (
        "auth_denied",
        re.compile(r"AccessDenied|not authorized to perform|403 Forbidden|unauthorized: authentication required", re.I),
        "The pipeline's identity is not allowed to do this.",
        "Check the service connection or IAM role permissions for the failing step.",
    ),
    (
        "timeout",
        re.compile(r"timed out|has exceeded the maximum execution time|operation was canceled", re.I),
        "A step timed out.",
        "Check what the step was waiting on; raise timeoutInMinutes only if the step is legitimately slow.",
    ),
]

_ERROR_LINE = re.compile(r"##\[error\]|\bERROR\b|\bFAILED\b|\bFATAL\b|Exception|exit code [1-9]", re.I)
# ADO prefixes each log line with an ISO timestamp.
_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T[\d:.]+Z\s?")


@dataclass
class FailedStep:
    stage: str | None
    job: str | None
    task: str
    log_id: int | None
    issues: list[str] = field(default_factory=list)


@dataclass
class Diagnosis:
    build_id: int
    pipeline: str
    branch: str
    result: str
    failed_steps: list[dict]
    error_excerpt: list[str]
    matched_patterns: list[dict]
    summary: str

    def to_dict(self) -> dict:
        return asdict(self)


def failed_steps(timeline: list[dict]) -> list[FailedStep]:
    by_id = {r["id"]: r for r in timeline}

    def ancestor(record: dict, kind: str) -> str | None:
        parent = by_id.get(record.get("parentId"))
        while parent:
            if parent.get("type") == kind:
                return parent.get("name")
            parent = by_id.get(parent.get("parentId"))
        return None

    steps = []
    for record in timeline:
        if record.get("type") == "Task" and record.get("result") == "failed":
            steps.append(
                FailedStep(
                    stage=ancestor(record, "Stage"),
                    job=ancestor(record, "Job"),
                    task=record.get("name", "?"),
                    log_id=(record.get("log") or {}).get("id"),
                    issues=[i.get("message", "") for i in record.get("issues") or [] if i.get("type") == "error"],
                )
            )
    return steps


def error_excerpt(log_text: str, max_lines: int = 25, context: int = 2) -> list[str]:
    """The error lines plus a little context, de-duplicated, from the end of the log backwards."""
    lines = [_TIMESTAMP.sub("", line).rstrip() for line in log_text.splitlines()]
    keep: set[int] = set()
    for i, line in enumerate(lines):
        if _ERROR_LINE.search(line):
            keep.update(range(max(0, i - context), min(len(lines), i + context + 1)))
    excerpt, seen = [], set()
    for i in sorted(keep):
        line = lines[i]
        if line and line not in seen:
            seen.add(line)
            excerpt.append(line)
    # The last errors are usually the real ones; earlier ones are often warnings promoted to errors.
    return excerpt[-max_lines:]


def match_patterns(text: str) -> list[dict]:
    return [
        {"pattern": name, "likely_cause": cause, "suggested_fix": fix}
        for name, regex, cause, fix in KNOWN_PATTERNS
        if regex.search(text)
    ]


def diagnose(build: dict, timeline: list[dict], logs: dict[int, str]) -> Diagnosis:
    steps = failed_steps(timeline)
    excerpt: list[str] = []
    for step in steps:
        excerpt.extend(step.issues)
        if step.log_id is not None and step.log_id in logs:
            excerpt.extend(error_excerpt(logs[step.log_id]))
    patterns = match_patterns("\n".join(excerpt))

    if not steps:
        summary = f"Build {build['id']} result is {build.get('result')}; no failed task found in the timeline."
    else:
        where = steps[0]
        location = " > ".join(p for p in (where.stage, where.job, where.task) if p)
        cause = patterns[0]["likely_cause"] if patterns else "No known pattern matched; read the error excerpt."
        summary = f"Failed at {location}. {cause}"

    return Diagnosis(
        build_id=build["id"],
        pipeline=(build.get("definition") or {}).get("name", "?"),
        branch=build.get("sourceBranch", "?"),
        result=build.get("result", "?"),
        failed_steps=[asdict(s) for s in steps],
        error_excerpt=excerpt[-40:],
        matched_patterns=patterns,
        summary=summary,
    )


def _duration_minutes(build: dict) -> float | None:
    try:
        start = datetime.fromisoformat(build["startTime"].replace("Z", "+00:00"))
        finish = datetime.fromisoformat(build["finishTime"].replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError):
        return None
    return round((finish - start).total_seconds() / 60, 1)


def health(builds: list[dict]) -> dict:
    """Success rate, duration and failure counts for a list of completed builds."""
    completed = [b for b in builds if b.get("status") == "completed"]
    results = Counter(b.get("result") for b in completed)
    durations = sorted(d for d in (_duration_minutes(b) for b in completed) if d is not None)
    succeeded = results.get("succeeded", 0)
    return {
        "builds": len(completed),
        "results": dict(results),
        "success_rate": round(succeeded / len(completed), 2) if completed else None,
        "median_duration_min": durations[len(durations) // 2] if durations else None,
        "slowest_duration_min": durations[-1] if durations else None,
        "failed_build_ids": [b["id"] for b in completed if b.get("result") == "failed"][:10],
    }
