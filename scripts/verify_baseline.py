"""Read-only reproduction of the Java source baseline check. No checkout or network I/O."""

import argparse
import json
import subprocess
from itertools import pairwise
from pathlib import Path

TAG_SHA = "470595cfdb2d6fcd0559f2a9c8a040e3cfb59c30"
REVIEWED_MAIN = "8ffb5d42024a12c5fa4ff261e3ecc6b4b8957b15"


def verify(java: Path):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(java), *args], text=True).strip()

    tags = {
        tag: git("rev-parse", "--verify", tag + "^{commit}")
        for tag in (f"tfv2/D{day:02d}" for day in range(1, 21))
    }
    commits = list(tags.values())
    for previous, current in pairwise(commits):
        git("merge-base", "--is-ancestor", previous, current)
    if commits[-1] != TAG_SHA or len(set(commits)) != 20:
        raise ValueError("D20 does not match, or days are duplicated")
    head = git("rev-parse", "HEAD")
    if head != TAG_SHA or git("status", "--porcelain", "--", "src"):
        raise ValueError("Use a dedicated, unmodified checkout at tfv2/D20")
    main = git("rev-parse", "origin/main")
    tree = git("rev-parse", TAG_SHA + ":src")
    if git("rev-parse", REVIEWED_MAIN + ":src") != tree:
        raise ValueError("Reviewed main has unexpected sources")
    return {
        "repository": "https://github.com/hyl0206/ticketflow",
        "day_tags_in_ancestry_order": tags,
        "checkout": head,
        "main_when_designed": REVIEWED_MAIN,
        "origin_main_local_ref": main,
        "src_tree_d20": tree,
        "src_tree_main": git("rev-parse", main + ":src"),
        "main_changes_from_d20": git("diff", "--name-only", TAG_SHA, main).splitlines(),
        "java_sources": {
            name: sum(
                path.endswith(".java")
                for path in git(
                    "ls-tree", "-r", "--name-only", TAG_SHA, "src/" + name + "/java"
                ).splitlines()
            )
            for name in ("main", "test")
        },
        "clean_checkout": not bool(git("status", "--porcelain")),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("java", type=Path)
    args = parser.parse_args()
    result = verify(args.java)
    print(json.dumps(result, indent=2))
    if result["src_tree_d20"] != result["src_tree_main"]:
        raise SystemExit("origin/main changed since D20. Review its API before upgrading.")


if __name__ == "__main__":
    main()
