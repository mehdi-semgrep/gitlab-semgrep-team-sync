# Changelog

## 0.1.0

First version.

- `plan`: read a GitLab group, work out the Semgrep teams it calls for, check them against GitLab's own member lists, and show the difference with Semgrep.
- `apply`: make the changes one team at a time and read each team back.
- `snapshot`: save a GitLab reading to a file.
- Several GitLab groups in one run, with invites between them followed.
- People matched by identity map, GitLab username or an email address GitLab vouches for; projects by repository address.
- Removal limit, and a run record for every `apply`.
- GitLab CI pipeline: tests on push, the sync on a schedule.
