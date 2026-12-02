"""Semgrep client. Reading is GET plus POST to the list/search endpoints; the three write calls are at the end."""

from __future__ import annotations

import time
from dataclasses import dataclass

import httpx

DEFAULT_URL = "https://semgrep.dev"
ROLE_FROM_API = {"TEAM_ROLE_READONLY": "readonly", "TEAM_ROLE_MEMBER": "member", "TEAM_ROLE_MANAGER": "manager"}
ROLE_TO_API = {v: k for k, v in ROLE_FROM_API.items()}


# Team updates are limited to 100 a minute; this spacing keeps a long run just under it.
WRITE_GAP = 0.65
MAX_ACTIONS = 500  # user actions, and project actions, per update request


class SemgrepError(RuntimeError):
    def __init__(self, message: str, status: int = 0, body: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.body = body


@dataclass(frozen=True)
class SemgrepUser:
    id: str
    email: str
    # Set only for people who sign in to Semgrep through GitLab: their GitLab username.
    gitlab_login: str = ""


@dataclass(frozen=True)
class SemgrepProject:
    id: str
    name: str
    url: str


@dataclass(frozen=True)
class SemgrepTeam:
    id: str
    name: str
    scim_managed: bool = False
    is_default: bool = False


@dataclass
class SemgrepState:
    users: list[SemgrepUser]
    projects: list[SemgrepProject]
    teams: list[SemgrepTeam]
    # Filled only for teams this tool manages.
    members: dict[str, dict[str, str]]  # team id -> {user id -> role}
    team_projects: dict[str, set[str]]  # team id -> project ids


class Semgrep:
    def __init__(self, token: str, deployment_id: int | str, base_url: str = DEFAULT_URL, *,
                 client: httpx.Client | None = None, sleep=time.sleep, max_retries: int = 6,
                 clock=time.monotonic, write_gap: float = WRITE_GAP) -> None:
        if not token:
            raise SemgrepError("No Semgrep token. Set SEMGREP_API_TOKEN to an API token of an org Admin.")
        self._http = client or httpx.Client(timeout=60)
        self._base = base_url.rstrip("/")
        self._dep = str(deployment_id)
        self._headers = {"Authorization": f"Bearer {token}"}
        self._sleep = sleep
        self._max_retries = max_retries
        self._clock = clock
        self._write_gap = write_gap
        self._next_write = 0.0
        self.calls = 0
        self.writes = 0

    def _call(self, method: str, path: str, *, json: dict | None = None, params: dict | None = None) -> dict:
        for attempt in range(self._max_retries + 1):
            try:
                resp = self._http.request(method, self._base + path, json=json, params=params, headers=self._headers)
            except httpx.TransportError as exc:
                if attempt == self._max_retries:
                    raise SemgrepError(f"Semgrep unreachable: {exc.__class__.__name__}") from exc
                self._sleep(min(2 ** attempt, 30))
                continue
            self.calls += 1
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < self._max_retries:
                wait = resp.headers.get("Retry-After", "")
                self._sleep(float(wait) if wait.isdigit() else (20 if resp.status_code == 429 else min(2 ** attempt, 30)))
                continue
            if resp.status_code != 200:
                raise SemgrepError(f"{method} {path} -> HTTP {resp.status_code}: {resp.text[:200]}",
                                   resp.status_code, resp.text)
            return resp.json() if resp.content else {}
        raise AssertionError("unreachable")  # pragma: no cover

    def _pages(self, fetch, items_key: str) -> list:
        """Follow cursors until none is returned or a page brings nothing new.

        A page can hold more or fewer items than the limit asked for, so only the cursor decides
        when the listing is complete.
        """
        out, seen, cursor = [], set(), None
        while True:
            body = fetch(cursor)
            fresh = [x for x in body.get(items_key, []) if _ident(x) not in seen]
            seen.update(_ident(x) for x in fresh)
            out.extend(fresh)
            cursor = body.get("cursor")
            if not cursor or not fresh:
                return out

    def users(self) -> list[SemgrepUser]:
        out, token = [], ""
        while True:
            body = self._call("POST", f"/api/agent/deployments/{self._dep}/users/list",
                              json={"options": {"pageSize": 100, "pageToken": token}})
            out.extend(SemgrepUser(str(u["id"]), (u.get("email") or "").lower(),
                                   (u.get("login") or "").lower() if "gitlab" in (u.get("authentication") or []) else "")
                       for u in body.get("users", []))
            token = body.get("pageToken") or ""
            if not token:
                return out

    def projects(self) -> list[SemgrepProject]:
        rows = self._pages(lambda c: self._call("POST", f"/api/agent/deployments/{self._dep}/repos/search",
                                                json={"pageSize": 500, **({"cursor": c} if c else {})}), "repos")
        return [SemgrepProject(str(r["id"]), r.get("name", ""), r.get("url") or "") for r in rows]

    def teams(self) -> list[SemgrepTeam]:
        try:
            rows = self._team_rows()
        except SemgrepError as exc:
            if "RBAC is not enabled" in exc.body:
                raise SemgrepError("Teams is not switched on for this Semgrep deployment (Settings > Access > Teams).",
                                   exc.status, exc.body) from exc
            raise
        return [SemgrepTeam(str(t["id"]), t["name"], bool(t.get("scimManaged")),
                            bool(t.get("isProjectDefault") or t.get("isUserDefault"))) for t in rows]

    def _team_rows(self) -> list:
        return self._pages(lambda c: self._call("POST", f"/api/permissions/v2/deployments/{self._dep}/teams/list",
                                                json={"limit": 100, **({"cursor": c} if c else {})}), "teams")

    def team_members(self, team_id: str) -> dict[str, str]:
        rows = self._pages(lambda c: self._call("GET", f"/api/permissions/v2/deployments/{self._dep}/teams/{team_id}/members",
                                                params={"limit": 1000, **({"cursor": c} if c else {})}), "users")
        return {str(u["userId"]): ROLE_FROM_API.get(u["role"], u["role"]) for u in rows}

    def team_projects(self, team_id: str) -> set[str]:
        rows = self._pages(lambda c: self._call("GET", f"/api/permissions/v2/deployments/{self._dep}/teams/{team_id}/repos",
                                                params={"limit": 500, **({"cursor": c} if c else {})}), "repositoryIds")
        return {str(r) for r in rows}

    # --- writes ---

    def _write(self, method: str, path: str, json: dict | None = None) -> dict:
        wait = self._next_write - self._clock()
        if wait > 0:
            self._sleep(wait)
        self._next_write = self._clock() + self._write_gap
        self.writes += 1
        return self._call(method, path, json=json)

    def create_team(self, name: str) -> str:
        """Create an empty team. Members and projects are added afterwards with `update_team`:
        projects sent along with the create call are not attached."""
        body = self._write("POST", f"/api/permissions/v2/deployments/{self._dep}/teams", {"team": {"name": name}})
        return str(body["team"]["id"])

    def update_team(self, team_id: str, *, name: str | None = None, users: list[tuple[str, str, str]] = (),
                    projects: list[tuple[str, str]] = ()) -> None:
        """One update. `users` are (user id, "set" | "remove", role); `projects` are (project id, "add" | "remove").

        "set" adds the user or changes their role. "remove" must carry the user's current role: with
        any other role the API answers 200 and removes nobody.
        """
        team: dict = {}
        if name is not None:
            team["name"] = name
        if users:
            team["users"] = [{"userId": uid, "role": ROLE_TO_API[role],
                              "action": "UPDATE_ACTION_UPDATE" if act == "set" else "UPDATE_ACTION_REMOVE"}
                             for uid, act, role in users]
        if projects:
            team["repositories"] = [{"repositoryId": pid,
                                     "action": "UPDATE_ACTION_ADD" if act == "add" else "UPDATE_ACTION_REMOVE"}
                                    for pid, act in projects]
        self._write("PATCH", f"/api/permissions/v2/deployments/{self._dep}/teams/{team_id}", {"team": team})

    def delete_team(self, team_id: str) -> None:
        # No JSON body: a DELETE that declares one is refused with a generic 400.
        self._write("DELETE", f"/api/permissions/v2/deployments/{self._dep}/teams/{team_id}")


def _ident(row) -> str:
    if isinstance(row, dict):
        return str(row.get("id") or row.get("userId"))
    return str(row)


def read_state(sg: Semgrep, is_ours) -> SemgrepState:
    """Read users, projects and teams; members and projects only for teams `is_ours(name)` accepts."""
    teams = sg.teams()
    members, team_projects = {}, {}
    for t in teams:
        if is_ours(t.name):
            members[t.id] = sg.team_members(t.id)
            team_projects[t.id] = sg.team_projects(t.id)
    return SemgrepState(sg.users(), sg.projects(), teams, members, team_projects)
