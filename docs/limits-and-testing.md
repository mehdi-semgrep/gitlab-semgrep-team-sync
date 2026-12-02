# Limits and testing

This page is deliberately plain about what has been shown to work and what has not.

## Verified end to end

On gitlab.com and Semgrep's cloud platform, with a small test group, in December 2026:

| What | How it was confirmed |
|---|---|
| Reading a group with subgroups, projects, direct members, inherited access and group invites | The teams reproduced GitLab's own member list on every project |
| Creating teams, and a second run changing nothing | Read back from Semgrep after each run |
| A new GitLab project picked up and added to the right team | A scheduled run, with a project that had appeared in between |
| Matching people by GitLab username, with no identity map | Two accounts, both matched |
| What a non-admin actually sees | Read from that person's own Semgrep session: the same projects and roles GitLab gives them, and nothing else |
| Several teams on one project give the highest role | Same, with deliberately overlapping teams |
| Removing access | A person removed from a GitLab group lost their Semgrep access on the next run, about a minute after it started; added back, they got the same access again |
| A role change in GitLab, up and down | Developer to Maintainer became manager, to Reporter became read-only, also through a capped group invite |
| A direct grant on a single project | Its own team appeared, and was deleted when the grant was removed |
| Raising, withdrawing and re-adding a group invite | The team's role followed, the team was deleted and created again |
| A group renamed in GitLab | Its teams were renamed, not recreated. The project under the old address left the team until the name was restored |
| A managed team edited by hand in Semgrep | Put back on the next run |
| Two teams carrying the same marker | Reported as blocked, neither changed |
| A wrong or missing token | Exit code 1 with a clear message, nothing written |
| The identity map overriding the username match | The person was reported as not found |
| A subgroup as the root, with someone inheriting access from above | Stopped at the check with exit code 2 |
| A sustained run | 40 extra teams created in 90 seconds with 80 spaced write calls, none refused; a second run changed nothing; all 40 deleted in 92 seconds once the removal limit was raised |
| Two top-level groups in one run | Teams for both were created and kept, a group of the first invited into a project of the second gave the capped role, the check passed on every project, and a second run changed nothing. A run naming only one of the groups planned to delete the other's teams, as documented |
| The removal limit stopping a run | Nothing was written |
| A rename in GitLab | Once Semgrep has synced its project list, the same Semgrep project carries the new name and address |
| The scheduled GitLab CI pipeline, with the run record as an artifact | Run on gitlab.com shared runners |

## Covered by automated tests only

These are exercised against an in-memory stand-in for Semgrep that reproduces the API's observed behaviour, not yet against the live service:

- Semgrep refusing a user or a project in the middle of a run, and the tool isolating it;
- more than 500 changes to one team, split over several requests;
- staying under Semgrep's limit of 100 team updates a minute;
- directory-managed teams, which the tool must leave alone;
- the run stopping because the teams do not reproduce GitLab's access (exit code 2);
- matching by an email address from GitLab.

The suite has 328 tests. It includes 200 randomly generated group trees for which the teams must give exactly the access the rules give, and 60 pairs of unrelated trees that must each converge in a single run when applied one after the other.

## Not yet exercised

- **Size.** Thousands of projects, people or teams. A first run makes about two write calls per team, spaced to respect the rate limit, and reads each team back, which measured 2.3 seconds per team over 40 teams: a little over an hour for 2,000 teams if that holds. Later runs only write to teams that changed, but still read every managed team: 25 seconds for 44 teams.
- **Self-managed GitLab.** The tool takes `--gitlab-url`, but only gitlab.com has been used.
- **A group invited from outside the mirrored group.** Handled by reading that group's member list, with a warning; not seen live.
- **Custom roles** and **project visibility** (`internal`, `public`). Custom roles are read by their base role. Access that comes only from a project being internal or public is not mirrored.
- **Two runs at the same moment.** The pipeline's one-at-a-time setting has not been seen holding a second run back.
- **Memberships with an expiry date.** They should drop out when GitLab stops listing them; not observed.
- **Email matching for enterprise users**, since the test group had no verified domain.

## Known limits

- **The mirrored group must be a top-level group.** With a subgroup as the root, access inherited from the groups above it is not read. As soon as one person has such access, the run stops at the check.
- **All groups in one run.** Several top-level groups can be mirrored into one Semgrep deployment, but only by naming them all in the same run. A run deletes the managed teams it does not find under the groups it was given, so separate runs with different groups would undo each other.
- **Renamed or moved GitLab projects.** Semgrep learns the new address only when it next syncs its project list. Until then the project is not matched and is taken out of its teams; it returns by itself afterwards.
- **Delay.** Access is added or removed at the next run, so the schedule interval is the delay.
- **First sign-in.** A person gets access on the first run after their first Semgrep sign-in. The tool cannot create Semgrep users.
- **Org role and the default team.** Team limits apply only to people whose org role is Member or Read-only. Anyone in the default team sees everything. The tool changes neither.
- **Manager is a strong role.** By default Maintainers and Owners become team managers, who can delete the Semgrep project. See [How it works](how-it-works.md#roles) to change the mapping.
- **Changing the role mapping means editing one table in the source.** There is no option for it yet.
- **A team is deleted when nobody needs it and created again later** under a new Semgrep id. Anything set on that team by hand is lost.
- **No removal command.** Taking the tool out means deleting its teams in Semgrep; see [Operations](operations.md#removing-the-tool).
- **One run at a time.** The pipeline enforces this. Outside it, nothing stops two runs at once.
- **The run record is a plain file.** It is not tamper-evident on its own.
