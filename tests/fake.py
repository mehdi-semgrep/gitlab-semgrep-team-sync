"""An in-memory Semgrep that behaves the way the real API was observed to behave."""

import re
from dataclasses import replace

from gitlab_team_sync.model import User
from gitlab_team_sync.semgrep import MAX_ACTIONS, SemgrepError, SemgrepProject, SemgrepTeam, SemgrepUser

HOST = "https://gitlab.example"


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


class FakeSemgrep:
    def __init__(self) -> None:
        self.user_rows: dict[str, SemgrepUser] = {}
        self.project_rows: dict[str, SemgrepProject] = {}
        self.team_rows: dict[str, SemgrepTeam] = {}
        self.m: dict[str, dict[str, str]] = {}
        self.p: dict[str, set[str]] = {}
        self.gone_users: set[str] = set()  # listed, but refused on update as not in the deployment
        self.gone_projects: set[str] = set()
        self.stale_count: set[str] = set()  # teams refusing deletion until their project removals are re-sent
        self.drop_adds = False  # answer 200 to additions and apply nothing
        self.log: list[tuple] = []
        self.calls = self.writes = 0
        self._next = 100

    # reads
    def users(self): return list(self.user_rows.values())
    def projects(self): return list(self.project_rows.values())
    def teams(self): return list(self.team_rows.values())
    def team_members(self, tid): return dict(self.m[tid])
    def team_projects(self, tid): return set(self.p[tid])

    # helpers for tests
    def add_team(self, name, members=None, projects=(), **flags) -> str:
        tid = f"t{self._next}"; self._next += 1
        self.team_rows[tid] = SemgrepTeam(tid, name, **flags)
        self.m[tid] = dict(members or {}); self.p[tid] = set(projects)
        return tid

    def by_name(self) -> dict:
        return {t.name: (self.m[t.id], self.p[t.id]) for t in self.team_rows.values()}

    # writes
    def create_team(self, name):
        self.writes += 1; self.log.append(("create", name))
        if _slug(name) in {_slug(t.name) for t in self.team_rows.values()}:
            raise SemgrepError("POST teams -> HTTP 409", 409, f"Team '{name}' already exists. Team names must be unique.")
        return self.add_team(name)

    def update_team(self, tid, *, name=None, users=(), projects=()):
        self.writes += 1; self.log.append(("update", tid, name, list(users), list(projects)))
        if len(users) > MAX_ACTIONS or len(projects) > MAX_ACTIONS:
            raise SemgrepError("PATCH -> HTTP 400", 400, "too many actions")
        if any(act == "set" and (uid in self.gone_users or uid not in self.user_rows) for uid, act, _ in users):
            raise SemgrepError("PATCH -> HTTP 400", 400, '{"error": "User(s) must be members of the deployment"}')
        if any(act == "add" and (pid in self.gone_projects or pid not in self.project_rows) for pid, act in projects):
            raise SemgrepError("PATCH -> HTTP 400", 400, '{"error": "Repositories must belong to the deployment"}')
        if name is not None:
            self.team_rows[tid] = replace(self.team_rows[tid], name=name)
        for uid, act, role in users:
            if act == "set" and not self.drop_adds:
                self.m[tid][uid] = role
            elif act == "remove" and self.m[tid].get(uid) == role:  # any other role: 200 and nothing happens
                del self.m[tid][uid]
        if any(act == "remove" for _, act in projects) and not self.p[tid]:
            self.stale_count.discard(tid)  # removals re-sent to an already empty team reset the count
        for pid, act in projects:
            if act == "add" and not self.drop_adds:
                self.p[tid].add(pid)
            elif act == "remove":
                self.p[tid].discard(pid)

    def delete_team(self, tid):
        self.writes += 1; self.log.append(("delete", tid))
        if self.m[tid] or self.p[tid] or tid in self.stale_count:
            raise SemgrepError("DELETE -> HTTP 400", 400, '{"error": "Cannot delete non-empty team"}')
        del self.team_rows[tid], self.m[tid], self.p[tid]


def link(tree, fake: FakeSemgrep | None = None) -> FakeSemgrep:
    """Give every person in the tree an address and every project a URL, with matching Semgrep rows."""
    fake = fake or FakeSemgrep()
    for uid, u in list(tree.users.items()):
        tree.users[uid] = User(uid, u.username, u.bot, u.active, (f"user{uid}@corp.example",))
        fake.user_rows[f"s{uid}"] = SemgrepUser(f"s{uid}", f"user{uid}@corp.example")
    for key, n in list(tree.nodes.items()):
        if n.is_project:
            url = f"{HOST}/{n.path}"
            tree.nodes[key] = type(n)(key, n.path, n.parent, url)
            fake.project_rows.setdefault(f"r:{n.path}", SemgrepProject(f"r:{n.path}", n.path, url))
    return fake
