#!/usr/bin/env python3
"""Verify, against the live Alpine indexes, that every supported PHP major
actually ships at or above the security floor in config/php-min-versions.env.

This replaces the hand-maintained version/CVE/branch tables that used to live
in README.md: those go stale silently, this fails loudly.

Usage:
  python3 tools/check_alpine_php.py [--alpine 3.24] [--arch x86_64,aarch64]
                                    [--mirror URL] [--allow-missing 82]
Exit code 0 = every supported major is installable and at/above the floor.
"""

from __future__ import annotations

import argparse
import io
import re
import sys
import tarfile
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAILURES: list[str] = []


def parse_env(text: str) -> dict[str, str]:
    return dict(re.findall(r"^([A-Z0-9_]+)=(\S+)", text, re.M))


def parse_apkindex(raw: str) -> dict[str, str]:
    """Return {package: version} from an APKINDEX blob."""
    packages: dict[str, str] = {}
    name = version = None
    for line in raw.splitlines():
        if line.startswith("P:"):
            name = line[2:]
        elif line.startswith("V:"):
            version = line[2:]
        elif line == "":
            if name and version:
                packages[name] = version
            name = version = None
    if name and version:
        packages[name] = version
    return packages


def fetch_index(mirror: str, branch: str, arch: str) -> dict[str, str]:
    """Merge the main and community indexes; PHP lives in community, some
    runtime packages (icu-data-*) only exist in main."""
    merged: dict[str, str] = {}
    for repo in ("main", "community"):
        url = f"{mirror.rstrip('/')}/v{branch}/{repo}/{arch}/APKINDEX.tar.gz"
        with urllib.request.urlopen(url, timeout=60) as response:
            payload = response.read()
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as tar:
            member = tar.extractfile("APKINDEX")
            if member is None:
                raise RuntimeError(f"{url}: APKINDEX member missing")
            merged.update(parse_apkindex(member.read().decode("utf-8", "replace")))
    return merged


def version_tuple(version: str) -> tuple[int, ...]:
    core = version.split("-")[0]
    parts = []
    for chunk in core.split("."):
        digits = re.match(r"\d+", chunk)
        parts.append(int(digits.group()) if digits else 0)
    return tuple(parts)


def at_or_above(installed: str, floor: str) -> bool:
    return version_tuple(installed) >= version_tuple(floor)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--alpine", help="Alpine branch (default: Dockerfile ARG)")
    parser.add_argument("--arch", default="x86_64,aarch64")
    parser.add_argument("--mirror", help="APK mirror (default: Dockerfile ARG)")
    parser.add_argument("--allow-missing", default="",
                        help="comma-separated PHP majors that may be absent")
    args = parser.parse_args()

    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    arg_defaults = dict(re.findall(r"^ARG ([A-Z_]+)=(\S+)", dockerfile, re.M))
    alpine = args.alpine or arg_defaults["ALPINE_VERSION"]
    mirror = args.mirror or arg_defaults["APK_MIRROR"]
    floors = parse_env((ROOT / "config/php-min-versions.env").read_text(encoding="utf-8"))
    majors = sorted(k.removeprefix("PHP_MIN_") for k in floors if k.startswith("PHP_MIN_"))
    if not majors:
        print("FAIL config/php-min-versions.env declares no PHP_MIN_* floor",
              file=sys.stderr)
        return 2
    allow_missing = {m for m in args.allow_missing.split(",") if m}

    # Package names the Dockerfile installs, with ${PHP_MAJOR} left in place.
    template_pkgs = re.findall(r"^\s+(php\$\{PHP_MAJOR\}-[a-z0-9_-]+)\s*\\?$",
                               dockerfile, re.M)
    template_pkgs += [f"php${{PHP_MAJOR}}-{suffix}" for suffix in re.findall(
        r'apk add "php\$\{PHP_MAJOR\}-([a-z0-9_-]+)"', dockerfile)]
    static_pkgs = re.findall(r"^\s+(bash|curl|git|supervisor|redis)\s*\\?$",
                             dockerfile, re.M)
    icu_pkgs = ["icu-data-full", "icu-data-en"]

    for arch in args.arch.split(","):
        try:
            index = fetch_index(mirror, alpine, arch)
        except (urllib.error.URLError, RuntimeError, tarfile.TarError) as exc:
            print(f"FAIL cannot read {mirror} v{alpine} {arch}: {exc}", file=sys.stderr)
            return 2

        for major in majors:
            prefix = f"php{major}"
            floor = floors[f"PHP_MIN_{major}"]
            required = [p.replace("${PHP_MAJOR}", major) for p in template_pkgs]
            required += static_pkgs + icu_pkgs
            if major == "85":
                # OPcache is bundled from 8.5; the standalone package must not exist
                if f"{prefix}-opcache" in index:
                    FAILURES.append(
                        f"{arch} php{major}: {prefix}-opcache exists, "
                        "Dockerfile assumes it is bundled")
                required = [p for p in required if p != f"{prefix}-opcache"]

            missing = [p for p in required if p not in index]
            if missing:
                if major in allow_missing:
                    print(f"note {arch} php{major}: unavailable (allowed): "
                          f"{len(missing)} packages")
                    continue
                FAILURES.append(f"{arch} php{major}: not in v{alpine}/community: "
                                f"{sorted(missing)}")
                continue

            installed = index[prefix]
            if not at_or_above(installed, floor):
                FAILURES.append(
                    f"{arch} php{major}: {installed} < floor {floor}")
                continue
            # pecl-* extensions carry their own upstream version, not PHP's
            siblings = {p: index[p] for p in required
                        if p.startswith(prefix) and "-pecl-" not in p}
            drifted = {p: v for p, v in siblings.items() if v != installed}
            if drifted:
                FAILURES.append(
                    f"{arch} php{major}: subpackages disagree with {prefix} "
                    f"{installed}: {drifted}")
            print(f"ok   {arch} php{major}: {installed} >= {floor} "
                  f"({len(required)} packages present)")

    for failure in FAILURES:
        print(f"FAIL {failure}", file=sys.stderr)
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
