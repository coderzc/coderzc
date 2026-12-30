"""Copy a public GitHub repository and its latest releases to Gitee.

Environment: GITEE_TOKEN (required), GITHUB_TOKEN (raises the API rate limit).
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

GITHUB = "coderzc/open-xiaoai-bridge"
GITEE = "coderzc/open-xiaoai-bridge"
GITEE_USER = GITEE.split("/")[0]
API = f"https://gitee.com/api/v5/repos/{GITEE}"
# The checksum goes last: an installer that runs during an upload fails the
# check and falls back to GitHub instead of installing half a release.
CHECKSUM = ".sha256"


def run(*command, **options):
    return subprocess.run(command, check=True, **options)


def curl(*arguments):
    return run("curl", "-sS", "--fail-with-body", "--retry", "3", "--max-time", "1500", *arguments,
               stdout=subprocess.PIPE).stdout


def github(path):
    headers = ["-H", "Accept: application/vnd.github+json"]
    if os.environ.get("GITHUB_TOKEN"):
        headers += ["-H", f"Authorization: Bearer {os.environ['GITHUB_TOKEN']}"]
    return json.loads(curl(*headers, f"https://api.github.com/repos/{GITHUB}/{path}"))


def gitee(method, path, *fields, file=None):
    """Call the Gitee API. The token travels on stdin, never on the command line."""
    token = os.environ["GITEE_TOKEN"]
    arguments = ["-X", method, "-K", "-"]
    for field in fields:
        arguments += ["--form-string", field]
    if file:
        arguments += ["-F", f"file=@{file}"]
    config = f'header = "Authorization: token {token}"\n'
    result = run("curl", "-sS", "--fail-with-body", "--max-time", "1500", *arguments, f"{API}/{path}",
                 input=config.encode(), stdout=subprocess.PIPE).stdout
    return json.loads(result) if result.strip() else None


def push_git(work):
    askpass = work / "askpass.sh"
    askpass.write_text('#!/bin/sh\nprintf %s "$GITEE_TOKEN"\n')
    askpass.chmod(0o700)
    env = dict(os.environ, GIT_ASKPASS=str(askpass), GIT_TERMINAL_PROMPT="0")
    mirror = work / "mirror.git"
    run("git", "clone", "-q", "--bare", f"https://github.com/{GITHUB}.git", str(mirror))
    remote = f"https://{GITEE_USER}@gitee.com/{GITEE}.git"

    def push(*refs):
        run("git", "-C", str(mirror), "push", "-q", remote, *refs, env=env)

    # Never forced: a rejected push means Gitee has commits of its own.
    push("refs/heads/main:refs/heads/main")
    tags = run("git", "-C", str(mirror), "tag", stdout=subprocess.PIPE, text=True).stdout.split()
    existing = run("git", "ls-remote", "--tags", remote, stdout=subprocess.PIPE, text=True, env=env).stdout
    for tag in tags:
        ref = f"refs/tags/{tag}"
        if tag.startswith("edge-"):
            push(f"+{ref}:{ref}")  # edge-main moves with every build
        elif tag.startswith("v") and f"\t{ref}\n" not in existing:
            push(f"{ref}:{ref}")

    def commit(tag):
        return run("git", "-C", str(mirror), "rev-parse", f"{tag}^{{commit}}", stdout=subprocess.PIPE,
                   text=True).stdout.strip()

    return commit


def wanted_releases():
    """The rolling build and the newest versioned edge release."""
    releases = [r for r in github("releases?per_page=30") if not r["draft"]]
    chosen = [r for r in releases if r["tag_name"] == "edge-main"]
    chosen += [r for r in releases if r["tag_name"].startswith("edge-v")][:1]
    return chosen


def sync_release(release, commit, work):
    tag = release["tag_name"]
    assets = sorted(release["assets"], key=lambda a: a["name"].endswith(CHECKSUM))
    if not any(a["name"].endswith(CHECKSUM) for a in assets):
        sys.exit(f"{tag}: the GitHub release has no checksum file")
    folder = work / tag
    folder.mkdir()
    for asset in assets:
        curl("-L", "-o", str(folder / asset["name"]), asset["browser_download_url"])
    for checksum in folder.glob(f"*{CHECKSUM}"):
        run("sha256sum", "-c", checksum.name, cwd=folder, stdout=subprocess.DEVNULL)

    fields = [f"tag_name={tag}", f"name={release['name'] or tag}", f"body={release['body'] or tag}",
              f"prerelease={'true' if release['prerelease'] else 'false'}"]
    target = gitee("GET", f"releases/tags/{tag}")
    if not target:
        target = gitee("POST", "releases", *fields, f"target_commitish={commit(tag)}")
    else:
        gitee("PATCH", f"releases/{target['id']}", *fields)

    uploaded = gitee("GET", f"releases/{target['id']}/attach_files?per_page=100")
    have = {f["name"]: f for f in uploaded}

    def current(asset):
        old = have.get(asset["name"])
        if not old or old["size"] != asset["size"]:
            return False
        # Equal sizes are not enough for the program: compare its checksum file.
        if asset["name"].endswith(CHECKSUM):
            return curl("-L", old["browser_download_url"]) == (folder / asset["name"]).read_bytes()
        return True

    if len(have) == len(uploaded) == len(assets) and all(current(a) for a in assets):
        print(f"{tag}: up to date")
        return
    for old in uploaded:
        gitee("DELETE", f"releases/{target['id']}/attach_files/{old['id']}")
    for asset in assets:
        gitee("POST", f"releases/{target['id']}/attach_files", file=folder / asset["name"])
        print(f"{tag}: uploaded {asset['name']}")


def main():
    if not os.environ.get("GITEE_TOKEN"):
        sys.exit("GITEE_TOKEN is not set")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        commit = push_git(work)
        print("git: main and tags are on Gitee")
        for release in wanted_releases():
            sync_release(release, commit, work)


if __name__ == "__main__":
    main()
