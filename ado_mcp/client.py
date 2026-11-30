"""Thin, read-only client for the Azure DevOps REST API (api-version 7.1)."""

from __future__ import annotations

import os
from dataclasses import dataclass

import httpx

API_VERSION = "7.1"


class AdoError(RuntimeError):
    pass


@dataclass(frozen=True)
class AdoConfig:
    org_url: str  # e.g. https://dev.azure.com/my-org
    project: str
    pat: str  # Personal Access Token with Build (Read) and Code (Read) scopes only

    @classmethod
    def from_env(cls) -> AdoConfig:
        missing = [n for n in ("ADO_ORG_URL", "ADO_PROJECT", "ADO_PAT") if not os.environ.get(n)]
        if missing:
            raise AdoError(f"Missing environment variables: {', '.join(missing)}")
        return cls(os.environ["ADO_ORG_URL"].rstrip("/"), os.environ["ADO_PROJECT"], os.environ["ADO_PAT"])


class AdoClient:
    def __init__(self, config: AdoConfig, transport: httpx.BaseTransport | None = None):
        self.config = config
        self.http = httpx.Client(
            base_url=f"{config.org_url}/{config.project}/_apis",
            auth=("", config.pat),
            timeout=30,
            transport=transport,
        )

    def _get(self, path: str, **params) -> httpx.Response:
        params = {k: v for k, v in params.items() if v is not None}
        params["api-version"] = API_VERSION
        response = self.http.get(path, params=params)
        if response.status_code in (401, 203):
            # ADO returns 203 with a sign-in page when the PAT is wrong.
            raise AdoError("Azure DevOps rejected the PAT. Check it has Build (Read) and Code (Read) scopes.")
        if response.status_code == 404:
            raise AdoError(f"Not found: {path}")
        response.raise_for_status()
        return response

    def list_pipelines(self) -> list[dict]:
        return self._get("/pipelines").json()["value"]

    def list_builds(
        self,
        definition_id: int | None = None,
        top: int = 10,
        result: str | None = None,
        min_time: str | None = None,
        branch: str | None = None,
    ) -> list[dict]:
        return self._get(
            "/build/builds",
            definitions=definition_id,
            **{"$top": top, "resultFilter": result, "minTime": min_time, "branchName": branch},
            queryOrder="finishTimeDescending",
        ).json()["value"]

    def get_build(self, build_id: int) -> dict:
        return self._get(f"/build/builds/{build_id}").json()

    def get_timeline(self, build_id: int) -> list[dict]:
        return self._get(f"/build/builds/{build_id}/timeline").json().get("records", [])

    def get_log(self, build_id: int, log_id: int) -> str:
        return self._get(f"/build/builds/{build_id}/logs/{log_id}").text

    def list_pull_requests(self, repository: str | None = None, status: str = "active", top: int = 20) -> list[dict]:
        path = f"/git/repositories/{repository}/pullrequests" if repository else "/git/pullrequests"
        return self._get(path, **{"searchCriteria.status": status, "$top": top}).json()["value"]
