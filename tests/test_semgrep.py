import json

import httpx
import respx

from gitlab_team_sync.cli import main
from gitlab_team_sync.model import key_from_team_name, team_name
from gitlab_team_sync.semgrep import Semgrep, read_state

BASE = "https://semgrep.example"
DEP = f"{BASE}/api/permissions/v2/deployments/7"
AGENT = f"{BASE}/api/agent/deployments/7"


def mock_semgrep(router, ours="top/sub [gitlab:g2]"):
    router.post(f"{AGENT}/users/list").respond(json={"users": [{"id": 5, "email": "U101@corp.example"}]})
    router.post(f"{AGENT}/repos/search").respond(json={"repos": [{"id": "70", "name": "top/sub/proj", "url": "https://gitlab.example/top/sub/proj"}]})
    teams = router.post(f"{DEP}/teams/list")
    teams.side_effect = [
        httpx.Response(200, json={"teams": [{"id": "1", "name": "default", "isProjectDefault": True}], "cursor": "c1"}),
        httpx.Response(200, json={"teams": [{"id": "2", "name": ours}]}),
    ]
    router.get(f"{DEP}/teams/2/members").respond(json={"users": [{"userId": "5", "role": "TEAM_ROLE_READONLY"}]})
    repos = router.get(f"{DEP}/teams/2/repos")
    repos.side_effect = [httpx.Response(200, json={"repositoryIds": ["70"], "cursor": "x"}),
                         httpx.Response(200, json={"repositoryIds": ["70"], "cursor": "x"})]  # cursor that never ends


@respx.mock
def test_read_state_follows_cursors_reads_only_our_teams_and_never_writes():
    mock_semgrep(respx.mock)
    state = read_state(Semgrep("t", 7, BASE), lambda n: key_from_team_name(n) is not None)
    assert [t.name for t in state.teams] == ["default", "top/sub [gitlab:g2]"] and state.teams[0].is_default
    assert state.members == {"2": {"5": "readonly"}} and state.team_projects == {"2": {"70"}}
    assert state.users[0].email == "u101@corp.example"
    allowed = {("GET", None), ("POST", "list"), ("POST", "search")}
    assert all((c.request.method, c.request.url.path.rsplit("/", 1)[-1] if c.request.method == "POST" else None) in allowed
               for c in respx.calls)


@respx.mock
def test_rate_limit_is_waited_out():
    waits = []
    respx.post(f"{AGENT}/users/list").side_effect = [httpx.Response(429), httpx.Response(200, json={"users": []})]
    assert Semgrep("t", 7, BASE, sleep=waits.append).users() == [] and waits == [20]


@respx.mock
def test_cli_plan_shows_the_diff_against_semgrep(monkeypatch, capsys, tmp_path):
    from test_gitlab import mock_group
    mock_group(respx.mock)
    mock_semgrep(respx.mock, ours=team_name("top/sub", "g2"))
    monkeypatch.setenv("GITLAB_TOKEN", "t"); monkeypatch.setenv("SEMGREP_API_TOKEN", "t")
    ident = tmp_path / "ids.json"; ident.write_text(json.dumps({"u101": "u101@corp.example"}))
    code = main(["plan", "--root", "top", "--gitlab-url", "https://gitlab.example", "--semgrep-deployment", "7",
                 "--semgrep-url", BASE, "--identity-map", str(ident)])
    out = capsys.readouterr().out
    assert code == 0
    assert "~ member  u101: readonly -> member" in out
    assert "1 update" in out and "2 waiting" in out
    assert "No Semgrep account found for 2 GitLab users" in out and "1 not managed by this tool" in out


def test_cli_without_semgrep_token_fails_cleanly(monkeypatch, capsys, tmp_path):
    from build import Tree
    from gitlab_team_sync.model import snapshot_to_dict
    snap = tmp_path / "s.json"; snap.write_text(json.dumps(snapshot_to_dict(Tree().snap())))
    monkeypatch.delenv("SEMGREP_API_TOKEN", raising=False)
    assert main(["plan", "--snapshot", str(snap), "--semgrep-deployment", "7"]) == 1
    assert "SEMGREP_API_TOKEN" in capsys.readouterr().err


@respx.mock
def test_gitlab_username_is_taken_only_from_gitlab_sign_ins():
    respx.post(f"{AGENT}/users/list").respond(json={"users": [
        {"id": 1, "email": "a@corp.example", "login": "Alice", "authentication": ["gitlab", "simple"]},
        {"id": 2, "email": "b@corp.example", "login": "b@corp.example", "authentication": ["saml2"]}]})
    users = Semgrep("t", 7, BASE).users()
    assert [(u.id, u.gitlab_login) for u in users] == [("1", "alice"), ("2", "")]


@respx.mock
def test_teams_switched_off_is_reported_in_plain_words():
    import pytest
    from gitlab_team_sync.semgrep import SemgrepError
    respx.post(f"{DEP}/teams/list").respond(401, json={"error": "Project-level RBAC is not enabled for this deployment"})
    with pytest.raises(SemgrepError, match="Teams is not switched on"):
        Semgrep("t", 7, BASE).teams()
