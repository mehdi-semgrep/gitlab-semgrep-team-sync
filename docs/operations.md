# Operations

## Exit codes

| Code | Meaning | What to do |
|---|---|---|
| 0 | Done. Semgrep matches the plan, or there was nothing to change | Nothing |
| 1 | An error, or something was not applied as planned | Read the output. A failed team or a refused user is named, and the other teams were still applied. Fix the cause and run again: every step is safe to repeat |
| 2 | The teams the tool worked out do not give the access GitLab itself reports. Nothing was written | Do not override. Keep the output and a GitLab reading (`gitlab-team-sync snapshot --root <group>`) and report it: it points to a GitLab access rule the tool does not model |
| 3 | The plan removes more than `--max-removals`. Nothing was written | Check that GitLab was read correctly: right group, token still valid, no outage. If the removals are real, run once with a higher `--max-removals` |

Messages you may see with code 1:

| Message | Cause and fix |
|---|---|
| "Teams is not switched on for this Semgrep deployment" | Switch Teams on under Settings > Access > Teams |
| "No Semgrep token" / "No GitLab token" | The environment variable is missing. In GitLab CI, protected variables are only given to protected branches |
| "Semgrep refused N users as not in the deployment" | Those people left Semgrep between the read and the write. The next run skips them |
| A team "FAILED ... 409" | A team made by hand has a name that collides with the one the tool wants. Rename or remove that team |
| A team "NOT AS PLANNED" | Semgrep accepted the update but the team does not hold what was planned. Run again; if it repeats, report it with the run record |
| HTTP 401 or 403 from GitLab or Semgrep | The token has expired, was revoked, or lacks rights |

## The run record

Each `apply` writes one JSON file to `runs/` (or `--record-dir`), named by start time, command and deployment, readable by its owner only. In the GitLab pipeline it is kept as a job artifact for 90 days.

| Part | Holds |
|---|---|
| `gitlab.reading` | the groups, projects, direct members, group invites and GitLab's own member list per project, as read in that run |
| `teams_wanted` | each team, why it exists, its members with roles and its projects |
| `check` | whether the teams reproduced GitLab's member lists |
| `plan`, `applied` | every member and project added, changed or removed, per team, and what Semgrep confirmed |
| `left_out` | every person and project that got nothing, with the reason |
| `outcome`, `exit_code` | how the run ended. A run that stops or fails still writes its record |

**Answering "why could this person see this project on that day".** Open the last record before that day and look the person up in `teams_wanted`. The `why` of each team they are in names the GitLab group, project or invite the access came from.

**Answering "why can this person not see a project".** Look them up in `left_out.people`, and the project in `left_out.projects`.

The record is a plain file. If you need to show it was not altered, store it somewhere that guarantees that, such as write-once storage. Copy records out of the pipeline if you need them for longer than the artifact lifetime.

## Common situations

**A new joiner sees nothing in Semgrep.** They get access on the first run after their first Semgrep sign-in. If it persists, look for them in the output: "No Semgrep account found" means they could not be matched; add them to the identity map, or check how they sign in.

**Someone sees more than GitLab allows.** The tool only adds what GitLab grants, so look outside it: the person's Semgrep org role is Admin, they are in the default team, or they are in a team made by hand.

**A project is missing from its teams.** Semgrep has no project with that repository address yet, or the project was renamed or moved in GitLab and Semgrep has not synced its project list since. In Semgrep, Projects > Sync projects brings a renamed project up to date; the next run puts it back.

**A reorganisation in GitLab.** Renames and moves keep their teams. Large moves can exceed the removal limit: run `plan` first, read it, then run `apply` once with a higher `--max-removals`.

**Someone edited a managed team by hand.** The next run puts it back to what GitLab calls for.

**The schedule should pause.** Switch the pipeline schedule off. Access in Semgrep stays as it was at the last run.

## Changing how often it runs

The time between runs is the longest a removed GitLab access can survive in Semgrep. A run reads every group and project once, so it grows with the size of the group; watch the job duration before shortening the interval.

## Removing the tool

1. Switch off the schedule.
2. In Semgrep, under Settings > Access > Teams, delete the teams whose names end in `[gitlab:...]`. A team has to be emptied of members and projects before Semgrep will delete it.
3. Revoke both tokens.

Until step 2 is done, access stays as the last run left it. There is no command for step 2 yet.

## Upgrading

Pull the new version and let the `test` job pass. Then start the `plan` job by hand and read its output before the next scheduled run: a new version should show no changes on an unchanged group.
