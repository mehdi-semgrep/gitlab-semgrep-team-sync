"""GitLab access model: who can reach which project, and the Semgrep teams that express it.

Everything here is pure: it works on a Snapshot and never talks to an API.

How GitLab grants access (verified on a live group, 2026-12-01):

* A direct member of a group or project has that role on everything below it.
* A group invited into a group or project gives its members the LOWER of their
  role in the invited group and the invite's own role, on everything below the
  place it was invited.
* When several paths reach the same project, the HIGHEST role wins.
* Access only flows down the tree.

A team is built per *grant point*: one per group/project with direct members,
and one per invite. A user's Semgrep access is the union of their teams.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# GitLab access levels.
MINIMAL, GUEST, PLANNER, REPORTER, DEVELOPER, MAINTAINER, OWNER = 5, 10, 15, 20, 30, 40, 50

# Semgrep team roles, weakest first. The order is what "highest wins" means.
READONLY, MEMBER, MANAGER = "readonly", "member", "manager"
ROLE_RANK = {READONLY: 1, MEMBER: 2, MANAGER: 3}

# Default mapping. Levels below `reporter` map to no access.
DEFAULT_ROLE_MAP: dict[int, str] = {
    REPORTER: READONLY,
    DEVELOPER: MEMBER,
    MAINTAINER: MANAGER,
    OWNER: MANAGER,
}

TEAM_NAME_MAX = 120  # Semgrep limit, verified live.

# Every team this tool manages ends in `[gitlab:<key>]`. That suffix is how the tool recognises
# its own teams: it never touches a team without it, and it needs no state file.
TEAM_MARK = "gitlab:"
_TEAM_KEY = re.compile(r"\[gitlab:((?:[gp]\d+)(?:-via-g\d+)?)\]$")


def key_from_team_name(name: str) -> str | None:
    """The key of a team this tool manages, or None for anyone else's team."""
    m = _TEAM_KEY.search(name.strip())
    return m.group(1) if m else None


@dataclass(frozen=True)
class Node:
    """A GitLab group or project. `key` is 'g<id>' or 'p<id>' and never changes on rename."""

    key: str
    path: str
    parent: str | None  # key of the parent group; None for the root
    url: str | None = None  # web address, used to find the matching Semgrep project

    @property
    def is_project(self) -> bool:
        return self.key.startswith("p")


@dataclass(frozen=True)
class Grant:
    """A user added directly to a group or project."""

    node: str
    user: int
    level: int
    expires_at: str | None = None


@dataclass(frozen=True)
class Invite:
    """A group invited into a group or project, capped at `level`."""

    target: str  # node key the group was invited into
    group: str  # key of the invited group
    level: int
    expires_at: str | None = None


@dataclass(frozen=True)
class User:
    id: int
    username: str
    bot: bool = False
    active: bool = True
    # Addresses GitLab itself vouches for (enterprise-user email, SSO identity). Often empty.
    emails: tuple[str, ...] = ()


@dataclass
class Snapshot:
    """What was read from GitLab. `oracle` is GitLab's own answer per project, kept for the audit."""

    root: str
    nodes: dict[str, Node]
    users: dict[int, User]
    grants: list[Grant]
    invites: list[Invite]
    # project key -> {user id -> level} from `members/all`
    oracle: dict[str, dict[int, int]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    # Every group the reading started from, when there are several. `root` is the first.
    roots: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Team:
    """A Semgrep team to exist. `key` is the stable identity; `name` may change on a GitLab rename."""

    key: str
    name: str
    members: dict[int, str]  # user id -> Semgrep role
    projects: tuple[str, ...]  # project keys, sorted
    source: str  # human-readable reason this team exists


class Access:
    """Answers "what level does this user have here" from a snapshot."""

    def __init__(self, snap: Snapshot) -> None:
        self.snap = snap
        self._humans = {u.id for u in snap.users.values() if not u.bot and u.active}
        self._direct: dict[str, dict[int, int]] = {}
        for g in snap.grants:
            if g.user in self._humans and g.node in snap.nodes:
                slot = self._direct.setdefault(g.node, {})
                slot[g.user] = max(slot.get(g.user, 0), g.level)
        self._children: dict[str, list[str]] = {}
        for n in snap.nodes.values():
            if n.parent is not None:
                self._children.setdefault(n.parent, []).append(n.key)
        # GitLab allows a group to be invited into a place once; if a snapshot ever holds two, keep the stronger.
        strongest: dict[tuple[str, str], Invite] = {}
        for inv in snap.invites:
            pair = (inv.target, inv.group)
            if pair not in strongest or inv.level > strongest[pair].level:
                strongest[pair] = inv
        self._invites_at: dict[str, list[Invite]] = {}
        for inv in strongest.values():
            self._invites_at.setdefault(inv.target, []).append(inv)

    def chain(self, key: str) -> list[str]:
        """The node and its ancestors, nearest first."""
        out: list[str] = []
        cur: str | None = key
        while cur is not None and cur in self.snap.nodes:
            out.append(cur)
            cur = self.snap.nodes[cur].parent
        return out

    def direct(self, key: str) -> dict[int, int]:
        return self._direct.get(key, {})

    def inherited(self, key: str) -> dict[int, int]:
        """Level per user from direct membership on the node or any ancestor (no invites)."""
        out: dict[int, int] = {}
        for k in self.chain(key):
            for user, level in self.direct(k).items():
                out[user] = max(out.get(user, 0), level)
        return out

    def invite_members(self, inv: Invite) -> dict[int, int]:
        """Members an invite brings in, each at the lower of their role and the invite's role.

        Only people who are members of the invited group itself or of its ancestors count.
        People who reach the invited group through yet another invite do not: GitLab
        does not chain invites.
        """
        return {u: min(lvl, inv.level) for u, lvl in self.inherited(inv.group).items()}

    def invites_at(self, key: str) -> list[Invite]:
        return sorted(self._invites_at.get(key, []), key=lambda i: i.group)

    def is_human(self, user: int) -> bool:
        return user in self._humans

    def effective(self, key: str) -> dict[int, int]:
        """Level per user on a node, across every path."""
        out = self.inherited(key)
        for k in self.chain(key):
            for inv in self.invites_at(k):
                for user, level in self.invite_members(inv).items():
                    out[user] = max(out.get(user, 0), level)
        return out

    def projects_under(self, key: str) -> tuple[str, ...]:
        node = self.snap.nodes[key]
        if node.is_project:
            return (key,)
        found: list[str] = []
        stack = [key]
        while stack:
            for child in self._children.get(stack.pop(), []):
                (found if self.snap.nodes[child].is_project else stack).append(child)
        return tuple(sorted(found))

    def project_keys(self) -> list[str]:
        return sorted(k for k, n in self.snap.nodes.items() if n.is_project)


def team_name(path_part: str, key: str) -> str:
    """`<paths> [<key>]`, cut to Semgrep's limit while always keeping the key.

    Semgrep requires unique names after slugging, where `a/b` and `a-b` collide.
    The key holds GitLab ids, so it keeps names unique whatever the paths are.
    """
    suffix = f" [{TEAM_MARK}{key}]"
    room = TEAM_NAME_MAX - len(suffix)
    if len(path_part) > room:
        path_part = "..." + path_part[-(room - 3):]
    return path_part + suffix


def desired_teams(snap: Snapshot, role_map: dict[int, str] | None = None) -> list[Team]:
    """One team per grant point that gives at least one person something they would not otherwise have."""
    role_map = DEFAULT_ROLE_MAP if role_map is None else role_map
    access = Access(snap)
    teams: list[Team] = []

    def mapped(level: int) -> str | None:
        return role_map.get(level)

    for key in sorted(snap.nodes):
        node = snap.nodes[key]
        projects = access.projects_under(key)
        if not projects:
            continue

        # Direct members. A grant that adds nothing over what the user inherits from above is dropped,
        # otherwise every subgroup creator (GitLab makes them a direct Owner) would produce a team.
        above = access.inherited(node.parent) if node.parent else {}
        members = {}
        for user, level in access.direct(key).items():
            role = mapped(level)
            if role and ROLE_RANK[role] > ROLE_RANK.get(mapped(above.get(user, 0)) or "", 0):
                members[user] = role
        if members:
            teams.append(Team(key, team_name(node.path, key), members, projects, f"direct members of {node.path}"))

        # Invites into this node. Each is its own team because roles are capped by the invite.
        already = access.inherited(key)
        for inv in access.invites_at(key):
            members = {}
            for user, level in access.invite_members(inv).items():
                role = mapped(level)
                if role and ROLE_RANK[role] > ROLE_RANK.get(mapped(already.get(user, 0)) or "", 0):
                    members[user] = role
            if not members:
                continue
            group_path = snap.nodes[inv.group].path if inv.group in snap.nodes else inv.group
            tkey = f"{key}-via-{inv.group}"
            teams.append(
                Team(tkey, team_name(f"{node.path} via {group_path}", tkey), members, projects,
                     f"{group_path} invited into {node.path}")
            )
    return teams


def expected_roles(snap: Snapshot, role_map: dict[int, str] | None = None) -> dict[str, dict[int, str]]:
    """Per project, the Semgrep role each user should end up with, computed from the access rules."""
    role_map = DEFAULT_ROLE_MAP if role_map is None else role_map
    access = Access(snap)
    out: dict[str, dict[int, str]] = {}
    for p in access.project_keys():
        out[p] = {u: role_map[lvl] for u, lvl in access.effective(p).items() if lvl in role_map}
    return out


def roles_from_teams(teams: list[Team]) -> dict[str, dict[int, str]]:
    """Per project, the role each user gets from the union of their teams (highest wins)."""
    out: dict[str, dict[int, str]] = {}
    for team in teams:
        for p in team.projects:
            slot = out.setdefault(p, {})
            for user, role in team.members.items():
                if ROLE_RANK[role] > ROLE_RANK.get(slot.get(user, ""), 0):
                    slot[user] = role
    return out


@dataclass(frozen=True)
class Mismatch:
    check: str  # 'rules-vs-gitlab' or 'teams-vs-rules'
    project: str
    user: int
    expected: object
    got: object


def audit(snap: Snapshot, teams: list[Team], role_map: dict[int, str] | None = None) -> list[Mismatch]:
    """Two checks, both must be empty before anything is written to Semgrep.

    rules-vs-gitlab: the access rules in this file reproduce GitLab's own `members/all`, level for level.
    teams-vs-rules:  the union of the teams gives exactly the roles the rules call for.
    """
    access = Access(snap)
    problems: list[Mismatch] = []
    for p in access.project_keys():
        if p not in snap.oracle:
            continue
        ours = access.effective(p)
        theirs = {u: lvl for u, lvl in snap.oracle[p].items() if access.is_human(u)}
        for user in sorted(set(ours) | set(theirs)):
            if ours.get(user) != theirs.get(user):
                problems.append(Mismatch("rules-vs-gitlab", p, user, theirs.get(user), ours.get(user)))
    want = expected_roles(snap, role_map)
    have = roles_from_teams(teams)
    for p in access.project_keys():
        w, h = want.get(p, {}), have.get(p, {})
        for user in sorted(set(w) | set(h)):
            if w.get(user) != h.get(user):
                problems.append(Mismatch("teams-vs-rules", p, user, w.get(user), h.get(user)))
    return problems


def snapshot_to_dict(snap: Snapshot) -> dict:
    return {
        "root": snap.root,
        "roots": list(snap.roots),
        "nodes": [vars(n) for n in snap.nodes.values()],
        "users": [{**vars(u), "emails": list(u.emails)} for u in snap.users.values()],
        "grants": [vars(g) for g in snap.grants],
        "invites": [vars(i) for i in snap.invites],
        "oracle": {p: {str(u): lvl for u, lvl in m.items()} for p, m in snap.oracle.items()},
        "warnings": snap.warnings,
    }


def snapshot_from_dict(d: dict) -> Snapshot:
    return Snapshot(
        root=d["root"],
        roots=list(d.get("roots") or []),
        nodes={n["key"]: Node(**n) for n in d["nodes"]},
        users={u["id"]: User(**{**u, "emails": tuple(u.get("emails", ()))}) for u in d["users"]},
        grants=[Grant(**g) for g in d["grants"]],
        invites=[Invite(**i) for i in d["invites"]],
        oracle={p: {int(u): lvl for u, lvl in m.items()} for p, m in d.get("oracle", {}).items()},
        warnings=list(d.get("warnings", [])),
    )
