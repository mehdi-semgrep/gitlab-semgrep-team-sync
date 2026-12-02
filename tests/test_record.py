import json
import os
import stat

from build import Tree
from fake import FakeSemgrep, link

from gitlab_team_sync import record
from gitlab_team_sync.cli import main
from gitlab_team_sync.model import DEVELOPER, GUEST, OWNER, REPORTER, User, snapshot_to_dict
from gitlab_team_sync.semgrep import SemgrepError, SemgrepUser


def gitlab():
    t = Tree()
    t.group("top/a"); t.project("top/a/p1"); t.project("top/a/p2")
    t.grant("top", 1, OWNER); t.grant("top/a", 2, DEVELOPER); t.grant("top/a/p2", 3, REPORTER)
    return t


def run(monkeypatch, tmp_path, tree, fake, command="apply", *extra):
    snap = tmp_path / "s.json"; snap.write_text(json.dumps(snapshot_to_dict(tree.snap())))
    monkeypatch.setattr("gitlab_team_sync.cli.Semgrep", lambda *a, **k: fake)
    monkeypatch.setenv("SEMGREP_API_TOKEN", "SECRET-TOKEN-VALUE")
    monkeypatch.chdir(tmp_path)
    code = main([command, "--snapshot", str(snap), "--semgrep-deployment", "7", *extra])
    files = sorted((tmp_path / "runs").glob("*.json")) if (tmp_path / "runs").exists() else []
    return code, files


def test_apply_leaves_one_record_with_the_reading_the_reasons_and_the_changes(monkeypatch, tmp_path):
    t = gitlab(); fake = link(t)
    code, files = run(monkeypatch, tmp_path, t, fake)
    assert code == 0 and len(files) == 1 and files[0].name.endswith("-apply-7.json")
    assert stat.S_IMODE(os.stat(files[0]).st_mode) == 0o600
    text = files[0].read_text(); rec = json.loads(text)
    assert rec["command"] == "apply" and rec["exit_code"] == 0 and rec["outcome"] == "done"
    assert rec["started_at"] <= rec["finished_at"] and rec["record_version"] == 1
    assert rec["gitlab"]["projects"] == 2 and len(rec["gitlab"]["reading"]["direct_members"]) == 3
    assert rec["gitlab"]["roots"] == ["top"]
    assert rec["role_map"] == {"20": "readonly", "30": "member", "40": "manager", "50": "manager"}
    wanted = {w["key"]: w for w in rec["teams_wanted"]}
    assert wanted[t.keys["top/a"]]["members"] == {"user2": "member"} and "direct members" in wanted[t.keys["top/a"]]["why"]
    created = [x for x in rec["plan"]["teams"] if x["action"] == "create"]
    assert len(created) == 3 and all(x["semgrep_team"] for x in created)  # the new team ids are in the record
    assert {"semgrep_user": "s2", "gitlab_user": "user2", "role": "member"} in [m for x in created for m in x["add_members"]]
    assert len(rec["applied"]["teams_done"]) == 3 and rec["applied"]["write_calls"] == 6
    assert rec["left_out"] == {"people": [], "projects": []}


def test_record_holds_no_addresses_and_no_token(monkeypatch, tmp_path):
    t = gitlab(); fake = link(t)
    _code, files = run(monkeypatch, tmp_path, t, fake)
    text = files[0].read_text()
    assert "@" not in text and "corp.example" not in text and "SECRET-TOKEN-VALUE" not in text


def test_everyone_left_out_is_listed_with_the_reason(monkeypatch, tmp_path):
    t = gitlab()
    t.user(4, bot=True); t.grant("top/a/p1", 4, DEVELOPER)
    t.user(5, active=False); t.grant("top/a", 5, DEVELOPER)
    t.grant("top/a", 6, GUEST)
    t.grant("top/a/p1", 7, REPORTER)
    fake = link(t)
    del fake.user_rows["s2"]  # user2 never signed in to Semgrep
    fake.user_rows["s7b"] = SemgrepUser("s7b", "user7@corp.example")  # user7 has two Semgrep accounts
    del fake.project_rows["r:top/a/p2"]
    code, files = run(monkeypatch, tmp_path, t, fake)
    rec = json.loads(files[0].read_text())
    reasons = {p["gitlab_user"]: p["reason"] for p in rec["left_out"]["people"]}
    assert reasons == {"user2": record.NO_ACCOUNT, "user4": record.BOT, "user5": record.INACTIVE,
                       "user6": record.NO_ROLE, "user7": record.SEVERAL_ACCOUNTS}
    assert rec["left_out"]["projects"] == [{"gitlab_project": "top/a/p2", "reason": record.NO_PROJECT}]
    waiting = [x for x in rec["plan"]["teams"] if x["action"] == "waiting"]
    assert waiting and all(x["note"] for x in waiting)


def test_plan_writes_a_record_only_when_asked_and_apply_can_be_told_not_to(monkeypatch, tmp_path):
    t = gitlab(); fake = link(t)
    assert run(monkeypatch, tmp_path, t, fake, "plan") == (0, [])
    code, files = run(monkeypatch, tmp_path, t, fake, "plan", "--record-dir", "runs")
    rec = json.loads(files[0].read_text())
    assert code == 0 and rec["command"] == "plan" and "applied" not in rec and fake.writes == 0
    assert len(run(monkeypatch, tmp_path, t, fake, "apply", "--no-record")[1]) == 1  # still only the plan record


def test_a_stopped_run_and_a_failed_run_are_recorded_too(monkeypatch, tmp_path):
    t = gitlab(); fake = link(t)
    run(monkeypatch, tmp_path, t, fake)
    empty = Tree(); empty.grant("top", 1, OWNER); link(empty, fake)
    code, files = run(monkeypatch, tmp_path, empty, fake, "apply", "--max-removals", "2")
    stopped = next(r for r in map(lambda f: json.loads(f.read_text()), files) if r["exit_code"] == 3)
    assert code == 3 and stopped["exit_code"] == 3 and "removal limit" in stopped["outcome"] and "applied" not in stopped
    assert stopped["plan"]["stopped_by_removal_limit"] and stopped["plan"]["removals"] > 2

    def off():
        raise SemgrepError("Teams is not switched on for this Semgrep deployment.", 401, "RBAC is not enabled")
    fake.teams = off
    code, files = run(monkeypatch, tmp_path, t, fake)
    failed = next(r for r in map(lambda f: json.loads(f.read_text()), files) if r["exit_code"] == 1)
    assert code == 1 and failed["exit_code"] == 1 and failed["outcome"].startswith("error: Teams is not switched on")
    assert failed["teams_wanted"] and "plan" not in failed  # what was known before the failure is kept


def test_problems_during_apply_show_in_the_record(monkeypatch, tmp_path):
    t = gitlab(); fake = link(t); fake.gone_users = {"s2"}
    code, files = run(monkeypatch, tmp_path, t, fake)
    rec = json.loads(files[0].read_text())
    assert code == 1 and rec["applied"]["users_refused_by_semgrep"] == ["s2"] and "problems" in rec["outcome"]
