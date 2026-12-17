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

The controller's own main-only workflow is manual recovery only; it has no
scheduled trigger. Automatic checks run through the monitored repositories'
event-driven workflows. A failure on one PR or repository does not prevent
unrelated checks; incomplete operations fail the run visibly. Retrying uses
current GitHub state.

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

1. Maintainer reviews and merges each controller release first.
2. Pin monitored-repository workflow drafts to that reviewed release on main;
   verify its ancestry/content after merge, including squash merges.
3. Retain the existing App key and main-only environments.
4. Maintainer merges testing first and verifies fresh automatic App results on
   current PR heads and bases, including failure and changed-head cases.
5. Repeat for live, keeping existing fork-approval policies. Signal-job success
   alone is not App approval. Manual recovery remains available; no schedule is
   restored by a release update.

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

Run `python3 -m unittest discover -v`. Credential-free `Controller tests` runs
these tests on pull requests, including a real OCR test on a synthetic image.
That test workflow has no App key, protected environment or Checks-write
permission and cannot issue an `EAA Privacy Gate` approval.
This repository contains controller source, synthetic tests and fingerprints only;
never add research records, original names, credentials or backups.

The workflow verifies that its pinned controller commit is an ancestor of the
controller main fetched at checkout before exposing the App key. An unmerged
controller commit or an obsolete pin after squash merge fails this release gate.

## GitHub review suggestions

The scanner still flags email addresses in every new commit and changed file.
The trusted App can clear just the email on line three of a single
`Apply suggestion from @login` commit with one `Co-authored-by` trailer.
The commit must have a valid GitHub signature. GitHub must associate the
trailer address with the reviewer's account, and the credited name must match
that account's name or login. This works for linked regular and GitHub
`noreply` addresses. A public profile email is not required.

The same GitHub account must have submitted the matching suggestion on this PR
before the commit. The reviewer must differ from the PR opener and commit author.
The controller checks the parent, file, original line range
and complete replacement against the review comment. A signature or a copied
credit alone cannot clear a finding. GitHub supplies the account link through
[commit authors](https://docs.github.com/en/graphql/reference/commits) and
[GitActor](https://docs.github.com/en/graphql/reference/git).
The controller reads [review comments](https://docs.github.com/en/rest/pulls/comments)
with the existing installation permissions. The scanner receives no token.

GitHub can confirm that the address belongs to the credited account. Its API
does not say whether the address was inserted automatically or typed into
the same signed message. Another linked address for that reviewer can
therefore qualify when all the other checks match.

This covers one contiguous replacement in one modified file per suggestion
commit. Batches, edited review comments, custom messages, stale parent commits and
unmatched accounts still require review. The limit is ten candidate credits
per scan and the first 300 review comments. Another open PR to main with the
same head prevents the exception. Missing proof or an API error
cannot produce a pass. A maintainer can keep the edit and use username-only
credit in a replacement commit if the metadata cannot be verified.

The gate never edits commits or hides an address already in Git history.
Only a verified attribution email can be cleared. Other message findings and
all file, document and retired-history checks still apply.

## Reviewed catalogue exceptions

The December 2026 proposal adds ten unique fingerprints covering twelve false
positive occurrences in testing PR #135. They identify official SNV catalogue
URLs containing the EN standard number and edition. Each exception matches only
its category, complete line and repository-relative path. It is not a pattern
exemption and does not permit other standard-looking numbers automatically.
Identical reviewed lines at those paths can match in either monitored repository
and later commits; exceptions are not restricted to a PR, commit or line number.
Any changed line, path or category requires another review. The 1,668 retired
commit fingerprints are unchanged.

## Read-only PowerPoint checks

Ordinary `.pptx` files are read as bounded ZIP/XML data from Git objects, in every
new commit. The controller reads slide text, including groups and tables, notes,
comments, properties, alternate text and relationship targets. It joins runs in
paragraphs and inspects every embedded PNG/JPEG, including unused images, using
local Tesseract OCR with English and Swedish language data. No document is edited,
no language/style assessment is performed and no external AI service is used.
Hyperlinks are not visited; macros, Office applications and candidate code are
never executed.

The trusted workflows use Ubuntu 24.04 and pinned Ubuntu packages for Tesseract
5.3.4 and its language data, installed before the App key is exposed. Source:
[Ubuntu OCR package](https://packages.ubuntu.com/en/noble/tesseract-ocr).
The adjacent PPTX and ICC parsers are included in runtime integrity checks and result versioning;
an identically named file in a candidate repository is never imported.

Existing 2 MB input limits remain. Additional archive, XML, image pixel, output
and timeout limits apply. Missing/failed OCR, an empty OCR result, malformed or
encrypted content, unsupported media, external images, embedded objects, macros
and exceeded limits produce `unscanned-file`; they cannot receive a clean result.
Unparsed image metadata, unsupported ICC fields, XML comments/processing
instructions and ZIP comments/trailing payloads also require review.
Older `.ppt` and macro-enabled `.pptm` files remain unsupported. Decorative images
without detectable text can therefore require manual review. OCR does not identify
faces or establish that every name is personal data. Existing signal heuristics
and human review still apply; successful extraction is not a complete privacy audit.
OCR reads rendered text, not data deliberately concealed inside pixel or image
compression streams. This is not a steganography detector.

### ICC metadata inside PNG images

The reader separately inspects the PNG iCCP profile name and supported ICC v2/v4
metadata, including every localized or legacy description and copyright string.
It validates the bounded compressed stream, header, tag table, data extents,
permitted exact aliases, numeric layouts and zero padding. Supported Apple display
extensions include localized descriptions, gamma data and make/model metadata.
Unknown tag/type pairs remain unread even when their text can be extracted.

A populated device serial is reported as `device-identifier`, separately from
unread locations reported as `unscanned-file`. These are review signals, not proof
that an individual is identifiable. Neither is silently approved. Other readable
metadata and image OCR are retained for review when a field remains unsupported.
The compatibility text-only extraction API still rejects incomplete extraction.
No profile-wide or filename exception is added, and source image/PPTX bytes are
never rewritten or normalized.

Each decoded profile is limited to 1 MiB, with a 4 MiB document-wide budget counting
repeated profiles. Tag, localized-record, decoded-text and deadline limits apply.
The trusted ICC helper is pinned and integrity-checked with the other runtime
files; a candidate repository's helper cannot replace it.

Live PR #112 contains two identical display profiles with a populated device serial
field and an unresolved private `vcgp` payload. The current source investigation
has not established a complete `vcgp` layout; it remains blocking. No presentation
approval follows from reading the supported fields.

Format evidence: [PNG iCCP](https://www.w3.org/TR/png/#11iCCP),
[ICC v2](https://archive.color.org/specification/ICC.1-2001-04.pdf),
[ICC v4](https://archive.color.org/specifications/ICC.1-2022-05.pdf), and the
[ICC tag registry](https://registry.color.org/tag-signatures/).
Apple private structures are documented by the public ColorSync SDK declarations
`CMMakeAndModelType`, `CMVideoCardGammaType` and `CMNativeDisplayInfoType`.
The [ICC project's own visualization code](https://github.com/InternationalColorConsortium/iccDEV/blob/909e26d47443bd5786667d7f6f1a431f9c10000b/Tools/CmdLine/IccProfileVisualize/iccProfileVisualize.cpp#L1921)
also leaves Apple `vcgp` structure handling unimplemented; guesses about gamma
provenance are not sufficient to approve its payload.

Only categories, hashed locations and fingerprints are reported. Extracted text,
images, original filenames and matched values are not written to check logs or
artifacts. Temporary OCR inputs are deleted after processing.

For this rollout, review the controller first, then finalize both workflow pins to
the actual merged release. If squash/rebase changes its SHA, update the draft pins
before merging them. Keep other merges paused during activation, allow old runs
to finish, activate testing first and verify fresh App results on current heads
and bases before live. Do not manually dispatch this controller's recovery job
during the staged rollout: it uses controller main for both repositories.
