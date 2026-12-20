#!/usr/bin/env bash
set -euo pipefail

image=${1:?Usage: bash smoke-test.sh IMAGE PLATFORM}
platform=${2:?Usage: bash smoke-test.sh IMAGE PLATFORM}
PHP_MAJOR=${PHP_MAJOR:-84}
ICU_DATA=${ICU_DATA:-full}
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=config/php-min-versions.env
. "${script_dir}/config/php-min-versions.env"
case "${PHP_MAJOR}" in
  83) default_min="${PHP_MIN_83}" ;;
  84) default_min="${PHP_MIN_84}" ;;
  85) default_min="${PHP_MIN_85}" ;;
  *) echo "Unsupported PHP_MAJOR: ${PHP_MAJOR}" >&2; exit 1 ;;
esac
case "${ICU_DATA}" in
  full|en) ;;
  *) echo "Unsupported ICU_DATA: ${ICU_DATA}" >&2; exit 1 ;;
esac
MIN_PHP=${MIN_PHP:-${default_min}}

# 经典 image store 把一个 index digest 只绑定到一个平台，按同一个 index digest
# 拉第二个平台会报 cannot overwrite digest；若传入的是多架构/含 attestation 的 index，
# 先解析该平台的子清单 digest，若是单平台 manifest 则直接拉取。
if [[ "${image}" == *@sha256:* ]]; then
  media_type=$(docker buildx imagetools inspect "${image}" | awk '/^MediaType:/ && !seen {mt=$2; seen=1} END {print mt}')
  if [[ -z "${media_type}" ]]; then
    echo "Cannot inspect MediaType for ${image}" >&2
    exit 1
  fi
  if [[ "${media_type}" == "application/vnd.oci.image.index.v1+json" || "${media_type}" == "application/vnd.docker.distribution.manifest.list.v2+json" ]]; then
    platform_digest=$(docker buildx imagetools inspect "${image}" --format \
      "{{range .Manifest.Manifests}}{{if .Platform}}{{if eq (printf \"%s/%s\" .Platform.OS .Platform.Architecture) \"${platform}\"}}{{.Digest}}{{end}}{{end}}{{end}}")
    if [[ ! "${platform_digest}" =~ ^sha256:[0-9a-f]{64}$ ]]; then
      echo "Cannot resolve a single ${platform} manifest in ${image}: ${platform_digest}" >&2
      exit 1
    fi
    image="${image%@*}@${platform_digest}"
  fi
  docker pull --platform "${platform}" "${image}"
fi

echo "==> 验证 ${image} (${platform}, PHP ${PHP_MAJOR}, ICU ${ICU_DATA})"
# ICU_DATA 是 ICU 自身的数据目录变量，不能用来传递 full/en 测试期望值。
docker run --rm --platform "${platform}" \
  -e MIN_PHP="${MIN_PHP}" -e PHP_MAJOR="${PHP_MAJOR}" -e EXPECTED_ICU_DATA="${ICU_DATA}" \
  "${image}" php -r '
    if (PHP_MAJOR_VERSION . PHP_MINOR_VERSION !== getenv("PHP_MAJOR") ||
        version_compare(PHP_VERSION, getenv("MIN_PHP"), "<")) {
        fwrite(STDERR, "Unexpected PHP version: " . PHP_VERSION . "\n"); exit(1);
    }
    $required = ["bcmath", "ctype", "curl", "dom", "fileinfo", "gd", "gettext",
        "gmp", "iconv", "intl", "mbstring", "mysqli", "openssl", "pcntl", "PDO",
        "pdo_mysql", "pdo_sqlite", "Phar", "posix", "redis", "session", "SimpleXML",
        "sockets", "sodium", "sqlite3", "sysvsem", "tokenizer", "xml", "xmlreader",
        "xmlwriter", "zip", "json", "zlib", "Zend OPcache"];
    foreach ($required as $extension) {
        if (!extension_loaded($extension)) {
            fwrite(STDERR, "Missing extension: $extension\n"); exit(1);
        }
    }
    if (ini_get("expose_php") || ini_get("display_errors") || !ini_get("log_errors") ||
        !ini_get("session.cookie_httponly") || !ini_get("opcache.enable")) {
        fwrite(STDERR, "Unexpected PHP configuration\n"); exit(1);
    }
    foreach (["en_US" => true, "zh_CN" => getenv("EXPECTED_ICU_DATA") === "full"] as $requestedLocale => $expected) {
        $formatter = IntlDateFormatter::create($requestedLocale, IntlDateFormatter::FULL,
            IntlDateFormatter::NONE, "UTC");
        $actualLocale = $formatter === null ? false : $formatter->getLocale(Locale::ACTUAL_LOCALE);
        if ($actualLocale === false ||
            (Locale::getPrimaryLanguage($actualLocale) === Locale::getPrimaryLanguage($requestedLocale)) !== $expected) {
            $error = $formatter === null ? "create: " . intl_get_error_message()
                : "getLocale: " . $formatter->getErrorMessage();
            fwrite(STDERR, "Unexpected ICU locale for $requestedLocale: " . var_export($actualLocale, true) . "; " . $error . "\n");
            exit(1);
        }
    }
    printf("PHP %s: extensions, OPcache, hardening and ICU OK\n", PHP_VERSION);
  '
docker run --rm --platform "${platform}" "${image}" php-fpm8 -t
docker run --rm --platform "${platform}" "${image}" caddy version

workdir=$(mktemp -d)
container=
cleanup() {
  status=$?
  if [[ -n "${container}" ]]; then
    if [[ "${status}" != "0" ]]; then
      docker logs "${container}" >&2 || true
    fi
    docker rm -f "${container}" >/dev/null || true
  fi
  rm -rf "${workdir}"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

mkdir -p "${workdir}/public"
cat > "${workdir}/Caddyfile" <<'CADDY'
:80 {
    root * /www/public
    php_fastcgi unix//tmp/php-cgi.sock
    file_server
}
CADDY
cat > "${workdir}/public/index.php" <<'PHP'
<?php
if (!extension_loaded('Zend OPcache') || !ini_get('opcache.enable') ||
    ini_get('expose_php') || ini_get('display_errors') || !ini_get('log_errors') ||
    !ini_get('session.cookie_httponly')) {
    http_response_code(503);
    exit('invalid FPM configuration');
}
echo 'fpm-ok';
PHP
printf 'static-ok' > "${workdir}/public/static.txt"
cat > "${workdir}/worker.php" <<'PHP'
<?php
file_put_contents('/tmp/smoke-worker.pid', (string) getmypid());
echo "worker ready\n";
while (true) {
    sleep(60);
}
PHP
cat > "${workdir}/supervisord.conf" <<'SUPERVISOR'
[program:smoke-worker]
command=php8 /www/worker.php
autostart=true
autorestart=true
startretries=10
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
stderr_logfile=/dev/stderr
stderr_logfile_maxbytes=0
SUPERVISOR

container=$(docker create --platform "${platform}" --init \
  -v "${workdir}/Caddyfile:/run/caddy/Caddyfile:ro" \
  "${image}")
docker cp "${workdir}/public" "${container}:/www/public"
docker cp "${workdir}/worker.php" "${container}:/www/worker.php"
docker cp "${workdir}/supervisord.conf" "${container}:/run/supervisor/supervisord.conf"
docker start "${container}" >/dev/null

response=$(docker exec "${container}" curl --fail --silent --show-error \
  --retry 30 --retry-all-errors --retry-delay 1 --retry-max-time 60 --max-time 2 \
  http://127.0.0.1/index.php)
if [[ "${response}" != "fpm-ok" ]]; then
  echo "PHP HTTP response did not match: ${response}" >&2
  exit 1
fi
response=$(docker exec "${container}" curl --fail --silent --show-error --max-time 5 \
  http://127.0.0.1/static.txt)
if [[ "${response}" != "static-ok" ]]; then
  echo "Static HTTP response did not match: ${response}" >&2
  exit 1
fi
docker exec "${container}" sh -ec '
  test -L /etc/php8 && test -d /etc/php8
  env PATH=/sbin:/usr/sbin:/bin:/usr/bin sh -c "command -v php >/dev/null && command -v php8 >/dev/null && command -v php-fpm8 >/dev/null"
  for attempt in $(seq 1 30); do
    if test -S /tmp/php-cgi.sock && pidof crond >/dev/null &&
       test -s /tmp/smoke-worker.pid && kill -0 "$(cat /tmp/smoke-worker.pid)" &&
       test "$(redis-cli ping)" = PONG; then
      exit 0
    fi
    sleep 1
  done
  echo "Redis, cron or the custom worker did not become ready" >&2
  exit 1
'
docker stop --timeout 20 "${container}" >/dev/null
exit_code=$(docker inspect --format '{{.State.ExitCode}}' "${container}")
if [[ "${exit_code}" != "0" ]]; then
  echo "Container did not stop cleanly: ${exit_code}" >&2
  exit 1
fi
echo "==> ${platform}: HTTP / FPM / Redis / cron / 外挂任务 / 停止测试通过"
