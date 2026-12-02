"""Carry out a plan on Semgrep, one team at a time, and check each team afterwards.

A failure on one team is recorded and the run moves on. Every step is safe to repeat: a run
that stops half way leaves teams the next plan picks up as ordinary updates.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .plan import Plan, TeamPlan
from .semgrep import MAX_ACTIONS, Semgrep, SemgrepError

# Semgrep refuses a whole update when one user or project in it is not in the deployment.
NOT_A_USER = "must be members of the deployment"
NOT_A_PROJECT = "must belong to the deployment"
NOT_EMPTY = "non-empty"


class GuardTripped(RuntimeError):
    pass


@dataclass
class ApplyResult:
    done: list[str] = field(default_factory=list)  # team names applied and verified
    failed: list[str] = field(default_factory=list)  # "team name: what went wrong"
    drift: list[str] = field(default_factory=list)  # applied without error, but the team does not hold what was planned
    rejected_users: set[str] = field(default_factory=set)  # Semgrep user ids refused as not in the deployment
    rejected_projects: set[str] = field(default_factory=set)

    @property
    def ok(self) -> bool:
        return not (self.failed or self.drift or self.rejected_users or self.rejected_projects)


def _chunks(items: list, size: int = MAX_ACTIONS):
    return [items[i:i + size] for i in range(0, len(items), size)]


def _bisect(send, items: list, marker: str, rejected: set[str]) -> None:
    """Send `items`; when Semgrep refuses the batch because of one of them, halve until the
    offenders are alone, record them, and let the rest through. A refused batch applies nothing."""
    items = [i for i in items if i[0] not in rejected]
    if not items:
        return
    try:
        send(items)
    except SemgrepError as exc:
        if exc.status != 400 or marker not in exc.body:
            raise
        if len(items) == 1:
            rejected.add(items[0][0])
            return
        mid = len(items) // 2
        _bisect(send, items[:mid], marker, rejected)
        _bisect(send, items[mid:], marker, rejected)


def _send(sg: Semgrep, team_id: str, users: list, projects: list, result: ApplyResult) -> None:
    user_chunks, project_chunks = _chunks(users), _chunks(projects)
    for i in range(max(len(user_chunks), len(project_chunks))):
        u = user_chunks[i] if i < len(user_chunks) else []
        p = project_chunks[i] if i < len(project_chunks) else []
        try:
            sg.update_team(team_id, users=u, projects=p)
        except SemgrepError as exc:
            if exc.status != 400 or not (NOT_A_USER in exc.body or NOT_A_PROJECT in exc.body):
                raise
            _bisect(lambda part: sg.update_team(team_id, users=part), u, NOT_A_USER, result.rejected_users)
            _bisect(lambda part: sg.update_team(team_id, projects=part), p, NOT_A_PROJECT, result.rejected_projects)


def _actions(tp: TeamPlan) -> tuple[list, list]:
    # Removals and role changes go before additions, so nobody holds more than planned on the way.
    users = ([(uid, "remove", role) for uid, role in tp.remove_members.items()]
             + [(uid, "set", new) for uid, (_old, new) in tp.change_roles.items()]
             + [(uid, "set", role) for uid, role in tp.add_members.items()])
    projects = [(pid, "remove") for pid in tp.remove_projects] + [(pid, "add") for pid in tp.add_projects]
    return users, projects


def _apply_team(sg: Semgrep, tp: TeamPlan, result: ApplyResult) -> None:
    users, projects = _actions(tp)
    if tp.action == "create":
        tp.team_id = sg.create_team(tp.name)
    elif tp.rename_from:
        sg.update_team(tp.team_id, name=tp.name)
    if users or projects:
        _send(sg, tp.team_id, users, projects, result)
    if tp.action == "delete":
        try:
            sg.delete_team(tp.team_id)
        except SemgrepError as exc:
            if NOT_EMPTY not in exc.body or not projects:
                raise
            # A team can still be reported as non-empty right after its projects were removed.
            # Sending the removals once more clears that, and the deletion then goes through.
            for part in _chunks(projects):
                sg.update_team(tp.team_id, projects=part)
            sg.delete_team(tp.team_id)
        return

    # Confirm by reading the team back, rather than by the counts in the update response.
    want_members = {u: r for u, r in tp.expect_members.items()
                    if not (u in result.rejected_users and u in tp.add_members)}
    want_projects = {p for p in tp.expect_projects if p not in result.rejected_projects}
    have_members, have_projects = sg.team_members(tp.team_id), sg.team_projects(tp.team_id)
    if have_members != want_members or have_projects != want_projects:
        wrong_members = sorted(set(have_members.items()) ^ set(want_members.items()))
        wrong_projects = sorted(have_projects ^ want_projects)
        raise _Drift(f"{len(wrong_members)} member entries and {len(wrong_projects)} projects differ from the plan")


class _Drift(RuntimeError):
    pass


def apply_plan(plan: Plan, sg: Semgrep) -> ApplyResult:
    if plan.guard_tripped:
        raise GuardTripped(f"plan removes {plan.removals} members or projects; the limit is {plan.max_removals}")
    result = ApplyResult()
    for tp in plan.teams:
        if tp.action not in ("create", "update", "delete"):
            continue
        try:
            _apply_team(sg, tp, result)
            result.done.append(tp.name)
        except _Drift as exc:
            result.drift.append(f"{tp.name}: {exc}")
        except SemgrepError as exc:
            result.failed.append(f"{tp.name}: {exc}")
    return result
