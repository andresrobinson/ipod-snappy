"""Check the index (default) or each commit in a Git revision range."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

MANIFEST = "firmware/releases.sha256"
MODELS = {"classic", "mini", "video"}


def git(*args, data=None):
    return subprocess.check_output(["git", *args], input=data)


def changes(commit):
    # Read both blob IDs so neither working files nor later commits can help.
    if commit:
        # Combined diffs show merge resolutions that differ from every parent.
        args = ("diff-tree", "--root", "-r", "-c", "--no-commit-id", commit)
    else:
        args = ("diff", "--cached")
    fields = iter(git(*args, "--raw", "--no-abbrev", "--no-renames", "-z", "--").split(b"\0"))
    result = {}
    for header in fields:
        if header:
            path = os.fsdecode(next(fields))
            # One mode and object ID per parent, then the result, then status.
            parts = header.split()
            old = parts[len(parts) // 2]
            new = parts[-2]
            result[path] = (old, new)
    return result


def blob(oid):
    if not oid.strip(b"0"):
        return ""
    return git("cat-file", "blob", oid).decode(errors="replace")


def release_errors(pair, updated, diff):
    def entries(oid):
        return {path: digest for digest, path in
                (line.split() for line in blob(oid).splitlines() if line.strip())}

    try:
        before, after = map(entries, pair)
    except ValueError:
        yield f"check the SHA-256 and output path in {MANIFEST}"
        return
    changed = {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
    if not changed:
        yield f"avoid formatting-only changes to {MANIFEST}"
    for path in sorted(changed):
        model = path.split("/")[1] if path.startswith("build/") else "unknown"
        pages = {"README.md", f"docs/{model}.md"}
        digest = after.get(path, before.get(path))

        def documented(oid):
            for line in blob(oid).splitlines():
                cells = [cell.strip(" `") for cell in line.split("|")]
                if (line.lstrip().startswith("|") and path in cells and digest in cells
                        and re.search(r"\b[0-9]+[.][0-9]+[.][0-9]+\b", line)):
                    return True
            return False

        for page in pages & updated:
            old, new = diff[page]
            if path in after and documented(new) and not documented(old):
                break
            if path not in after and documented(old) and not documented(new):
                break
        else:
            yield f"update the version/SHA table in README.md or docs/{model}.md for {path}"


def check(diff, message):
    updated = {p for p, (old, new) in diff.items() if old != new and new.strip(b"0")}
    if MANIFEST in diff:
        yield from release_errors(diff[MANIFEST], updated, diff)

    # Git distinguishes trailers from examples in the subject or body.
    clean = git("stripspace", "--strip-comments", data=message)
    trailers = git("interpret-trailers", "--parse", data=clean)
    reasons = re.findall(rb"(?im)^Docs-Not-Needed:([^\n]*)", trailers)
    if reasons:
        if len(reasons) != 1 or not reasons[0].strip():
            yield "Docs-Not-Needed requires one nonempty reason"
        else:
            print("Docs-Not-Needed used: review that this is a pure refactor", file=sys.stderr)
            return

    required = set()
    for path in diff:
        root, _, tail = path.partition("/")
        model, nested, _ = tail.partition("/")
        if root == "sync" or (root == "tests" and model == "sync"):
            required.update(("docs/sync.md", "CHANGELOG.md"))
        elif nested and (root == "firmware" or
                         (root in {"tools", "tests"} and model in MODELS)):
            required.update((f"docs/{model}.md", "CHANGELOG.md"))
        elif root == "tools":
            required.add("docs/tools.md")
    for page in sorted(required - updated):
        yield f"update {page} in the same commit"
    if any(p.startswith("scripts/") for p in diff) and "CONTRIBUTING.md" not in updated:
        if not any(p.startswith("docs/") and p.endswith(".md") for p in updated):
            yield "update CONTRIBUTING.md or the relevant page under docs/"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--pre-commit", action="store_true", help="preview before Git has a message")
    mode.add_argument("--commit-msg", type=Path)
    mode.add_argument("--range", metavar="BASE..HEAD", help="use HEAD for all history")
    args = parser.parse_args()
    message = args.commit_msg.read_bytes() if args.commit_msg else b""
    os.chdir(git("rev-parse", "--show-toplevel").rstrip(b"\n"))
    commits = [None]
    if args.range:
        commits = git("rev-list", "--reverse", "--end-of-options",
                      args.range, "--").decode().splitlines()
    failed = False
    for commit in commits:
        if commit:
            message = git("show", "-s", "--format=%B", commit)
        for error in check(changes(commit), message):
            print(f"{commit[:12] if commit else 'staged'}: {error}", file=sys.stderr)
            failed = True
    if failed and args.pre_commit:
        print("commit-msg will enforce these checks. For pure refactors only, add a "
              "Docs-Not-Needed: <reason> trailer.", file=sys.stderr)
        return 0
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
