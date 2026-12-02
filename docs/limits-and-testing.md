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
| The removal limit stopping a run | Nothing was written |
| A rename in GitLab | Once Semgrep has synced its project list, the same Semgrep project carries the new name and address |
| The scheduled GitLab CI pipeline, with the run record as an artifact | Run on gitlab.com shared runners |

## Covered by automated tests only

These are exercised against an in-memory stand-in for Semgrep that reproduces the API's observed behaviour, not yet against the live service:

- Semgrep refusing a user or a project in the middle of a run, and the tool isolating it;
- more than 500 changes to one team, split over several requests;
- staying under Semgrep's limit of 100 team updates a minute;
- teams the tool must leave alone: directory-managed teams and duplicate markers;
- the run stopping because the teams do not reproduce GitLab's access (exit code 2);
- matching by an email address from GitLab.

The suite has 324 tests. It includes 200 randomly generated group trees for which the teams must give exactly the access the rules give, and 60 pairs of unrelated trees that must each converge in a single run when applied one after the other.

## Not yet exercised

- **Size.** Thousands of projects, people or teams. A first run makes about two write calls per team, spaced to respect the rate limit, and reads each team back, so allow roughly 2 seconds per team: about an hour for 2,000 teams. Later runs only touch teams that changed. That figure is arithmetic from a three-team run, not a measurement at size.
- **Self-managed GitLab.** The tool takes `--gitlab-url`, but only gitlab.com has been used.
- **A group invited from outside the mirrored group.** Handled by reading that group's member list, with a warning; not seen live.
- **Custom roles** and **project visibility** (`internal`, `public`). Custom roles are read by their base role. Access that comes only from a project being internal or public is not mirrored.
- **Memberships with an expiry date.** They should drop out when GitLab stops listing them; not observed.
- **Email matching for enterprise users**, since the test group had no verified domain.

## Known limits

- **The mirrored group must be a top-level group.** With a subgroup as the root, access inherited from the groups above it is not read, and the run stops at the check.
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
