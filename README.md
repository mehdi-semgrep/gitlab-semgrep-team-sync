# gitlab-semgrep-team-sync

Keeps Semgrep teams in line with who can access what in GitLab.

The tool reads a GitLab group (members, inherited access, invited groups), works out the Semgrep teams that give each person the same reach, checks that result against GitLab's own member lists, and applies the difference to Semgrep. Run on a schedule, it means a developer sees in Semgrep the projects they can see in GitLab, with a matching role, and loses that access when they lose it in GitLab.

```mermaid
flowchart LR
    G[GitLab group<br/>members, inherited access,<br/>invited groups] -->|read only| T[Teams wanted]
    T --> C{Same access as<br/>GitLab reports?}
    C -->|no| X[Stop, write nothing]
    C -->|yes| D[Difference with Semgrep]
    D -->|apply| S[Semgrep teams]
    D --> R[Run record]
```

What it guarantees:

- GitLab is only ever read.
- Semgrep is written only by the `apply` command, and only to teams whose name ends in `[gitlab:<key>]`. Teams made by hand, the default team and directory-managed teams are never changed.
- Before anything is written, the teams are checked against GitLab's own member list for every project. If they would not give exactly the access GitLab reports, the run stops.
- A run that would remove an unusual amount of access stops and asks.
- Every `apply` leaves a record of what it read, what it decided and what it changed.

## Status

Version 0.1.0. Built on Semgrep's public API. It is not an official Semgrep product and comes without a support commitment. Teams is marked beta in Semgrep at the time of writing.

It has been verified end to end on gitlab.com with a small group, including a real removal of access. It has not yet been run at large size or against self-managed GitLab. [Limits and testing](docs/limits-and-testing.md) says exactly what has and has not been proven.

## Quick start

You need Python 3.11 or newer, [uv](https://docs.astral.sh/uv/), a GitLab token and a Semgrep API token. [Setup](docs/setup.md) has the full checklist.

```sh
uv sync

export GITLAB_TOKEN=...        # read_api scope
export SEMGREP_API_TOKEN=...   # Web API scope

# 1. Which teams does GitLab call for? Reads GitLab only.
uv run gitlab-team-sync plan --root <group>

# 2. What would change on Semgrep? Reads both, writes nothing.
uv run gitlab-team-sync plan --root <group> --semgrep-deployment <id>

# 3. Make the changes, then read every changed team back to confirm.
uv run gitlab-team-sync apply --root <group> --semgrep-deployment <id>
```

`<group>` is the GitLab group's full path or numeric id; give several as `--root a --root b` or `--root a,b`. `<id>` is the numeric Semgrep deployment id.

## Documentation

| Document | Read it to |
|---|---|
| [Setup](docs/setup.md) | prepare Semgrep and GitLab, do the first run, and put the tool on a schedule |
| [How it works](docs/how-it-works.md) | understand which teams are created, how roles map, and how people and projects are matched |
| [Operations](docs/operations.md) | run it day to day: exit codes, the run record, troubleshooting, removing the tool |
| [Security and data](docs/security-and-data.md) | review the tokens, what is read and written, and what the records contain |
| [Limits and testing](docs/limits-and-testing.md) | see what has been verified, what has not, and the known limits |

## Options

For `plan` and `apply`:

| Option | Meaning |
|---|---|
| `--root GROUP` | GitLab group to mirror: full path or numeric id. For several groups, repeat the option or separate them with commas |
| `--semgrep-deployment ID` | Numeric Semgrep deployment id. Without it, `plan` only shows the teams GitLab calls for |
| `--identity-map file.json` | GitLab username to email, for people the automatic matching does not cover. See `examples/identity-map.example.json` |
| `--max-removals N` | Stop if the plan removes more than N members or projects in total. Default 25 |
| `--record-dir DIR` | Where the run record goes. `apply` defaults to `runs/`; `plan` writes none unless this is set |
| `--no-record` | `apply` only: write no record |
| `--snapshot file.json` | Use a GitLab reading saved earlier with the `snapshot` command instead of reading GitLab |
| `--no-oracle` | Skip reading GitLab's own member list per project. Faster, but the result is then checked against the tool's rules only |
| `--gitlab-url`, `--semgrep-url` | For self-managed GitLab or another Semgrep tenant. Also `GITLAB_URL`, `SEMGREP_URL` |
| `--json` | Machine-readable output |

## Development

```sh
uv sync
uv run pytest     # 328 tests, no network needed
```

| File | Role |
|---|---|
| `src/gitlab_team_sync/gitlab.py` | Reads GitLab (GET only) |
| `src/gitlab_team_sync/model.py` | Access rules, team builder, the check against GitLab's member lists |
| `src/gitlab_team_sync/semgrep.py` | Semgrep reads, and the three write calls |
| `src/gitlab_team_sync/plan.py` | Matching and the difference |
| `src/gitlab_team_sync/apply.py` | Carrying out a plan and reading it back |
| `src/gitlab_team_sync/record.py` | The run record |
| `src/gitlab_team_sync/cli.py` | Commands and exit codes |
| `.gitlab-ci.yml` | Tests on push, the sync on a schedule |
