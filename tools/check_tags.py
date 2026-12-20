#!/usr/bin/env python3
"""Behavioural check on the image tags build.sh computes.

The variant tag is assembled in shell, so a static lint can only confirm the
pieces are present, not that they combine correctly. This runs build.sh with a
stubbed docker and smoke-test and asserts the tags it would actually publish.

Usage: python3 tools/check_tags.py
"""

from __future__ import annotations

import itertools
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PHP_MAJORS = ("83", "84", "85")
ICU_VALUES = ("full", "en")

STUB_DOCKER = """#!/bin/sh
prev=
for a in "$@"; do
  if [ "$prev" = "--iidfile" ]; then printf 'sha256:stub' > "$a"; fi
  prev=$a
done
exit 0
"""
STUB_SMOKE = "#!/usr/bin/env bash\nexit 0\n"


def run_build_sh(sandbox: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(sandbox / "build.sh")], cwd=sandbox,
                          env=env, capture_output=True, text=True, timeout=120)


def tags_for(sandbox: Path, **overrides: str) -> tuple[str, str] | None:
    env = {
        "PATH": f"{sandbox / 'bin'}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(sandbox),
        "IMAGE": "probe",
    }
    env.update(overrides)
    result = run_build_sh(sandbox, env)
    match = re.search(r"^==> done: (\S+) / (\S+)$", result.stdout, re.M)
    if not match:
        return None
    return match.group(1).split(":", 1)[-1], match.group(2).split(":", 1)[-1]


def main() -> int:
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        sandbox = Path(tmp)
        shutil.copy(REPO / "build.sh", sandbox / "build.sh")
        (sandbox / "smoke-test.sh").write_text(STUB_SMOKE, encoding="utf-8")
        (sandbox / "smoke-test.sh").chmod(0o755)
        bindir = sandbox / "bin"
        bindir.mkdir()
        stub = bindir / "docker"
        stub.write_text(STUB_DOCKER, encoding="utf-8")
        stub.chmod(0o755)

        variants: dict[str, tuple[str, str]] = {}
        for major, icu in itertools.product(PHP_MAJORS, ICU_VALUES):
            got = tags_for(sandbox, PHP_MAJOR=major, ICU_DATA=icu)
            expected = f"php{major}" + ("" if icu == "full" else f"-{icu}")
            if got is None:
                failures.append(f"php{major}/{icu}: build.sh produced no tags")
                continue
            tag, variant = got
            variants[expected] = got
            if variant != expected:
                failures.append(f"php{major}/{icu}: variant {variant!r}, expected {expected!r}")
            if not tag.startswith(expected + "-"):
                failures.append(f"php{major}/{icu}: date tag {tag!r} does not start with {expected}-")

        default = tags_for(sandbox)
        if default is None or default[1] != "php84":
            failures.append(f"defaults must yield variant php84, got {default}")

        duplicates = {v for v in variants.values() if
                      sum(1 for other in variants.values() if other[1] == v[1]) > 1}
        if duplicates:
            failures.append(f"variants collide: {sorted(duplicates)}")

        for bad in ({"PHP_MAJOR": "82"}, {"ICU_DATA": "de"}):
            env = {"PATH": f"{bindir}:/usr/bin:/bin:/usr/sbin:/sbin",
                   "HOME": str(sandbox), "IMAGE": "probe", **bad}
            result = run_build_sh(sandbox, env)
            if result.returncode == 0:
                failures.append(f"{bad} was accepted")
            elif "docker" in result.stdout.split("==>")[0]:
                failures.append(f"{bad} reached docker before being rejected")

        help_env = {"PATH": f"{bindir}:/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(sandbox)}
        help_proc = subprocess.run(["bash", str(sandbox / "build.sh"), "--help"],
                                   cwd=sandbox, env=help_env,
                                   capture_output=True, text=True, timeout=60)
        if help_proc.returncode != 0:
            failures.append("--help exited non-zero")

    for failure in failures:
        print(f"FAIL {failure}", file=sys.stderr)
    if failures:
        return 1
    print(f"ok   {len(PHP_MAJORS) * len(ICU_VALUES)} variant tags are distinct, "
          f"default is php84, invalid input is rejected before docker")
    return 0


if __name__ == "__main__":
    sys.exit(main())
