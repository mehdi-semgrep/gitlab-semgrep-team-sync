# How it works

## The idea

GitLab decides access in many places: a person can be a member of a group, of a subgroup, of a single project, or reach a project because their group was invited into another group or project. Semgrep decides access through teams: a team has members with a role, and a list of projects.

The tool turns each place where GitLab grants access into one Semgrep team. Semgrep then combines a person's teams the same way GitLab combines their memberships: the union of the projects, and the highest role where several apply.

## Which teams are created

**One team per group or project with direct members.** Its members are the people added directly there, and its projects are every project underneath. A direct member who already has the same or a higher role from further up is left out, because the team would add nothing for them; a group where that is true of everyone gets no team.

**One team per group invite.** When group B is invited into group or project A, the team's members are B's members, each at the lower of their role in B and the role of the invite, and its projects are everything under A. This is the cap GitLab itself applies.

Teams are flat: the tool never nests them.

### Example

```text
acme                      Owner: dana
├── platform              Developer: lee
│   ├── api               (project)
│   └── infra             (project)   Reporter: sam
└── apps
    └── web               (project)   group "platform" invited as Reporter
```

| Team | Members | Projects |
|---|---|---|
| `acme [gitlab:g1]` | dana: manager | api, infra, web |
| `acme/platform [gitlab:g2]` | lee: member | api, infra |
| `acme/platform/infra [gitlab:p4]` | sam: read-only | infra |
| `acme/apps/web via acme/platform [gitlab:p6-via-g2]` | lee: read-only | web |

Lee ends up as member on `api` and `infra`, and read-only on `web`, which is what GitLab gives them.

## Roles

| GitLab | Semgrep team role | In Semgrep this allows |
|---|---|---|
| Guest, Planner, Minimal Access | none | nothing |
| Reporter | read-only | reading findings |
| Developer | member | reading and triaging findings |
| Maintainer, Owner | manager | the above, plus project settings, reassigning the project to teams, and deleting the project |

The mapping is one table, `DEFAULT_ROLE_MAP` in `src/gitlab_team_sync/model.py`. If manager is more than you want Maintainers to have in Semgrep, map them to member there.

## The check before anything is written

For every project, the tool also asks GitLab for its own complete member list, the one GitLab computes itself with all inheritance and invites applied. It then compares, person by person and project by project, the role its teams would give with the role GitLab reports.

Any difference stops the run with exit code 2 and nothing is written. This is what protects against a GitLab access rule the tool does not model.

## Team names and ownership

A team is named after the GitLab path, followed by a marker that carries GitLab's own ids:

```text
acme/platform [gitlab:g2]
acme/apps/web via acme/platform [gitlab:p6-via-g2]
```

- The marker is how the tool recognises its teams. It reads and changes only teams whose name ends in `[gitlab:<key>]`. There is no state file.
- The ids do not change when a group or project is renamed or moved in GitLab. The tool renames the team and keeps it.
- Semgrep limits names to 120 characters. Longer paths are shortened from the front; the marker is always kept.
- Do not rename these teams by hand. A team without the marker is no longer managed, and the tool will create a new one beside it.

## Matching people

A GitLab user is matched to a Semgrep user in this order:

1. **The identity map**, when the username is listed there. It is a JSON file of GitLab username to email, and it wins over everything else.
2. **The GitLab username**, for people who sign in to Semgrep through GitLab. Semgrep records that username at sign-in.
3. **An email address GitLab vouches for**: the verified `email` GitLab returns for enterprise users of a group with a verified domain, or a single sign-on identity that is an email address. A user's public profile email is never used.

People who are skipped, each listed in the output and in the run record with the reason:

- they have never signed in to Semgrep, so there is no Semgrep user to add;
- none of the three routes produces a match;
- two Semgrep accounts match the same person;
- bot accounts, and accounts that are blocked or deactivated in GitLab;
- people whose only GitLab roles are below Reporter.

They are picked up automatically on the first run after the cause is fixed.

## Matching projects

A GitLab project is matched to Semgrep projects by repository address: host and path, ignoring case, a trailing slash and `.git`. A project with the same name on another host never matches. If several Semgrep projects point at the same repository, all of them are added.

A project Semgrep does not have yet is listed as not found and picked up on a later run.

## What a run changes

- A team is **created** once it has at least one matched member and one matched project. Until then it is shown as waiting.
- An existing team is **updated** with the smallest set of changes: members added, roles changed, members removed, projects added or removed, and a rename if GitLab renamed the group or project.
- A team GitLab no longer calls for is emptied and **deleted**. If it is needed again later it is created again, under a new Semgrep id.
- Within a team, removals and role changes are sent before additions.
- After writing, each changed team is read back and compared with the plan.
- A team that is directory-managed, a default team, or one of two teams carrying the same marker is reported as **blocked** and left alone.

## The removal limit

A plan that removes more than 25 members and projects in total stops with exit code 3 before the first write. The usual cause is not a real change but a bad reading: the wrong group, an expired token that sees less, or an outage. Raise the limit with `--max-removals` for a run where the removals are intended, such as a reorganisation.
