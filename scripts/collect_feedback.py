#!/usr/bin/env python3
"""Collect public project feedback into the private Novus project directory."""

import csv
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import urlencode, urlsplit
from urllib.request import urlopen


REPOSITORY = "jurban1997/Moral_Theory_Runtime"
PROJECT = re.compile(r"objective[-‐‑– ]based systems ethics|moral[_ -]theory[_ -]runtime", re.I)
STATE = Path.home() / ".hermes/projects/moral-theory-runtime-feedback"


def github(path, fields):
    result = subprocess.run(
        ["/usr/bin/gh", "api", "--paginate", "--jq", fields, path],
        capture_output=True, text=True, check=True, timeout=90,
        env={**os.environ, "GH_PROMPT_DISABLED": "1"},
    )
    return [json.loads(line) for line in result.stdout.splitlines() if line.strip()]


def collect_github():
    endpoint = f"repos/{REPOSITORY}/issues"
    issues = github(
        endpoint + "?state=all&per_page=100",
        ".[] | select(.pull_request == null) | "
        "{number,title,body,html_url,state,updated_at,comments,author:.user.login}",
    )
    for issue in issues:
        issue["replies"] = github(
            f'{endpoint}/{issue["number"]}/comments?per_page=100',
            ".[] | {id,body,html_url,updated_at,author:.user.login}",
        ) if issue["comments"] else []
    return issues


def bluesky_api(method, **params):
    domain = "https://public.api.bsky.app/xrpc/"
    with urlopen(f"{domain}{method}?{urlencode(params)}", timeout=12) as response:
        return json.load(response)


def bluesky_post_uri(url):
    parsed = urlsplit(url)
    match = re.fullmatch(r"/profile/([a-zA-Z0-9.:%_-]+)/post/([a-zA-Z0-9_-]+)", parsed.path)
    if parsed.scheme != "https" or parsed.netloc != "bsky.app" or not match:
        raise ValueError("Expected a public Bluesky post URL")
    actor, post_id = match.groups()
    if not actor.startswith("did:"):
        actor = bluesky_api("com.atproto.identity.resolveHandle", handle=actor)["did"]
    return f"at://{actor}/app.bsky.feed.post/{post_id}"


def bluesky_replies(node):
    entries = []
    partial = False
    for reply in node.get("replies", []):
        post = reply.get("post")
        if not post:
            partial = True
            continue
        record = post["record"]
        entries.append({
            "id": post["uri"], "author": post["author"]["did"],
            "text": record.get("text", ""), "date": record.get("createdAt"),
        })
        nested, missing = bluesky_replies(reply)
        entries.extend(nested)
        partial = partial or missing
    return entries, partial or len(entries) < node["post"].get("replyCount", 0)


def collect_bluesky(profile, registered, previous):
    actor = urlsplit(profile).path.rsplit("/", 1)[-1]
    automatic = bluesky_api("app.bsky.feed.getAuthorFeed", actor=actor, limit=60)["feed"]
    posts = {
        item["post"]["uri"] for item in automatic if not item.get("reason")
        and item["post"]["author"]["handle"].lower() == actor.lower()
        and PROJECT.search(json.dumps(item["post"]["record"]))
    }
    posts.update(bluesky_post_uri(url) for url in registered)
    posts.update(previous)
    data = dict(previous)
    gaps = 0
    for uri in sorted(posts):
        try:
            root = bluesky_api("app.bsky.feed.getPostThread", uri=uri, depth=6)["thread"]
            replies, partial = bluesky_replies(root)
            data[uri] = {"replies": replies, "partial": partial}
            gaps += int(partial)
        except (OSError, KeyError, ValueError):
            gaps += 1
    return data, gaps


def read_sources(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return [(row[0], row[1]) for row in csv.reader(stream, delimiter="\t")
                if len(row) >= 2 and not row[0].startswith("#")]


def main():
    os.umask(0o077)
    snapshot = STATE / "public-input.json"
    previous = json.loads(snapshot.read_text()) if snapshot.exists() else {}
    data = dict(previous)
    profiles = dict(read_sources(STATE / "profiles.tsv"))
    sources = read_sources(STATE / "sources.tsv")
    coverage = {}
    try:
        issues = collect_github()
        data["github"] = issues
        coverage["github"] = f'{len(issues)} issues, {sum(len(i["replies"]) for i in issues)} comments'
    except (OSError, ValueError, subprocess.SubprocessError):
        coverage["github"] = "collection failed, retaining previous snapshot"
    try:
        threads, gaps = collect_bluesky(
            profiles["bluesky"], [url for channel, url in sources if channel == "bluesky"],
            previous.get("bluesky", {}),
        )
        data["bluesky"] = threads
        coverage["bluesky"] = (
            f'{len(threads)} project threads, '
            f'{sum(len(t["replies"]) for t in threads.values())} visible replies, '
            f'{gaps} incomplete or unavailable threads'
        )
    except (OSError, KeyError, ValueError):
        coverage["bluesky"] = "collection failed, retaining previous snapshot"
    for channel in sorted(set(profiles) | {channel for channel, _ in sources}):
        if channel != "bluesky":
            coverage[channel] = "maintainer handoff for comments"
    coverage["direct"] = f'{sum(p.is_file() for p in (STATE / "intake").glob("*.md"))} intake files'
    data["coverage"] = coverage
    temporary = snapshot.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    temporary.replace(snapshot)
    print(json.dumps(coverage, sort_keys=True))


if __name__ == "__main__":
    main()
