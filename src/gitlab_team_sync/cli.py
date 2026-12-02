"""Command line: read GitLab, work out the Semgrep teams it calls for, check them, and show what would change.

GitLab is only ever read. Semgrep is only written by the `apply` command.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from . import record
from .apply import ApplyResult, apply_plan
from .gitlab import DEFAULT_URL, GitLab, GitLabError, read_snapshot
from .model import Access, Snapshot, audit, desired_teams, key_from_team_name, snapshot_from_dict, snapshot_to_dict
from .plan import DEFAULT_MAX_REMOVALS, Plan, build_plan
from .semgrep import DEFAULT_URL as SEMGREP_URL
from .semgrep import Semgrep, SemgrepError, read_state

EXIT_OK, EXIT_ERROR, EXIT_MISMATCH, EXIT_GUARD = 0, 1, 2, 3


def _load(args: argparse.Namespace) -> Snapshot:
    if args.snapshot:
        with open(args.snapshot) as fh:
            return snapshot_from_dict(json.load(fh))
    roots = [r.strip() for given in (args.root or []) for r in given.split(",") if r.strip()]
    if not roots:
        raise GitLabError("Give --root <group> to read GitLab, or --snapshot <file>.")
    gl = GitLab(os.environ.get("GITLAB_TOKEN", ""), args.gitlab_url)
    snap = read_snapshot(gl, roots, with_oracle=not args.no_oracle)
    print(f"read {', '.join(roots)}: {gl.calls} GitLab calls", file=sys.stderr)
    return snap


def cmd_snapshot(args: argparse.Namespace) -> int:
    snap = _load(args)
    with open(args.out, "w") as fh:
        json.dump(snapshot_to_dict(snap), fh, indent=1)
    print(f"wrote {args.out}: {len(snap.nodes)} groups and projects, {len(snap.users)} users")
    return EXIT_OK


def cmd_plan(args: argparse.Namespace) -> int:
    return _run(args, write=False)


def cmd_apply(args: argparse.Namespace) -> int:
    if not args.semgrep_deployment:
        raise SemgrepError("apply needs --semgrep-deployment <id>.")
    return _run(args, write=True)


OUTCOMES = {EXIT_OK: "done", EXIT_ERROR: "finished with problems: see teams_failed, teams_not_as_planned and the refused lists",
            EXIT_MISMATCH: "stopped, nothing written: the teams do not reproduce the access GitLab reports",
            EXIT_GUARD: "stopped, nothing written: the plan removes more than the removal limit"}


def _run(args: argparse.Namespace, write: bool) -> int:
    """Run the command and, when a record directory is set, leave one record of the run whatever happens."""
    rec = record.start("apply" if write else "plan")
    directory = None if getattr(args, "no_record", False) else (args.record_dir or ("runs" if write else None))
    try:
        code = _run_steps(args, write, rec)
        rec["outcome"] = OUTCOMES[code]
    except (GitLabError, SemgrepError, OSError, json.JSONDecodeError) as exc:
        code, rec["outcome"] = EXIT_ERROR, f"error: {exc}"
        raise
    finally:
        rec["exit_code"] = code if rec["outcome"] else EXIT_ERROR
        if directory:
            print(f"record: {record.save(rec, directory)}", file=sys.stderr)
    return code


def _run_steps(args: argparse.Namespace, write: bool, rec: dict) -> int:
    snap = _load(args)
    teams = desired_teams(snap)
    problems = audit(snap, teams)
    rec["gitlab"] = record.gitlab_part(snap, f"snapshot file {args.snapshot}" if args.snapshot else "read live", args.gitlab_url)
    rec["role_map"] = record.ROLE_MAP_FOR_RECORD
    rec["teams_wanted"] = record.teams_part(snap, teams)
    rec["check"] = record.check_part(snap, problems)
    rec["left_out"] = record.left_out(snap, teams)
    access = Access(snap)
    name = lambda u: snap.users[u].username if u in snap.users else str(u)  # noqa: E731
    path = lambda k: snap.nodes[k].path if k in snap.nodes else k  # noqa: E731

    if args.json:
        json.dump({
            "teams": [{"key": t.key, "name": t.name, "source": t.source,
                       "members": {name(u): r for u, r in sorted(t.members.items())},
                       "projects": [path(p) for p in t.projects]} for t in teams],
            "mismatches": [vars(m) for m in problems],
            "warnings": snap.warnings,
        }, sys.stdout, indent=1)
        print()
    else:
        projects = access.project_keys()
        bots = sum(1 for u in snap.users.values() if u.bot)
        print(f"GitLab: {len(snap.nodes) - len(projects)} groups, {len(projects)} projects, "
              f"{len(snap.users) - bots} people, {bots} bots ignored, {len(snap.invites)} group invites")
        print(f"Semgrep teams needed: {len(teams)}\n")
        for t in teams:
            print(f"  {t.name}")
            print(f"    why:      {t.source}")
            print(f"    members:  {', '.join(f'{name(u)} ({r})' for u, r in sorted(t.members.items()))}")
            shown = ", ".join(path(p) for p in t.projects[:5]) + (f", and {len(t.projects) - 5} more" if len(t.projects) > 5 else "")
            print(f"    projects: {len(t.projects)}: {shown}\n")
        for w in snap.warnings:
            print(f"warning: {w}")
        if not snap.oracle:
            print("check: skipped the comparison with GitLab's own member lists (no oracle in this snapshot)")
        if problems:
            print(f"check: FAILED, {len(problems)} mismatches")
            for m in problems[:20]:
                print(f"  {m.check}: {path(m.project)} / {name(m.user)}: expected {m.expected}, got {m.got}")
        else:
            print(f"check: OK, the teams give every person the role GitLab reports on all {len(snap.oracle)} projects"
                  if snap.oracle else "check: OK, the teams match the access rules")
    if problems:
        return EXIT_MISMATCH
    if not args.semgrep_deployment:
        return EXIT_OK

    identity_map = {}
    if args.identity_map:
        with open(args.identity_map) as fh:
            identity_map = json.load(fh)
    rec["semgrep"] = {"url": args.semgrep_url, "deployment": str(args.semgrep_deployment)}
    sg = Semgrep(os.environ.get("SEMGREP_API_TOKEN", ""), args.semgrep_deployment, args.semgrep_url)
    state = read_state(sg, lambda n: key_from_team_name(n) is not None)
    print(f"read Semgrep deployment {args.semgrep_deployment}: {sg.calls} calls", file=sys.stderr)
    plan = build_plan(snap, teams, state, identity_map=identity_map, max_removals=args.max_removals)
    rec["plan"] = record.plan_part(plan, state)
    rec["left_out"] = record.left_out(snap, teams, plan)
    rec["warnings"] = list(plan.warnings)
    if args.json:
        json.dump({"teams": [vars(t) for t in plan.teams], "unmatched_users": plan.unmatched_users,
                   "unmatched_projects": plan.unmatched_projects, "warnings": plan.warnings,
                   "removals": plan.removals, "guard_tripped": plan.guard_tripped}, sys.stdout, indent=1)
        print()
    else:
        _print_plan(plan, state)
    if plan.guard_tripped:
        return EXIT_GUARD  # nothing is written past this point
    if not write:
        return EXIT_OK
    result = apply_plan(plan, sg)
    rec["applied"] = record.applied_part(result, sg.writes)
    rec["plan"] = record.plan_part(plan, state)  # again, now that new teams have their Semgrep ids
    print(f"applied to Semgrep deployment {args.semgrep_deployment}: {sg.writes} write calls", file=sys.stderr)
    if args.json:
        json.dump({"done": result.done, "failed": result.failed, "drift": result.drift,
                   "rejected_users": sorted(result.rejected_users),
                   "rejected_projects": sorted(result.rejected_projects)}, sys.stdout, indent=1)
        print()
    else:
        _print_result(plan, result)
    return EXIT_OK if result.ok else EXIT_ERROR


def _print_result(plan: Plan, result: ApplyResult) -> None:
    print(f"\nApplied: {len(result.done)} teams changed and checked" if plan.changed else "\nNothing to apply.")
    for line in result.failed:
        print(f"  FAILED  {line}")
    for line in result.drift:
        print(f"  NOT AS PLANNED  {line}")
    if result.rejected_users:
        print(f"  Semgrep refused {len(result.rejected_users)} users as not in the deployment: "
              + ", ".join(plan.user_labels.get(u, u) for u in sorted(result.rejected_users)))
    if result.rejected_projects:
        print(f"  Semgrep refused {len(result.rejected_projects)} projects as not in the deployment: "
              + ", ".join(plan.project_labels.get(p, p) for p in sorted(result.rejected_projects)))


def _print_plan(plan: Plan, state) -> None:
    who = lambda uid: plan.user_labels.get(uid, f"Semgrep user {uid}")  # noqa: E731
    proj = lambda pid: plan.project_labels.get(pid, f"project {pid}")  # noqa: E731
    counts: dict[str, int] = {}
    for t in plan.teams:
        counts[t.action] = counts.get(t.action, 0) + 1
    theirs = len(state.teams) - sum(1 for t in state.teams if key_from_team_name(t.name))
    print(f"\nSemgrep: {len(state.users)} users, {len(state.projects)} projects, {len(state.teams)} teams "
          f"({theirs} not managed by this tool and left alone)")
    print("Changes: " + (", ".join(f"{n} {a}" for a, n in sorted(counts.items())) or "none"))
    for t in plan.teams:
        if t.action == "unchanged":
            continue
        print(f"\n  {t.action.upper()}  {t.name}" + (f"  ({t.note})" if t.note else ""))
        if t.rename_from:
            print(f"    rename from: {t.rename_from}")
        for uid, role in t.add_members.items():
            print(f"    + member  {who(uid)} as {role}")
        for uid, (old, new) in t.change_roles.items():
            print(f"    ~ member  {who(uid)}: {old} -> {new}")
        for uid, role in t.remove_members.items():
            print(f"    - member  {who(uid)} (was {role})")
        for label, ids, sign in (("project", t.add_projects, "+"), ("project", t.remove_projects, "-")):
            for pid in ids[:10]:
                print(f"    {sign} {label} {proj(pid)}")
            if len(ids) > 10:
                print(f"    {sign} ... and {len(ids) - 10} more projects")
    if plan.unmatched_users:
        print(f"\nNo Semgrep account found for {len(plan.unmatched_users)} GitLab users (skipped until they sign in "
              f"or are added to the identity map): {', '.join(plan.unmatched_users[:10])}"
              + (" ..." if len(plan.unmatched_users) > 10 else ""))
    if plan.unmatched_projects:
        print(f"No Semgrep project found for {len(plan.unmatched_projects)} GitLab projects (not scanned yet): "
              f"{', '.join(plan.unmatched_projects[:10])}" + (" ..." if len(plan.unmatched_projects) > 10 else ""))
    for w in plan.warnings:
        print(f"warning: {w}")
    if plan.guard_tripped:
        print(f"\nSTOP: this plan removes {plan.removals} members or projects, more than the limit of {plan.max_removals}. "
              "Check GitLab was read correctly, then raise --max-removals to go ahead.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gitlab-team-sync", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, fn, text in (("snapshot", cmd_snapshot, "read GitLab and save what was read"),
                           ("plan", cmd_plan, "show the teams GitLab access calls for and check them"),
                           ("apply", cmd_apply, "show the plan, then make the changes on Semgrep")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--root", action="append",
                       help="GitLab group to read: id or full path. Repeat it, or separate with commas, for several groups")
        p.add_argument("--snapshot", help="use a saved snapshot instead of reading GitLab")
        p.add_argument("--gitlab-url", default=os.environ.get("GITLAB_URL", DEFAULT_URL))
        p.add_argument("--no-oracle", action="store_true", help="skip reading GitLab's own member list per project")
        p.set_defaults(fn=fn)
    sub.choices["snapshot"].add_argument("--out", default="snapshot.json")
    for name in ("plan", "apply"):
        p = sub.choices[name]
        p.add_argument("--json", action="store_true")
        p.add_argument("--semgrep-deployment", help="numeric Semgrep deployment id"
                       + ("; without it only the teams are shown" if name == "plan" else ""))
        p.add_argument("--semgrep-url", default=os.environ.get("SEMGREP_URL", SEMGREP_URL))
        p.add_argument("--identity-map", help="JSON file: GitLab username -> email, for users GitLab gives no address for")
        p.add_argument("--max-removals", type=int, default=DEFAULT_MAX_REMOVALS)
        p.add_argument("--record-dir", help="write a record of the run to this folder"
                       + (" (default: runs)" if name == "apply" else " (default: no record)"))
    sub.choices["apply"].add_argument("--no-record", action="store_true", help="do not write a record of the run")
    args = parser.parse_args(argv)
    try:
        return args.fn(args)
    except (GitLabError, SemgrepError, OSError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
