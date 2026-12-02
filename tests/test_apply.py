import json

import httpx
import pytest
import respx
from build import Tree, random_tree
from fake import FakeSemgrep, link

from gitlab_team_sync.apply import GuardTripped, apply_plan
from gitlab_team_sync.cli import main
from gitlab_team_sync.model import DEVELOPER, MAINTAINER, OWNER, REPORTER, desired_teams, key_from_team_name, snapshot_to_dict, team_name
from gitlab_team_sync.plan import build_plan
from gitlab_team_sync.semgrep import Semgrep, read_state

OURS = lambda n: key_from_team_name(n) is not None  # noqa: E731


def gitlab():
    """top > a > (p1, p2); user 1 Owner on top, user 2 Developer on a, user 3 Reporter on p2."""
    t = Tree()
    t.group("top/a"); t.project("top/a/p1"); t.project("top/a/p2")
    t.grant("top", 1, OWNER); t.grant("top/a", 2, DEVELOPER); t.grant("top/a/p2", 3, REPORTER)
    return t


def plan_for(tree, fake, **kw):
    snap = tree.snap()
    return build_plan(snap, desired_teams(snap), read_state(fake, OURS), **kw)


def sync(tree, fake, **kw):
    plan = plan_for(tree, fake, **kw)
    return plan, apply_plan(plan, fake)


def wanted(tree):
    """What Semgrep should hold for this tree: team name -> (members, projects)."""
    snap = tree.snap()
    return {t.name: ({f"s{u}": r for u, r in t.members.items()}, {f"r:{snap.nodes[p].path}" for p in t.projects})
            for t in desired_teams(snap)}


def test_first_apply_creates_the_teams_and_a_second_plan_finds_nothing_to_do():
    t = gitlab(); fake = link(t)
    plan, result = sync(t, fake)
    assert result.ok and len(result.done) == 3
    assert fake.by_name() == wanted(t)
    assert fake.writes == 6  # per team: one create, one update carrying members and projects
    assert not plan_for(t, fake).changed


def test_changes_in_gitlab_are_carried_over_and_other_teams_are_never_touched():
    t = gitlab(); fake = link(t)
    hand = fake.add_team("hand-made", {"s1": "manager"}, {"r:top/a/p1"})
    sync(t, fake)
    t2 = Tree()  # a renamed to b, user 2 promoted, user 3 gone, user 4 new on p1
    t2.group("top/b"); t2.project("top/b/p1"); t2.project("top/b/p2")
    t2.grant("top", 1, OWNER); t2.grant("top/b", 2, MAINTAINER); t2.grant("top/b/p1", 4, REPORTER)
    link(t2, fake)
    before = len(fake.log)
    plan, result = sync(t2, fake)
    assert result.ok and {p.action for p in plan.changed} == {"create", "update", "delete"}
    ours = {n: v for n, v in fake.by_name().items() if n != "hand-made"}
    assert ours == wanted(t2)
    assert fake.m[hand] == {"s1": "manager"} and fake.p[hand] == {"r:top/a/p1"}
    assert all(entry[1] != hand for entry in fake.log[before:] if entry[0] != "create")
    assert not plan_for(t2, fake).changed


@pytest.mark.parametrize("seed", range(60))
def test_any_tree_then_any_other_tree_converges_in_one_apply_each(seed):
    first, second = random_tree(seed), random_tree(seed + 1000)
    fake = link(first)
    hand = fake.add_team("hand-made", {"s1": "member"})
    for tree in (first, second):
        link(tree, fake)
        _plan, result = sync(tree, fake, max_removals=10 ** 6)
        assert result.ok
        assert {n: v for n, v in fake.by_name().items() if n != "hand-made"} == wanted(tree)
        assert not plan_for(tree, fake).changed
    assert fake.m[hand] == {"s1": "member"}


def test_a_user_semgrep_refuses_is_singled_out_and_everyone_else_goes_through():
    t = Tree(); t.project("top/p")
    for uid in range(1, 10):
        t.grant("top", uid, DEVELOPER)
    fake = link(t); fake.gone_users = {"s4"}
    _plan, result = sync(t, fake)
    assert result.rejected_users == {"s4"} and not result.ok and not result.failed and not result.drift
    (members, projects), = fake.by_name().values()
    assert set(members) == {f"s{u}" for u in range(1, 10)} - {"s4"} and projects == {"r:top/p"}


def test_a_project_semgrep_refuses_is_singled_out_too():
    t = Tree()
    for i in range(6):
        t.project(f"top/p{i}")
    t.grant("top", 1, DEVELOPER)
    fake = link(t); fake.gone_projects = {"r:top/p2"}
    _plan, result = sync(t, fake)
    assert result.rejected_projects == {"r:top/p2"} and not result.rejected_users
    (members, projects), = fake.by_name().values()
    assert members == {"s1": "member"} and projects == {f"r:top/p{i}" for i in range(6)} - {"r:top/p2"}


def test_one_team_failing_does_not_stop_the_others():
    t = gitlab(); fake = link(t)
    clash = team_name("top/a", t.keys["top/a"]).replace("/", "-").replace("[", "").replace("]", "").replace(":", " ")
    fake.add_team(clash)  # a hand-made team whose name collides once Semgrep normalises it
    _plan, result = sync(t, fake)
    assert len(result.failed) == 1 and "409" in result.failed[0] and len(result.done) == 2 and not result.ok


def test_guard_stops_before_the_first_write():
    t = gitlab(); fake = link(t)
    sync(t, fake)
    empty = Tree(); empty.grant("top", 1, OWNER); link(empty, fake)
    writes = fake.writes
    with pytest.raises(GuardTripped):
        apply_plan(plan_for(empty, fake, max_removals=2), fake)
    assert fake.writes == writes


def test_an_update_semgrep_accepts_but_does_not_carry_out_is_reported():
    t = gitlab(); fake = link(t); fake.drop_adds = True
    _plan, result = sync(t, fake)
    assert len(result.drift) == 3 and not result.done and not result.ok


def test_removal_names_the_current_role_and_deletion_survives_a_stale_project_count():
    t = gitlab(); fake = link(t)
    sync(t, fake)
    doomed = next(tid for tid, row in fake.team_rows.items() if key_from_team_name(row.name) == t.keys["top/a/p2"])
    fake.stale_count.add(doomed)
    t2 = gitlab(); t2.grants.pop(); link(t2, fake)  # user 3 loses the direct grant on p2
    _plan, result = sync(t2, fake)
    assert result.ok and doomed not in fake.team_rows
    updates = [e for e in fake.log if e[0] == "update" and e[1] == doomed]
    assert updates[1][3] == [("s3", "remove", "readonly")] and updates[1][4] == [("r:top/a/p2", "remove")]
    assert updates[2][3] == [] and updates[2][4] == [("r:top/a/p2", "remove")]  # the re-send
    assert [e[0] for e in fake.log if e[1] == doomed and e[0] == "delete"] == ["delete", "delete"]


def test_more_than_500_actions_are_split_over_several_updates():
    t = Tree()
    for i in range(620):
        t.project(f"top/p{i}")
    for uid in range(1, 4):
        t.grant("top", uid, REPORTER)
    fake = link(t)
    _plan, result = sync(t, fake)
    assert result.ok and fake.writes == 3  # create, then 500 + 120 projects
    assert len(next(iter(fake.p.values()))) == 620


BASE = "https://semgrep.example"
TEAMS = f"{BASE}/api/permissions/v2/deployments/7/teams"


@respx.mock
def test_write_calls_have_the_shape_the_api_accepts_and_are_spaced_out():
    respx.post(TEAMS).respond(json={"team": {"id": "55", "name": "x"}})
    patch = respx.patch(f"{TEAMS}/55").respond(json={"team": {}})
    delete = respx.delete(f"{TEAMS}/55").respond(json={})
    now, waits = [0.0], []
    sg = Semgrep("t", 7, BASE, sleep=lambda s: (waits.append(round(s, 2)), now.__setitem__(0, now[0] + s)), clock=lambda: now[0])
    assert sg.create_team("a [gitlab:g2]") == "55"
    sg.update_team("55", name="b [gitlab:g2]", users=[("5", "set", "readonly"), ("6", "remove", "manager")],
                   projects=[("70", "add"), ("71", "remove")])
    sg.delete_team("55")
    assert json.loads(respx.calls[0].request.content) == {"team": {"name": "a [gitlab:g2]"}}
    assert json.loads(patch.calls[0].request.content) == {"team": {
        "name": "b [gitlab:g2]",
        "users": [{"userId": "5", "role": "TEAM_ROLE_READONLY", "action": "UPDATE_ACTION_UPDATE"},
                  {"userId": "6", "role": "TEAM_ROLE_MANAGER", "action": "UPDATE_ACTION_REMOVE"}],
        "repositories": [{"repositoryId": "70", "action": "UPDATE_ACTION_ADD"},
                         {"repositoryId": "71", "action": "UPDATE_ACTION_REMOVE"}]}}
    assert "content-type" not in delete.calls[0].request.headers and not delete.calls[0].request.content
    assert waits == [0.65, 0.65] and sg.writes == 3


@respx.mock
def test_a_refusal_carries_the_status_and_body_so_apply_can_tell_why():
    respx.patch(f"{TEAMS}/55").respond(400, json={"error": "User(s) must be members of the deployment"})
    from gitlab_team_sync.semgrep import SemgrepError
    with pytest.raises(SemgrepError) as err:
        Semgrep("t", 7, BASE, sleep=lambda s: None).update_team("55", users=[("5", "set", "member")])
    assert err.value.status == 400 and "must be members of the deployment" in err.value.body


def _cli(monkeypatch, tmp_path, tree, fake, *extra):
    snap = tmp_path / "s.json"; snap.write_text(json.dumps(snapshot_to_dict(tree.snap())))
    monkeypatch.setattr("gitlab_team_sync.cli.Semgrep", lambda *a, **k: fake)
    return main(["apply", "--snapshot", str(snap), "--record-dir", str(tmp_path / "runs"), *extra])


def test_cli_apply_writes_and_reports(monkeypatch, capsys, tmp_path):
    t = gitlab(); fake = link(t)
    assert _cli(monkeypatch, tmp_path, t, fake, "--semgrep-deployment", "7") == 0
    out = capsys.readouterr().out
    assert "Changes: 3 create" in out and "Applied: 3 teams changed and checked" in out
    assert _cli(monkeypatch, tmp_path, t, fake, "--semgrep-deployment", "7") == 0
    assert "Nothing to apply." in capsys.readouterr().out


def test_cli_apply_exits_3_on_the_guard_and_1_on_a_refused_user_or_missing_deployment(monkeypatch, capsys, tmp_path):
    t = gitlab(); fake = link(t)
    _cli(monkeypatch, tmp_path, t, fake, "--semgrep-deployment", "7")
    empty = Tree(); empty.grant("top", 1, OWNER); link(empty, fake)
    writes = fake.writes
    assert _cli(monkeypatch, tmp_path, empty, fake, "--semgrep-deployment", "7", "--max-removals", "2") == 3
    assert fake.writes == writes and "STOP" in capsys.readouterr().out
    t3 = gitlab(); fake3 = link(t3); fake3.gone_users = {"s2"}
    assert _cli(monkeypatch, tmp_path, t3, fake3, "--semgrep-deployment", "7") == 1
    assert "refused 1 users" in capsys.readouterr().out
    assert _cli(monkeypatch, tmp_path, t, fake) == 1 and "--semgrep-deployment" in capsys.readouterr().err


def test_blocked_and_waiting_teams_get_no_write_calls():
    t = gitlab(); fake = link(t)
    directory = fake.add_team(team_name("top/a", t.keys["top/a"]), {"s3": "manager"}, scim_managed=True)
    del fake.user_rows["s1"]  # the root team now has nobody to hold: it waits
    plan, result = sync(t, fake)
    assert {p.action for p in plan.teams} == {"blocked", "waiting", "create"}
    assert result.ok and len(result.done) == 1 and fake.m[directory] == {"s3": "manager"}
    assert [e[0] for e in fake.log] == ["create", "update"]


def test_two_top_level_groups_in_one_run_keep_each_others_teams():
    from gitlab_team_sync.model import Node
    t = gitlab()
    t.nodes["g50"] = Node("g50", "second", None); t.keys["second"] = "g50"
    t.project("second/lib"); t.grant("second", 5, DEVELOPER)
    t.invite("top/a/p1", "second", REPORTER)  # a group of one root invited into a project of the other
    fake = link(t)
    plan, result = sync(t, fake)
    assert result.ok and fake.by_name() == wanted(t) and len(fake.team_rows) == 5
    assert not plan_for(t, fake).changed  # no team of either root is seen as left over
    names = {n: m for n, (m, _p) in fake.by_name().items()}
    assert names[next(n for n in names if "via second" in n)] == {"s5": "readonly"}
