#!/usr/bin/env python3
"""Fetch everything the hub shows from GitHub and write data/cache/github.json.

Needs the `gh` CLI, logged in (locally) or with GH_TOKEN set (in Actions).
Reads only: penpot/penpot is public, so the default Actions token is enough.
"""

import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG = {
    "user": os.environ.get("HUB_USER", "EvaMarco"),
    "repo": "penpot/penpot",
    "hub_repo": os.environ.get("GITHUB_REPOSITORY", "EvaMarco/eva-hub"),
    "epic": 12375,
    "merged_days": 14,
    # The "Registro" tab lists every PR merged since this date.
    "log_since": "2026-01-01",
}


def gh(*args, tries=3):
    """Run gh and parse its JSON output.

    Retries with a short wait: heavy GraphQL queries sometimes time out on
    GitHub's side (502/504) and pass on the next try.
    """
    for attempt in range(1, tries + 1):
        out = subprocess.run(["gh", *args], capture_output=True, text=True)
        if out.returncode == 0:
            return json.loads(out.stdout) if out.stdout.strip() else None
        print(f"gh failed (try {attempt}/{tries}): {out.stderr.strip()[:500]}", file=sys.stderr)
        if attempt < tries:
            time.sleep(10 * attempt)
    out.check_returncode()


# CI rollup state of a PR's last commit → ok | fail | running | none
CI_STATES = {"SUCCESS": "ok", "FAILURE": "fail", "ERROR": "fail",
             "PENDING": "running", "EXPECTED": "running"}

PR_FIELDS = """
  number title url isDraft baseRefName mergeable updatedAt mergedAt
  repository { nameWithOwner }
  reviews(last: 50) { nodes { state author { login } } }
  assignees(first: 10) { nodes { login } }
  labels(first: 20) { nodes { name } }
  closingIssuesReferences(first: 10) { nodes { number } }
  commits(last: 1) { nodes { commit { committedDate statusCheckRollup { state } } } }
  comments(last: 20) { nodes { author { login __typename } createdAt } }
  latestReviews: reviews(last: 20) { nodes { author { login __typename } submittedAt state body } }
  reviewThreads(first: 50) { nodes { isResolved comments(last: 1) { nodes { author { login } } } } }
"""


def user_prs(state, limit):
    """The user's PRs in the repo, newest first.

    Reads user.pullRequests instead of `gh pr list --author`, which goes
    through the search API: with the Actions token, search only finds repos
    the token can reach, so penpot/penpot came back empty.
    """
    query = f"""query($login: String!) {{
      user(login: $login) {{
        pullRequests(states: {state}, first: {limit},
                     orderBy: {{field: UPDATED_AT, direction: DESC}}) {{
          nodes {{ {PR_FIELDS} }}
        }}
      }}
    }}"""
    data = gh("api", "graphql", "-f", f"query={query}", "-F", f"login={CONFIG['user']}")
    return [p for p in data["data"]["user"]["pullRequests"]["nodes"]
            if p["repository"]["nameWithOwner"] == CONFIG["repo"]]


def is_person(author):
    return bool(author) and author.get("__typename") != "Bot" and not author["login"].endswith("[bot]")


def feedback(p, user):
    """Comments on my PR that I have not handled yet.

    Counts unresolved review threads whose last comment is not mine, and says
    whether someone else commented or reviewed after my last commit or comment.
    """
    threads = sum(1 for t in p["reviewThreads"]["nodes"]
                  if not t["isResolved"] and t["comments"]["nodes"]
                  and (t["comments"]["nodes"][0]["author"] or {}).get("login") != user)
    mine, others = [], []
    if p["commits"]["nodes"]:
        mine.append(p["commits"]["nodes"][0]["commit"]["committedDate"])
    events = [(c["author"], c["createdAt"]) for c in p["comments"]["nodes"]]
    # An approval with no text needs no answer.
    events += [(r["author"], r["submittedAt"]) for r in p["latestReviews"]["nodes"]
               if r["submittedAt"] and not (r["state"] == "APPROVED" and not (r["body"] or "").strip())]
    for author, date in events:
        if not is_person(author):
            continue
        (mine if author["login"] == user else others).append(date)
    new = bool(others) and max(others) > max(mine, default="")
    return {"open_threads": threads, "new_comments": new}


def closes(p):
    """Issues the PR closes, as GitHub links them."""
    return [i["number"] for i in p["closingIssuesReferences"]["nodes"]]


def open_prs():
    rows = []
    for p in user_prs("OPEN", 100):
        reviews = p["reviews"]["nodes"]
        rollup = p["commits"]["nodes"][0]["commit"]["statusCheckRollup"] if p["commits"]["nodes"] else None
        rows.append({
            "number": p["number"],
            "title": p["title"],
            "url": p["url"],
            "draft": p["isDraft"],
            "base": p["baseRefName"],
            "conflict": p["mergeable"] == "CONFLICTING",
            "approved_by": sorted({r["author"]["login"] for r in reviews
                                   if r["state"] == "APPROVED" and r["author"]}),
            "changes_requested": any(r["state"] == "CHANGES_REQUESTED" for r in reviews),
            "assignees": [a["login"] for a in p["assignees"]["nodes"]],
            "ci": CI_STATES.get((rollup or {}).get("state"), "none"),
            "updated": p["updatedAt"],
            "labels": [l["name"] for l in p["labels"]["nodes"]],
            "closes": closes(p),
            **feedback(p, CONFIG["user"]),
        })
    return sorted(rows, key=lambda r: r["number"], reverse=True)


def merged_prs():
    since = (dt.datetime.now(dt.timezone.utc)
             - dt.timedelta(days=CONFIG["merged_days"])).isoformat()
    prs = [{"number": p["number"], "title": p["title"], "url": p["url"],
            "mergedAt": p["mergedAt"], "closes": closes(p)}
           for p in user_prs("MERGED", 100) if p["mergedAt"] >= since[:19]]
    return sorted(prs, key=lambda p: p["mergedAt"], reverse=True)


LOG_QUERY = """query($login: String!, $after: String) {
  user(login: $login) {
    pullRequests(states: MERGED, first: 100, after: $after,
                 orderBy: {field: CREATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes { number title url mergedAt createdAt repository { nameWithOwner }
              milestone { title } }
    }
  }
}"""


def log_prs():
    """Every PR of the user merged since log_since, newest first.

    Pages by creation date and stops at the first page whose PRs were all
    created before log_since: a PR can only be merged after it is created.
    """
    since = CONFIG["log_since"]
    prs, after = [], None
    while True:
        args = ["api", "graphql", "-f", f"query={LOG_QUERY}", "-F", f"login={CONFIG['user']}"]
        if after:
            args += ["-f", f"after={after}"]
        page = gh(*args)["data"]["user"]["pullRequests"]
        nodes = page["nodes"]
        prs += [{"number": p["number"], "title": p["title"], "url": p["url"],
                 "mergedAt": p["mergedAt"],
                 "milestone": (p["milestone"] or {}).get("title")}
                for p in nodes
                if p["repository"]["nameWithOwner"] == CONFIG["repo"]
                and p["mergedAt"] >= since]
        if (not page["pageInfo"]["hasNextPage"]
                or all(p["createdAt"] < since for p in nodes)):
            break
        after = page["pageInfo"]["endCursor"]
    return sorted(prs, key=lambda p: p["mergedAt"], reverse=True)


REVIEWED_QUERY = """query($q: String!, $after: String, $login: String!) {
  search(query: $q, type: ISSUE, first: 100, after: $after) {
    pageInfo { hasNextPage endCursor }
    nodes { ... on PullRequest {
      number title url state mergedBy { login }
      reviews(author: $login, first: 50) { nodes { state submittedAt } }
    } }
  }
}"""


def review_outcome(reviews, pr_state):
    """approved | rejected | pending | commented, from my last decision.

    Approved after asking for changes counts as approved. Changes asked and
    the PR closed or merged without my approval counts as rejected; still
    open, it is pending (waiting on the author).
    """
    decisions = [r for r in sorted(reviews, key=lambda r: r["submittedAt"])
                 if r["state"] in ("APPROVED", "CHANGES_REQUESTED")]
    if decisions and decisions[-1]["state"] == "APPROVED":
        return "approved"
    if decisions:
        return "pending" if pr_state == "OPEN" else "rejected"
    return "pending" if pr_state == "OPEN" else "commented"


def reviewed_prs():
    """Other people's PRs the user reviewed since log_since.

    Uses the search API, which comes back empty for penpot/penpot with the
    Actions token: the caller keeps the last saved file in that case.
    """
    q = (f"repo:{CONFIG['repo']} is:pr reviewed-by:{CONFIG['user']} "
         f"-author:{CONFIG['user']} created:>={CONFIG['log_since']}")
    prs, after = [], None
    while True:
        args = ["api", "graphql", "-f", f"query={REVIEWED_QUERY}", "-f", f"q={q}",
                "-F", f"login={CONFIG['user']}"]
        if after:
            args += ["-f", f"after={after}"]
        page = gh(*args)["data"]["search"]
        for p in page["nodes"]:
            reviews = [r for r in p["reviews"]["nodes"] if r["submittedAt"]]
            if not reviews:
                continue
            prs.append({"number": p["number"], "title": p["title"], "url": p["url"],
                        "first_review": min(r["submittedAt"] for r in reviews),
                        "outcome": review_outcome(reviews, p["state"]),
                        "merged_by_me": (p["mergedBy"] or {}).get("login") == CONFIG["user"]})
        if not page["pageInfo"]["hasNextPage"]:
            break
        after = page["pageInfo"]["endCursor"]
    return sorted(prs, key=lambda p: p["first_review"], reverse=True)


EXTRA_QUERY = """query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      number title url state mergedBy { login }
      comments(first: 100) { nodes { author { login } createdAt } }
    }
  }
}"""


def extra_reviewed():
    """PRs reviewed through plain comments instead of a GitHub review, listed
    by hand in data/reviewed_extra.yml: `reviewed-by:` does not find them.
    The first review is my first comment; merged counts as approved."""
    path = ROOT / "data" / "reviewed_extra.yml"
    numbers = (yaml.safe_load(path.read_text()) if path.exists() else None) or []
    owner, name = CONFIG["repo"].split("/")
    out = []
    for n in numbers:
        p = gh("api", "graphql", "-f", f"query={EXTRA_QUERY}", "-F", f"owner={owner}",
               "-F", f"name={name}", "-F", f"number={n}")["data"]["repository"]["pullRequest"]
        mine = [c["createdAt"] for c in p["comments"]["nodes"]
                if (c["author"] or {}).get("login") == CONFIG["user"]]
        if not mine:
            continue
        outcome = {"MERGED": "approved", "OPEN": "pending"}.get(p["state"], "commented")
        out.append({"number": p["number"], "title": p["title"], "url": p["url"],
                    "first_review": min(mine), "outcome": outcome,
                    "merged_by_me": (p["mergedBy"] or {}).get("login") == CONFIG["user"]})
    return out


def save_reviewed():
    """Writes data/reviewed.json. When the search comes back empty (the
    Actions token), it keeps the saved list; the PRs listed by hand are
    added on top either way, never in place of the rest."""
    out = ROOT / "data" / "reviewed.json"
    try:
        prs = reviewed_prs()
    except subprocess.CalledProcessError:
        prs = []
    if not prs and out.exists():
        prs = json.loads(out.read_text())
    try:
        extra = extra_reviewed()
    except subprocess.CalledProcessError:
        extra = []
    seen = {p["number"] for p in prs}
    prs += [p for p in extra if p["number"] not in seen]
    if prs:
        prs.sort(key=lambda p: p["first_review"], reverse=True)
        out.write_text(json.dumps(prs, ensure_ascii=False, indent=1) + "\n")
    return len(prs)


REVIEW_QUERY = """query($owner: String!, $name: String!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, first: 50, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number title url isDraft updatedAt mergeable headRefOid authorAssociation
        author { login }
        assignees(first: 10) { nodes { login } }
        reviewRequests(first: 10) { nodes { requestedReviewer { ... on User { login } } } }
        commits(last: 1) { nodes { commit { committedDate statusCheckRollup { state } } } }
        comments(last: 20) { nodes { author { login } createdAt } }
        reviews(last: 20) { nodes { author { login } submittedAt state } }
      }
    }
  }
}"""


def review_turn(p, user, author):
    """Whose turn it is on a PR the user reviews: "first", "me" or "author".

    "author" when the user's last comment or review is newer than the
    author's last commit or comment; "me" when the author answered after it.
    """
    mine, theirs = [], []
    for c in p["comments"]["nodes"]:
        who = (c["author"] or {}).get("login")
        (mine if who == user else theirs if who == author else []).append(c["createdAt"])
    for r in p["reviews"]["nodes"]:
        who = (r["author"] or {}).get("login")
        if r["submittedAt"]:
            (mine if who == user else theirs if who == author else []).append(r["submittedAt"])
    if p["commits"]["nodes"]:
        theirs.append(p["commits"]["nodes"][0]["commit"]["committedDate"])
    if not mine:
        return "first"
    return "author" if max(mine) > max(theirs, default="") else "me"


def review_activity(p, user, author):
    """Dates of the user's and the author's last activity on a PR, and the
    state of the user's last review that approved or asked for changes.

    `changes_at` is when the user last asked for changes, while that is
    still their verdict; the close-after-a-month policy counts from it.
    """
    mine, theirs, verdict, changes_at = [], [], None, None
    for c in p["comments"]["nodes"]:
        who = (c["author"] or {}).get("login")
        (mine if who == user else theirs if who == author else []).append(c["createdAt"])
    for r in p["reviews"]["nodes"]:
        who = (r["author"] or {}).get("login")
        if not r["submittedAt"]:
            continue
        (mine if who == user else theirs if who == author else []).append(r["submittedAt"])
        if who == user and r["state"] in ("APPROVED", "CHANGES_REQUESTED"):
            verdict = r["state"]
            changes_at = r["submittedAt"] if r["state"] == "CHANGES_REQUESTED" else None
    if p["commits"]["nodes"]:
        theirs.append(p["commits"]["nodes"][0]["commit"]["committedDate"])
    if verdict is None and mine:
        verdict = "COMMENTED"
    return {"last_mine": max(mine, default=None), "last_author": max(theirs, default=None),
            "verdict": verdict, "changes_at": changes_at}


def ci_waiting_approval(sha):
    """Workflow runs of a commit that wait for a maintainer to approve them,
    as happens on every push of a first-time contributor."""
    data = gh("api", f"repos/{CONFIG['repo']}/actions/runs?head_sha={sha}&status=action_required&per_page=50")
    return (data or {}).get("total_count", 0)


def review_prs():
    """Open PRs by someone else where the user is an assignee or a requested reviewer.

    Walks the repo's open PRs through GraphQL instead of searching: the Actions
    token cannot search penpot/penpot.
    """
    owner, name = CONFIG["repo"].split("/")
    user, after, rows = CONFIG["user"], None, []
    while True:
        args = ["api", "graphql", "-f", f"query={REVIEW_QUERY}", "-F", f"owner={owner}", "-F", f"name={name}"]
        if after:
            args += ["-F", f"after={after}"]
        page = gh(*args)["data"]["repository"]["pullRequests"]
        for p in page["nodes"]:
            author = (p["author"] or {}).get("login")
            assignees = [a["login"] for a in p["assignees"]["nodes"]]
            requested = [(r["requestedReviewer"] or {}).get("login") for r in p["reviewRequests"]["nodes"]]
            if author == user or (user not in assignees and user not in requested):
                continue
            rollup = p["commits"]["nodes"][0]["commit"]["statusCheckRollup"] if p["commits"]["nodes"] else None
            rows.append({
                "number": p["number"], "title": p["title"], "url": p["url"], "author": author,
                "draft": p["isDraft"], "conflict": p["mergeable"] == "CONFLICTING",
                "requested": user in requested, "updated": p["updatedAt"],
                # Not a member of the org: a contributor, collaborator or first-timer.
                "external": p.get("authorAssociation") not in ("MEMBER", "OWNER"),
                "turn": review_turn(p, user, author),
                "ci": CI_STATES.get((rollup or {}).get("state"), "none"),
                **review_activity(p, user, author),
                "ci_approval": ci_waiting_approval(p["headRefOid"]),
            })
        if not page["pageInfo"]["hasNextPage"]:
            break
        after = page["pageInfo"]["endCursor"]
    return sorted(rows, key=lambda r: r["number"], reverse=True)


def assigned_issues():
    issues = gh("issue", "list", "--repo", CONFIG["repo"], "--assignee", CONFIG["user"],
                "--state", "open", "--limit", "100",
                "--json", "number,title,url,labels,milestone,updatedAt")
    return [{
        "number": i["number"],
        "title": i["title"],
        "url": i["url"],
        "labels": [l["name"] for l in i["labels"]],
        "milestone": (i.get("milestone") or {}).get("title"),
        "updated": i["updatedAt"],
    } for i in issues]


def pr_states(numbers):
    """State of many PRs in one GraphQL call."""
    if not numbers:
        return {}
    owner, name = CONFIG["repo"].split("/")
    fields = " ".join(f"p{n}: pullRequest(number: {n}) {{ number state isDraft title url }}"
                      for n in numbers)
    query = f'query {{ repository(owner: "{owner}", name: "{name}") {{ {fields} }} }}'
    data = gh("api", "graphql", "-f", f"query={query}")
    out = {}
    for pr in data["data"]["repository"].values():
        if pr:
            state = "draft" if pr["isDraft"] and pr["state"] == "OPEN" else pr["state"].lower()
            out[pr["number"]] = {"state": state, "title": pr["title"], "url": pr["url"]}
    return out


# The PR table in a group issue: "| #123 | Area | @owner | State |" (older
# tables have no Owner column). Rows of claimed areas with no PR yet are skipped.
PR_ROW = re.compile(r"^\|\s*#(\d+)\s*\|")


def table_rows(body):
    rows = []
    for line in (body or "").splitlines():
        m = PR_ROW.match(line)
        if m:
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            owner = cells[2].lstrip("@") if len(cells) > 3 else None
            rows.append({"number": int(m[1]), "area": cells[1], "owner": owner,
                         "table_state": cells[-1]})
    return rows


def epic():
    repo = CONFIG["repo"]
    meta = gh("issue", "view", str(CONFIG["epic"]), "--repo", repo, "--json", "title,url,state")
    # Sub-issues come with their body, where each group keeps its PR table.
    subs = gh("api", f"repos/{repo}/issues/{CONFIG['epic']}/sub_issues")

    groups = [{"number": g["number"], "title": g["title"], "url": g["html_url"],
               "state": g["state"], "prs": table_rows(g.get("body"))} for g in subs]
    states = pr_states([r["number"] for g in groups for r in g["prs"]])
    for g in groups:
        for r in g["prs"]:
            r.update(states.get(r["number"], {"state": "unknown"}))

    return {"title": meta["title"], "url": meta["url"], "state": meta["state"],
            "groups": groups}


def ideas():
    try:
        issues = gh("issue", "list", "--repo", CONFIG["hub_repo"], "--state", "all",
                    "--limit", "100",
                    "--json", "number,title,url,state,labels,createdAt,closedAt,body")
    except subprocess.CalledProcessError as e:
        print(f"ideas: {e.stderr.strip()}", file=sys.stderr)
        return []
    return [{
        "number": i["number"],
        "title": i["title"],
        "url": i["url"],
        "open": i["state"] == "OPEN",
        "labels": [l["name"] for l in i["labels"]],
        "created": i["createdAt"],
        "closed": i["closedAt"],
        "body": (i["body"] or "")[:400],
    } for i in issues]


def main():
    data = {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "config": CONFIG,
        "open_prs": open_prs(),
        "merged_prs": merged_prs(),
        "log_prs": log_prs(),
        "issues": assigned_issues(),
        "reviews": review_prs(),
        "epic": epic(),
        "ideas": ideas(),
    }
    n_reviewed = save_reviewed()
    out = ROOT / "data" / "cache" / "github.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    print(f"wrote {out.relative_to(ROOT)}: {len(data['open_prs'])} open PRs, "
          f"{len(data['issues'])} issues, {len(data['reviews'])} to review, "
          f"{sum(len(g['prs']) for g in data['epic']['groups'])} epic PRs, "
          f"{len(data['ideas'])} ideas, {len(data['log_prs'])} PRs in the log, "
          f"{n_reviewed or 'kept saved'} reviewed PRs")


if __name__ == "__main__":
    main()
