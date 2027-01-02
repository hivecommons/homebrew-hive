# Runbook: the conversion pipeline has stalled

Use this when the tap is not picking up new `hive-contributor` images: no new
`generated/contribute` PR or `contribute-<digest12>` release appears after
upstream promoted a new `stable` image, or `Convert Hive contributor image`
runs are failing.

## Impact

Users keep receiving the last merged formula. Nothing breaks for them, but
fixes promoted upstream do not reach `brew install` / `brew upgrade` until the
pipeline recovers. Staleness grows silently because the workflow is the only
producer of formula updates.

## Detect

- The latest `Convert Hive contributor image` run on `main` is red, or the
  latest scheduled run is older than ~12 hours (cron is `17 */6 * * *`).
- A scheduled or promotion-triggered (`repository_dispatch`) failure opens a
  `Convert pipeline failing` issue.
- A failed `candidate` conversion opens `Convert candidate pipeline failing`
  instead. Schedules convert only `stable`, so it closes when a candidate
  formula is next published.
- A push re-conversion that fails or times out opens a
  `Convert push re-conversion failing` issue, closed when a stable formula is
  next published. Re-run that run, or push a fix.
- A promotion-triggered (`repository_dispatch`) or manually dispatched
  (`workflow_dispatch`) run that was cancelled — a `build` or `publish` job
  hit its `timeout-minutes`, or the run was superseded while pending in the
  per-channel concurrency group — reports on the channel's own
  `Convert pipeline failing` / `Convert candidate pipeline failing` issue
  (#581). Candidate converts only via dispatch and the freshness sweep looks
  at scheduled runs only, so without this report a cancelled run leaves no
  trace at all. Re-run the run, with `force=true` if it had already published
  its release.
- The daily `convert freshness` workflow opens a `Convert pipeline stale`
  issue when no scheduled run started in the last ~12 hours, or when runs
  keep starting on time but none has succeeded in that window (every run
  timed out and was cancelled; see
  [Automated detection](#automated-detection)).
- The daily `convert freshness` workflow itself opens a `Convert freshness
  check failing` issue when one of its checks errors mid-sweep (a `gh` call
  failing on a rate limit, a 5xx or a permissions regression) and leaves the
  run red; the checks that did not fail still ran (#564).
- The weekly `contribute formula assets` workflow
  (`.github/workflows/contribute-serve-check.yml`) opens a `contribute formula
  assets failing` issue if any asset pinned by `Formula/contribute.rb` on
  `main` fails its serve-check (404, missing/zero `Content-Length`, or SHA-256
  mismatch; manifest SHA-256 every week, full SIF SHA-256 on the first Monday
  of each month or when dispatched with `full_checksum=true`). Recover with
  `force=true` or restore the release; see [Recover](#recover).
- `hive-contribute --wrapper-version` on a fresh install prints an `image=`
  digest that differs from the current upstream `stable` digest:

  ```sh
  docker buildx imagetools inspect ghcr.io/hivecommons/hive-contributor:stable
  ```

- GitHub disables scheduled workflows in repositories with no activity for 60
  days; a missing run history then means the schedule is off, not failing.

## Triage

1. List recent runs and open the newest failure:

   ```sh
   gh run list --repo hivecommons/homebrew-hive --workflow convert.yml --limit 10
   gh run view <run-id> --repo hivecommons/homebrew-hive --log-failed
   ```

2. Match the failing job:

   | Failing job / step | Likely cause | Action |
   |---|---|---|
   | `resolve` / "could not resolve digest" | `stable` or `candidate` tag missing or GHCR unavailable | Check the tag upstream; re-run once GHCR recovers. Fix the channel upstream if it was removed. |
   | `build` / Install Apptainer | PPA or apt mirror outage | Each `add-apt-repository` attempt is bounded by a timeout and retried five times; if all fail, re-run the failed jobs. |
   | `build` / Build SIF | Image cannot be pulled or converted (one arch missing) | Confirm the upstream manifest lists both `linux/amd64` and `linux/arm64`. |
   | `publish` / release assets | A partial release exists for this digest | Re-run with `force=true` (below). |
   | Generate / smoke formula | `scripts/generate-formula.py` or wrapper template regression | Reproduce locally with `python3 scripts/test_generate_formula.py`, then fix on a branch. |
   | `publish` / Validate generated formula like Tap CI (`brew is not on the runner image`, `brew tap`, or `brew install` download) | Runner image dropped Homebrew (the step never bootstraps it from a remote script because this job holds a write token), or a network/GitHub outage while tapping or fetching the just-published SIF | Re-run with `force=true` (below), or let the next cron run resume it: `resolve` sees the release exists but no generated PR (from the long-lived head or a legacy per-tag head) ever carried it and no formula pins its assets, so it resumes publication instead of skipping. "Re-run failed jobs" reuses the stale outputs and fails at "Publish release assets" with "refusing to clobber". |
   | `publish` / Validate generated formula like Tap CI (`brew style`, `brew audit --strict --new`, `brew install --build-from-source`, `<binary> --help`, `brew test`) | Generated formula or wrapper regression that `ruby -c` did not catch | Reproduce locally: `brew tap hivecommons/hive <checkout>`, then `brew style`, `brew audit --strict --new hivecommons/hive/contribute`, `brew install --build-from-source hivecommons/hive/contribute`, `brew test hivecommons/hive/contribute`. Fix `scripts/generate-formula.py` or `scripts/contribute-wrapper.sh.in` on a branch; the push to `main` reruns with `force` semantics. |
   | `resolve`, `build`, `publish`, or `notify-failure` / "The job running on runner ... has exceeded the maximum execution time of N minutes" | The job exceeded its `timeout-minutes` and was cancelled (`resolve` and `notify-failure` 10m, `build` 45m, `publish` 30m) | `build`: re-run the failed jobs; transient runner slowness often resolves. `publish`: re-run with `force=true` (below), because the release assets are usually already uploaded and "Re-run failed jobs" would fail with "refusing to clobber". If a job consistently exceeds the limit, raise its `timeout-minutes` in `convert.yml`. |
   | Commit step / `git push` (`refusing to allow a GitHub App to create or update workflow ... without workflows permission`) | The generated branch was based on a commit whose workflow files differ from `main`, because a workflow change merged while the run was building (#617). The step now bases the branch on the current `main` and tries the push three times | If all three attempts failed, let the next cron run resume publication (see the `publish` rows above); "Re-run failed jobs" would fail at "refusing to clobber". A run from before this fix cannot recover by re-running, since it keeps its old commit and workflow. Avoid `force=true` here, because it replaces SIF assets the formula on `main` may already pin. No token permission change is needed. |
   | Commit step / `gh pr` | Token permissions or branch protection | Check the repository's Actions permissions; a maintainer must adjust them. |
   | Commit step / `gh pr create` after the branch push (branch `generated/<formula>` updated, no PR opened) | Transient GitHub API error, or Actions no longer allowed to create PRs | The next cron run no longer reopens the PR: the branch push that preceded the failure already pins the tag on `generated/<formula>`, so `resolve` treats the release as done and skips (#570). Recover by re-running with `force=true` (below), which rebuilds, re-pushes the branch and opens the PR — or, without a rebuild, have a maintainer open the PR from the already-pushed branch: `gh pr create --repo hivecommons/homebrew-hive --head generated/<formula> --base main`. If `gh pr create` fails again, check "Allow GitHub Actions to create and approve pull requests" in the repository settings (maintainer). |
   | `publish` / Release held Tap CI run (`::warning::no action_required run appeared`) or the generated PR shows `Tap CI` as "action required" | GitHub held the PR's `Tap CI` run because the author is `github-actions[bot]`, and neither the self-release step nor `hive-ok-to-test.yml` approved it | See [Held Tap CI on generated PRs](#held-tap-ci-on-generated-prs). |

3. If the schedule is silently disabled, re-enable it in the Actions tab (or
   any push or manual dispatch to `convert.yml` resets the 60-day timer).

## Recover

Re-run the failed run first. If the release for the digest already exists but
no PR was produced (including when the formula validation step failed after
the release was published), or assets are incomplete, force a rebuild:

```sh
gh workflow run convert.yml --repo hivecommons/homebrew-hive \
  -f channel=stable -f force=true
```

A manual `force=true` run replaces the release's SIF assets even when a
formula or generated PR already pins them, and a rebuilt SIF never matches the
old checksum. Check everywhere a non-force run would keep the assets or treat
the release as already done: the formula on `main`, the formula on the
`generated/<formula>` branch, and any generated PR (any state) from the
long-lived head or a legacy per-tag head (use `Formula/contribute-candidate.rb`,
the `generated/contribute-candidate` branch and the
`generated/contribute-candidate-<digest12>` legacy head for the candidate
channel):

```sh
git fetch origin main generated/contribute
git show origin/main:Formula/contribute.rb | grep -F "/releases/download/contribute-<digest12>/"
git show origin/generated/contribute:Formula/contribute.rb | grep -F "/releases/download/contribute-<digest12>/"
for head in generated/contribute "generated/contribute-<digest12>"; do
  gh api --paginate --slurp \
    "repos/hivecommons/homebrew-hive/pulls?head=hivecommons:${head}&state=all&per_page=100" |
    jq '[.[][] | select(.title | endswith(" contribute-<digest12>"))] | length'
done
```

A match from either `git show`, or a count above zero from either head's
query, means the assets are already served: new installs of that formula fail
checksum verification from the moment the assets are replaced until the
generated PR merges, so have a maintainer ready to merge it. These are the
same pinned and carriage checks the workflow's `resolve` and publish steps
use (`--paginate` walks every PR of the head, not just the newest 100), so
they also catch a generated PR that carries the tag while `main` does not pin
it yet (#510). If the run fails after "Publish release assets", run it again
with `force=true` until it opens that PR.

Do not use `force=true` while upstream `stable` points at a known-bad digest;
follow [rollback.md](rollback.md) first.

The workflow keeps one long-lived branch per channel
(`generated/contribute`, `generated/contribute-candidate`) and force-pushes it,
so a re-run updates the existing PR rather than opening a new one. Review and
merge the PR as usual (needs a maintainer).

## Verify

- The newest `Convert Hive contributor image` run is green.
- The `generated/contribute` PR references the current upstream `stable`
  digest, the "Validate generated formula like Tap CI" step of the Convert
  run that pushed it is green, and the PR's own `Tap CI` check is green (not
  "action required"; see [Held Tap CI on generated PRs](#held-tap-ci-on-generated-prs)).
- After merge: `brew update && brew upgrade hivecommons/hive/contribute &&
  hive-contribute --wrapper-version` prints the expected `image=` digest.

## Held Tap CI on generated PRs

GitHub creates the `pull_request` `Tap CI` run for every PR that `convert.yml`
opens, but holds it in `action_required` because the PR author is
`github-actions[bot]` (the workflow pushes and opens the PR with
`github.token`). Prow's `tide` will not merge without the check, and on this
repository `/ok-to-test` belongs to Prow, which only honours it from trusted
users and rejects Hive's `hivecommons-hive[bot]`; Hive then stops with
`<!-- hive-ok-to-test-rejected -->` and asks for a human. #110 and #144 stalled
on this.

Two mechanisms now release the held run without a human:

1. **`convert.yml` self-release.** After the `publish` job pushes the branch
   and opens or updates the PR, its "Release held Tap CI run on the generated
   PR" step (job permission `actions: write`) polls for up to two minutes for
   `status=action_required` runs on exactly the head SHA it pushed and
   `POST /actions/runs/{id}/approve`s them. This is safe because the same job
   already ran `brew style`, `brew audit --strict --new`, `brew install
   --build-from-source` and `brew test` on that formula.
2. **`.github/workflows/hive-ok-to-test.yml`** (fallback). Hive's
   self-contained ok-to-test workflow, rendered from `hivectl
   ok-to-test-template`. When `hivecommons-hive[bot]` (or anyone with write)
   comments exactly `/ok-to-test` on a same-repository PR, the repository
   `GITHUB_TOKEN` approves that head's held runs. Besides the template's
   default trusted authors (`dependabot[bot]`, `renovate[bot]`, the Hive App),
   it trusts `github-actions[bot]` **only when the head branch starts with
   `generated/`**; it never approves fork heads or PRs labelled
   `sentinel-alert`. Prow will still post its own rejection comment for Hive's
   `/ok-to-test`; that is noise, the workflow run is what matters. Re-render
   from the hive template when it changes, keeping the `GENERATED_AUTHORS` /
   `GENERATED_BRANCH_PREFIX` addition.

GitHub creates no `pull_request` run at all (held or otherwise) for a PR that
conflicts with `main` (`needs-rebase`); the self-release step reports this
case separately. It only happens when `Formula/contribute.rb` was changed on
`main` outside the pipeline, or when `convert.yml` was dispatched from a stale
branch: the next run from `main` recreates `generated/contribute` from
`main`'s HEAD and clears it. Always dispatch `convert.yml` from `main`; a
dispatch from a feature branch that touches `.github/workflows/` also makes
the publish push fail with `refusing to allow a GitHub App to create or
update workflow ... without workflows permission` until the next run from
`main` recreates the branch.

If a generated PR still shows `Tap CI` as "action required":

```sh
gh run list --repo hivecommons/homebrew-hive --branch generated/contribute --limit 3
gh api -X POST repos/hivecommons/homebrew-hive/actions/runs/<run-id>/approve
```

then check why the self-release step warned (run log of the Convert run that
pushed the head) and whether `hive-ok-to-test.yml` ran on Hive's comment
(`gh run list --workflow hive-ok-to-test.yml`). The repository setting
`actions/permissions/fork-pr-contributor-approval` is already the least strict
(`first_time_contributors_new_to_github`); the hold is GitHub's policy for
PRs authored by `github-actions[bot]`, not the fork policy. Opening the PR
with a Hive App token (author `hivecommons-hive[bot]`) would avoid the hold
entirely, but this repository has no App credentials configured.

## Follow-up

If the pipeline was down for more than a day, record the window and cause in an
issue using [postmortem-template.md](postmortem-template.md).

## Automated detection

The `convert freshness` workflow (`.github/workflows/convert-freshness.yml`)
checks daily that a scheduled `convert.yml` run started within the last 12
hours (twice its 6-hour period). If not, it opens or updates an issue titled
`Convert pipeline stale`, and closes it at the next daily check that finds a
fresh scheduled run (so up to ~24 hours after recovery).

For `convert.yml` the check also requires a successful scheduled run within
the same 12 hours: a job that hits its `timeout-minutes` is cancelled, not
failed, and a cancelled scheduled result writes nothing (a cancelled
dispatch-triggered run does report; see [Detect](#detect)), so runs whose
`build` or `publish` job times out leave `notify-failure` quiet while the
formula goes stale (#523). When scheduled runs keep starting on time but none has
succeeded within the window, the check opens or updates the same
`Convert pipeline stale` issue, naming the last successful run. A single
cancelled run stays quiet by design — the last success must be older than
the window, which takes more than one missed run — and the issue closes at
the next check that finds a success within the window.

The same workflow also checks the weekly drift workflows — `crux.yml`,
`hotshot.yml`, `quorum-companion.yml`, `contribute-serve-check.yml` and `osv-lockfile-scan.yml` — whose
`notify-failure` jobs only fire when a run actually executes, so a schedule
GitHub silently disabled would otherwise make the drift signal disappear
without an issue (#501). When a scheduled run of one of them has not started,
or none has succeeded, within 14 days (twice the weekly period), it opens or
updates an issue titled `crux formula stale`, `hotshot formula stale`,
`quorum-companion cask stale`, `contribute formula assets stale` or `OSV lockfile scan stale`, and closes
it at the next daily check that finds a fresh scheduled run and success. A
workflow with no scheduled run at all is only reported once the workflow
itself is older than its window: a newly added workflow has no runs until its
first cron fires — up to seven days for the weekly drift workflows — so that
silence is onboarding, not a disabled schedule (#611). If runs
start but do not succeed, open the newest one and check for a job timeout;
otherwise re-enable the schedule in the Actions tab, or any push or manual
dispatch of that workflow resets the 60-day timer.

Each of the six checks is fault-isolated: one failing `gh` call fails only
its own check, the remaining checks still run, the run fails red, and the
workflow opens or updates a `Convert freshness check failing` issue naming
the checks that errored; it closes at the next sweep that completes all six
checks (#564). A red `convert freshness` run with no such issue means the
report itself could not be written — read the run log.

Limitation: the freshness workflow is itself schedule-triggered, so GitHub's
60-day inactivity disable turns it off together with `convert.yml` and no
issue is filed in that case. It does catch dropped or delayed runs, a manual
disable of `convert.yml`, and early-stage failures. The manual staleness check
in [Detect](#detect) remains the fallback for the inactivity case.
