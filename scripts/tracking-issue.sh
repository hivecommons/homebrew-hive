#!/usr/bin/env bash
# The tap's "one open tracking issue per signal" lifecycle.
#
# Every failure signal in this repository -- a red scheduled run, a formula
# drifting behind upstream, a schedule going quiet, the freshness sweep itself
# erroring -- reports through the same decision table: look up the one open
# issue with an exact title, comment on it (or create it) while the signal is
# active, and close it once the signal recovers. That table used to be
# hand-copied into eleven workflow steps, and a copy that drifted failed
# silently because nobody watches a scheduled run's log (#587); it lives here
# once, and each step passes its per-signal title, body and close comment as
# arguments.
#
# Usage:
#   tracking-issue.sh report TITLE BODY [NOTE]
#     Comment on the open issue titled TITLE with BODY, or create one when
#     none is open. NOTE, when given, is appended after a blank line to the
#     created issue's body only -- it is where a fresh issue sends its reader
#     (runbook, close condition), so repeating comments stay short.
#   tracking-issue.sh close TITLE COMMENT
#     Close the open issue titled TITLE with COMMENT. A no-op when none is
#     open, so a caller can treat "recovered" and "nothing to close" alike.
#
# The lookup matches the title exactly, never a substring: a stale
# "TITLE (old)" issue must not capture the signal's issue. A failed gh call
# exits non-zero so fault-isolating callers (the freshness sweep, #564) can
# report it.
set -euo pipefail

find_open() {
  local title="$1"
  gh issue list --state open --search "\"$title\" in:title" --json number,title \
    --jq "[.[] | select(.title == \"$title\")][0].number // empty"
}

report() {
  local title="$1" body="$2" note="${3:-}" existing
  existing=$(find_open "$title")
  if [ -n "$existing" ]; then
    gh issue comment "$existing" --body "$body"
  elif [ -n "$note" ]; then
    gh issue create --title "$title" --body "$body"$'\n\n'"$note"
  else
    gh issue create --title "$title" --body "$body"
  fi
}

close() {
  local title="$1" comment="$2" existing
  existing=$(find_open "$title")
  if [ -n "$existing" ]; then
    gh issue close "$existing" --comment "$comment"
  fi
}

usage() {
  {
    echo "usage: $0 report TITLE BODY [NOTE]"
    echo "       $0 close TITLE COMMENT"
  } >&2
  exit 2
}

case "${1:-}" in
  report)
    if [ "$#" -lt 3 ] || [ "$#" -gt 4 ]; then usage; fi
    report "$2" "$3" "${4:-}"
    ;;
  close)
    if [ "$#" -ne 3 ]; then usage; fi
    close "$2" "$3"
    ;;
  *)
    usage
    ;;
esac
