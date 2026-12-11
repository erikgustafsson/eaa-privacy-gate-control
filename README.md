# EAA Privacy Gate

Independent personal-data review for the testing and live EAA research repositories. The GitHub App reads pull requests and publishes checks; it cannot modify repository content or merge pull requests.

The controller scans Git objects as data. It never checks out or executes code from a monitored pull request. Checker and policy changes require separate trusted maintenance.

## Operation

Runs from protected main when the monitored repositories dispatch PR/main-change events, with manual dispatch retained for recovery. No scheduled polling. Merge the cron-removal change only after automatic event delivery is verified in both repositories. Missing or failed checks must block merging. Configure the required check as `EAA Privacy Gate` from the dedicated GitHub App ID, with an up-to-date base required. A matching name from GitHub Actions is not sufficient.

Store the App key only in environment `privacy-gate-controller`, restricted to branch main with no tag or pull-request access. Do not use repository-wide secrets. The App must be installed only on the two monitored repositories, not on this controller.

## Policy changes

Freeze merges in both monitored repositories before updating controller code or policy. Force a manual rerun for every open PR after the change and confirm current results before releasing the freeze. GitHub does not inspect the external version identifier when enforcing a required check.

Every dispatched run re-fetches open PRs in both configured repositories. A closed or retargeted PR is skipped after repository identity validation. A per-PR or per-repository exception is reported without stopping unrelated checks; incomplete sweeps fail visibly and require recovery. A completed technical failure needs recovery dispatch if no later event occurs.

## Limits

Heuristic findings require human review. They are not a complete audit of personal data. Retired commit fingerprints prevent reintroduction of original history, but copied or rewritten text still requires content review. File contents, names and email addresses are not printed in check reports.

This repository contains controller source, synthetic tests and commit fingerprints only. Do not add research records, original names, credentials or backups.

## Tests

Run `python3 test_gate.py`, `python3 test_poll.py` `python3 test_isolation.py` and `python3 test_event_sweep.py`.

## Event relay deployment

Each monitored repository uses an unprivileged PR signal followed by a default-main
`workflow_run` dispatcher. The dispatcher has no checkout and accepts no PR-supplied
code, artifacts, results, commands or destination. It calls this workflow on main.
A separate fine-grained token is restricted to Actions write on this controller
repository only and stored in each source repository's `privacy-gate-dispatch`
environment, allowing branch main only and no tags or PR refs. This permission
also permits other Actions operations; it cannot edit content or issue App checks.
The App key stays exclusively in the existing controller environment.

The authoritative deployment steps and limitations are in the monitored
repositories' `.github/agents/privacy-gate-events.md`. Keep cron until both
repository relays have been tested end to end; then merge this removal. Do not
merge automatically, weaken required checks, inspect credentials or remove backups.
