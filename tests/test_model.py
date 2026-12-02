import random

import pytest
from build import Tree, random_tree

from gitlab_team_sync.model import (DEVELOPER, GUEST, MAINTAINER, MANAGER, MEMBER, OWNER, READONLY, REPORTER,
                                    TEAM_NAME_MAX, Access, audit, desired_teams, expected_roles, roles_from_teams,
                                    snapshot_from_dict, snapshot_to_dict, team_name)

OWNER_ID, USER2, BOT = 1, 2, 9


def live_group() -> Tree:
    """The structure built and read back on the live test group on 2026-12-01."""
    t = Tree("top")
    for g in ("top/alpha", "top/alpha/team-a", "top/beta"):
        t.group(g)
    for p in ("top/alpha/app1", "top/alpha/team-a/svc1", "top/beta/lib1"):
        t.project(p)
    t.user(BOT, bot=True)
    for g in ("top", "top/alpha", "top/alpha/team-a", "top/beta"):
        t.grant(g, OWNER_ID, OWNER)  # GitLab makes a subgroup's creator a direct Owner
    for p in ("top/alpha/app1", "top/alpha/team-a/svc1", "top/beta/lib1"):
        t.grant(p, BOT, DEVELOPER)  # GitLab adds this bot to every new project
    t.grant("top/beta", USER2, DEVELOPER)
    t.grant("top/alpha/team-a", USER2, GUEST, "2026-12-08")
    t.invite("top/alpha/app1", "top/beta", REPORTER)
    return t


# What GitLab's members/all returned on the live group, before and after the second invite.
LIVE_BEFORE = {
    "top/alpha/app1": {OWNER_ID: OWNER, BOT: DEVELOPER, USER2: REPORTER},
    "top/alpha/team-a/svc1": {OWNER_ID: OWNER, BOT: DEVELOPER, USER2: GUEST},
    "top/beta/lib1": {OWNER_ID: OWNER, BOT: DEVELOPER, USER2: DEVELOPER},
}
LIVE_AFTER = {**LIVE_BEFORE, "top/alpha/team-a/svc1": {OWNER_ID: OWNER, BOT: DEVELOPER, USER2: DEVELOPER}}


def test_rules_reproduce_gitlab_on_the_live_structure():
    t = live_group()
    snap = t.snap(LIVE_BEFORE)
    assert audit(snap, desired_teams(snap)) == []
    t.invite("top/alpha/team-a", "top/beta", MAINTAINER)
    snap = t.snap(LIVE_AFTER)
    assert audit(snap, desired_teams(snap)) == []


def test_live_structure_needs_four_teams_not_one_per_project_or_subgroup():
    t = live_group()
    t.invite("top/alpha/team-a", "top/beta", MAINTAINER)
    teams = {t_.source: t_ for t_ in desired_teams(t.snap())}
    assert set(teams) == {
        "direct members of top",
        "direct members of top/beta",
        "top/beta invited into top/alpha/app1",
        "top/beta invited into top/alpha/team-a",
    }
    assert teams["direct members of top"].members == {OWNER_ID: MANAGER}
    assert len(teams["direct members of top"].projects) == 3
    assert teams["direct members of top/beta"].members == {USER2: MEMBER}
    assert teams["top/beta invited into top/alpha/app1"].members == {USER2: READONLY}
    assert teams["top/beta invited into top/alpha/team-a"].members == {USER2: MEMBER}


def test_a_bot_on_every_project_creates_no_team():
    t = Tree()
    t.user(BOT, bot=True)
    for i in range(5):
        t.project(f"top/p{i}")
        t.grant(f"top/p{i}", BOT, DEVELOPER)
    t.grant("top", OWNER_ID, OWNER)
    assert [x.source for x in desired_teams(t.snap())] == ["direct members of top"]


def test_blocked_user_gets_nothing():
    t = Tree()
    t.project("top/p")
    t.user(5, active=False)
    t.grant("top", 5, DEVELOPER)
    assert desired_teams(t.snap()) == []


def test_invite_caps_the_role_and_highest_path_wins():
    t = Tree()
    t.group("top/x"); t.group("top/y"); t.project("top/y/p")
    t.grant("top/x", 5, MAINTAINER)
    t.invite("top/y", "top/x", REPORTER)
    acc = Access(t.snap())
    assert acc.effective(t.keys["top/y/p"]) == {5: REPORTER}
    t.grant("top/y/p", 5, DEVELOPER)
    assert Access(t.snap()).effective(t.keys["top/y/p"]) == {5: DEVELOPER}


def test_inherited_members_of_an_invited_group_come_along():
    t = Tree()
    t.group("top/x"); t.group("top/x/deep"); t.group("top/y"); t.project("top/y/p")
    t.grant("top/x", 5, DEVELOPER)  # inherited member of top/x/deep
    t.invite("top/y", "top/x/deep", MAINTAINER)
    assert Access(t.snap()).effective(t.keys["top/y/p"]) == {5: DEVELOPER}


def test_invites_do_not_chain():
    t = Tree()
    t.group("top/a"); t.group("top/b"); t.group("top/c"); t.project("top/c/p")
    t.grant("top/a", 5, DEVELOPER)
    t.invite("top/b", "top/a", DEVELOPER)  # user 5 reaches b only through an invite
    t.invite("top/c", "top/b", DEVELOPER)
    assert Access(t.snap()).effective(t.keys["top/c/p"]) == {}


def test_access_only_flows_down():
    t = Tree()
    t.group("top/a"); t.project("top/a/p"); t.project("top/q")
    t.grant("top/a", 5, DEVELOPER)
    roles = expected_roles(t.snap())
    assert roles[t.keys["top/a/p"]] == {5: MEMBER}
    assert roles[t.keys["top/q"]] == {}


def test_guest_only_grant_makes_no_team():
    t = Tree()
    t.project("top/p")
    t.grant("top", 5, GUEST)
    assert desired_teams(t.snap()) == []


def test_group_without_projects_makes_no_team():
    t = Tree()
    t.group("top/empty")
    t.grant("top/empty", 5, OWNER)
    assert desired_teams(t.snap()) == []


def test_stronger_grant_lower_down_is_kept_and_weaker_one_dropped():
    t = Tree()
    t.group("top/a"); t.project("top/a/p")
    t.grant("top", 5, DEVELOPER); t.grant("top/a", 5, MAINTAINER)   # stronger below: kept
    t.grant("top", 6, MAINTAINER); t.grant("top/a", 6, DEVELOPER)   # weaker below: dropped
    by_source = {x.source: x.members for x in desired_teams(t.snap())}
    assert by_source["direct members of top"] == {5: MEMBER, 6: MANAGER}
    assert by_source["direct members of top/a"] == {5: MANAGER}


def test_team_names_are_unique_and_within_the_limit_even_when_paths_collide():
    assert team_name("a/b", "g1") != team_name("a-b", "g2")
    long = team_name("x/" * 200 + "leaf", "g123-via-g456")
    assert len(long) <= TEAM_NAME_MAX and long.endswith(" [gitlab:g123-via-g456]") and "leaf" in long


def test_team_key_survives_a_rename():
    t = Tree(); t.project("top/p"); t.grant("top", 5, DEVELOPER)
    before = desired_teams(t.snap())[0]
    t.nodes["g1"] = type(t.nodes["g1"])("g1", "renamed", None)
    after = desired_teams(t.snap())[0]
    assert before.key == after.key and before.name != after.name


def test_audit_reports_a_difference_with_gitlab():
    t = Tree(); t.project("top/p"); t.grant("top", 5, DEVELOPER)
    snap = t.snap({"top/p": {5: MAINTAINER}})
    [m] = audit(snap, desired_teams(snap))
    assert (m.check, m.user, m.expected, m.got) == ("rules-vs-gitlab", 5, MAINTAINER, DEVELOPER)


def test_snapshot_round_trips_through_json():
    snap = live_group().snap(LIVE_BEFORE)
    again = snapshot_from_dict(snapshot_to_dict(snap))
    assert again == snap


@pytest.mark.parametrize("seed", range(200))
def test_union_of_teams_equals_the_rules_on_random_trees(seed):
    t = random_tree(seed)
    snap = t.snap()
    teams = desired_teams(snap)
    want = {p: r for p, r in expected_roles(snap).items() if r}
    assert roles_from_teams(teams) == want
    assert len({x.key for x in teams}) == len(teams) and len({x.name for x in teams}) == len(teams)
    assert all(x.members and x.projects for x in teams)


def test_only_names_with_the_mark_are_recognised_as_ours():
    from gitlab_team_sync.model import key_from_team_name
    assert key_from_team_name(team_name("a/b", "g12")) == "g12"
    assert key_from_team_name(team_name("a via b", "p3-via-g4")) == "p3-via-g4"
    for foreign in ("platform-team", "a/b [g12]", "[gitlab:g12] renamed by hand", "x [gitlab:team]", "spike-team-1"):
        assert key_from_team_name(foreign) is None
