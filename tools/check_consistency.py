#!/usr/bin/env python3
"""Cross-file invariant checks for php-ujj.

Every rule here used to be prose in README.md. If a fact can be derived from
the repo, it belongs here instead: this script fails CI when the Dockerfile,
build.sh, smoke-test.sh, the CI workflow and the config files drift apart.

Usage: python3 tools/check_consistency.py
Exit code 0 = all invariants hold.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAILURES: list[str] = []
CHECKS = 0


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    if not ok:
        FAILURES.append(f"{name}: {detail}" if detail else name)


def equal_sets(name: str, sources: dict[str, set[str]]) -> None:
    """Every source must declare exactly the same option set."""
    check(name, len({frozenset(v) for v in sources.values()}) == 1,
          "; ".join(f"{k}={sorted(v)}" for k, v in sources.items()))


def case_arms(text: str, subject: str) -> set[str]:
    """Extract the literal alternatives of `case "$subject" in a|b) ...`."""
    return set().union(*case_sites(text, subject)) if case_sites(text, subject) else set()


def case_sites(text: str, subject: str) -> list[set[str]]:
    """Per-`case`-site alternatives, so a union cannot mask one site drifting."""
    pattern = re.compile(
        r'case\s+"\$\{?' + re.escape(subject) + r'\}?"\s+in(.*?)esac', re.S)
    sites: list[set[str]] = []
    for body in pattern.findall(text):
        arms: set[str] = set()
        for line in body.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or line.startswith("*)"):
                continue
            head = line.split(")")[0].strip()
            if re.fullmatch(r"[0-9A-Za-z_./*|-]+(\|[0-9A-Za-z_./*|-]+)*", head):
                arms.update(a for a in head.split("|") if not any(c in a for c in "*.[]"))
        sites.append(arms)
    return sites


def validation_arms(text: str, subject: str) -> set[str]:
    """Alternatives of the `case` sites that reject unknown values.

    A file may switch on the same subject for other reasons (the Dockerfile
    picks the opcache package from PHP_MAJOR without rejecting anything), so
    only sites whose default arm exits non-zero are the option whitelist.
    """
    pattern = re.compile(
        r'case\s+"\$\{?' + re.escape(subject) + r'\}?"\s+in(.*?)esac', re.S)
    arms: set[str] = set()
    for body in pattern.findall(text):
        if "exit 1" not in body:
            continue
        for line in body.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or line.startswith("*)"):
                continue
            head = line.split(")")[0].strip()
            if re.fullmatch(r"[0-9A-Za-z_./*|-]+(\|[0-9A-Za-z_./*|-]+)*", head):
                arms.update(a for a in head.split("|") if not any(c in a for c in "*.[]"))
    return arms


def main() -> int:
    dockerfile = read("Dockerfile")
    build_sh = read("build.sh")
    smoke = read("smoke-test.sh")
    workflow = read(".github/workflows/build.yml")
    compose = read("docker-compose.example.yml")
    fpm = read("config/php-fpm.conf")
    supervisor = read("config/supervisord.conf")
    hardening = read("config/php-hardening.ini")
    min_env = read("config/php-min-versions.env")

    # ---- 1. PHP_MAJOR option set is declared in five places -----------------
    wf_options = re.search(
        r"php_major:\s*\n(?:\s+.*\n)*?\s+options:\s*\[([^\]]*)\]", workflow)
    wf_php = set(re.findall(r'"(\d+)"', wf_options.group(1))) if wf_options else set()
    min_keys = set(re.findall(r"^PHP_MIN_(\d+)=", min_env, re.M))
    equal_sets("php_major option set", {
        "Dockerfile": validation_arms(dockerfile, "PHP_MAJOR"),
        "build.sh": validation_arms(build_sh, "PHP_MAJOR"),
        "smoke-test.sh": validation_arms(smoke, "PHP_MAJOR"),
        "workflow dispatch options": wf_php,
        "workflow input validation": validation_arms(workflow, "PHP_MAJOR"),
        "config/php-min-versions.env": min_keys,
    })

    # ---- 2. ICU_DATA option set --------------------------------------------
    wf_icu = re.search(
        r"icu_data:\s*\n(?:\s+.*\n)*?\s+options:\s*\[([^\]]*)\]", workflow)
    equal_sets("icu_data option set", {
        "Dockerfile": validation_arms(dockerfile, "ICU_DATA"),
        "build.sh": validation_arms(build_sh, "ICU_DATA"),
        "smoke-test.sh": validation_arms(smoke, "ICU_DATA"),
        "workflow dispatch options": set(re.findall(r'"(\w+)"', wf_icu.group(1))) if wf_icu else set(),
        "workflow input validation": validation_arms(workflow, "ICU_DATA"),
    })

    # ---- 3. Target platforms ----------------------------------------------
    wf_platforms = set(re.findall(r"^\s+- platform:\s*(\S+)", workflow, re.M))
    equal_sets("target platform set", {
        "build.sh": case_arms(build_sh, "platform"),
        "workflow build matrix": wf_platforms,
    })
    check("workflow runners are native per architecture",
          "ubuntu-24.04-arm" in workflow and "setup-qemu-action" not in workflow,
          "arm64 must build on a native runner; QEMU breaks the Redis COW probe")

    # ---- 4. Defaults agree across Dockerfile / build.sh / CI ---------------
    arg_defaults = dict(re.findall(r"^ARG ([A-Z_]+)=(\S+)", dockerfile, re.M))
    env_defaults = dict(re.findall(r"^([A-Z_]+)=\$\{\1:-(\S+)\}", build_sh, re.M))
    for key in ("PHP_MAJOR", "ALPINE_VERSION", "APK_MIRROR", "ICU_DATA", "APK_CACHE_BUST"):
        check(f"default for {key} matches between Dockerfile and build.sh",
              arg_defaults.get(key) == env_defaults.get(key),
              f"Dockerfile={arg_defaults.get(key)!r} build.sh={env_defaults.get(key)!r}")
    for key, arg in (("PHP_MAJOR", "php_major"), ("ICU_DATA", "icu_data")):
        wf_default = re.search(
            r"inputs\.%s \|\| '([^']*)'" % arg, workflow)
        check(f"workflow default for {arg} matches Dockerfile ARG {key}",
              wf_default is not None and wf_default.group(1) == arg_defaults.get(key),
              f"workflow={wf_default.group(1) if wf_default else None!r} "
              f"Dockerfile={arg_defaults.get(key)!r}")
    wf_alpine = re.search(r"ALPINE_VERSION=(\S+)\s*;;", workflow)
    check("workflow ALPINE_VERSION matches Dockerfile ARG",
          wf_alpine is not None and wf_alpine.group(1) == arg_defaults.get("ALPINE_VERSION"),
          f"workflow={wf_alpine.group(1) if wf_alpine else None!r} "
          f"Dockerfile={arg_defaults.get('ALPINE_VERSION')!r}")

    # ---- 5. Min-version floor ----------------------------------------------
    for major in sorted(min_keys):
        value = re.search(rf"^PHP_MIN_{major}=(\S+)", min_env, re.M).group(1)
        check(f"PHP_MIN_{major} targets the {major[0]}.{major[1:]} series",
              value.startswith(f"{major[0]}.{major[1:]}."), f"got {value}")
    referenced = set(re.findall(r"PHP_MIN_(\d+)", dockerfile + smoke))
    check("every PHP_MIN_* referenced by Dockerfile/smoke-test.sh is defined",
          referenced <= min_keys, f"undefined: {sorted(referenced - min_keys)}")
    check("every defined PHP_MIN_* is referenced",
          min_keys <= referenced, f"unreferenced: {sorted(min_keys - referenced)}")
    check("Dockerfile fails the build below the floor",
          'version_compare(PHP_VERSION, getenv("MIN_PHP"), "<")' in dockerfile
          and "exit(1)" in dockerfile)
    check("smoke-test.sh re-asserts the same floor on the published image",
          'version_compare(PHP_VERSION, getenv("MIN_PHP"), "<")' in smoke)

    # ---- 6. Compatibility symlinks are created and verified ----------------
    created = set(re.findall(r'ln -sf?n?\s+"?[^"\s]+"?\s+(/[\w/.-]+)', dockerfile))
    check("Dockerfile creates the php8 compatibility symlinks",
          created == {"/etc/php8", "/usr/bin/php8", "/usr/sbin/php-fpm8", "/usr/bin/php"},
          f"found {sorted(created)}")
    check("smoke-test.sh verifies every compatibility symlink",
          all(f"command -v {Path(p).name}" in smoke or f"test -L {p}" in smoke
              for p in created),
          f"unverified: {sorted(p for p in created if not (f'command -v {Path(p).name}' in smoke or f'test -L {p}' in smoke))}")

    # ---- 7. Runtime paths agree across Dockerfile / configs / smoke test ---
    for path, owners in {
        "/tmp/php-cgi.sock": ("config/php-fpm.conf", "smoke-test.sh"),
        "/run/caddy/Caddyfile": ("config/supervisord.conf", "smoke-test.sh"),
        "/run/supervisor/supervisord.conf": ("config/supervisord.conf", "smoke-test.sh"),
        "/wwwlogs": ("config/php-fpm.conf", "Dockerfile"),
    }.items():
        for owner in owners:
            check(f"{owner} references {path}", path in read(owner) if owner != "Dockerfile"
                  else f"mkdir -p {path}" in dockerfile or path in dockerfile)
    check("FPM listens on the socket Caddy proxies to",
          re.search(r"^listen = /tmp/php-cgi\.sock", fpm, re.M) is not None
          and "php_fastcgi unix//tmp/php-cgi.sock" in smoke)
    check("FPM socket mode is pinned",
          re.search(r"^listen\.mode = 0660", fpm, re.M) is not None)
    check("supervisord includes exactly one external config file",
          re.search(r"^files = /run/supervisor/supervisord\.conf$", supervisor, re.M) is not None)

    # The smoke test must exercise the deployment shape the example ships. A
    # path that compose bind-mounts read-only cannot be written with `docker
    # cp`, so injecting it that way proves nothing about a real deployment:
    # an operator's own file would be mounted, not copied.
    ro_mounts = set()
    for line in compose.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line.startswith("- "):
            continue
        parts = line[2:].strip().split(":")
        if len(parts) >= 3 and "ro" in parts[2].split(","):
            ro_mounts.add(parts[1])
    cp_targets = set(re.findall(r'docker cp\s+"[^"]+"\s+"\$\{container\}:([^"]+)"', smoke))
    check("smoke-test.sh does not docker cp into a path compose mounts read-only",
          not (cp_targets & ro_mounts),
          f"read-only compose mounts {sorted(ro_mounts)} are also docker cp targets "
          f"{sorted(cp_targets & ro_mounts)}; mount them with -v instead")
    for path in sorted(ro_mounts):
        check(f"smoke-test.sh mounts the compose read-only path {path}",
              re.search(rf'-v\s+"[^"]*:{re.escape(path)}:ro"', smoke) is not None,
              "the smoke test must reproduce the read-only mount compose declares")

    # ---- 8. Every hardening directive is verified by the smoke test --------
    directives = set(re.findall(r"^\s*([a-z_.]+)\s*=", hardening, re.M))
    check("smoke-test.sh asserts every php-hardening.ini directive",
          directives <= set(re.findall(r'ini_get\("([^"]+)"\)', smoke)),
          f"unasserted: {sorted(directives - set(re.findall(r'ini_get\(\"([^\"]+)\"\)', smoke)))}")

    # ---- 9. Redis is loopback-only and unauthenticated-by-design -----------
    redis_cmd = re.search(r"^command=redis-server (.*)$", supervisor, re.M)
    check("redis command found in supervisord.conf", redis_cmd is not None)
    if redis_cmd:
        cmd = redis_cmd.group(1)
        check("redis binds loopback only",
              "--bind 127.0.0.1 -::1" in cmd and "0.0.0.0" not in cmd, cmd)
        check("redis protected-mode is on", "--protected-mode yes" in cmd, cmd)
        check("redis persistence is off by default",
              '--save ""' in cmd and "--appendonly no" in cmd, cmd)

    # ---- 10. supervisord resource floor matches the compose ulimits -------
    minfds = re.search(r"^minfds=(\d+)", supervisor, re.M)
    nofile = re.search(r"nofile:\s*(\d+)", compose)
    check("compose nofile ulimit covers supervisord minfds",
          minfds is not None and nofile is not None
          and int(nofile.group(1)) >= int(minfds.group(1)),
          f"minfds={minfds.group(1) if minfds else None} "
          f"nofile={nofile.group(1) if nofile else None}")

    # ---- 11. Published ports match the compose example ---------------------
    exposed = set(re.findall(r"^EXPOSE (.+)$", dockerfile, re.M)[0].split())
    published = {p.split(":")[1] for p in re.findall(r'^\s+- "(\d+:\d+)"', compose, re.M)}
    check("compose publishes every EXPOSEd port", exposed <= published,
          f"EXPOSE={sorted(exposed)} compose={sorted(published)}")

    # ---- 12. CI supply-chain pinning ---------------------------------------
    uses = re.findall(r"uses:\s*(\S+)", workflow)
    check("workflow has no local action references",
          all("@" in u for u in uses), f"{[u for u in uses if '@' not in u]}")
    unpinned = [u for u in uses if not re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", u)]
    check("every workflow action is pinned to a 40-char commit SHA",
          not unpinned, f"unpinned: {unpinned}")
    check("buildx pushes by digest and only tags after tests pass",
          "push-by-digest=true" in workflow and "imagetools create" in workflow)
    check("latest tag is restricted to the default variant",
          re.search(r'value=latest,enable=.*variant == .php84.', workflow) is not None)
    check("apk cache is busted on every run including reruns",
          "APK_CACHE_BUST=${{ github.run_id }}-${{ github.run_attempt }}" in workflow)

    # ---- 13. Base images are major-locked ---------------------------------
    caddy_from = re.search(r"^FROM (caddy:\S+)", dockerfile, re.M)
    check("caddy base image is major-locked to 2",
          caddy_from is not None and re.fullmatch(r"caddy:2(-\S+)?", caddy_from.group(1)),
          caddy_from.group(1) if caddy_from else "not found")
    check("runtime base image is parameterised alpine",
          re.search(r"^FROM alpine:\$\{ALPINE_VERSION\}$", dockerfile, re.M) is not None)

    # ---- 14. Extension contract: smoke test ⊆ what the image installs ------
    required = re.search(r"\$required = \[(.*?)\];", smoke, re.S)
    check("smoke-test.sh declares a required-extension list", required is not None)
    if required:
        exts = set(re.findall(r'"([^"]+)"', required.group(1)))
        packages = set(re.findall(r"php\$\{PHP_MAJOR\}-([a-z0-9_-]+)", dockerfile))
        builtin = {"json", "zlib", "Core", "standard"}
        alias = {"redis": "pecl-redis", "Zend OPcache": "opcache", "PDO": "pdo",
                 "Phar": "phar", "SimpleXML": "simplexml"}
        # opcache is bundled from 8.5, so its absence from the apk list is expected
        majors = case_arms(dockerfile, "PHP_MAJOR")
        if "85" in majors:
            builtin |= {"Zend OPcache"}
        missing = {
            e for e in exts
            if e not in builtin and alias.get(e, e.lower()) not in packages
        }
        check("every extension the smoke test requires is installed by the Dockerfile",
              not missing, f"not installed: {sorted(missing)}")

    # ---- 15. build.sh --help documents the real defaults -------------------
    check("build.sh exposes --help", "--help" in build_sh and "usage()" in build_sh)
    usage_body = re.search(r"usage\(\) \{\n(.*?)\n\}", build_sh, re.S)
    check("build.sh defines usage()", usage_body is not None)
    if usage_body:
        documented = set(re.findall(r"^\s+([A-Z_]+)\s", usage_body.group(1), re.M))
        check("build.sh --help documents every environment variable it reads",
              set(env_defaults) <= documented,
              f"undocumented: {sorted(set(env_defaults) - documented)}")
    check("build.sh --help exits before validating or building",
          build_sh.index("--help") < build_sh.index('case "${PHP_MAJOR}"'))

    # ---- 16. build.sh tests before it tags ---------------------------------
    # Match the invocation, not the word: --help prose mentions smoke-test.sh
    # long before it runs, so a bare index() would pass on a script that never
    # tests anything.
    smoke_call = re.search(r'bash\s+"\$\{script_dir\}/smoke-test\.sh"', build_sh)
    check("build.sh runs the smoke test before promoting tags",
          smoke_call is not None and smoke_call.start() < build_sh.index("docker tag"),
          "the smoke-test invocation must precede the first `docker tag`")
    check("build.sh validates PHP_MAJOR before building",
          build_sh.index('case "${PHP_MAJOR}"') < build_sh.index("docker build"))

    # ---- 17. shell syntax --------------------------------------------------
    import subprocess
    for script in ("build.sh", "smoke-test.sh"):
        result = subprocess.run(["bash", "-n", script], cwd=ROOT,
                                capture_output=True, text=True)
        check(f"{script} parses", result.returncode == 0, result.stderr.strip())

    print(f"{CHECKS - len(FAILURES)}/{CHECKS} invariants hold")
    for failure in FAILURES:
        print(f"FAIL {failure}", file=sys.stderr)
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
