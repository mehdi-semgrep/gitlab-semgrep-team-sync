import httpx
import respx

from gitlab_team_sync.cli import main
from gitlab_team_sync.gitlab import GitLab, read_snapshot
from gitlab_team_sync.model import DEVELOPER, OWNER, REPORTER, audit, desired_teams

API = "https://gitlab.example/api/v4"


def member(uid, level, **kw):
    return {"id": uid, "username": f"u{uid}", "access_level": level, "state": "active", "membership_state": "active", **kw}


def mock_group(router):
    """top (g1) > sub (g2) > proj (p10); g3 'other' sits outside the tree and is invited into the project."""
    router.get(f"{API}/groups/top").respond(json={"id": 1, "full_path": "top", "parent_id": None, "shared_with_groups": []})
    router.get(f"{API}/groups/1/descendant_groups").respond(json=[{"id": 2, "full_path": "top/sub", "parent_id": 1}])
    router.get(f"{API}/groups/2", params={"with_projects": "false"}).respond(json={"id": 2, "full_path": "top/sub", "parent_id": 1, "shared_with_groups": []})
    router.get(f"{API}/groups/1/projects").respond(json=[{
        "id": 10, "path_with_namespace": "top/sub/proj", "namespace": {"id": 2},
        "shared_with_groups": [{"group_id": 3, "group_full_path": "other", "group_access_level": REPORTER, "expires_at": None}]}])
    router.get(f"{API}/groups/1/members").respond(json=[member(100, OWNER)])
    router.get(f"{API}/groups/2/members").respond(json=[member(101, DEVELOPER), member(102, DEVELOPER, membership_state="awaiting")])
    router.get(f"{API}/projects/10/members").respond(json=[member(900, DEVELOPER)])
    router.get(f"{API}/projects/10/members/all").respond(
        json=[member(100, OWNER), member(101, DEVELOPER), member(900, DEVELOPER), member(103, REPORTER)])
    router.get(f"{API}/groups/3", params={"with_projects": "false"}).respond(json={"id": 3, "full_path": "other", "parent_id": None})
    router.get(f"{API}/groups/3/members/all").respond(json=[member(103, DEVELOPER)])
    for uid in (100, 101, 103):
        router.get(f"{API}/users/{uid}").respond(json={"id": uid, "bot": False, "state": "active"})
    router.get(f"{API}/users/900").respond(json={"id": 900, "bot": True, "state": "active"})


@respx.mock
def test_read_snapshot_builds_teams_that_match_gitlab():
    mock_group(respx.mock)
    snap = read_snapshot(GitLab("t", "https://gitlab.example"), "top")
    teams = desired_teams(snap)
    assert audit(snap, teams) == []
    assert {t.source: {snap.users[u].username: r for u, r in t.members.items()} for t in teams} == {
        "direct members of top": {"u100": "manager"},
        "direct members of top/sub": {"u101": "member"},
        "other invited into top/sub/proj": {"u103": "readonly"},
    }
    assert snap.users[900].bot and 102 not in snap.users  # pending member is skipped
    assert any("outside top" in w for w in snap.warnings)
    assert all(call.request.method == "GET" for call in respx.calls)


@respx.mock
def test_unreadable_invited_group_is_a_warning_and_the_audit_catches_the_gap():
    mock_group(respx.mock)
    respx.get(f"{API}/groups/3", params={"with_projects": "false"}).respond(404)
    snap = read_snapshot(GitLab("t", "https://gitlab.example"), "top")
    assert any("cannot be read" in w for w in snap.warnings)
    assert [(m.check, m.user) for m in audit(snap, desired_teams(snap))] == [("rules-vs-gitlab", 103)]


@respx.mock
def test_pagination_follows_next_link_and_rate_limit_is_waited_out():
    waits = []
    route = respx.get(f"{API}/groups/1/members")
    route.side_effect = [
        httpx.Response(429, headers={"Retry-After": "7"}),
        httpx.Response(200, json=[member(1, OWNER)], headers={"Link": f'<{API}/groups/1/members?page=2>; rel="next"'}),
        httpx.Response(200, json=[member(2, OWNER)]),
    ]
    gl = GitLab("t", "https://gitlab.example", sleep=waits.append)
    assert [m["id"] for m in gl.many("/groups/1/members")] == [1, 2]
    assert waits == [7.0]


@respx.mock
def test_cli_plan_prints_teams_and_exits_zero(monkeypatch, capsys):
    mock_group(respx.mock)
    monkeypatch.setenv("GITLAB_TOKEN", "t")
    assert main(["plan", "--root", "top", "--gitlab-url", "https://gitlab.example"]) == 0
    out = capsys.readouterr().out
    assert "Semgrep teams needed: 3" in out and "check: OK" in out and "1 bots ignored" in out


def test_cli_without_token_fails_cleanly(monkeypatch, capsys):
    monkeypatch.delenv("GITLAB_TOKEN", raising=False)
    assert main(["plan", "--root", "top"]) == 1
    assert "GITLAB_TOKEN" in capsys.readouterr().err


def mock_second_root(router):
    """`other` (g3) read as a group of its own: one project, user 103 as Developer."""
    router.get(f"{API}/groups/other").respond(json={"id": 3, "full_path": "other", "parent_id": None, "shared_with_groups": []})
    router.get(f"{API}/groups/3/descendant_groups").respond(json=[])
    router.get(f"{API}/groups/3/projects").respond(json=[{"id": 11, "path_with_namespace": "other/lib", "namespace": {"id": 3}, "shared_with_groups": []}])
    router.get(f"{API}/groups/3/members").respond(json=[member(103, DEVELOPER)])
    router.get(f"{API}/projects/11/members").respond(json=[])
    router.get(f"{API}/projects/11/members/all").respond(json=[member(103, DEVELOPER)])


@respx.mock
def test_several_groups_are_read_into_one_picture_and_invites_between_them_are_followed():
    mock_group(respx.mock); mock_second_root(respx.mock)
    snap = read_snapshot(GitLab("t", "https://gitlab.example"), ["top", "other"])
    teams = desired_teams(snap)
    assert audit(snap, teams) == []
    assert snap.roots == ["g1", "g3"] and snap.nodes["g1"].parent is None and snap.nodes["g3"].parent is None
    assert {t.source: {snap.users[u].username: r for u, r in t.members.items()} for t in teams} == {
        "direct members of top": {"u100": "manager"},
        "direct members of top/sub": {"u101": "member"},
        "direct members of other": {"u103": "member"},
        "other invited into top/sub/proj": {"u103": "readonly"},  # capped by the invite, as within one group
    }
    assert not any("outside" in w for w in snap.warnings)  # `other` was read, not approximated
    assert all(call.request.method == "GET" for call in respx.calls)


@respx.mock
def test_a_group_given_twice_or_inside_another_is_read_once():
    mock_group(respx.mock)
    respx.get(f"{API}/groups/top%2Fsub").respond(json={"id": 2, "full_path": "top/sub", "parent_id": 1, "shared_with_groups": []})
    respx.get(f"{API}/groups/2/descendant_groups").respond(json=[])
    respx.get(f"{API}/groups/2/projects").respond(json=[{
        "id": 10, "path_with_namespace": "top/sub/proj", "namespace": {"id": 2},
        "shared_with_groups": [{"group_id": 3, "group_full_path": "other", "group_access_level": REPORTER, "expires_at": None}]}])
    gl = GitLab("t", "https://gitlab.example")
    single = read_snapshot(gl, "top")
    nested = read_snapshot(gl, ["top", "top/sub", "top"])
    assert nested.nodes == single.nodes and nested.grants == single.grants and nested.invites == single.invites
    assert nested.roots == ["g1", "g2"] and nested.oracle == single.oracle
    assert nested.nodes["g2"].parent == "g1" and not any("not a top-level group" in w for w in nested.warnings)
    assert audit(nested, desired_teams(nested)) == []


@respx.mock
def test_cli_takes_several_roots_repeated_or_comma_separated(monkeypatch, capsys):
    mock_group(respx.mock); mock_second_root(respx.mock)
    monkeypatch.setenv("GITLAB_TOKEN", "t")
    for args in (["--root", "top", "--root", "other"], ["--root", "top, other"]):
        assert main(["plan", *args, "--gitlab-url", "https://gitlab.example"]) == 0
        out = capsys.readouterr().out
        assert "Semgrep teams needed: 4" in out and "check: OK" in out and "outside" not in out
