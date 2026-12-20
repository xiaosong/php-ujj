# lcrp8

Caddy + PHP-FPM + Redis + Supervisor in one container. A self-maintained
replacement for `tokumeikoi/lcrp8`, which stopped in 2023-05 on an EOL PHP 8.0
and Alpine 3.15. Multi-arch (`linux/amd64`, `linux/arm64`).

## Start here

    ./build.sh --help    # every build variable with its real default
    ./build.sh           # build, smoke-test, then tag
    cp docker-compose.example.yml docker-compose.yml && docker compose up -d

Five checks own everything mechanically verifiable, and CI runs them before
anything is built or published:

    python3 tools/check_consistency.py   # Dockerfile, build.sh, smoke-test.sh, CI and config/ cannot drift
    python3 tools/check_checker.py       # that checker still catches each invariant being broken
    python3 tools/check_tags.py          # the tags build.sh would actually publish
    python3 tools/check_readme.py        # this file may not restate what code already owns
    python3 tools/check_alpine_php.py    # the pinned Alpine branch still ships PHP at or above the floor

The PHP security floor lives in `config/php-min-versions.env` and nowhere else.
The Dockerfile refuses to build below it and `smoke-test.sh` re-asserts it on the
published image, so a stale copy in prose can only ever be wrong.

## Decisions that are not derivable from the code

**Pinning the Alpine branch is a security control, not a version preference.**
PHP packages live in Alpine's `community` repository, which stops receiving
updates one release after a branch is cut. Falling behind the branch means PHP
security fixes stop arriving, silently. `tools/check_alpine_php.py` fails when
that happens; the fix is to raise `ALPINE_VERSION`, not to lower the floor.

**`ICU_DATA` defaults to `full`.** Alpine split ICU data at 3.16. Choosing `en`
saves real space but silently degrades `IntlDateFormatter` and `Collator` for
non-English locales to the root locale. The saving is not worth a behaviour
change in a drop-in replacement.

**No QEMU, anywhere.** Under cross-architecture emulation Redis's `MADV_FREE`
plus fork probe reports `ARM64-COW-BUG` and exits 1. That guard is correct for
genuinely affected kernels, so the answer is native runners per architecture,
never `ignore-warnings` in the image.

**Supervisor stays.** It is why existing `supervisord.conf` mounts, restart and
retry semantics, and cron keep working unchanged. Splitting into four containers
is right for a new deployment and wrong for a drop-in replacement.

**Tags are promoted by digest, after tests pass.** Date tags can be overwritten
by a same-day rebuild, so roll back to a verified `image@sha256:...`.

## Deployment shape

An outer Caddy terminates TLS and owns the certificates. The inner Caddy listens
on `:80` only and needs no certificate volume. `EXPOSE` declaring 443 is not the
same as listening on it.

Mount points, the compatibility symlinks and the process set are asserted by
`smoke-test.sh`. Read that script rather than trusting a summary of it.

## Risks we accept, and why

1. **php-fpm and the container run as root.** An application RCE is container
   root. `no-new-privileges` blocks re-escalation but does not de-privilege.
   Moving to `www-data` means reworking `/www` and `/wwwlogs` ownership, which is
   a behaviour change and deliberately not the default.
2. **No HEALTHCHECK.** Container liveness is not service health. Monitor inner
   HTTP and PHP, Redis, Supervisor program state and queue progress.
   `restart: always` does not act on `unhealthy`.
3. **Caddy's admin API is on loopback and unauthenticated.** An RCE can rewrite
   the inner Caddy config. Add `{ admin off }` to the Caddyfile when dynamic
   configuration is not needed.
4. **Redis is loopback-only, unauthenticated, persistence off.** Anything that
   previously reached 6379 from another container now breaks. If queue state
   matters, point workers at a Redis with persistence, backups and ACLs;
   mounting a volume does not enable persistence.
5. **Cron duplicates across replicas.** Scale the web tier and every replica
   runs the schedule.
6. **Supervisor's descriptor and process floor can exceed the host's hard
   limit.** `docker run` without the compose `ulimits` can make supervisord exit
   at startup.
7. **Caddy floats within major version 2.** A Caddyfile using a directive
   deprecated in a newer 2.x fails to start. Validate before deploying:
   `docker run --rm -v $PWD/Caddyfile:/run/caddy/Caddyfile:ro <image> caddy validate --config /run/caddy/Caddyfile`
8. **`session.cookie_httponly` is on.** Applications that read `PHPSESSID` from
   JavaScript must override it.
9. **The FPM config exposes a status path.** It is not routed by default; a
   Caddyfile that routes it leaks process and request detail.

## Operating the image

- CI rebuilds and republishes weekly so Alpine security updates land without a
  commit. The `apk` layer cache is busted on every run, including reruns, so a
  rerun cannot silently reuse stale packages.
- Actions are pinned to commit SHAs and updated by Dependabot. Do not
  reintroduce floating action tags.
- On a new CVE: read the upstream fixed version, confirm the pinned branch ships
  it with `tools/check_alpine_php.py`, then build. If the branch has frozen,
  raise `ALPINE_VERSION` first.
- Rollback needs the previous digest plus your own config and data backup.
  Schema, queue and session state are not covered by an image rollback.
- Log rotation is configured for Caddy only. FPM, Supervisor, worker, Horizon
  and application logs need rotation sized to your own output.
- Supervisor's stop timeout should exceed the longest job, and the container's
  stop grace period should exceed that.

## Licence

MIT, see [LICENSE](LICENSE).
