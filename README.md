# EAA Privacy Gate

Independent personal-data checks for the testing and live research repositories.
The existing GitHub App reads PRs and publishes checks; it cannot edit content or
merge. Its existing permissions and installations remain unchanged.

## Event-driven operation

A secret-free PR signal starts a `workflow_run` job from protected default main
in each monitored repository. That job checks out only a reviewed, full-SHA-pinned
release of this controller and runs `event.py`. No candidate code, artifact or
cache is executed. Pushes to main recheck open PRs against the changed base.

`event.py` validates the repository ID, workflow path, main ref, event type and
checked-out controller SHA before authentication. It obtains a short-lived App
installation token scoped to that repository: Contents read, Pull requests read
and Checks write. It re-fetches open PRs instead of trusting event-supplied refs.
Checks remain named `EAA Privacy Gate`, required from App 6166888, with strict base
updates. A same-named GitHub Actions job is not sufficient.

The controller's own main-only workflow remains available for manual recovery.
Its existing timer is retained temporarily until both event paths pass live
activation tests; remove it in a separate reviewed change afterwards. A failure
on one PR or repository does not prevent unrelated checks; incomplete operations
fail the run visibly. Retrying uses current GitHub state.

## Credentials and trust

Store the existing App key as `KONTROLLKOD` in each monitored repository's
`privacy-gate-dispatch` environment, allowing **branch main only**, no tags or
PR refs, and no administrator bypass. This environment name is retained from
setup; it now runs the App check directly. The controller's original key stays
in `privacy-gate-controller`, also restricted to main. Never use repository-wide
secrets. No personal token, new App permission or external server is required.

GitHub cannot read back or automatically share an existing encrypted secret
between these repositories. The maintainer must enter the existing saved PEM
through a private channel; never expose it in chat, logs or command arguments.
Installation tokens are short-lived and scoped, but the private key itself can
authenticate the App's configured installations. Therefore both protected main
workflows and their environment administrators become trusted credential holders.
An unmerged PR must never have access to those environments.

## Rollout and maintenance

1. Maintainer reviews and merges the controller runner first, retaining cron.
2. Pin monitored-repository workflow drafts to the reviewed controller release
   on main; verify its ancestry/content after merge, including squash merges.
3. Install the existing App key in the prepared main-only environments.
4. Maintainer merges testing first. Verify automatic creation, push, reopen,
   simultaneous PRs, closure/change during scanning and missing-signal cases.
5. Repeat for live, keeping existing fork-approval policies. Verify actual App
   results on current heads, not just successful signal jobs. Close fixtures
   without merging. Only then remove cron in a separate reviewed controller PR.

Use the monitored repositories' `.github/agents/privacy-gate-events.md` for the
activation checklist. Retain all backups and human merge approval. Freeze merges
while changing checker/policy versions, refresh all open-PR results and verify the
current versions before releasing the freeze. Required-check rules do not inspect
our external version identifier. Do not silently advance the pinned release.

## Limits and tests

Heuristics are not a complete personal-data audit. Retired-history fingerprints
prevent reintroduction of original history; copied text needs content review.
Findings never print matched values or file contents. Missing or failed checks
must block merging. Fork workflow approval or a removed signal can delay a check;
these conditions do not confer App approval. Manual recovery remains available.

Run `python3 -m unittest test_gate test_poll test_isolation test_event_sweep test_event`.
This repository contains controller source, synthetic tests and fingerprints only;
never add research records, original names, credentials or backups.

The workflow verifies that its pinned controller commit is an ancestor of the
controller main fetched at checkout before exposing the App key. An unmerged
controller commit or an obsolete pin after squash merge fails this release gate.
