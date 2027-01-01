# Runbook: roll back a formula

Use this when a merged `Formula/contribute.rb` (or `contribute-candidate.rb`)
installs a broken, wrong, or unwanted `hive-contributor` image.

## Impact

Users running `brew install` / `brew upgrade hivecommons/hive/contribute` get
the SIF pinned in the formula on `main`. Already-installed copies keep working
until upgraded; only new installs and upgrades are affected.

## Detect

- The `Tap CI` workflow fails on `main` (`brew audit`, `brew install`,
  `hive-contribute --help`, `brew test`). On macOS this is the
  `Install and test contribute formula on macOS` step of the `cask` job, which
  also dry-runs the wrapper under `/bin/bash`; the Linux `formula` job can be
  green while it is red.
- The weekly `contribute formula assets` workflow
  (`.github/workflows/contribute-serve-check.yml`) opens a `contribute formula
  assets failing` issue when a pinned asset on `contribute-<digest12>` returns
  a 404, missing/zero `Content-Length`, or SHA-256 mismatch (manifest SHA-256
  every week; full SIF SHA-256 on the first Monday of each month or when
  dispatched with `full_checksum=true`).
- `hive-contribute --wrapper-version` prints an unexpected `image=` digest.
- Upstream (`hivecommons/hive`) reports the promoted image is bad.
- `hive-contribute` misbehaves with a known-good `image=` digest: see
  [a bad wrapper or generator change](#rolling-back-a-bad-wrapper-or-generator-change).

## Why a plain upstream rollback is not enough

`convert.yml` resolves `ghcr.io/hivecommons/hive-contributor:<channel>` to a
digest and exits early when a release `contribute-<digest12>` already exists
and a generated PR (open, merged or closed, from the long-lived
`generated/<formula>` head or a legacy per-tag head) already carried it, or a
formula on `main` or the `generated/<formula>` branch already pins its assets.
If upstream re-points `stable` to a previous digest whose release still exists,
the workflow does nothing and the formula keeps the bad digest. Roll back the
formula explicitly using one of the options below.

## Option A: revert the generated formula (fastest)

Reverting restores the earlier formula's UTC generation timestamp, so its
`<YYYYMMDD>.<HHMMSS>.<digest12>` version is lower than the bad formula's.
Homebrew only upgrades to a greater version: `brew upgrade` will not roll back
users who already installed the bad version. Those users must run
`brew reinstall` as shown in [Verify](#verify) after the revert merges.
New installs use the restored formula.

1. Find the merge commit of the bad generated-formula PR on `main`.
2. Revert it and open a PR against `main`:

   ```sh
   git switch -c revert-contribute-<bad-digest12> origin/main
   git revert --no-edit <bad-merge-commit>
   git commit --amend -s --no-edit
   git push origin HEAD
   ```

3. Wait for `Tap CI` to pass, then merge (needs a maintainer).
4. Release assets of earlier digests (`contribute-<digest12>`) are retained, so
   the reverted formula's URLs and SHA-256 values remain valid. Confirm with:

   ```sh
   gh release view contribute-<previous-digest12> --repo hivecommons/homebrew-hive
   ```

## Option B: regenerate from a known-good channel state

1. Make sure upstream `stable` (or `candidate`) points at the known-good digest:

   ```sh
   docker buildx imagetools inspect ghcr.io/hivecommons/hive-contributor:stable
   ```

2. Run the conversion with `force` so the existing release is not skipped:

   ```sh
   gh workflow run convert.yml --repo hivecommons/homebrew-hive \
     -f channel=stable -f force=true
   ```

3. Review and merge the generated PR (`generated/contribute`). If the formula
   on `main` already pins the digest being rebuilt, installs fail checksum
   verification until this PR merges; see
   [Recover](convert-stalled.md#recover).

Use Option A when the bad image is still `stable` upstream and you need the tap
fixed first; fix upstream afterwards so the next six-hourly run does not
re-introduce the bad digest.

## Release retention and pruning

`convert.yml` runs `scripts/prune-releases.py` after each publish. It keeps the
newest 30 generated releases per channel, everything published in the last 14
days, and every tag referenced by the formula on `main` or the generated
branches. By default it only reports what it would delete. Deletion happens
only when the repository variable `CONTRIBUTE_RELEASE_PRUNE` is `true`; the
window is tunable with `CONTRIBUTE_RELEASE_KEEP` and
`CONTRIBUTE_RELEASE_MIN_AGE_DAYS`. Set `CONTRIBUTE_RELEASE_PRUNE` back to
anything else to stop pruning.

A failed prune never blocks publication (the step is `continue-on-error`), so
check the "Prune old generated releases" step log: a deletion failure prints
`deleted N of M prune candidates; not deleted: <tags>` before the error, and
the next publishing run plans them again.

The prune also keeps a `Contribute release retention pending` issue open while
a dry run counts candidates or the prune keeps failing, and closes it when a
run finds nothing to prune or finishes deleting the backlog. An open issue does
not by itself mean nothing is being deleted: only the dry-run backlog body -
the one with the per-channel counts - implies `CONTRIBUTE_RELEASE_PRUNE` is
not `true` and nothing was deleted. A body reporting a prune failure instead
says either that the backlog could not be measured (a dry run) or that
deletion was enabled, with how far it got only when the failure happened
during deletion; the step log above lists what is left.

A pruned release and its tag are gone: Option A cannot restore a formula that
points at one, and old formula URLs return 404. To roll back to a pruned
digest, use Option B after upstream points the channel at that digest; the
force run rebuilds the release from the image, which must still exist in GHCR.
Prefer reverting to a digest still within the retention window.

## Prevent re-introduction

If upstream `stable` still points at the bad digest, any later conversion for
that digest (for example after a release is deleted, or with `force=true`) will
regenerate the bad formula. Fix the channel upstream first, and do not delete
release assets of a digest that upstream still serves.

A merge to `main` that touches `scripts/generate-formula.py`,
`scripts/contribute-wrapper.sh.in` or `.github/workflows/convert.yml` also
converts `stable`, including a follow-up fix for this incident. Like
`force=true`, it does not skip a digest whose release exists, although it keeps
the assets of a release that a formula or generated PR already used. Until the
channel is fixed upstream, close any `generated/contribute` PR for the bad
digest instead of merging it.

## Rolling back a bad wrapper or generator change

The image can be good while the script around it is bad: a regression in
`scripts/contribute-wrapper.sh.in` or `scripts/generate-formula.py`. Options A
and B alone do not fix this, because every later conversion, including a
`force=true` run, renders the formula from the script on `main`.

1. Revert the script change and open a PR against `main`:

   ```sh
   git switch -c revert-wrapper-BAD_COMMIT origin/main
   git revert --no-edit BAD_COMMIT
   git commit --amend -s --no-edit
   git push origin HEAD
   ```

2. Wait for `Tap CI` to pass, then merge (needs a maintainer). The merge
   converts `stable` again, keeps the release assets already served and
   updates the `generated/contribute` PR.
3. Merge the generated PR. Its formula version is later than the bad one, so
   `brew update && brew upgrade hivecommons/hive/contribute` replaces the bad
   wrapper. The `image=` digest does not identify the script, so check that
   `hive-contribute --wrapper-version` reports the new version and that the
   failing behaviour is gone. When a regeneration re-ships wrapper changes,
   the release notes and the generated PR body list them under a
   `Wrapper changes shipped by this regeneration (WRAPPER_VERSION …)` heading,
   which maps a version to the commits it carries.

If users need relief before the revert can merge, apply
[Option A](#option-a-revert-the-generated-formula-fastest) as well. The script
revert is still required.

The push converts only `stable`. If a `candidate` formula carries the fault,
dispatch `convert.yml` with `channel=candidate` and `force=true` after the
revert merges, and read [Recover](convert-stalled.md#recover) first: a manual
force run replaces the SIF assets that the current formula pins.

## Verify

For Option A, use `brew reinstall`, not `brew upgrade`, to replace an already
installed bad version despite the restored formula's lower version number.

```sh
brew update
brew reinstall hivecommons/hive/contribute
hive-contribute --wrapper-version
```

The printed `image=` digest must match the intended known-good digest.

## Follow-up

- Record the bad digest, the window it was live on `main`, and the cause in an
  issue on this repository, using [postmortem-template.md](postmortem-template.md).
- If the cause was missing validation, extend `.github/workflows/ci.yml` or
  `scripts/generate-formula.py` so it is caught before merge.

## Rolling back `hotshot` (hand-maintained)

`Formula/hotshot.rb` is not generated, so Options A and B above do not apply:
there is no channel to re-point and `convert.yml` never touches it. A bad
`hotshot` is a bad `url`/`sha256` bump (or a build break) merged to `main`.

Impact: new installs and upgrades build the bad tag from source. Installed
copies keep working until upgraded.

1. Detect: the weekly `hotshot formula (macOS)` workflow or `Tap CI` fails on
   `main`, or users report the installed binary misbehaves.
2. Revert the bump commit and open a PR against `main`:

   ```sh
   git switch -c revert-hotshot-<bad-tag> origin/main
   git revert --no-edit <bad-merge-commit>
   git commit --amend -s --no-edit
   git push origin HEAD
   ```

3. Wait for `Tap CI` and the `hotshot` workflow to pass, then merge (needs a
   maintainer). The restored `url` points at an earlier upstream tag, which
   stays downloadable as long as upstream does not delete it; confirm with
   `curl -sIL <restored-url>` returning 200.
4. Users who already installed the bad version have a higher version than the
   restored formula, so `brew upgrade` will not downgrade them:

   ```sh
   brew update
   brew reinstall hivecommons/hive/hotshot
   ```

After the revert merges, do not merge a new `hotshot: bump to <bad-tag>` PR:
upstream's release automation can propose the bad version again. See
[While a hand-maintained rollback is in place](#while-a-hand-maintained-rollback-is-in-place).

If the bad tag is upstream's fault, fix or re-tag upstream and bump forward
using the checklist in [`Formula/README.md`](../Formula/README.md#hand-maintained-formulae-hotshotrb-cruxrb).
Record the incident with [postmortem-template.md](postmortem-template.md).

The same procedure applies to `Formula/crux.rb`, the other hand-maintained
formula: it is detected by the `crux formula` workflow (macOS and Linux) or
`Tap CI`, reverted with a `revert-crux-<bad-tag>` branch, and reinstalled with
`brew reinstall hivecommons/hive/crux`. Its `url` lines point at prebuilt
release archives rather than a source tarball, so confirm all four restored
URLs still return 200.

## Rolling back `quorum-companion` (hand-maintained cask)

`Casks/quorum-companion.rb` is the only cask in the tap. Like `hotshot` and
`crux` it is not generated, so Options A and B above do not apply. A bad
cask is a bad `version`/`sha256` bump merged to `main`, or an upstream release
whose app bundle is broken. `url` is derived from `version`, so a bump changes
the download in one line.

Impact: new installs and `brew upgrade --cask` download the bad
`QuorumCompanion-<version>-macos-arm64.zip`. Installed copies keep working
until upgraded.

1. Detect: the `cask` job in `Tap CI` fails on a PR or on `main`. Open the
   failed step first: if it is `Install and test contribute formula on macOS`,
   the fault is in the `contribute` formula or wrapper, not the cask, so start
   at [Detect](#detect) instead. That step is skipped when a cask step fails,
   so `contribute` is untested on macOS until the cask is fixed. The job runs on
   a macOS runner and does `brew style`, `brew audit --cask --strict` and
   `brew fetch --cask hivecommons/hive/quorum-companion`, then installs the
   cask and validates the installed bundle with
   `scripts/validate-quorum-companion-bundle.sh`. The fetch downloads
   the archive and verifies the pinned `sha256`, so a wrong checksum or a
   missing upstream asset fails the job; the install and validation catch a
   broken or repacked bundle that still matches its `sha256` (#502). An
   upstream asset deleted or replaced after merge is caught by the weekly
   `quorum-companion cask` workflow, which runs the same fetch, install and
   validation and opens a `quorum-companion cask failing` issue until a
   later scheduled run is green.
2. Revert the bump commit and open a PR against `main`:

   ```sh
   git switch -c revert-quorum-companion-<bad-version> origin/main
   git revert --no-edit <bad-merge-commit>
   git commit --amend -s --no-edit
   git push origin HEAD
   ```

3. Before merging (needs a maintainer), confirm the restored archive is still
   served and still matches the pinned checksum:

   ```sh
   curl -sIL -o /dev/null -w '%{http_code}\n' "<restored-url>"   # expect 200
   curl -sL "<restored-url>" | shasum -a 256     # must equal the restored sha256
   ```

4. Users who already installed the bad version have a higher version than the
   restored cask, so `brew upgrade` will not downgrade them:

   ```sh
   brew update
   brew reinstall --cask hivecommons/hive/quorum-companion
   ```

   The app is ad-hoc signed, so macOS may ask again for Open Anyway and for the
   Microphone and Screen & System Audio Recording permissions after the
   reinstall; this is expected, not part of the fault.

If the bad release is upstream's fault, fix or re-release upstream and bump
forward: change `version` and `sha256` together in one commit. Record the
incident with [postmortem-template.md](postmortem-template.md).

## While a hand-maintained rollback is in place

The weekly `check-upstream` jobs compare each pin with the latest upstream
release, so after a revert they open or comment on `hotshot formula behind
upstream`, `crux formula behind upstream` or `quorum-companion cask behind
upstream` and link the bump checklist. If the upstream release itself is bad,
do not follow that issue: comment on it with the bad version and the incident
so nobody bumps back to it.

It clears once upstream publishes a fixed release and the tap bumps to it. A
maintainer of the upstream repository can also mark the bad release as a
pre-release, which keeps its assets and stops it being "latest":

```sh
gh release edit <bad-tag> --repo hivecommons/<name> --prerelease
```

For `hotshot`, the pre-release flag does not stop the bad version from being
proposed again. Upstream's `release.yml` runs on every push to its `main` that
touches `CHANGELOG.md`, and on manual dispatch. It takes the newest released
version from `CHANGELOG.md`, not from GitHub Releases. If the formula on this
tap's `main` does not pin that version, which is the case after a revert, it
pushes the `hotshot-<bad-tag>` branch again, and `hotshot-bump.yml` here opens
a bump PR and approves its CI runs.

Do not merge that PR, even if its checks are green; comment on it with the
incident. Closing it lasts only until the next such upstream run, which opens
another. This stops once upstream cuts a newer release: the automation then
proposes that version instead, and any PR still open for the bad one can be
closed. See upstream's
[rollback runbook](https://github.com/hivecommons/hotshot/blob/main/runbooks/release-rollback.md).
