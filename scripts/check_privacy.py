#!/usr/bin/env python3
"""Fail if personal data is about to be committed.

Usage: check_privacy.py            # scan all tracked files (CI)
       check_privacy.py --message F  # check a commit message (commit-msg hook)
       check_privacy.py --staged   # scan staged files (pre-commit hook)
"""
import hashlib
import re
import subprocess
import sys
from pathlib import PurePosixPath

# Steam lists and local-only notes. Matched by basename anywhere in the tree.
FORBIDDEN_NAMES = {
    "raw_licenses.txt",
    "my_steam_games.txt",
    "ROADMAP.md",
    "AGENTS.md",
    "CODEBASE_REPORT.md",
    ".env",
}
FORBIDDEN_GLOBS = ("*.dump", "*licenses*dump*", "*steam*games*.txt")

# Real home directories. Generic placeholders used by tests/docs stay allowed.
ALLOWED_HOMES = {"deck", "user", "runner", "username", "you", "example", "test", "<user>"}
HOME_RE = re.compile(r"(?:/home/|/Users/|C:\\\\?Users\\\\?)([A-Za-z0-9_.-]+)")
# Steam account data (userdata/<steamid>) and license-dump signatures.
CONTENT_RES = [
    (re.compile(r"userdata[/\\][0-9]{5,}"), "Steam userdata/<account id> path"),
    (re.compile(r"Payment Method|Purchase Date|Acquisition Method"), "Steam license dump text"),
]

# Words and email addresses to look for, as SHA-256 of their lowercase form.
IDENTITY_HASHES = set()
WORD_RE = re.compile(r"[A-Za-z]+")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+")


def identity_hits(text):
    for tok in set(WORD_RE.findall(text)) | set(EMAIL_RE.findall(text)):
        if hashlib.sha256(tok.lower().encode()).hexdigest() in IDENTITY_HASHES:
            yield tok


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True).stdout


def main():
    if "--message" in sys.argv:
        msg = open(sys.argv[sys.argv.index("--message") + 1], encoding="utf-8", errors="replace").read()
        if any(identity_hits(msg)):
            print("Privacy check failed: commit message contains a private name or email.", file=sys.stderr)
            return 1
        return 0
    staged = "--staged" in sys.argv
    if staged:
        files = git("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z")
    else:
        files = git("ls-files", "-z")
    problems = []
    for name in filter(None, files.decode().split("\0")):
        p = PurePosixPath(name)
        if p.name in FORBIDDEN_NAMES or any(p.match(g) for g in FORBIDDEN_GLOBS):
            problems.append(f"{name}: forbidden personal/local file")
            continue
        try:
            data = git("show", f":{name}") if staged else open(name, "rb").read()
        except (OSError, subprocess.CalledProcessError):
            continue
        if b"\0" in data[:8192]:
            continue
        text = data.decode("utf-8", "replace")
        for n, line in enumerate(text.splitlines(), 1):
            if p.name == "check_privacy.py" and not any(identity_hits(line)):
                continue
            for m in HOME_RE.finditer(line):
                if m.group(1).lower() not in ALLOWED_HOMES:
                    problems.append(f"{name}:{n}: real home path {m.group(0)!r}")
            if any(identity_hits(line)):
                problems.append(f"{name}:{n}: private name or email")
            for rx, why in CONTENT_RES:
                if rx.search(line):
                    problems.append(f"{name}:{n}: {why}")
    if problems:
        print("Privacy check failed (see PRIVACY.md):", file=sys.stderr)
        print("\n".join("  " + x for x in problems), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
