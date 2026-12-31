#!/usr/bin/env bash
# The one-open-tracking-issue-per-signal lifecycle shared by this tap's
# workflows.
#
# Scheduled workflows keep exactly one issue open while their signal is red
# and close it when a later run recovers: "Convert pipeline failing" and its
# candidate and push re-conversion siblings in convert.yml, "<formula>
# failing" and "<formula> behind upstream" in the weekly drift workflows,
# hotshot-bump.yml's bump PR failures, and the freshness sweep's staleness
# issues. That decision table used to be hand-copied into every workflow
# step, and a copy that drifted failed silently because nobody watches a
# scheduled run's log; it lives here now, parameterized by title, body and
# the caller's own close condition:
#
#   report   comment on the one open issue with this exact title, or create
#            it when none is open. A newly created issue appends --footer
#            (the runbook pointer and the "closes automatically" note) to
#            the body; a comment carries the body alone, because the reader
#            of an existing issue has already seen the footer.
#   recover  close the one open issue with this exact title, or do nothing
#            when none is open.
#
# Both subcommands find the issue with an exact-title lookup, so an issue
# whose title merely contains the sought one is never picked up. Any gh
# failure exits non-zero, which every caller relies on: the notify-failure
# steps fail their run, and the fault-isolated freshness sweep (#564) fails
# only the check whose call broke. GH_TOKEN and GH_REPO come from the
# calling workflow.
set -euo pipefail

usage() {
  cat >&2 <<'EOF'
usage: scripts/tracking-issue.sh report --title TITLE --body BODY [--footer FOOTER]
       scripts/tracking-issue.sh recover --title TITLE --comment COMMENT
EOF
  exit 2
}

lookup() {
  # The --search narrows the list; the jq filter refuses an issue whose title
  # merely contains the sought one.
  gh issue list --state open --search "\"$1\" in:title" --json number,title \
    --jq "[.[] | select(.title == \"$1\")][0].number // empty"
}

report() {
  local title="$1" body="$2" footer="${3:-}"
  local existing
  existing=$(lookup "$title")
  if [ -n "$existing" ]; then
    gh issue comment "$existing" --body "$body"
  elif [ -n "$footer" ]; then
    gh issue create --title "$title" --body "$body"$'\n\n'"$footer"
  else
    gh issue create --title "$title" --body "$body"
  fi
}

recover() {
  local title="$1" comment="$2"
  local existing
  existing=$(lookup "$title")
  if [ -n "$existing" ]; then
    gh issue close "$existing" --comment "$comment"
  fi
}

case "${1:-}" in
  report)
    shift
    title="" body="" footer=""
    while [ $# -gt 0 ]; do
      case "$1" in
        --title) title="$2" ;;
        --body) body="$2" ;;
        --footer) footer="$2" ;;
        *) usage ;;
      esac
      shift 2
    done
    if [ -z "$title" ] || [ -z "$body" ]; then usage; fi
    report "$title" "$body" "$footer"
    ;;
  recover)
    shift
    title="" comment=""
    while [ $# -gt 0 ]; do
      case "$1" in
        --title) title="$2" ;;
        --comment) comment="$2" ;;
        *) usage ;;
      esac
      shift 2
    done
    if [ -z "$title" ] || [ -z "$comment" ]; then usage; fi
    recover "$title" "$comment"
    ;;
  *) usage ;;
esac
