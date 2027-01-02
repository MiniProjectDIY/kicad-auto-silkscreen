"""Build the PCM package and publish it as a GitHub release.

    python tools/release.py               # check and build only; nothing changes on GitHub
    python tools/release.py --publish     # the same, then create release v<version>
    python tools/release.py --publish --notes "what changed"

The version is `__version__` in src/auto_silkscreen/__init__.py: raise it, commit and
push, then run this. The release gets the PCM zip attached, and GitHub creates
the tag on the pushed commit.

Needs only the standard library, git and the GitHub CLI (`gh auth login`).
The tests run first if this Python has pytest.
"""

from __future__ import annotations

import argparse
import importlib.util
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_pcm import ROOT, __version__, build  # noqa: E402

TAG = f"v{__version__}"

NOTES = """\
## Installation

Download `{asset}` below (not the source code). In the KiCad main window, open the Plugin and Content Manager,
choose "Install from File…" and select it, then restart the PCB editor.

Requires KiCad 10 with Preferences → Preferences… → Plugins → Enable KiCad API turned on. The button is at the right end
of the top toolbar in the PCB editor ([can't find it?]({url}/blob/{tag}/README.md#i-cant-find-the-button)).

[Chinese documentation]({url}/blob/{tag}/README.zh-CN.md)

## Changes

{changes}
"""


def call(*cmd: str, stdin: Optional[str] = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, cwd=ROOT, input=stdin, capture_output=True,
                              text=True, encoding="utf-8", errors="replace")
    except FileNotFoundError:
        sys.exit(f"{cmd[0]} is not installed or not on PATH")


def git(*args: str) -> str:
    r = call("git", *args)
    if r.returncode:
        sys.exit(f"git {' '.join(args)} failed:\n{r.stderr.strip()}")
    return r.stdout.strip()


def blockers() -> List[str]:
    """Reasons not to publish what is in the working folder right now."""
    out = []
    if git("status", "--porcelain"):
        out.append("there are uncommitted changes; the package would not match the tagged source")
    git("fetch", "--quiet", "--tags", "origin")
    if not git("branch", "--remotes", "--contains", "HEAD"):
        out.append("the current commit is not on GitHub yet; run git push")
    if git("ls-remote", "--tags", "origin", f"refs/tags/{TAG}"):
        out.append(f"{TAG} is already released; raise __version__ in src/auto_silkscreen/__init__.py")
    if call("gh", "auth", "status").returncode:
        out.append("not signed in to GitHub; run gh auth login")
    return out


def run_tests() -> bool:
    if importlib.util.find_spec("pytest") is None:
        print("tests: NOT RUN, this Python has no pytest")
        return True
    print("tests:", flush=True)
    # in a venv of KiCad's Python on Windows, a child has no stdout unless a handle is set, and pytest exits at once
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "tests"], cwd=ROOT,
                          stdin=subprocess.DEVNULL).returncode == 0


def changes() -> str:
    """Commit subjects since the previous release."""
    last = call("git", "describe", "--tags", "--abbrev=0", "--match", "v*")
    since = [f"{last.stdout.strip()}..HEAD"] if last.returncode == 0 else []
    return git("log", "--no-merges", "--pretty=- %s", *since)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Build the PCM package and publish it as a GitHub release")
    ap.add_argument("--publish", action="store_true", help="create the release (default: check and build only)")
    ap.add_argument("--notes", help="what changed (default: commit subjects since the last release)")
    args = ap.parse_args(argv)

    problems = blockers()
    if problems and args.publish:
        sys.exit("not published:\n" + "\n".join(f"  - {p}" for p in problems))
    if not run_tests():
        sys.exit("not published: tests failed" if args.publish else "tests failed")
    package = build()
    print(f"built {package} ({package.stat().st_size / 1024:.0f} KB)")

    if not args.publish:
        for p in problems:
            print(f"before publishing: {p}")
        print(f"nothing published; add --publish to create release {TAG}")
        return 0

    url = call("gh", "repo", "view", "--json", "url", "--jq", ".url").stdout.strip()
    notes = NOTES.format(asset=package.name, url=url, tag=TAG, changes=args.notes or changes())
    r = call("gh", "release", "create", TAG, str(package), "--target", git("rev-parse", "HEAD"),
             "--title", f"Auto Silkscreen {__version__}", "--notes-file", "-", stdin=notes)
    if r.returncode:
        sys.exit(f"gh release create failed:\n{r.stderr.strip()}")
    print(f"published {r.stdout.strip()}")
    print("next, for KiCad's official repository: python tools/pcm_submit.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
