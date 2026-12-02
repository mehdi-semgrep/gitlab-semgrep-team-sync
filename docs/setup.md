# Setup

Three parts: prepare Semgrep, prepare GitLab, then run the tool by hand before putting it on a schedule.

## 1. Prepare Semgrep

The tool can only limit what people see if Semgrep is set up so that teams decide access. Check each of these with an org Admin.

| Check | Where | Why |
|---|---|---|
| Teams is switched on | Settings > Access > Teams | Without it the tool stops with "Teams is not switched on" |
| The default role for new users is **Member** or **Read-only member**, not Admin | Settings > Access > Defaults | Admins see every project whatever their teams are |
| Existing users who should be limited have the Member or Read-only org role | Settings > Access > Users | Same reason |
| The default team has no ordinary users in it | Settings > Access > Teams | Semgrep puts every project in the default team. Anyone in that team sees everything. The tool never touches it |
| Projects are in Semgrep | Projects | A GitLab project is only added to teams once Semgrep has a project with the same repository address, through the GitLab connection or a CI scan |
| People can sign in | Settings > Access > Login methods | A person gets Semgrep access on the first run after their first sign-in, not before |

Create the token: Settings > Tokens > create an API token with the **Web API** scope. It must be created by an org Admin.

Find the deployment id:

```sh
curl -s -H "Authorization: Bearer $SEMGREP_API_TOKEN" https://semgrep.dev/api/v1/deployments
```

The `id` in the answer is the value for `--semgrep-deployment`.

## 2. Prepare GitLab

Create an access token with the **`read_api`** scope and nothing else. The tool sends only GET requests.

The group you mirror must be a top-level group. The account behind the token must be able to see every subgroup, project, member and group invite under it. The tool was verified with an Owner of the top-level group. A lower role may not see everything; if in doubt, compare the first `plan` output with what you know of the group.

Use a dedicated account or a group access token rather than a personal one, so the sync does not stop when someone leaves.

## 3. First run, by hand

```sh
uv sync
export GITLAB_TOKEN=...
export SEMGREP_API_TOKEN=...
```

**Step 1. Read GitLab only.**

```sh
uv run gitlab-team-sync plan --root <group>
```

This lists the teams GitLab calls for, each with the reason it exists, its members and its projects, and ends with a check line. `check: OK` means the teams give every person exactly the role GitLab reports on every project. Read a few teams you know well and confirm they look right.

**Step 2. Compare with Semgrep. Still writes nothing.**

```sh
uv run gitlab-team-sync plan --root <group> --semgrep-deployment <id> --record-dir runs
```

Look at three things:

- the teams marked CREATE, and whether their members and projects are what you expect;
- "No Semgrep account found for N GitLab users": people who have not signed in to Semgrep yet, or who cannot be matched. See [How it works](how-it-works.md#matching-people);
- "No Semgrep project found for N GitLab projects": projects Semgrep does not have yet.

**Step 3. Apply.**

```sh
uv run gitlab-team-sync apply --root <group> --semgrep-deployment <id>
```

The first run has no removals, so the removal limit does not come into play. The tool prints the plan, makes the changes one team at a time, and reads each team back.

**Step 4. Confirm with a real person.** Ask one non-admin user to open Semgrep and check that they see the projects they should, and none they should not. Then run `apply` again: it should report `Nothing to apply`.

Point `--root` at a top-level group. If you have several top-level groups, give them all in the same run: `--root group-a --root group-b`, or `--root group-a,group-b`.

- **All groups in one run.** Each run treats the managed teams it does not find under the groups it was given as no longer needed, and deletes them. Two separate runs with different groups against one Semgrep deployment would undo each other.
- **Groups are read into one picture.** A group invited from one of them into another is followed like any other invite.
- **A subgroup is not supported as a root.** Access that people inherit from the groups above it is not read; as soon as one person has such access, the check against GitLab's member lists fails and the run stops with exit code 2.

To go step by step instead, stay on `plan` until the output looks right for the whole group.

## 4. Put it on a schedule

The repository includes a GitLab CI pipeline, `.gitlab-ci.yml`:

| Job | When | What |
|---|---|---|
| `test` | every push and merge request | the test suite |
| `sync` | scheduled pipelines on the default branch | `apply`, with the run record kept as a job artifact for 90 days |
| `plan` | started by hand (Build > Pipelines > New pipeline, on the default branch) | `plan`, writes nothing |

In a **private** GitLab project that holds this repository:

1. Under Settings > CI/CD > Variables add:

   | Variable | Value | Flags |
   |---|---|---|
   | `GITLAB_TOKEN` | the GitLab token | masked, protected |
   | `SEMGREP_API_TOKEN` | the Semgrep token | masked, protected |
   | `SYNC_GITLAB_GROUP` | the group's full path or id; several separated by commas | |
   | `SEMGREP_DEPLOYMENT` | the deployment id | |
   | `SYNC_MAX_REMOVALS` | optional, default 25 | |
   | `SYNC_IDENTITY_MAP` | optional, a "File" type variable holding the identity map | |

2. Under Build > Pipeline schedules add a schedule on the default branch. The time between runs is the longest a removed GitLab access can survive in Semgrep. One run on a small group takes about a minute.
3. Start the `plan` job once by hand and read its output before the first scheduled run.

A failed `sync` job fails the pipeline, so GitLab's pipeline notifications tell you about any exit code other than 0. Only one sync runs at a time: a second pipeline waits for the first.

The image is pinned by digest. To update it, pick a release at least a week old and replace both the tag and the digest.

If your scheduled automation runs somewhere else, the same three commands work from any scheduler that can hold two secrets. See [Operations](operations.md) for exit codes.
