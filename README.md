# homebrew-hive — the Homebrew tap for Hive

This tap ships the **Hive contribute app** as a one-command install:

```sh
brew install hivecommons/hive/contribute
hive-contribute
```

Installing the formula does not register you with a hive. Pick a hive on the
[Hive Hub][hub], open its `/contribute` page, and follow the
[Homebrew steps in hive's contributor relay guide][relay-homebrew] to register
and start the relay.

It also carries hand-maintained formulae for other hivecommons CLIs; today
that is [hotshot](https://github.com/hivecommons/hotshot), the macOS
screenshot-to-path menu-bar helper for AI coding terminals:

```sh
brew install hivecommons/hive/hotshot
hotshot &
```

and [crux](https://github.com/hivecommons/crux), the governed AI agent
runtime from Hive:

```sh
brew install hivecommons/hive/crux
```

and, as a cask, [Quorum Companion](https://github.com/hivecommons/quorum-companion),
the macOS desktop companion that lets hive's Betty listen to your own meeting
app after you confirm the participants were told (ad-hoc signed: approve it
once under System Settings, Privacy & Security, Open Anyway):

```sh
brew install --cask hivecommons/hive/quorum-companion
```

The contribute formula exists so that contributing to a Hive does not require cloning a repository
first. The formula wraps the published `ghcr.io/hivecommons/hive-contributor`
container image, converted to a self-contained [Apptainer](https://apptainer.org)
SIF for Linux, with documented Docker/Podman/Lima fallbacks for platforms where
Apptainer is not native.

## Decisions recorded 2026-09-24

The two open Phase 2 inputs from [`hivecommons/hive#6635`][i6635] are resolved
for this tap:

1. **Binary name:** formula `contribute` (`brew install hivecommons/hive/contribute`)
   installs **`hive-contribute`**. The ClankeR nickname is intentionally not part
   of the installed command.
2. **Channel policy:** `contribute` tracks the **`stable`** image channel,
   resolved to an immutable digest when the formula is generated. The conversion
   workflow can also generate `contribute-candidate`, installing
   `hive-contribute-candidate`, from the `candidate` channel; it is labelled as
   pre-release and is not the default install path.

## Ownership contract

This tap is the downstream half of a two-repo split ratified in
[`hivecommons/hive` → `docs/contribute-distribution-roadmap.md`][roadmap]:

| Repo | Owns |
|---|---|
| [`hivecommons/hive`][hive] | the contributor OCI image `ghcr.io/hivecommons/hive-contributor`, published multi-arch by digest with immutable short-SHA tags plus `stable`, `candidate`, and `latest` channels; its size and reproducibility; documentation of the install path |
| **this repo** | the Apptainer conversion, the generated formulae, and the release automation that publishes them |

Upstream's only contract to this tap is **a stable image reference and
tag/digest discipline**. That precondition is satisfied, so the tap workflow can
pin `stable` by digest and convert that exact image.

The practical consequence: **`Formula/contribute*.rb` is generated output.** If
one of those formulae is wrong, fix `scripts/generate-formula.py` or
`.github/workflows/convert.yml`, not the generated artifact. Other files in
`Formula/` are hand-maintained; see [Hand-maintained formulae](#hand-maintained-formulae).

## Hand-maintained formulae

Homebrew serves a tap's formulae from a single directory (`Formula/` once it
exists), so hand-maintained formulae share `Formula/` with the generated ones
and ownership is tracked per file in [`Formula/README.md`](Formula/README.md):

| Formula | Installs | Source | Owner |
|---|---|---|---|
| `contribute` | `hive-contribute` | generated from the `hive-contributor` image | `convert.yml` |
| `hotshot` | `hotshot` | `swift build -c release` of the tagged [hivecommons/hotshot](https://github.com/hivecommons/hotshot) tarball (macOS 13+, Xcode 15+) | pull requests |
| `crux` | `crux` | prebuilt release binaries from [hivecommons/crux](https://github.com/hivecommons/crux) (darwin/linux × arm64/amd64) | pull requests |
| `quorum-companion` (cask, in `Casks/`) | `Quorum Companion.app` | prebuilt arm64 macOS zip from [hivecommons/quorum-companion](https://github.com/hivecommons/quorum-companion) releases | pull requests |

The generator writes and stages only `Formula/<formula>.rb` for the channel it
converts, and `convert.yml` fails if a run modifies any other file under
`Formula/`. To bump `hotshot`, follow the checklist in
[`Formula/README.md`](Formula/README.md#hand-maintained-formulae-hotshotrb-cruxrb);
`.github/workflows/hotshot.yml` builds it from source and runs `brew test` on a
macOS runner for PRs that touch it and weekly on `main`; a failed scheduled
run opens (or updates) a "hotshot formula failing" issue that the next green
scheduled run closes, the same way `convert.yml` reports its own schedule. To
bump `crux`, follow the checklist in
[`Formula/README.md`](Formula/README.md#hand-maintained-formulae-hotshotrb-cruxrb);
`.github/workflows/crux.yml` builds it on macOS and Linux and runs `brew test`
for PRs that touch it and weekly on `main`; a failed scheduled run opens (or
updates) a "crux formula failing" issue that the next green scheduled run
closes. The `hotshot` formula ships the CLI binary only; the double-clickable
`Hotshot.app` bundle is still produced with upstream's `scripts/bundle.sh`.

## Platform reality

- **Linux:** Apptainer runs natively on Linux. Homebrew-on-Linux has an
  `apptainer` formula, and `Formula/contribute.rb` depends on it. The wrapper
  starts the generated SIF as a named instance in interactive mode (the
  default), runs the relay inside it, and attaches your terminal to its
  `contributor` tmux session. Detaching or exiting stops the instance.
  `HIVE_CONTAINER_NAME` overrides the default instance name `hive-contributor`.
  Set `CONTRIBUTOR_MODE=headless` for non-TTY use; this keeps the foreground
  `apptainer run` path. Both modes use `--containall --writable-tmpfs`, bind a
  workspace plus Hive/CLI credential directories, and forward Hive, GitHub,
  and backend provider environment variables. Older relay banners may still
  print a Docker-style attach hint; while the wrapper is running, the correct
  command is `apptainer exec instance://hive-contributor tmux attach -t contributor`
  (substitute your instance name if overridden).
- **macOS:** Apptainer is not native; it needs a Linux VM. Lima has an
  Apptainer template (`limactl create --name=apptainer --mount-writable
  template://apptainer`).
  The wrapper defaults to Docker or Podman if available. Its Docker/Podman
  path (including gVisor) uses `--cap-drop ALL --security-opt no-new-privileges`.
  It also supports `HIVE_CONTRIBUTE_RUNTIME=lima` for operators who have created a Lima
  Apptainer VM. Interactive mode attaches via a named instance inside the VM
  and stops it on exit, just like Linux; use `CONTRIBUTOR_MODE=headless` for
  non-TTY use. Run manual attach commands inside `limactl shell apptainer`.
  Caveat: the Lima path runs the pinned OCI image reference inside
  the VM rather than a local SIF asset (macOS installs do not download one). It forwards the same environment (including the HTTPS git
  credential helper) and honours the same `HIVE_CONTRIBUTE_MOUNT_*` opt-ins as
  the Linux Apptainer path. This requires Lima to share your home directory
  into the VM at the same path **writable**: Lima's default home share is
  read-only, so create the VM with `--mount-writable` (or set
  `mounts: - location: "~"` / `writable: true` in the instance config);
  otherwise the workspace and state binds are read-only inside the VM.
- **Windows:** use WSL2 and the Linux path (`brew` on Linux + Apptainer), or run
  Docker/Podman manually with the pinned image digest from the formula caveats.
  For the same hardening as the wrapper, include
  `--cap-drop ALL --security-opt no-new-privileges` in the manual run.
- **KVM/gVisor:** the earlier roadmap wording overstated this. Apptainer's
  normal SIF runtime does not auto-detect KVM or switch to gVisor. gVisor is
  available only through an OCI runtime such as Docker/Podman configured with
  `runsc`; set `HIVE_CONTRIBUTE_RUNTIME=gvisor` to ask the wrapper to pass
  `--runtime=runsc`. Any KVM/platform choice is controlled by the host's gVisor
  configuration, not by this tap. The fallback is Apptainer on Linux, then
  Docker/Podman/Lima on macOS.

### When interactive mode times out

Interactive Apptainer (Linux, and Lima on macOS) waits up to
`TMUX_WAIT_SECONDS` (default 60) for the relay's `contributor` tmux pane. On a
slow machine, a cold cache, or with a relay that hangs before creating the
pane, the wrapper exits 1 after the wait and stops the instance, printing the
diagnostic route:

- **Re-run with `CONTRIBUTOR_MODE=headless`.** Headless keeps the relay in the
  foreground (`apptainer run`), so its output — and the reason it never created
  the pane — is visible instead of disappearing with the instance.
- **Check `$HIVE_CONTRIBUTE_STATE_DIR/home`** (default
  `~/.local/state/hive/contribute/home`) for state the relay wrote; the
  directory persists across runs and wrapper exits.
- **Raise the wait** with `TMUX_WAIT_SECONDS=<seconds>` if 60 is simply too
  short for the machine. `--wrapper-dry-run` reports the resolved value as
  `tmux_wait_seconds`.

## Runtime inputs passed through

The wrapper forwards the inputs the contributor relay needs:

- Hive registration and routing: `HIVE_HUB`, `HIVE_REGISTRATION_TOKEN`,
  `HIVE_SESSION`, `HIVE_AGENT_ROLE`, and other `HIVE_*` variables.
- Backend choice: `AGENT_BACKEND`, `AGENT_MODEL`, `AGENT_REASONING_EFFORT`, and
  `CONTRIBUTOR_MODE`.
- GitHub auth: `GH_TOKEN` (or `GITHUB_TOKEN`, copied to `GH_TOKEN` when needed)
  and read-only `~/.gitconfig` (mounted at `/etc/gitconfig`, the system config) when present. Git inside the container uses HTTPS
  with the forwarded token through an env-configured credential helper
  (`GIT_CONFIG_*`); without a token, authenticated clones and pushes fail and
  the wrapper warns on stderr. `~/.ssh` and `~/.config/gh` are **not** mounted
  by default; opt in with `HIVE_CONTRIBUTE_MOUNT_SSH=1` (read-only `~/.ssh`)
  and/or `HIVE_CONTRIBUTE_MOUNT_GH=1` (`~/.config/gh`). A `~/.gitconfig`
  `insteadOf` rule that rewrites `https://github.com/` to SSH bypasses the
  helper and needs `HIVE_CONTRIBUTE_MOUNT_SSH=1`.
- Backend credentials/config: Claude, Copilot, Codex, Goose, Muse, Bob, OMP, Pi,
  Kilo, Gemini/Google, OpenAI, Anthropic, Azure, AWS, LiteLLM, Ollama, Groq, and
  xAI environment variables matching the wrapper allow-list, plus these paths
  when present: `~/.claude`, `~/.claude.json`, `~/.copilot`, `$CODEX_HOME`
  (default `~/.codex`), `~/.config/goose`, `~/.config/muse` and `~/.bob`. No
  other backend directory is mounted, so host sign-ins kept by Pi, OMP, Kilo or
  Gemini/Antigravity are not carried into the container; only the variables
  above reach it. In a
  [hivecommons/hive](https://github.com/hivecommons/hive) checkout,
  `just contribute-hive pi` and `just contribute-hive omp` stage the sign-in for
  the selected provider.
- Workspace: `${HIVE_WORKSPACE_DIR:-$PWD}` is bound read-write to
  `/home/dev/workspace` and exported as `HIVE_WORKSPACE_DIR` inside the
  container. Because that bind would carry every credential directory under
  `$HOME` into the container, the wrapper refuses to start (exit 2) when the
  workspace resolves to `$HOME`, an ancestor of it, or `/` — for example when
  run from your home directory, or via `.`, `..` or a symlink that lands
  there. Run it from a project directory or set
  `HIVE_WORKSPACE_DIR`; `HIVE_CONTRIBUTE_ALLOW_HOME_WORKSPACE=1` overrides.

## Persistent state and wrapper flags

The wrapper creates these host directories as needed and mounts them read-write
across container runs (Apptainer, Docker/Podman, and Lima):

| Host override | Default | Container path |
|---|---|---|
| `HIVE_CONTRIBUTOR_CONFIG_DIR` | `~/.config/hive` | `/home/dev/.config/hive` (re-exported as `HIVE_CONTRIBUTOR_CONFIG_DIR` inside the container) |
| `HIVE_CONTRIBUTE_STATE_DIR` | `~/.local/state/hive/contribute` | `home/` → `/home/dev/.local/state/hive`; `metrics/` → `/var/run/hive-metrics` |

For example, to keep a separate contributor profile:

```sh
HIVE_CONTRIBUTOR_CONFIG_DIR="$HOME/.config/hive-profile" \
HIVE_CONTRIBUTE_STATE_DIR="$HOME/.local/state/hive/profile" \
hive-contribute
```

For Lima, these paths must also be shared into the VM at the same path and be
writable. Lima temporarily stores a mode-0600 `lima-env.*` file containing the
forwarded environment in the state directory and removes it when `limactl` exits.

These diagnostic flags do not launch the relay; pass each as the first argument:

- `hive-contribute --wrapper-version` prints the wrapper version, channel, and
  pinned image reference, then exits. The version is
  `<YYYYMMDD>.<HHMMSS>.<digest12>`: the UTC time the formula was generated,
  then the first 12 hex characters of the image digest. The time prefix makes
  every regeneration sort above the previous one, so `brew upgrade` also picks
  up wrapper changes published under an unchanged image digest.
- `hive-contribute --wrapper-print-runtime` prints the selected runtime, or
  `none` with exit status 1 when none is found. This is a selection diagnostic,
  not a runtime health check: Linux's automatic selection reports `apptainer`
  without checking that it is installed. It exits before creating any of the
  directories above. An unrecognised `HIVE_CONTRIBUTE_RUNTIME` value is
  rejected with exit status 2, the same as a real run.
- `hive-contribute --wrapper-dry-run` prints the plan a real run would
  execute as `key=value` lines (`runtime`, `runtime_available`, `mode`,
  `lifecycle` = `instance` for interactive Apptainer/Lima or `run` otherwise,
  `container_name`, `tmux_session`, `tmux_wait_seconds` (honours the
  `TMUX_WAIT_SECONDS` override), `image`,
  `workspace`, `config_dir`, `state_dir`, and one `bind=` line per resolved
  bind — the same set for every runtime, so a Docker or Podman plan shows its
  mounts too) without starting an engine, forwarding secrets, or creating
  directories. It applies the same checks as a real run (unknown runtime and
  home-directory workspace both exit 2). The formula's `brew test` uses it to
  check the instance/tmux lifecycle contract in CI, where no instance can run.
- `hive-contribute --help` (or `-h`) prints wrapper usage.

## Automation

`.github/workflows/convert.yml` runs every six hours, on manual dispatch, on
repository dispatch from upstream promotion automation, and on pushes to `main`
that change the generator inputs (`scripts/generate-formula.py`,
`scripts/contribute-wrapper.sh.in`, or the workflow itself), so formula changes
are regenerated without waiting for the cron. Push runs behave like `force`:
they rebuild and regenerate even when the release exists. Any run that
republishes an existing release — a push run or a resume — keeps the assets of
a release the checked-out formula pins or that any generated PR (open or
merged, from the long-lived head or a legacy per-tag head) carried (replacing
them would break the pinned checksums; the run's checkout can predate a
generated PR that pins the tag, #510); only a manual `force=true` dispatch
replaces them. It:

1. resolves `ghcr.io/hivecommons/hive-contributor:<channel>` to an immutable
   digest;
2. exits when the release for that digest already exists and a generated PR
   (open, merged or closed, from the long-lived head or a legacy per-tag
   head) already carried it, or a formula on `main` or the
   `generated/<formula>` branch already pins its assets; a release nothing
   carried or pinned is resumed instead;
3. builds `amd64` and `arm64` SIF assets on native GitHub runners;
4. refuses assets at or above GitHub's 2 GB release-asset limit;
5. publishes a `contribute-<digest>` release (or `contribute-candidate-<digest>`)
   whose notes also list, under a `Wrapper changes shipped by this
   regeneration (WRAPPER_VERSION …)` heading, the generator, wrapper-template
   and workflow commits on `main` since the last formula commit when a
   regeneration re-ships wrapper behaviour under an unchanged tag;
6. regenerates the formula with per-arch URLs and SHA-256 values;
7. validates the generated formula with the same commands as `Tap CI`
   (`brew style`, `brew audit --strict --new`, `brew install
   --build-from-source`, `brew test`) against the just-published release;
8. opens a PR for the generated formula, whose body carries the same wrapper
   change list and `WRAPPER_VERSION` as the release notes.

The workflow pins third-party GitHub Actions by full commit SHA and grants
write scopes per job: `actions: write` / `contents: write` /
`pull-requests: write` / `issues: write` to the publish job, whose prune step
opens, updates and closes the "Contribute release retention pending" tracking
issue, and `issues: write` to the failure-notification job that opens, updates
and closes the "Convert pipeline failing" tracking issue, plus separate
"Convert candidate pipeline failing" and "Convert push re-conversion failing"
issues for `candidate` and push runs.

After each publish, the prune step (`scripts/prune-releases.py`) reports which
generated releases fall outside the retention policy — the newest 30 per
channel, everything published in the last 14 days, and every tag a formula
still pins are kept — and deletes candidates only when the repository variable
`CONTRIBUTE_RELEASE_PRUNE` is `true`. The step is `continue-on-error`, so the
publish job stays green even when it fails: with `--track-issue` it therefore
keeps a "Contribute release retention pending" issue open while a dry run
still counts candidates or the prune keeps failing, and closes it when a run
finds nothing to prune or finishes deleting the backlog, so the signal cannot
stay buried in a green run's step log. See
[`runbooks/rollback.md`](runbooks/rollback.md#release-retention-and-pruning).

`.github/workflows/convert-freshness.yml` runs daily and opens, updates and
closes a "Convert pipeline stale" tracking issue when the newest scheduled
`convert.yml` run is older than 12 hours (its job holds `actions: read`,
`contents: read` and `issues: write`). It applies the same check to the
weekly drift workflows
(`crux.yml`, `hotshot.yml`, `quorum-companion.yml`, `contribute-serve-check.yml`, `osv-lockfile-scan.yml`)
on a 14-day threshold,
opening a "<workflow> stale" tracking issue per workflow when their schedules
go quiet or their runs stop succeeding, so neither a schedule GitHub silently
disabled nor a job that always times out can hide the drift signal.
Because it is schedule-triggered too, GitHub's 60-day
inactivity disable silences it along with `convert.yml`; see
[`runbooks/convert-stalled.md`](runbooks/convert-stalled.md#automated-detection).

## Testing the generator

`scripts/test_generate_formula.py` renders the formula with fixed inputs and
runs the embedded `hive-contribute` wrapper against stub `apptainer`, `docker`,
`podman` and `limactl` binaries; a stub `uname` reporting Darwin drives the
macOS `auto` dispatch (docker → podman → Lima) on Linux. It needs only Python 3
(the `ruby -c` case is skipped when Ruby is absent, and the shellcheck lint of
the rendered wrapper when shellcheck is absent; Tap CI installs shellcheck):

```sh
python3 -m unittest discover -s scripts -p 'test_*.py' -v
```

## Contributing

- Do not edit `Formula/contribute.rb` by hand; it is generated. Change
  `scripts/generate-formula.py`, `scripts/contribute-wrapper.sh.in`, or
  `.github/workflows/convert.yml` instead, and run the generator tests (see
  [Testing the generator](#testing-the-generator)) before opening a PR.
- `Formula/hotshot.rb`, `Formula/crux.rb` (and any formula listed as
  hand-maintained in `Formula/README.md`) are edited directly by PR; run that
  formula's `brew style`, `brew audit`, `brew install` and `brew test` steps
  from its checklist in
  [`Formula/README.md`](Formula/README.md#hand-maintained-formulae-hotshotrb-cruxrb)
  first. `hotshot` is macOS-only, so validate it on macOS; `crux` ships
  macOS and Linux binaries, so either OS works.
- Sign off every commit (`git commit -s`) to satisfy the Developer Certificate
  of Origin check.
- CI fails PRs with AI tool credits in commits. This includes
  `Co-authored-by:`, `Assisted-by:`, `Generated with`, and `Signed-off-by:`
  lines that credit a tool, as well as tool author email addresses. See
  [AI credit in commits](CONTRIBUTING.md#ai-credit-in-commits) for how to fix
  commits on an existing branch.
- Generated formula PRs (the long-lived `generated/contribute` and
  `generated/contribute-candidate` branches, force-pushed by each run) are
  opened by the conversion workflow; review them, do not push to them.

## Community

Ask setup and contributor questions on [Discord](https://hivecommons.dev/discord),
watch the hive live on [Twitch](https://www.twitch.tv/hivecommons), or start a
thread in [Hive's GitHub Discussions](https://github.com/hivecommons/hive/discussions).
To talk to the maintainers live, join the biweekly
[Hive Commons community meeting](https://docs.hivecommons.dev/docs/community/meetings).

## Rollback

If a generated formula installs a bad image, follow
[`runbooks/rollback.md`](runbooks/rollback.md). If new upstream images are not
reaching the tap, follow [`runbooks/convert-stalled.md`](runbooks/convert-stalled.md).
After either incident, record it with
[`runbooks/postmortem-template.md`](runbooks/postmortem-template.md).

## Installing from source

To run the relay from a `hivecommons/hive` checkout instead, use the
from-source flow (`just contribute-hive`) documented in hive's
[contributor relay guide][relay-from-source]. The tap is an additional
on-ramp, not a replacement.

[roadmap]: https://github.com/hivecommons/hive/blob/v6/docs/contribute-distribution-roadmap.md
[hive]: https://github.com/hivecommons/hive
[relay-from-source]: https://github.com/hivecommons/hive/blob/v6/src/docs/contributor-relay.md#from-source
[relay-homebrew]: https://github.com/hivecommons/hive/blob/v6/src/docs/contributor-relay.md#homebrew
[hub]: https://hive.hivecommons.dev
[i6635]: https://github.com/hivecommons/hive/issues/6635
