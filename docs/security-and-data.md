# Security and data

## The two tokens

| Token | Scope needed | What the tool does with it |
|---|---|---|
| GitLab (`GITLAB_TOKEN`) | `read_api` | GET requests only, listed below |
| Semgrep (`SEMGREP_API_TOKEN`) | Web API, created by an org Admin | Reads users, projects and teams; creates, updates and deletes teams it manages |

Both are read from environment variables. They are never written to disk, to the run record or to the output.

Things to know when deciding where they live:

- **The Semgrep token can do more than the tool uses.** A Web API token is not limited to teams. Treat it as an admin credential.
- **Whoever can change the pipeline can use the tokens.** In GitLab CI, mark both variables masked and protected, protect the default branch, and keep the project's membership small.
- **Use a `read_api`-only GitLab token.** The tool has no need to write to GitLab, so the token should not be able to.
- **Rotate on a schedule you already use.** When a token expires the run fails with exit code 1 and changes nothing.

`SEMGREP_APP_TOKEN` is deliberately not read, so a token set up for the Semgrep CLI is never picked up by accident.

## What is read from GitLab

All with GET, under the group given by `--root`:

| Request | For |
|---|---|
| `/groups/:id`, `/groups/:id/descendant_groups` | the group tree and group invites |
| `/groups/:id/projects` | the projects, without projects shared from elsewhere |
| `/groups/:id/members`, `/projects/:id/members` | direct members |
| `/projects/:id`, and `/groups/:id/members/all` for invited groups outside the tree | project invites and outside groups |
| `/projects/:id/members/all` | GitLab's own complete member list, for the check |
| `/users/:id` | whether an account is a bot, and whether it is active |

No repository content, issue, merge request or pipeline is read.

## What is read and written in Semgrep

| Request | For |
|---|---|
| list users, search projects, list teams | matching and the difference |
| list members and projects of a team | only for teams the tool manages |
| create team, update team, delete team | only for teams whose name ends in `[gitlab:<key>]` |

The tool does not create, change or remove Semgrep users, projects, policies, findings or settings.

## What the tool will not do

- Write to GitLab.
- Change a Semgrep team it does not manage, including the default team and directory-managed teams.
- Write anything when its teams would not reproduce the access GitLab reports.
- Remove more than the removal limit without being told to.
- Give access to someone who has not signed in to Semgrep: it cannot create users.

## Personal data

| Where | Contains |
|---|---|
| Console output and CI job logs | GitLab usernames, project paths, role names |
| Run record (`runs/*.json`) | GitLab usernames and numeric ids, group and project paths, roles, Semgrep user and project ids. No email addresses, no tokens |
| Snapshot file (`snapshot` command) | the same GitLab reading, and any email addresses GitLab returned |
| Identity map | GitLab usernames and email addresses, supplied by you |

- `runs/` and `snapshot*.json` are ignored by git. Keep it that way.
- Run records are written readable by their owner only. As CI artifacts they are visible to members of the project, so keep that project private.
- Pass the identity map as a "File" type CI variable or from a secret store, not as a file in the repository.
- Records are access-control evidence about named people. Keep them for as long as your retention rules require and no longer.

## Supply chain

- One runtime dependency, `httpx`. Versions are locked in `uv.lock`, and the project ignores package releases newer than a week.
- The CI image is pinned by digest.
