"""One record per run, for audit.

It answers, for the moment of the run: what GitLab said, which Semgrep teams that calls for and why,
what was changed in Semgrep, and who or what was left out and for which reason. It holds GitLab
usernames and ids but no email addresses and no tokens.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from importlib import metadata

from .model import DEFAULT_ROLE_MAP, Access, Snapshot, Team

RECORD_VERSION = 1

NO_ROLE = "GitLab role gives no Semgrep access (below Reporter, or only on groups without projects)"
NO_ACCOUNT = "no Semgrep account found (not signed in to Semgrep yet, or no username or address match)"
SEVERAL_ACCOUNTS = "several Semgrep accounts match this person"
BOT = "bot account"
INACTIVE = "blocked or deactivated in GitLab"
NO_PROJECT = "no Semgrep project with this repository address (not scanned or not connected yet)"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def start(command: str) -> dict:
    try:
        version = metadata.version("gitlab-semgrep-team-sync")
    except metadata.PackageNotFoundError:  # pragma: no cover - running from a source tree
        version = "unknown"
    return {"record_version": RECORD_VERSION, "tool": f"gitlab-semgrep-team-sync {version}", "command": command,
            "started_at": now(), "finished_at": None, "exit_code": None, "outcome": None}


def gitlab_part(snap: Snapshot, source: str, url: str) -> dict:
    projects = Access(snap).project_keys()
    bots = sum(1 for u in snap.users.values() if u.bot)
    return {
        "url": url, "source": source, "roots": [snap.nodes[r].path if r in snap.nodes else r for r in (snap.roots or [snap.root])],
        "groups": len(snap.nodes) - len(projects), "projects": len(projects),
        "people": len(snap.users) - bots, "bots": bots, "group_invites": len(snap.invites),
        "warnings": list(snap.warnings),
        # The reading itself, so the decision can be re-derived later. Addresses are left out on purpose.
        "reading": {
            "nodes": [{"key": n.key, "path": n.path, "parent": n.parent, "url": n.url} for n in snap.nodes.values()],
            "users": [{"id": u.id, "username": u.username, "bot": u.bot, "active": u.active} for u in snap.users.values()],
            "direct_members": [vars(g) for g in snap.grants],
            "group_invites": [vars(i) for i in snap.invites],
            "gitlab_member_lists": {p: {str(u): lvl for u, lvl in m.items()} for p, m in snap.oracle.items()},
        },
    }


def teams_part(snap: Snapshot, teams: list[Team]) -> list[dict]:
    name = lambda u: snap.users[u].username if u in snap.users else str(u)  # noqa: E731
    return [{"key": t.key, "name": t.name, "why": t.source,
             "members": {name(u): role for u, role in sorted(t.members.items())},
             "projects": [snap.nodes[p].path if p in snap.nodes else p for p in t.projects]} for t in teams]


def check_part(snap: Snapshot, problems: list) -> dict:
    return {"compared_with_gitlab_member_lists": bool(snap.oracle), "projects_compared": len(snap.oracle),
            "ok": not problems, "mismatches": [vars(m) for m in problems]}


def plan_part(plan, state) -> dict:
    who = lambda uid: plan.user_labels.get(uid, "")  # noqa: E731
    proj = lambda pid: plan.project_labels.get(pid, "")  # noqa: E731
    people = lambda d: [{"semgrep_user": uid, "gitlab_user": who(uid), "role": role} for uid, role in d.items()]  # noqa: E731
    projects = lambda ids: [{"semgrep_project": pid, "name": proj(pid)} for pid in ids]  # noqa: E731
    return {
        "semgrep_users": len(state.users), "semgrep_projects": len(state.projects), "semgrep_teams": len(state.teams),
        "removals": plan.removals, "removal_limit": plan.max_removals, "stopped_by_removal_limit": plan.guard_tripped,
        "teams": [{"key": t.key, "name": t.name, "action": t.action, "semgrep_team": t.team_id, "note": t.note,
                   "renamed_from": t.rename_from, "add_members": people(t.add_members),
                   "change_roles": [{"semgrep_user": uid, "gitlab_user": who(uid), "from": old, "to": new}
                                    for uid, (old, new) in t.change_roles.items()],
                   "remove_members": people(t.remove_members), "add_projects": projects(t.add_projects),
                   "remove_projects": projects(t.remove_projects)} for t in plan.teams],
    }


def left_out(snap: Snapshot, teams: list[Team], plan=None) -> dict:
    """Everyone and everything GitLab knows that ends up with nothing in Semgrep, with the reason."""
    in_a_team = {u for t in teams for u in t.members}
    unmatched = set(plan.unmatched_users) if plan else set()
    several = set(plan.ambiguous_users) if plan else set()
    people = []
    for u in sorted(snap.users.values(), key=lambda u: u.username.lower()):
        reason = (BOT if u.bot else INACTIVE if not u.active else NO_ROLE if u.id not in in_a_team
                  else SEVERAL_ACCOUNTS if u.username in several else NO_ACCOUNT if u.username in unmatched else None)
        if reason:
            people.append({"gitlab_user": u.username, "gitlab_id": u.id, "reason": reason})
    projects = [{"gitlab_project": p, "reason": NO_PROJECT} for p in (plan.unmatched_projects if plan else [])]
    return {"people": people, "projects": projects}


def applied_part(result, writes: int) -> dict:
    return {"write_calls": writes, "teams_done": list(result.done), "teams_failed": list(result.failed),
            "teams_not_as_planned": list(result.drift), "users_refused_by_semgrep": sorted(result.rejected_users),
            "projects_refused_by_semgrep": sorted(result.rejected_projects)}


def save(rec: dict, directory: str) -> str:
    """Write the record, readable by its owner only, under a name that sorts by time."""
    rec["finished_at"] = now()
    os.makedirs(directory, exist_ok=True)
    stamp = rec["started_at"].replace("-", "").replace(":", "").replace(".", "")
    target = rec.get("semgrep", {}).get("deployment") or "gitlab-only"
    base = os.path.join(directory, f"{stamp}-{rec['command']}-{target}")
    path, n = base + ".json", 1
    while os.path.exists(path):  # two runs in the same second
        n += 1
        path = f"{base}-{n}.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(rec, fh, indent=1)
        fh.write("\n")
    return path


ROLE_MAP_FOR_RECORD = {str(level): role for level, role in sorted(DEFAULT_ROLE_MAP.items())}
