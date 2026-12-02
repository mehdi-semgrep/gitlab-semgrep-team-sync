"""Read-only GitLab reader. It sends GET requests only and builds a Snapshot."""

from __future__ import annotations

import time
from urllib.parse import quote

import httpx

from .model import Grant, Invite, Node, Snapshot, User

DEFAULT_URL = "https://gitlab.com"


class GitLabError(RuntimeError):
    pass


class GitLab:
    def __init__(self, token: str, base_url: str = DEFAULT_URL, *, client: httpx.Client | None = None,
                 sleep=time.sleep, max_retries: int = 6) -> None:
        if not token:
            raise GitLabError("No GitLab token. Set GITLAB_TOKEN to a token with the read_api scope.")
        self._http = client or httpx.Client(timeout=30)
        self._base = base_url.rstrip("/") + "/api/v4"
        self._headers = {"PRIVATE-TOKEN": token}
        self._sleep = sleep
        self._max_retries = max_retries
        self.calls = 0

    def _get(self, url: str, params: dict | None = None) -> httpx.Response:
        """GET with a wait on rate limits and a short retry on server or network errors."""
        for attempt in range(self._max_retries + 1):
            try:
                resp = self._http.get(url, params=params, headers=self._headers)
            except httpx.TransportError as exc:
                if attempt == self._max_retries:
                    raise GitLabError(f"GitLab unreachable: {exc.__class__.__name__}") from exc
                self._sleep(min(2 ** attempt, 30))
                continue
            self.calls += 1
            if resp.status_code == 429 and attempt < self._max_retries:
                self._sleep(float(resp.headers.get("Retry-After", 30)))
                continue
            if resp.status_code >= 500 and attempt < self._max_retries:
                self._sleep(min(2 ** attempt, 30))
                continue
            return resp
        return resp  # pragma: no cover

    def one(self, path: str, params: dict | None = None, *, missing_ok: bool = False) -> dict | None:
        resp = self._get(self._base + path, params)
        if missing_ok and resp.status_code in (403, 404):
            return None
        if resp.status_code != 200:
            raise GitLabError(f"GET {path} -> HTTP {resp.status_code}")
        return resp.json()

    def many(self, path: str, params: dict | None = None, *, missing_ok: bool = False) -> list[dict] | None:
        """Every page of a list endpoint. Follows the `next` link, so it works with offset and keyset paging."""
        out: list[dict] = []
        url: str | None = self._base + path
        query: dict | None = {"per_page": 100, **(params or {})}
        while url:
            resp = self._get(url, query)
            if missing_ok and resp.status_code in (403, 404):
                return None
            if resp.status_code != 200:
                raise GitLabError(f"GET {path} -> HTTP {resp.status_code}")
            out.extend(resp.json())
            url, query = resp.links.get("next", {}).get("url"), None
        return out


def _gid(i: int) -> str:
    return f"g{i}"


def _pid(i: int) -> str:
    return f"p{i}"


def read_snapshot(gl: GitLab, root, *, with_oracle: bool = True) -> Snapshot:
    """Read one or more group trees: groups, projects, direct members, invites and (optionally) GitLab's own answer.

    `root` is a group id or full path, or a list of them. Several groups are read into one picture,
    so a group invited from one of them into another is followed like any other invite. Cost: about
    two calls per group, one or two per project, one per distinct user.
    """
    wanted = [root] if isinstance(root, (str, int)) else list(root)
    if not wanted:
        raise GitLabError("No GitLab group given.")
    tops: list[dict] = []
    group_rows: dict[int, dict] = {}
    project_rows: dict[int, dict] = {}
    for r in wanted:
        top = gl.one(f"/groups/{quote(str(r), safe='')}", {"with_projects": "false"})
        if any(t["id"] == top["id"] for t in tops):
            continue  # the same group given twice
        tops.append(top)
        group_rows[top["id"]] = top  # this row carries the group's invites
        for g in gl.many(f"/groups/{top['id']}/descendant_groups"):
            group_rows.setdefault(g["id"], g)
        for p in gl.many(f"/groups/{top['id']}/projects", {"include_subgroups": "true", "with_shared": "false"}):
            project_rows.setdefault(p["id"], p)
    top_ids = {t["id"] for t in tops}
    read_as = ", ".join(t["full_path"] for t in tops)
    groups, projects = list(group_rows.values()), list(project_rows.values())

    warnings: list[str] = []
    for top in tops:
        if top.get("parent_id") and top["parent_id"] not in group_rows:
            warnings.append(
                f"{top['full_path']} is not a top-level group: access inherited from the groups above it is not read."
            )
    nodes: dict[str, Node] = {}
    for g in groups:
        # A group whose parent was not read is a root of the picture.
        parent = _gid(g["parent_id"]) if g.get("parent_id") in group_rows else None
        nodes[_gid(g["id"])] = Node(_gid(g["id"]), g["full_path"], parent)
    for p in projects:
        nodes[_pid(p["id"])] = Node(_pid(p["id"]), p["path_with_namespace"], _gid(p["namespace"]["id"]), p.get("web_url"))

    grants: list[Grant] = []
    invites: list[Invite] = []
    seen_users: dict[int, dict] = {}
    emails: dict[int, set[str]] = {}

    def note(m: dict) -> None:
        seen_users.setdefault(m["id"], m)
        found = emails.setdefault(m["id"], set())
        # `email` is only present for a group's enterprise users, read by a top-level Owner.
        if m.get("email"):
            found.add(m["email"].lower())
        # With SSO, the identity GitLab stores is usually the directory's sign-in address.
        ident = (m.get("group_saml_identity") or {}).get("extern_uid") or ""
        if "@" in ident:
            found.add(ident.lower())

    def take_members(node_key: str, rows: list[dict]) -> None:
        for m in rows:
            if m.get("membership_state", "active") != "active":
                continue  # invited but not yet accepted, or awaiting a seat
            note(m)
            grants.append(Grant(node_key, m["id"], m["access_level"], m.get("expires_at")))

    def take_invites(node_key: str, shares: list[dict]) -> None:
        for s in shares or []:
            invites.append(Invite(node_key, _gid(s["group_id"]), s["group_access_level"], s.get("expires_at")))

    for g in groups:
        key = _gid(g["id"])
        take_members(key, gl.many(f"/groups/{g['id']}/members"))
        detail = g if g["id"] in top_ids else gl.one(f"/groups/{g['id']}", {"with_projects": "false"})
        take_invites(key, detail.get("shared_with_groups"))

    oracle: dict[str, dict[int, int]] = {}
    for p in projects:
        key = _pid(p["id"])
        take_members(key, gl.many(f"/projects/{p['id']}/members"))
        shares = p.get("shared_with_groups")
        if shares is None:  # not all list responses carry it
            shares = gl.one(f"/projects/{p['id']}").get("shared_with_groups")
        take_invites(key, shares)
        if with_oracle:
            rows = gl.many(f"/projects/{p['id']}/members/all")
            oracle[key] = {m["id"]: m["access_level"] for m in rows if m.get("membership_state", "active") == "active"}
            for m in rows:
                note(m)

    # A group invited from outside the tree: its members are not in what we read above.
    for key in sorted({i.group for i in invites} - set(nodes)):
        gid = key[1:]
        info = gl.one(f"/groups/{gid}", {"with_projects": "false"}, missing_ok=True)
        rows = gl.many(f"/groups/{gid}/members/all", missing_ok=True) if info else None
        if rows is None:
            warnings.append(f"Invited group {key} cannot be read with this token: its members get no access here.")
            continue
        nodes[key] = Node(key, info["full_path"], None)
        take_members(key, rows)
        warnings.append(
            f"Invited group {info['full_path']} is outside {read_as}: its member list was taken as GitLab reports it."
        )

    # Bots are only marked on the user record. GitLab adds one to every new project on some plans.
    users: dict[int, User] = {}
    for uid, row in sorted(seen_users.items()):
        detail = gl.one(f"/users/{uid}", missing_ok=True) or {}
        users[uid] = User(uid, row.get("username", str(uid)), bool(detail.get("bot", False)),
                          detail.get("state", row.get("state", "active")) == "active",
                          tuple(sorted(emails.get(uid, ()))))

    return Snapshot(_gid(tops[0]["id"]), nodes, users, grants, invites, oracle, warnings, [_gid(t["id"]) for t in tops])
