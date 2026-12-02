"""Match GitLab to Semgrep and work out the smallest set of changes. Nothing here writes anything.

Rules that come from how the Teams API behaves:
* send real changes only, never a full restatement of a team;
* a removal must name the user's current role, so the plan records it;
* only teams ending in `[gitlab:<key>]` are ever touched.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import urlsplit

from .model import Snapshot, Team, key_from_team_name
from .semgrep import SemgrepState

DEFAULT_MAX_REMOVALS = 25


def normalise_url(url: str) -> str:
    """Host and path, lower-cased, without scheme, trailing slash or `.git`. GitLab paths ignore case."""
    parts = urlsplit(url.strip() if "//" in url else "//" + url.strip())
    path = parts.path.rstrip("/")
    if path.endswith(".git"):
        path = path[:-4]
    return f"{parts.hostname or ''}{path}".lower()


@dataclass
class TeamPlan:
    key: str
    name: str
    action: str  # create | update | delete | unchanged | waiting | blocked
    team_id: str | None = None
    rename_from: str | None = None
    add_members: dict[str, str] = field(default_factory=dict)  # Semgrep user id -> role
    change_roles: dict[str, tuple[str, str]] = field(default_factory=dict)  # user id -> (old, new)
    remove_members: dict[str, str] = field(default_factory=dict)  # user id -> current role
    add_projects: list[str] = field(default_factory=list)
    remove_projects: list[str] = field(default_factory=list)
    note: str = ""
    # What the team should hold once the plan is applied; apply checks the result against these.
    expect_members: dict[str, str] = field(default_factory=dict)
    expect_projects: list[str] = field(default_factory=list)

    @property
    def removals(self) -> int:
        return len(self.remove_members) + len(self.remove_projects)

    @property
    def has_changes(self) -> bool:
        return self.action in ("create", "delete") or bool(
            self.rename_from or self.add_members or self.change_roles or self.remove_members
            or self.add_projects or self.remove_projects)


@dataclass
class Plan:
    teams: list[TeamPlan]
    unmatched_users: list[str]  # GitLab usernames with no Semgrep account found
    unmatched_projects: list[str]  # GitLab project paths with no Semgrep project found
    warnings: list[str]
    max_removals: int = DEFAULT_MAX_REMOVALS
    user_labels: dict[str, str] = field(default_factory=dict)  # Semgrep user id -> GitLab username
    project_labels: dict[str, str] = field(default_factory=dict)  # Semgrep project id -> name
    ambiguous_users: list[str] = field(default_factory=list)  # GitLab usernames matching several Semgrep accounts

    @property
    def removals(self) -> int:
        return sum(t.removals for t in self.teams)

    @property
    def guard_tripped(self) -> bool:
        return self.removals > self.max_removals

    @property
    def changed(self) -> list[TeamPlan]:
        return [t for t in self.teams if t.has_changes]


def match_users(snap: Snapshot, state: SemgrepState, identity_map: dict[str, str] | None = None):
    """GitLab user id -> Semgrep user id.

    In order: the identity map (GitLab username -> email) when the user is listed there; otherwise
    the GitLab username, for Semgrep users who sign in through GitLab (Semgrep records it), together
    with any address GitLab vouches for. A user nothing matches (typically: they have not signed in
    to Semgrep yet) is left out and picked up on a later run.
    """
    identity_map = {k.lower(): v.lower() for k, v in (identity_map or {}).items()}
    by_email: dict[str, set[str]] = {}
    for u in state.users:
        if u.email:
            by_email.setdefault(u.email, set()).add(u.id)
    by_login: dict[str, set[str]] = {}
    for u in state.users:
        if u.gitlab_login:
            by_login.setdefault(u.gitlab_login, set()).add(u.id)
    matched: dict[int, str] = {}
    unmatched: list[str] = []
    warnings: list[str] = []
    for user in snap.users.values():
        if user.bot or not user.active:
            continue
        mapped = identity_map.get(user.username.lower())
        addresses = [mapped] if mapped else list(user.emails)
        hits = {sid for a in addresses for sid in by_email.get(a, ())}
        if not mapped:
            hits |= by_login.get(user.username.lower(), set())
        if len(hits) == 1:
            matched[user.id] = next(iter(hits))
        elif len(hits) > 1:
            warnings.append(f"{user.username}: several Semgrep accounts match; skipped")
        else:
            unmatched.append(user.username)
    return matched, sorted(unmatched), warnings


def match_projects(snap: Snapshot, state: SemgrepState):
    """GitLab project key -> Semgrep project ids, by repository address.

    Matching on the address (host and path) rather than the name keeps projects from other
    source hosts, such as Azure DevOps, out of reach even when names collide. Several Semgrep
    projects can point at one repository; all of them are attached.
    """
    by_url: dict[str, list[str]] = {}
    for p in state.projects:
        if p.url:
            by_url.setdefault(normalise_url(p.url), []).append(p.id)
    matched: dict[str, list[str]] = {}
    unmatched: list[str] = []
    for key, node in sorted(snap.nodes.items()):
        if not node.is_project:
            continue
        ids = by_url.get(normalise_url(node.url), []) if node.url else []
        if ids:
            matched[key] = sorted(ids)
        else:
            unmatched.append(node.path)
    return matched, unmatched


def build_plan(snap: Snapshot, desired: list[Team], state: SemgrepState, *,
               identity_map: dict[str, str] | None = None, max_removals: int = DEFAULT_MAX_REMOVALS) -> Plan:
    users, unmatched_users, warnings = match_users(snap, state, identity_map)
    projects, unmatched_projects = match_projects(snap, state)

    ours: dict[str, list] = {}
    for t in state.teams:
        key = key_from_team_name(t.name)
        if key:
            ours.setdefault(key, []).append(t)

    plans: list[TeamPlan] = []
    for team in desired:
        want_members = {users[u]: role for u, role in team.members.items() if u in users}
        want_projects = sorted({sid for p in team.projects for sid in projects.get(p, [])})
        existing = ours.pop(team.key, [])
        if len(existing) > 1:
            plans.append(TeamPlan(team.key, team.name, "blocked",
                                  note=f"{len(existing)} Semgrep teams carry this key; remove the duplicates by hand"))
            continue
        if not existing:
            if not want_members or not want_projects:
                missing = " and ".join(x for x, empty in (("members", not want_members), ("projects", not want_projects)) if empty)
                plans.append(TeamPlan(team.key, team.name, "waiting", note=f"no matching Semgrep {missing} yet"))
            else:
                plans.append(TeamPlan(team.key, team.name, "create", add_members=want_members, add_projects=want_projects,
                                      expect_members=dict(want_members), expect_projects=list(want_projects)))
            continue
        cur = existing[0]
        if cur.scim_managed or cur.is_default:
            plans.append(TeamPlan(team.key, team.name, "blocked", cur.id,
                                  note="managed by the directory or a default team; left alone"))
            continue
        have_members = state.members.get(cur.id, {})
        have_projects = state.team_projects.get(cur.id, set())
        tp = TeamPlan(team.key, team.name, "update", cur.id, rename_from=cur.name if cur.name != team.name else None,
                      expect_members=dict(want_members), expect_projects=list(want_projects))
        for uid, role in sorted(want_members.items()):
            if uid not in have_members:
                tp.add_members[uid] = role
            elif have_members[uid] != role:
                tp.change_roles[uid] = (have_members[uid], role)
        tp.remove_members = {uid: role for uid, role in sorted(have_members.items()) if uid not in want_members}
        tp.add_projects = [p for p in want_projects if p not in have_projects]
        tp.remove_projects = sorted(have_projects - set(want_projects))
        if not tp.has_changes:
            tp.action = "unchanged"
        plans.append(tp)

    # Teams of ours that GitLab no longer calls for: empty them, then delete.
    for key, leftovers in sorted(ours.items()):
        for cur in leftovers:
            plans.append(TeamPlan(key, cur.name, "delete", cur.id,
                                  remove_members=dict(state.members.get(cur.id, {})),
                                  remove_projects=sorted(state.team_projects.get(cur.id, set()))))

    by_id = {v: snap.users[k].username for k, v in users.items()}
    ambiguous = sorted(u.username for u in snap.users.values() if not u.bot and u.active
                       and u.id not in users and u.username not in unmatched_users)
    return Plan(plans, unmatched_users, unmatched_projects, warnings, max_removals,
                by_id, {p.id: p.name for p in state.projects}, ambiguous)
