# Autopilot

A scheduled Claude run that improves this project every day. It picks a task from the plan, works on a branch, runs every check, opens a pull request, and merges it.

## What merges by itself, and what waits for you

| Change | What happens |
| --- | --- |
| Low or medium risk, all checks pass | Merged automatically |
| High-risk task, protected file, major package upgrade, or a very large change | Pull request stays open for you |
| A check fails, a secret is found, a test is disabled, or nothing really changed | No pull request is raised |

Close a pull request without merging to turn a task down. It will not be tried again.

## Change how it works

| To change | Edit |
| --- | --- |
| What gets built, and in what order | `plan.json` |
| Pull requests per day (now 3) | `maxPullRequestsPerDay` in `config.json` |
| Review everything yourself | Set `autoMerge` to `false` in `config.json` |
| Files that always need your review | `ownerReview` in `config.json` |
| GitHub checks that must pass before a merge | `githubChecks` in `config.json` |
| How Claude works each day | `RUNBOOK.md` |
| Time of day, or pause it | The scheduled task in Claude |

## Commands

Run `node .autopilot/autopilot.mjs <command>`. The tool itself needs Node 20 or later, git, and the GitHub CLI signed in, whatever language the project uses.

| Command | Purpose |
| --- | --- |
| `doctor` | Check that everything it needs is available |
| `status` | Show plan progress, open pull requests and the Pull Shark count |
| `init <folder>` | Add the tool to another project. Outside Node, add `--check "tests=<command>"` for each check |

The other commands are steps of the daily run, described in `RUNBOOK.md`. Test the tool with `node --test .autopilot/test/*.test.mjs`.
