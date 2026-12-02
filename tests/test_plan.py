from build import Tree

from gitlab_team_sync.model import DEVELOPER, MAINTAINER, OWNER, REPORTER, User, desired_teams, team_name
from gitlab_team_sync.plan import build_plan, match_projects, match_users, normalise_url
from gitlab_team_sync.semgrep import SemgrepProject, SemgrepState, SemgrepTeam, SemgrepUser


def gitlab():
    """top > a > (p1, p2); user 1 Owner on top, user 2 Developer on a, user 3 Reporter on p2."""
    t = Tree()
    t.group("top/a"); t.project("top/a/p1"); t.project("top/a/p2")
    for path in ("top/a/p1", "top/a/p2"):
        key = t.keys[path]
        t.nodes[key] = type(t.nodes[key])(key, path, t.nodes[key].parent, f"https://gitlab.com/{path}")
    t.grant("top", 1, OWNER); t.grant("top/a", 2, DEVELOPER); t.grant("top/a/p2", 3, REPORTER)
    for uid in (1, 2, 3):
        t.users[uid] = User(uid, f"user{uid}", emails=(f"user{uid}@corp.example",))
    return t


def semgrep(teams=(), members=None, team_projects=None, users=(1, 2, 3)):
    return SemgrepState(
        users=[SemgrepUser(f"s{u}", f"user{u}@corp.example") for u in users],
        projects=[SemgrepProject("r1", "top/a/p1", "https://gitlab.com/top/a/p1"),
                  SemgrepProject("r2", "top/a/p2", "https://gitlab.com/top/a/p2"),
                  SemgrepProject("r9", "top/a/p1", "https://dev.azure.com/top/a/_git/p1")],
        teams=list(teams), members=members or {}, team_projects=team_projects or {})


def plan_for(t, state, **kw):
    snap = t.snap()
    return build_plan(snap, desired_teams(snap), state, **kw)


def by_action(plan):
    return {(p.action, p.key) for p in plan.teams}


def test_first_run_creates_every_team_with_matched_members_and_projects():
    t = gitlab()
    plan = plan_for(t, semgrep())
    assert by_action(plan) == {("create", "g1"), ("create", t.keys["top/a"]), ("create", t.keys["top/a/p2"])}
    top = next(p for p in plan.teams if p.key == "g1")
    assert top.add_members == {"s1": "manager"} and top.add_projects == ["r1", "r2"]
    assert plan.removals == 0 and not plan.guard_tripped


def test_same_name_on_another_host_is_never_matched():
    t = gitlab()
    matched, unmatched = match_projects(t.snap(), semgrep())
    assert "r9" not in {sid for ids in matched.values() for sid in ids} and unmatched == []


def test_two_semgrep_projects_for_one_repository_are_both_attached():
    t = gitlab()
    state = semgrep()
    state.projects.append(SemgrepProject("r1b", "local_scan/p1", "https://gitlab.com/top/a/p1.git"))
    assert match_projects(t.snap(), state)[0][t.keys["top/a/p1"]] == ["r1", "r1b"]


def test_url_normalising():
    same = {normalise_url(u) for u in ("https://GitLab.com/Top/A/p1", "http://gitlab.com/top/a/p1/", "gitlab.com/top/a/p1.git")}
    assert same == {"gitlab.com/top/a/p1"}


def test_second_run_with_everything_in_place_changes_nothing():
    t = gitlab()
    a, p2 = t.keys["top/a"], t.keys["top/a/p2"]
    teams = [SemgrepTeam("t1", team_name("top", "g1")), SemgrepTeam("t2", team_name("top/a", a)),
             SemgrepTeam("t3", team_name("top/a/p2", p2)), SemgrepTeam("t4", "someone-elses-team")]
    state = semgrep(teams, {"t1": {"s1": "manager"}, "t2": {"s2": "member"}, "t3": {"s3": "readonly"}},
                    {"t1": {"r1", "r2"}, "t2": {"r1", "r2"}, "t3": {"r2"}})
    plan = plan_for(t, state)
    assert plan.changed == [] and {p.action for p in plan.teams} == {"unchanged"}
    assert all(p.team_id != "t4" for p in plan.teams)


def test_role_change_removal_and_project_moves_are_minimal_and_carry_the_old_role():
    t = gitlab()
    a = t.keys["top/a"]
    t.grants = [g for g in t.grants if g.user != 2]; t.grant("top/a", 2, MAINTAINER)  # promoted
    teams = [SemgrepTeam("t2", team_name("top/a", a))]
    state = semgrep(teams, {"t2": {"s2": "member", "s3": "readonly"}}, {"t2": {"r1", "r7"}})
    tp = next(p for p in plan_for(t, state).teams if p.key == a)
    assert tp.action == "update"
    assert tp.change_roles == {"s2": ("member", "manager")}
    assert tp.remove_members == {"s3": "readonly"}  # current role recorded: a removal without it does nothing
    assert tp.add_projects == ["r2"] and tp.remove_projects == ["r7"] and tp.add_members == {}


def test_rename_in_gitlab_renames_the_team_instead_of_recreating_it():
    t = gitlab()
    a = t.keys["top/a"]
    state = semgrep([SemgrepTeam("t2", team_name("top/old-name", a))], {"t2": {"s2": "member"}}, {"t2": {"r1", "r2"}})
    tp = next(p for p in plan_for(t, state).teams if p.key == a)
    assert tp.action == "update" and tp.rename_from == team_name("top/old-name", a) and tp.removals == 0


def test_team_no_longer_needed_is_emptied_and_deleted_and_foreign_teams_are_ignored():
    t = gitlab()
    gone = SemgrepTeam("t8", team_name("top/gone", "g999"))
    state = semgrep([gone, SemgrepTeam("t9", "hand-made")], {"t8": {"s2": "member"}}, {"t8": {"r1"}})
    plan = plan_for(t, state)
    tp = next(p for p in plan.teams if p.action == "delete")
    assert (tp.team_id, tp.remove_members, tp.remove_projects) == ("t8", {"s2": "member"}, ["r1"])
    assert all(p.team_id != "t9" for p in plan.teams)


def test_user_without_semgrep_account_is_skipped_and_reported():
    t = gitlab()
    plan = plan_for(t, semgrep(users=(1, 2)))
    assert plan.unmatched_users == ["user3"]
    waiting = next(p for p in plan.teams if p.key == t.keys["top/a/p2"])
    assert waiting.action == "waiting" and "members" in waiting.note


def test_project_not_in_semgrep_is_reported_and_team_waits():
    t = gitlab()
    state = semgrep(); state.projects = [p for p in state.projects if p.id != "r2"]
    plan = plan_for(t, state)
    assert plan.unmatched_projects == ["top/a/p2"]
    assert next(p for p in plan.teams if p.key == t.keys["top/a/p2"]).action == "waiting"
    assert next(p for p in plan.teams if p.key == "g1").add_projects == ["r1"]


def test_identity_map_supplies_addresses_gitlab_does_not_give():
    t = gitlab()
    t.users[2] = User(2, "user2")  # GitLab gives no address
    snap = t.snap()
    assert match_users(snap, semgrep())[1] == ["user2"]
    matched, unmatched, _ = match_users(snap, semgrep(), {"User2": "USER2@corp.example"})
    assert matched[2] == "s2" and unmatched == []


def test_address_matching_two_semgrep_accounts_is_skipped_with_a_warning():
    t = gitlab()
    state = semgrep(); state.users.append(SemgrepUser("s2b", "user2@corp.example"))
    matched, _, warnings = match_users(t.snap(), state)
    assert 2 not in matched and "user2" in warnings[0]


def test_bots_and_blocked_users_are_not_reported_as_unmatched():
    t = gitlab()
    t.user(50, bot=True); t.user(51, active=False)
    assert match_users(t.snap(), semgrep())[1] == []


def test_removal_guard_trips_when_gitlab_suddenly_reads_empty():
    t = gitlab()
    a = t.keys["top/a"]
    state = semgrep([SemgrepTeam("t2", team_name("top/a", a))],
                    {"t2": {f"s{i}": "member" for i in range(30)}}, {"t2": {"r1", "r2"}})
    t.grants = [g for g in t.grants if g.node != a]  # GitLab read lost every member of the group
    plan = plan_for(t, state)
    assert plan.removals == 32 and plan.guard_tripped
    assert not plan_for(t, state, max_removals=100).guard_tripped


def test_duplicate_team_keys_and_directory_managed_teams_are_blocked_not_changed():
    t = gitlab()
    a = t.keys["top/a"]
    dup = [SemgrepTeam("t2", team_name("top/a", a)), SemgrepTeam("t3", team_name("top/a-copy", a)),
           SemgrepTeam("t1", team_name("top", "g1"), scim_managed=True)]
    plan = plan_for(t, semgrep(dup))
    blocked = {p.key: p for p in plan.teams if p.action == "blocked"}
    assert set(blocked) == {a, "g1"} and not any(p.has_changes for p in blocked.values())


def test_gitlab_username_matches_only_semgrep_users_who_sign_in_through_gitlab():
    t = gitlab()
    for uid in (1, 2, 3):
        t.users[uid] = User(uid, f"User{uid}")  # GitLab gives no address
    state = semgrep(users=())
    state.users = [SemgrepUser("s1", "one@elsewhere.example", gitlab_login="user1"),
                   SemgrepUser("s2", "user2")]  # same text, but not a GitLab sign-in: not trusted
    matched, unmatched, warnings = match_users(t.snap(), state)
    assert matched == {1: "s1"} and unmatched == ["User2", "User3"] and not warnings


def test_identity_map_wins_over_the_gitlab_username_and_a_double_match_is_skipped():
    t = gitlab()
    for uid in (1, 2, 3):
        t.users[uid] = User(uid, f"user{uid}", emails=(f"user{uid}@corp.example",) if uid == 2 else ())
    state = semgrep(users=(2,))
    state.users += [SemgrepUser("g1", "x@corp.example", gitlab_login="user1"), SemgrepUser("m1", "mapped@corp.example"),
                    SemgrepUser("g2", "y@corp.example", gitlab_login="user2")]
    matched, _unmatched, warnings = match_users(t.snap(), state, {"user1": "mapped@corp.example"})
    assert matched == {1: "m1"}  # user 2 has an address match and a different username match: skipped
    assert any("user2" in w for w in warnings)
