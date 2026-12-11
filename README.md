# EAA Privacy Gate

Independent personal-data review for the testing and live EAA research repositories. The GitHub App reads pull requests and publishes checks; it cannot modify repository content or merge pull requests.

The controller scans Git objects as data. It never checks out or executes code from a monitored pull request. Checker and policy changes require separate trusted maintenance.

## Operation

Runs from protected main manually and every fifteen minutes. GitHub may delay scheduled runs. Missing or failed checks must block merging. Configure the required check as `EAA Privacy Gate` from the dedicated GitHub App ID, with an up-to-date base required. A matching name from GitHub Actions is not sufficient.

Store the App key only in environment `privacy-gate-controller`, restricted to branch main with no tag or pull-request access. Do not use repository-wide secrets. The App must be installed only on the two monitored repositories, not on this controller.

## Policy changes

Freeze merges in both monitored repositories before updating controller code or policy. Force a manual rerun for every open PR after the change and confirm current results before releasing the freeze. GitHub does not inspect the external version identifier when enforcing a required check.

A completed technical failure needs a manual rerun if head, base and controller have not changed. Scheduled polling reuses completed results.

## Limits

Heuristic findings require human review. They are not a complete audit of personal data. Retired commit fingerprints prevent reintroduction of original history, but copied or rewritten text still requires content review. File contents, names and email addresses are not printed in check reports.

This repository contains controller source, synthetic tests and commit fingerprints only. Do not add research records, original names, credentials or backups.

## Tests

Run `python3 test_gate.py`, `python3 test_poll.py` and `python3 test_isolation.py`.
