#!/usr/bin/env python3
"""Mutation self-test for tools/check_consistency.py.

An invariant checker that can be edited by whoever edits the repo is only as
strong as its last edit: the ablation showed a replicate making its own probe
pass by extending the checker. This tool breaks one invariant at a time in a
throwaway copy of the tree and asserts the checker notices. A mutation that
goes undetected means the checker has a hole, not that the mutation is fine.

Usage: python3 tools/check_checker.py
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CHECKER = "tools/check_consistency.py"


def sub_once(text: str, pattern: str, replacement: str) -> str:
    """Replace the first regex match, or raise so a stale mutation is loud."""
    # A lambda replacement keeps backslashes literal; re.subn would treat a
    # trailing backslash in a shell line continuation as a bad escape.
    new, count = re.subn(pattern, lambda _m: replacement, text, count=1, flags=re.M)
    if count != 1:
        raise AssertionError(f"mutation pattern did not match exactly once: {pattern}")
    return new


# (label, file, pattern, replacement). Each must make the checker fail.
MUTATIONS: list[tuple[str, str, str, str]] = [
    ("PHP_MAJOR option set drifts in Dockerfile",
     "Dockerfile", r"^\s*83\|84\|85\) ;; \\$", "        83|84) ;; \\"),
    ("PHP_MAJOR default drifts in build.sh",
     "build.sh", r"^PHP_MAJOR=\$\{PHP_MAJOR:-84\}$", "PHP_MAJOR=${PHP_MAJOR:-83}"),
    ("ICU_DATA option set drifts in build.sh",
     "build.sh", r"^\s*en\) variant=", "  de) variant="),
    ("a hardening directive stops being asserted",
     "smoke-test.sh", r'!\s*ini_get\("log_errors"\)\s*\|\|', ""),
    ("the smoke test requires an extension the image never installs",
     "smoke-test.sh", r'"bcmath", ', '"bcmath", "imagick", '),
    ("a required extension is dropped from the Dockerfile",
     "Dockerfile", r"^\s*php\$\{PHP_MAJOR\}-sodium \\$", ""),
    ("compat symlink is no longer created",
     "Dockerfile", r'^\s*ln -sf "/usr/bin/php\$\{PHP_MAJOR\}" /usr/bin/php8; \\$', ""),
    ("supervisord minfds exceeds the compose nofile limit",
     "config/supervisord.conf", r"^minfds=\d+", "minfds=999999"),
    ("compose nofile limit is lowered below minfds",
     "docker-compose.example.yml", r"nofile:\s*\d+", "nofile: 1024"),
    ("a published port is not declared by EXPOSE",
     "docker-compose.example.yml", r'^\s*- "80:80"$', '      - "8080:8080"'),
    ("an action is unpinned from its commit SHA",
     ".github/workflows/build.yml",
     r"uses: actions/checkout@[0-9a-f]{40}",
     "uses: actions/checkout@v7"),
    ("the apk cache bust is dropped from CI build-args",
     ".github/workflows/build.yml",
     r"^\s*APK_CACHE_BUST=\$\{\{ github\.run_id \}\}-\$\{\{ github\.run_attempt \}\}$",
     ""),
    ("latest is no longer gated to the default variant",
     ".github/workflows/build.yml",
     r" && steps\.vars\.outputs\.variant == 'php84'",
     ""),
    ("push-by-digest is replaced by a plain push",
     ".github/workflows/build.yml", r"push-by-digest=true,", ""),
    ("QEMU emulation is reintroduced",
     ".github/workflows/build.yml", r"^\s*- uses: docker/setup-buildx-action",
     "      - uses: docker/setup-qemu-action@v3\n      - uses: docker/setup-buildx-action"),
    ("a base image is no longer major-locked",
     "Dockerfile", r"^FROM caddy:2-alpine AS caddy$", "FROM caddy:2.10-alpine AS caddy"),
    ("build.sh tags before testing",
     "build.sh", r'^\s*bash "\$\{script_dir\}/smoke-test\.sh" "\$\{built_image\}" "\$\{platform\}"$',
     "  :"),
    ("the smoke test stops reproducing the read-only compose mount",
     "smoke-test.sh", r'^\s*-v "\$\{workdir\}/Caddyfile:/run/caddy/Caddyfile:ro" \\$', ""),
    ("an env var build.sh reads is undocumented in --help",
     "build.sh", r"^\s*ICU_DATA\s+\$\{ICU_DATA\}$", ""),
]


def run_checker(tree: Path) -> tuple[int, str]:
    result = subprocess.run([sys.executable, CHECKER], cwd=tree,
                            capture_output=True, text=True, timeout=180)
    return result.returncode, (result.stdout + result.stderr).strip()


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp) / "tree"
        shutil.copytree(REPO, tree, ignore=shutil.ignore_patterns(".git", ".agents", "__pycache__"))

        code, out = run_checker(tree)
        if code != 0:
            print("FAIL the unmutated tree does not pass the checker:", file=sys.stderr)
            print(out, file=sys.stderr)
            return 2
        print(f"ok   unmutated tree passes ({out.splitlines()[-1] if out else ''})")

        undetected = []
        for label, rel, pattern, replacement in MUTATIONS:
            target = tree / rel
            original = target.read_text(encoding="utf-8")
            try:
                target.write_text(sub_once(original, pattern, replacement), encoding="utf-8")
            except AssertionError as exc:
                print(f"FAIL {label}: {exc}", file=sys.stderr)
                undetected.append(label)
                target.write_text(original, encoding="utf-8")
                continue
            code, out = run_checker(tree)
            target.write_text(original, encoding="utf-8")
            if code == 0:
                print(f"FAIL {label}: checker still passes", file=sys.stderr)
                undetected.append(label)
            else:
                first = next((ln for ln in out.splitlines() if ln.startswith("FAIL")), "")
                print(f"ok   detected: {label}" + (f"  [{first[:90]}]" if first else ""))

        code, out = run_checker(tree)
        if code != 0:
            print("FAIL tree was not restored to a passing state", file=sys.stderr)
            return 2

    if undetected:
        print(f"\n{len(undetected)} mutation(s) went undetected", file=sys.stderr)
        return 1
    print(f"\nall {len(MUTATIONS)} mutations detected")
    return 0


if __name__ == "__main__":
    sys.exit(main())
