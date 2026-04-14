"""
TeamCity REST API client.

Wraps the TeamCity REST API used across tools. All methods return plain
dicts/lists so callers don't depend on requests internals.
"""

import time
import requests
from typing import Optional


class TCError(Exception):
    """Raised when the TC API returns a non-2xx response."""
    def __init__(self, status_code: int, message: str):
        super().__init__(f"TC API error {status_code}: {message}")
        self.status_code = status_code


class TCClient:
    def __init__(self, base_url: str, token: str):
        self.base_url = base_url.rstrip("/")
        self._session = requests.Session()
        self._session.headers.update({
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        })

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #

    def _get(self, path: str, params: Optional[dict] = None) -> dict:
        url = f"{self.base_url}/app/rest/{path.lstrip('/')}"
        resp = self._session.get(url, params=params)
        if not resp.ok:
            raise TCError(resp.status_code, resp.text[:500])
        return resp.json()

    def _get_text(self, path: str) -> str:
        url = f"{self.base_url}/app/rest/{path.lstrip('/')}"
        resp = self._session.get(url, headers={"Accept": "text/plain"})
        if not resp.ok:
            raise TCError(resp.status_code, resp.text[:500])
        return resp.text

    def _download_log(self, build_id: int | str) -> str:
        """Download build log via the HTML download endpoint (plain text)."""
        url = f"{self.base_url}/downloadBuildLog.html?buildId={build_id}&archived=false"
        resp = self._session.get(url)
        if not resp.ok:
            raise TCError(resp.status_code, resp.text[:500])
        return resp.text

    # ------------------------------------------------------------------ #
    # Projects
    # ------------------------------------------------------------------ #

    def get_project(self, project_id: str) -> dict:
        """Fetch a project's metadata including its sub-projects and build types."""
        return self._get(f"projects/id:{project_id}")

    def get_subprojects(self, project_id: str) -> list[dict]:
        """Return direct sub-projects of the given project."""
        data = self._get(
            f"projects/id:{project_id}",
            params={"fields": "projects(project(id,name,description,parentProjectId))"},
        )
        return data.get("projects", {}).get("project", [])

    def get_build_types(self, project_id: str) -> list[dict]:
        """Return all build configurations in the project (not recursive)."""
        data = self._get(
            f"projects/id:{project_id}",
            params={"fields": "buildTypes(buildType(id,name,projectId,href))"},
        )
        return data.get("buildTypes", {}).get("buildType", [])

    # ------------------------------------------------------------------ #
    # Builds
    # ------------------------------------------------------------------ #

    def get_builds(
        self,
        project_id: Optional[str] = None,
        build_type_id: Optional[str] = None,
        branch: Optional[str] = None,
        count: int = 10,
        status: Optional[str] = None,  # SUCCESS | FAILURE | ERROR | UNKNOWN
    ) -> list[dict]:
        """
        Query builds with flexible filters.

        Either project_id or build_type_id should be provided.
        """
        locator_parts = [f"count:{count}"]
        if project_id:
            locator_parts.append(f"project:(id:{project_id})")
        if build_type_id:
            locator_parts.append(f"buildType:(id:{build_type_id})")
        if branch:
            locator_parts.append(f"branch:(name:{branch})")
        if status:
            locator_parts.append(f"status:{status}")

        locator = ",".join(locator_parts)
        fields = "build(id,number,status,state,statusText,buildTypeId,branchName,startDate,finishDate,href,webUrl)"
        data = self._get("builds", params={"locator": locator, "fields": fields})
        return data.get("build", [])

    def get_build(self, build_id: int | str) -> dict:
        """Fetch full detail for a single build."""
        return self._get(f"builds/id:{build_id}")

    def get_build_log(self, build_id: int | str) -> str:
        """Download the full plain-text build log."""
        return self._download_log(build_id)

    def get_build_log_tail(self, build_id: int | str, lines: int = 200) -> str:
        """Return the last N lines of the build log (useful for large logs)."""
        full_log = self._download_log(build_id)
        log_lines = full_log.splitlines()
        return "\n".join(log_lines[-lines:])

    def get_build_problems(self, build_id: int | str) -> list[dict]:
        """Return the list of build problems (failure reasons) for a build."""
        data = self._get(
            f"builds/id:{build_id}",
            params={"fields": "problemOccurrences(problemOccurrence(id,details,type,identity))"},
        )
        return data.get("problemOccurrences", {}).get("problemOccurrence", [])

    def get_build_test_failures(self, build_id: int | str) -> list[dict]:
        """Return failed test occurrences for a build."""
        data = self._get(
            "testOccurrences",
            params={
                "locator": f"build:(id:{build_id}),status:FAILURE",
                "fields": "testOccurrence(id,name,status,details,duration,href)",
            },
        )
        return data.get("testOccurrence", [])

    def get_build_statistics(self, build_id: int | str) -> dict:
        """Return build statistics (duration, queue wait time, etc.)."""
        data = self._get(f"builds/id:{build_id}/statistics")
        return {item["name"]: item["value"] for item in data.get("property", [])}

    # ------------------------------------------------------------------ #
    # VCS / branches
    # ------------------------------------------------------------------ #

    def get_branches(self, project_id: str) -> list[dict]:
        """Return branches that have at least one build in this project.

        TC REST API exposes branches per build-type, not per project.
        We query the first build configuration in the project and deduplicate.
        If you want branches for a specific build type, call get_branches_for_build_type().
        """
        # Get all build types for the project, then union their branches
        build_types = self.get_build_types(project_id)
        if not build_types:
            return []
        seen: set[str] = set()
        all_branches: list[dict] = []
        for bt in build_types:
            try:
                branches = self.get_branches_for_build_type(bt["id"])
                for b in branches:
                    name = b.get("name", "")
                    if name not in seen:
                        seen.add(name)
                        all_branches.append(b)
            except TCError:
                continue
        return sorted(all_branches, key=lambda b: b.get("name", ""))

    def get_branches_for_build_type(self, build_type_id: str) -> list[dict]:
        """Return branches for a specific build configuration."""
        data = self._get(f"buildTypes/id:{build_type_id}/branches")
        return data.get("branch", [])

    # ------------------------------------------------------------------ #
    # Build status (lightweight poll)
    # ------------------------------------------------------------------ #

    def get_build_status(self, build_id: int | str) -> dict:
        """Lightweight status poll — only fetches fields needed to decide if a build is done."""
        data = self._get(
            f"builds/id:{build_id}",
            params={
                "fields": "id,number,status,state,statusText,percentageComplete,"
                          "estimatedTotalSeconds,elapsedSeconds,"
                          "buildTypeId,branchName,startDate,finishDate,webUrl"
            },
        )
        return data

    def wait_for_build(
        self,
        build_id: int | str,
        timeout_seconds: int = 3600,
        poll_callback=None,
    ) -> dict:
        """
        Block until a build reaches a terminal state (finished/cancelled/failed to start).

        Uses TC's estimatedTotalSeconds to sleep adaptively:
        - If a build is estimated to take 15 min and 2 min have elapsed, sleep ~10 min,
          then shorter intervals as it approaches the estimated end time.
        - Falls back to 30s fixed polling if no estimate is available.

        poll_callback: optional callable(status_dict) called after each poll — useful
                       for logging progress. Returning True from it cancels the wait.

        Returns the final status dict.
        Raises TimeoutError if timeout_seconds is exceeded.
        """
        deadline = time.monotonic() + timeout_seconds
        MIN_POLL = 10       # never sleep less than 10s
        MAX_POLL = 120      # never sleep more than 2 min
        FALLBACK_POLL = 30  # when no estimate is available

        while True:
            status = self.get_build_status(build_id)

            if poll_callback and poll_callback(status):
                break

            state = status.get("state", "")
            if state in ("finished", "deleted"):
                return status
            # "queued" or "running" — keep waiting

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Build {build_id} did not finish within {timeout_seconds}s. "
                    f"Last state: {state}, status: {status.get('status')}"
                )

            # Adaptive sleep using TC's own estimate
            elapsed = status.get("elapsedSeconds") or 0
            estimated = status.get("estimatedTotalSeconds") or 0

            if estimated > 0 and elapsed > 0:
                remaining_build = max(estimated - elapsed, 0)
                # Sleep ~80% of remaining estimate (wake up a bit early to catch overruns)
                sleep = max(MIN_POLL, min(int(remaining_build * 0.8), MAX_POLL))
            else:
                sleep = FALLBACK_POLL

            # Don't sleep past our timeout deadline
            sleep = min(sleep, int(remaining))
            time.sleep(sleep)

    # ------------------------------------------------------------------ #
    # Build changes (commits)
    # ------------------------------------------------------------------ #

    def get_build_changes(self, build_id: int | str) -> list[dict]:
        """Return VCS changes (commits) that are included in this build."""
        data = self._get(
            f"builds/id:{build_id}/changes",
            params={"fields": "change(id,version,username,date,comment,href)"},
        )
        return data.get("change", [])

    # ------------------------------------------------------------------ #
    # Trigger / rerun builds
    # ------------------------------------------------------------------ #

    def trigger_build(
        self,
        build_type_id: str,
        branch: Optional[str] = None,
        parameters: Optional[dict[str, str]] = None,
        comment: Optional[str] = None,
    ) -> dict:
        """
        Add a build to the queue and return the queued build object.

        parameters: dict of name→value for build configuration parameters.
        """
        payload: dict = {"buildType": {"id": build_type_id}}
        if branch:
            payload["branchName"] = branch
        if comment:
            payload["comment"] = {"text": comment}
        if parameters:
            payload["properties"] = {
                "property": [{"name": k, "value": v} for k, v in parameters.items()]
            }

        url = f"{self.base_url}/app/rest/buildQueue"
        resp = self._session.post(url, json=payload)
        if not resp.ok:
            raise TCError(resp.status_code, resp.text[:500])
        return resp.json()

    def rerun_build(self, build_id: int | str, comment: Optional[str] = None) -> dict:
        """
        Retrigger a build with the same build type and branch as an existing build.
        Useful for agent-related failures where just re-running fixes things.
        """
        existing = self.get_build_status(build_id)
        build_type_id = existing.get("buildTypeId")
        branch = existing.get("branchName")
        if not build_type_id:
            raise ValueError(f"Could not determine buildTypeId for build {build_id}")
        return self.trigger_build(
            build_type_id=build_type_id,
            branch=branch,
            comment=comment or f"Rerun of build {build_id} (triggered via MCP)",
        )

    # ------------------------------------------------------------------ #
    # Convenience: latest build on branch
    # ------------------------------------------------------------------ #

    def get_latest_build_on_branch(
        self,
        project_id: str,
        branch: str,
        build_type_id: Optional[str] = None,
    ) -> Optional[dict]:
        """Return the single most-recent build on the given branch."""
        builds = self.get_builds(
            project_id=project_id if not build_type_id else None,
            build_type_id=build_type_id,
            branch=branch,
            count=1,
        )
        return builds[0] if builds else None
