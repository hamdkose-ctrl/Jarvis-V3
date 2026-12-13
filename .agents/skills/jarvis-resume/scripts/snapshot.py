"""Read-only worktree and GitHub snapshot. No token, log or user content in output."""
import json
import re
import subprocess
import sys

REPO = "hamdkose-ctrl/Jarvis-V3"
QUERY = """{repository(owner:"hamdkose-ctrl",name:"Jarvis-V3"){
 databaseId isPrivate ref(qualifiedName:"refs/heads/main"){target{oid}}
 pullRequests(first:50,states:OPEN){pageInfo{hasNextPage}
 nodes{number headRefName headRefOid mergeable isDraft}}}}"""


def read(*args):
    return subprocess.run(args, check=True, timeout=25, capture_output=True,
                          encoding="utf-8").stdout.strip()


def main():
    origin = read("git", "remote", "get-url", "origin").removesuffix(".git")
    if origin not in ("https://github.com/" + REPO, "git@github.com:" + REPO):
        sys.exit("Unexpected origin. Verify repository ownership.")
    repo = json.loads(read("gh", "api", "graphql", "-f", "query=" + QUERY))["data"]["repository"]
    if repo["databaseId"] != 1490690572 or repo["isPrivate"] is not True:
        sys.exit("Repository identity mismatch.")
    sha = repo["ref"]["target"]["oid"]
    head = read("git", "rev-parse", "HEAD")
    branch = read("git", "branch", "--show-current")
    dirty = read("git", "--no-optional-locks", "status", "--porcelain")
    print("main", sha, "HEAD", head, branch or "detached", "dirty" if dirty else "clean")
    pulls = repo["pullRequests"]
    blocked = bool(dirty or not branch or pulls["pageInfo"]["hasNextPage"])
    for pr in pulls["nodes"]:
        print("#" + str(pr["number"]), pr["headRefName"], pr["headRefOid"],
              pr["mergeable"], "draft" if pr["isDraft"] else "ready for review")
        if pr["headRefName"] == branch and pr["headRefOid"] != head:
            print("Local and PR heads differ.")
            blocked = True
    for doc in ("AGENTS.md", "ARCHITECTURE.md", "ROADMAP.md", "PROGRESS.md"):
        ref = sha + ":" + doc
        print(doc, read("git", "rev-parse", "--verify", ref))
    progress = read("git", "show", sha + ":PROGRESS.md").splitlines()
    road = read("git", "show", sha + ":ROADMAP.md").splitlines()
    end = next(i for i, line in enumerate(progress) if line.startswith("## 2"))
    active = next(line.split("|")[2].strip()[:2] for line in progress[:end]
                  if line.startswith("| Aktif aşama |"))
    table = [i for i, line in enumerate(road, 1) if re.match(r"^\| \d\d \|", line)]
    start = next(i for i, line in enumerate(road) if line.startswith("### " + active + " "))
    stop = next((i for i in range(start + 1, len(road)) if road[i].startswith("##")), len(road))
    print(f"PROGRESS 1-{end}, ROADMAP {table[0]}-{table[-1]}, {active} {start+1}-{stop}")
    if blocked:
        sys.exit("Check status, PR completeness and ownership before editing.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, LookupError, TypeError, StopIteration, subprocess.SubprocessError):
        sys.exit("Snapshot incomplete. Check git objects, gh access and document headings.")
