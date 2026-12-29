# Formula/ — who owns which file

Homebrew reads exactly one formula directory per tap (`Formula/` when it
exists; `HomebrewFormula/` and the repository root are ignored once `Formula/`
is present), so every formula served as `brew install hivecommons/hive/<name>`
must live here. Ownership is therefore split **per file**, not per directory:

| File | Owner | How it changes |
|---|---|---|
| `contribute.rb` | generator | Rewritten by `.github/workflows/convert.yml` via `scripts/generate-formula.py` from the `stable` `ghcr.io/hivecommons/hive-contributor` digest. **Do not hand-edit.** |
| `contribute-candidate.rb` (when generated) | generator | Same pipeline, `candidate` channel, installs `hive-contribute-candidate`. **Do not hand-edit.** |
| `hotshot.rb` | hand-maintained | Edited by pull request. Builds [hivecommons/hotshot](https://github.com/hivecommons/hotshot) from its tagged source tarball. |
| `crux.rb` | hand-maintained | Edited by pull request. Installs the prebuilt `crux` binary from a [hivecommons/crux](https://github.com/hivecommons/crux) GitHub release (darwin/linux × arm64/amd64). |
| `../Casks/quorum-companion.rb` | hand-maintained | Not a formula: casks live in `Casks/`. Edited by pull request. Installs the prebuilt macOS app zip from a [hivecommons/quorum-companion](https://github.com/hivecommons/quorum-companion) GitHub release. See [Bumping the cask](#bumping-the-quorum-companion-cask). |
| `../Casks/forager.rb` | hand-maintained | Not a formula: casks live in `Casks/`. Linux only. Installs the Flatpak bundle from a [hivecommons/forager](https://github.com/hivecommons/forager) GitHub release. See [Bumping the forager cask](#bumping-the-forager-cask). |
| `README.md` | hand-maintained | This file. |

The generator writes only `Formula/<formula>.rb` for the channel it is
converting, stages only that file, and `convert.yml` fails its run if anything
else under `Formula/` is modified ("Guard hand-maintained formulae" step).
Add new hand-maintained formulae to the table above.

## Generated formulae (`contribute*.rb`)

The formula `version` is `<YYYYMMDD>.<HHMMSS>.<digest12>` (UTC generation
time, then the image digest prefix). Homebrew only upgrades when the version
compares greater than the installed one, and digest strings do not sort in
promotion order, so the time prefix is what makes `brew upgrade` deliver both
new images and wrapper fixes regenerated under the same digest. Never emit a
bare digest or reuse a version for changed content.

If a generated formula is wrong, fix `scripts/generate-formula.py` or
`.github/workflows/convert.yml`; the next conversion run overwrites manual
edits to `contribute*.rb`.

## Hand-maintained formulae (`hotshot.rb`, `crux.rb`)

Weekly and manually dispatched checks open or update a tracking issue when either formula differs from its latest upstream release; a matching scheduled check closes it.

To bump `hotshot` to a new upstream tag `vX.Y.Z`:

1. Confirm the tag and GitHub Release exist upstream.
2. Compute the tarball checksum:
   `curl -sL https://github.com/hivecommons/hotshot/archive/refs/tags/vX.Y.Z.tar.gz | shasum -a 256`
3. Update `url` and `sha256` in `Formula/hotshot.rb`; adjust `depends_on`
   if `Package.swift` raised its tools version or platform floor.
4. Run `brew style --fix Formula/hotshot.rb`, then on macOS
   `brew tap hivecommons/hive "$PWD" && brew audit --strict --new hivecommons/hive/hotshot && brew install --build-from-source hivecommons/hive/hotshot && brew test hivecommons/hive/hotshot`.
5. Open a PR. `.github/workflows/hotshot.yml` repeats step 4 on a macOS
   runner; `Tap CI` styles and audits it on Linux.

A hotshot release does steps 1 to 3 and 5 itself: the hotshot release workflow
pushes a `hotshot-vX.Y.Z` branch to this repository with a write deploy key
(titled `hotshot release tap bump`), and `.github/workflows/hotshot-bump.yml`
opens the PR for it. That workflow refuses a branch that changes anything
other than `Formula/hotshot.rb`, and a failed run opens a
`hotshot bump PR failing` issue. Review the PR as usual; the `depends_on`
check in step 3 is still a human one. If no PR appears after a release, the
weekly check above still opens its tracking issue, and the steps above work
by hand.

To bump `crux` to a new upstream tag `vX.Y.Z`:

1. Confirm the tag and GitHub Release exist at hivecommons/crux (releases
   are cut by pushing a `vX.Y.Z` tag to hivecommons/crux; its release
   workflow, which runs on `v*` tags, publishes the archives. Tagging
   hivecommons/hive `crux/vX.Y.Z` releases nothing: the hive `crux-sync`
   workflow has been workflow_dispatch-only since hivecommons/hive#23890
   retired the mirror, as the caveats in `Formula/crux.rb` record).
2. Fetch the four sha256s from the release's `checksums.txt`:
   `curl -sL https://github.com/hivecommons/crux/releases/download/vX.Y.Z/checksums.txt`
3. Update the version in the four `url` lines and the four `sha256` lines in
   `Formula/crux.rb` (no `version` stanza: brew scans it from the URLs).
4. Run `brew style --fix Formula/crux.rb`, then
   `brew tap hivecommons/hive "$PWD" && brew audit --strict --new hivecommons/hive/crux && brew install hivecommons/hive/crux && brew test hivecommons/hive/crux`.
5. Open a PR. `.github/workflows/crux.yml` repeats step 4 on macOS and
   Linux; `Tap CI` styles and audits it.

## Bumping the `quorum-companion` cask

`.github/workflows/quorum-companion.yml` checks weekly that the pinned archive
still downloads, matches its `sha256`, and installs as a working app bundle,
and opens a `quorum-companion cask behind upstream` issue when a newer release exists. For a new upstream tag `vX.Y.Z`:

1. Confirm the tag and GitHub Release exist at hivecommons/quorum-companion and
   carry `QuorumCompanion-X.Y.Z-macos-arm64.zip`.
2. Compute the archive checksum:
   `curl -sL https://github.com/hivecommons/quorum-companion/releases/download/vX.Y.Z/QuorumCompanion-X.Y.Z-macos-arm64.zip | shasum -a 256`
3. Update `version` and `sha256` in `Casks/quorum-companion.rb` (the `url`
   interpolates `version`). If upstream raised its `minimumSystemVersion`,
   update the floor in all three places that carry it: the release symbol in
   `depends_on macos:` (major version only — Homebrew accepts no finer floor
   there), the `14.2` compared against `sw_vers` in the cask's
   `preflight_steps` guard, and the caveats text.
4. Open a PR. The `cask` job in `Tap CI` runs `brew style`,
   `brew audit --cask --strict` and
   `brew fetch --cask hivecommons/hive/quorum-companion` on a macOS runner.
   `brew fetch` downloads the archive and fails if it is missing or does not
   match the pinned `sha256`. The job then installs the cask and runs
   `scripts/validate-quorum-companion-bundle.sh` on the installed app
   bundle, so a broken or repacked archive fails the PR even when its
   checksum matches (#502).

## Bumping the `forager` cask

Forager is released only as Flatpak bundles, so `Casks/forager.rb` downloads
the bundle for the computer's architecture and hands it to the system's
`flatpak`, for the current user. A formula cannot do that: Homebrew runs a
formula's install steps in a sandbox that cannot write to the user's Flatpak
installation.

A forager release proposes the bump itself: its release workflow pushes a
`forager-vX.Y.Z` branch (with the tag's suffix for a pre-release) to this
repository with a write deploy key (titled `forager release tap bump`), and
`.github/workflows/forager-bump.yml` opens the PR for it. That workflow refuses
a branch that changes anything other than `Casks/forager.rb`, and a failed run
opens a `forager bump PR failing` issue. Once the cask pins a final release,
pre-release tags are no longer proposed.

To bump it by hand:

1. Confirm the tag and GitHub Release exist at hivecommons/forager and carry
   `Forager-x86_64.flatpak` and `Forager-aarch64.flatpak`.
2. Read the two checksums from the release's `.sha256` files:
   `curl -sL https://github.com/hivecommons/forager/releases/download/vX.Y.Z/Forager-x86_64.flatpak.sha256`
   and the same for `aarch64`.
3. Update `version` (without the `v`), `arm64_linux:` (aarch64) and
   `x86_64_linux:` in `Casks/forager.rb`.
4. Open a PR. `.github/workflows/forager.yml` installs the cask on Linux on
   both architectures, starts the app, reinstalls and uninstalls it; `Tap CI`
   styles and audits it. To undo a bad bump, revert it in a PR; people who
   already have it run `brew update` and
   `brew reinstall --cask hivecommons/hive/forager`.
