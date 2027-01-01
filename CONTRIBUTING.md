# Contributing to homebrew-hive

This is the Homebrew tap for Hive Commons. Open pull requests against
**`main`**, the default branch. Do not push to the `generated/contribute*`
branches; the conversion workflow force-pushes them. The `v4`/`v5` branch rules
in the org-wide
[Hive Commons contributing guide](https://github.com/hivecommons/.github/blob/main/CONTRIBUTING.md)
were written for `hivecommons/hive` and do not apply to this tap.

## What to change, and where

- `Formula/contribute*.rb` is **generated**. Do not edit it by hand. Change
  `scripts/generate-formula.py`, `scripts/contribute-wrapper.sh.in` or
  `.github/workflows/convert.yml` instead.
- `Formula/hotshot.rb` and `Formula/crux.rb` are hand-maintained and edited
  by pull request.
- `Casks/quorum-companion.rb` is a hand-maintained cask, also edited by pull
  request; `Formula/README.md` has its bump checklist.

The full rules are in the README's [Contributing](README.md#contributing)
section and [`Formula/README.md`](Formula/README.md), which has the `brew`
checklist for each hand-maintained formula. Generator and wrapper changes
must pass the same tests CI runs:

```sh
python3 -m unittest discover -s scripts -p 'test_*.py' -v
```

Sign off every commit (`git commit -s`) for the Developer Certificate of
Origin check.

### AI credit in commits

The tap’s [AI credit check](.github/workflows/ai-credit-check.yml) fails a pull
request if any of its commits credits an AI tool. This includes
`Co-authored-by:`, `Assisted-by:`, `Generated with`, and `Signed-off-by:`
lines that credit a tool, as well as a commit with the tool’s own author
email address. Keep your own DCO sign-off and any `Co-authored-by:` trailers
that credit people.

If CI fails, open the **No AI credit lines in commits** job summary for the
affected commits and the rewrite commands. For a credit line on your latest
commit, run `git commit --amend` and delete the line in your editor. For older
commits, follow the rewrite commands in the job summary. If the check reports
your commit as written by a tool, amend that commit with
`git commit --amend --reset-author -s` using your own Git identity and remove
any tool credit or tool sign-off from the message. If you already pushed the
branch, update your fork with `git push --force-with-lease`.

## Finding something to work on

- [`good first issue`](https://github.com/hivecommons/homebrew-hive/labels/good%20first%20issue)
  and [`help wanted`](https://github.com/hivecommons/homebrew-hive/labels/help%20wanted)
  issues are ready to pick up. Comment on the issue before you start.
- Found a broken install or a stale formula? Use the
  [bug form](https://github.com/hivecommons/homebrew-hive/issues/new?template=bug_report.yml)
  or the [feature form](https://github.com/hivecommons/homebrew-hive/issues/new?template=feature_request.yml).
  Problems with the programs themselves go upstream; the
  [issue chooser](https://github.com/hivecommons/homebrew-hive/issues/new/choose)
  links each project.

## Questions

Ask on [Discord](https://hivecommons.dev/discord) or bring it to the biweekly
[Hive Commons community meeting](https://docs.hivecommons.dev/docs/community/meetings).

For review, governance and the AI-agent contribution policy, see the org-wide
[contributing guide](https://github.com/hivecommons/.github/blob/main/CONTRIBUTING.md).

The tap’s [commit credit rule](#ai-credit-in-commits) takes precedence here
where the org-wide AI policy tolerates model co-author trailers.
