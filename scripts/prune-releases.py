#!/usr/bin/env python3
"""Inventory, and optionally prune, generated contribute releases.

Reports which `contribute-<digest12>` / `contribute-candidate-<digest12>`
releases fall outside the retention policy. It is a dry run unless --delete
is passed, in which case exactly the reported candidates are deleted together
with their tags.

Retention, applied per channel: a release is kept if it is among the newest
--keep releases, is younger than --min-age-days, or its tag is protected
(referenced by the formula on main, on the long-lived generated/<formula>
branch, on any legacy generated/<formula>-<digest12> branch that still has an open pull
request, or listed with
--protect-tag). Age and ordering use published_at (the moment the release
went live; created_at is the target commit's date), falling back to
created_at for unpublished drafts. Hand-maintained releases (crux, hotshot,
...) never match. Any API failure, including a missing stable formula on main,
aborts with a non-zero exit so nothing is ever reported from partial data.

With --track-issue, the outcome is also mirrored into a single open
"Contribute release retention pending" issue (created, commented on or
closed): the prune step that runs this script is continue-on-error, so its
job stays green and without the issue a dry-run backlog or a persistent
prune failure reaches no one.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

CHANNEL_PATTERNS = {
    "stable": re.compile(r"^contribute-[0-9a-f]{12}$"),
    "candidate": re.compile(r"^contribute-candidate-[0-9a-f]{12}$"),
}
FORMULAE = {"stable": "contribute", "candidate": "contribute-candidate"}
TAG_REF = re.compile(r"/releases/download/(contribute(?:-candidate)?-[0-9a-f]{12})/")
LEGACY_BRANCH = re.compile(r"^generated/(contribute(?:-candidate)?)-[0-9a-f]{12}$")
# Formula files that must resolve; a 404 here means the lookup is wrong, not that nothing is served.
REQUIRED_FORMULAE = {("main", "contribute")}


class ApiError(RuntimeError):
    pass


def gh_api(path: str, *extra: str) -> str:
    proc = subprocess.run(["gh", "api", *extra, path], capture_output=True, text=True)
    if proc.returncode != 0:
        raise ApiError(f"gh api {path} failed: {proc.stderr.strip()}")
    return proc.stdout


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def release_time(release: dict) -> datetime:
    return parse_time(release.get("published_at") or release["created_at"])


def channel_of(tag: str) -> str | None:
    for channel, pattern in CHANNEL_PATTERNS.items():
        if pattern.match(tag):
            return channel
    return None


def fetch_releases(repo: str) -> list[dict]:
    # --paginate --slurp yields one JSON array of pages.
    pages = json.loads(gh_api(f"repos/{repo}/releases?per_page=100", "--paginate", "--slurp"))
    return [release for page in pages for release in page]


def fetch_formula_tags(repo: str, ref: str, formula: str, required: bool = False) -> set[str]:
    try:
        text = gh_api(f"repos/{repo}/contents/Formula/{formula}.rb?ref={ref}", "-H", "Accept: application/vnd.github.raw")
    except ApiError as exc:
        if not required and ("404" in str(exc) or "Not Found" in str(exc)):
            return set()
        raise
    return set(TAG_REF.findall(text))


def fetch_legacy_branches(repo: str) -> dict[str, str]:
    """Map legacy generated/<formula>-<digest12> branch names to their formula."""
    pages = json.loads(gh_api(f"repos/{repo}/branches?per_page=100", "--paginate", "--slurp"))
    branches = {}
    for branch in (b for page in pages for b in page):
        match = LEGACY_BRANCH.match(branch["name"])
        if match:
            branches[branch["name"]] = match.group(1)
    return branches


def has_open_pr(repo: str, branch: str) -> bool:
    owner = repo.split("/")[0]
    return bool(json.loads(gh_api(f"repos/{repo}/pulls?state=open&head={owner}:{branch}&per_page=1")))


def protected_tags(repo: str, extra: list[str]) -> set[str]:
    tags = set(extra)
    for formula in FORMULAE.values():
        for ref in ("main", f"generated/{formula}"):
            tags |= fetch_formula_tags(repo, ref, formula, required=(ref, formula) in REQUIRED_FORMULAE)
    for branch, formula in fetch_legacy_branches(repo).items():
        # A legacy branch only backs an in-flight formula PR; once that PR is closed it must not pin its release.
        if not has_open_pr(repo, branch):
            print(f"skipping orphaned legacy branch {branch}: no open pull request, so it does not protect its release")
            continue
        tags |= fetch_formula_tags(repo, branch, formula)
    return tags


def plan(releases: list[dict], protected: set[str], keep: int, min_age_days: int, now: datetime) -> dict:
    cutoff = now - timedelta(days=min_age_days)
    result = {}
    for channel in CHANNEL_PATTERNS:
        generated = sorted(
            (r for r in releases if channel_of(r["tag_name"]) == channel),
            key=release_time,
            reverse=True,
        )
        kept, candidates = [], []
        for index, release in enumerate(generated):
            if (
                index < keep
                or release_time(release) >= cutoff
                or release["tag_name"] in protected
            ):
                kept.append(release["tag_name"])
            else:
                candidates.append(release["tag_name"])
        result[channel] = {"kept": kept, "candidates": candidates}
    return result


def delete_release(repo: str, tag: str) -> None:
    proc = subprocess.run(
        ["gh", "release", "delete", tag, "--repo", repo, "--yes", "--cleanup-tag"],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise ApiError(f"gh release delete {tag} failed: {proc.stderr.strip()}")


def gh_cli(*argv: str) -> str:
    """Run a gh subcommand (the issue-tracking writes); raise ApiError on failure."""
    proc = subprocess.run(["gh", *argv], capture_output=True, text=True)
    if proc.returncode != 0:
        raise ApiError(f"gh {argv[0]} {argv[1]} failed: {proc.stderr.strip()}")
    return proc.stdout


def surface_failure(message: str) -> None:
    """Annotate the Actions run: the prune step is continue-on-error, so its job stays green."""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        escaped = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        print(f"::warning title=Release prune failed::{escaped}")


def write_summary(lines: list[str]) -> None:
    """Put the inventory on the run page as well as in the step log."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as summary:
            summary.write("### Contribute release prune\n\n" + "".join(f"- {line}\n" for line in lines))
    except OSError as exc:
        print(f"warning: could not write the step summary: {exc}", file=sys.stderr)


TRACKING_TITLE = "Contribute release retention pending"


def actions_run_url() -> str:
    """The URL of the Actions run this prune belongs to, or "" outside Actions."""
    base, repo, run_id = (
        os.environ.get(name, "") for name in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID")
    )
    return f"{base}/{repo}/actions/runs/{run_id}" if base and repo and run_id else ""


def open_tracking_issue(repo: str) -> str:
    """The number of the open retention tracking issue, or "" when there is none."""
    out = gh_cli(
        "issue", "list", "--repo", repo, "--state", "open",
        "--search", f'"{TRACKING_TITLE}" in:title', "--json", "number,title",
        "--jq", f'[.[] | select(.title == "{TRACKING_TITLE}")][0].number // empty',
    )
    return out.strip()


def plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def with_run(text: str, url: str) -> str:
    return f"{text} Run: {url}" if url else text


def track_retention(args, report: dict | None, error: str | None = None) -> None:
    """Mirror this run into the retention tracking issue; never raises.

    The prune step is continue-on-error, so its job stays green: without this
    issue, a dry-run backlog (the retention policy not yet enacted) or a
    persistent prune failure reaches no one. The same create/comment/close
    pattern the notify-failure job uses keeps exactly one issue open while
    candidates remain or the prune keeps failing, and closes it when a run
    finds nothing pending.
    """
    url = actions_run_url()
    run = f"\n\nRun: {url}" if url else ""
    try:
        existing = open_tracking_issue(args.repo)
        if error is not None:
            # A --delete run reaches here with CONTRIBUTE_RELEASE_PRUNE already
            # "true" and deletions possibly partway done, so its body must not
            # read as if the retention policy were still awaiting enactment.
            if args.delete:
                head = (
                    'The release prune step failed with deletion enabled '
                    '(CONTRIBUTE_RELEASE_PRUNE is "true"), so releases outside the '
                    f"retention policy may already be gone:\n\n{error}"
                )
                guidance = (
                    "The candidates this run did not reach are planned again by the next "
                    "publishing run. This issue closes automatically when a run finishes "
                    "deleting the remaining candidates or finds nothing to prune."
                )
            else:
                head = (
                    "The release prune step failed, so the retention backlog could not be "
                    f"measured:\n\n{error}"
                )
                guidance = (
                    'Set the repository variable CONTRIBUTE_RELEASE_PRUNE to "true" to enact '
                    "the retention policy agreed in #224, or record a maintainer decision to "
                    "keep releases unbounded. This issue closes automatically when a run "
                    "finds nothing to prune or finishes deleting the backlog."
                )
            if existing:
                gh_cli("issue", "comment", existing, "--repo", args.repo, "--body", f"{head}{run}")
            else:
                body = f"{head}\n\n{guidance} See runbooks/rollback.md.{run}"
                gh_cli("issue", "create", "--repo", args.repo, "--title", TRACKING_TITLE, "--body", body)
            return
        total = sum(len(data["candidates"]) for data in report.values())
        if total == 0:
            if existing:
                gh_cli("issue", "close", existing, "--repo", args.repo, "--comment",
                       with_run("No generated releases outside the retention policy; nothing to prune.", url))
            return
        if args.delete:
            # A successful --delete run removed every candidate just counted, so
            # the pending state is resolved.
            if existing:
                gh_cli("issue", "close", existing, "--repo", args.repo, "--comment",
                       with_run(f"Pruned {plural(total, 'generated release')} outside the retention policy.", url))
            return
        inventory = "\n".join(
            f"- {channel}: keep={len(data['kept'])} prune-candidates={len(data['candidates'])}"
            for channel, data in report.items()
        )
        policy = f"keep={args.keep} per channel, minimum age {args.min_age_days} days"
        if existing:
            body = (
                f"Dry-run prune still counts {plural(total, 'generated release')} outside the "
                f'retention policy ({policy}); CONTRIBUTE_RELEASE_PRUNE is not "true", so '
                f"nothing was deleted.\n\n{inventory}{run}"
            )
            gh_cli("issue", "comment", existing, "--repo", args.repo, "--body", body)
        else:
            body = (
                f"The release prune ran as a dry run and found {plural(total, 'generated release')} "
                f"outside the retention policy ({policy}):\n\n{inventory}\n\n"
                'The repository variable CONTRIBUTE_RELEASE_PRUNE is not "true", so nothing was '
                'deleted. Set it to "true" to enact the retention policy agreed in #224, or '
                "record a maintainer decision to keep releases unbounded. This issue closes "
                "automatically when a run finds nothing to prune or finishes deleting the "
                f"backlog.\n\nSee runbooks/rollback.md.{run}"
            )
            gh_cli("issue", "create", "--repo", args.repo, "--title", TRACKING_TITLE, "--body", body)
    except ApiError as exc:
        print(f"warning: could not update the '{TRACKING_TITLE}' issue: {exc}", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--keep", type=int, default=30)
    parser.add_argument("--min-age-days", type=int, default=14)
    parser.add_argument("--protect-tag", action="append", default=[])
    parser.add_argument("--delete", action="store_true", help="delete the candidates instead of only listing them")
    parser.add_argument("--track-issue", action="store_true",
                        help=f"mirror the outcome into the '{TRACKING_TITLE}' tracking issue")
    args = parser.parse_args()
    progress = ""
    try:
        releases = fetch_releases(args.repo)
        protected = protected_tags(args.repo, args.protect_tag)
        report = plan(releases, protected, args.keep, args.min_age_days, datetime.now(timezone.utc))
        if args.delete:
            pending = [tag for data in report.values() for tag in data["candidates"]]
            for done, tag in enumerate(pending):
                try:
                    delete_release(args.repo, tag)
                except ApiError:
                    # The step is continue-on-error and the summary below is skipped, so say what is left.
                    remaining = " ".join(pending[done:])
                    progress = f"deleted {done} of {len(pending)} prune candidates; not deleted: {remaining}"
                    print(progress, file=sys.stderr)
                    raise
                print(f"deleted {tag}")
    except (ApiError, ValueError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        failure = "\n".join(filter(None, [str(exc), progress]))
        surface_failure(failure)
        if args.track_issue:
            track_retention(args, None, error=failure)
        return 1
    summary = []
    for channel, data in report.items():
        summary.append(f"{channel}: keep={len(data['kept'])} prune-candidates={len(data['candidates'])}")
        print(summary[-1])
        if not args.delete:
            for tag in data["candidates"]:
                print(f"  would delete {tag}")
    if not args.delete:
        summary.append("dry run: nothing was deleted")
        print(summary[-1])
    write_summary(summary)
    if args.track_issue:
        track_retention(args, report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
