#!/bin/sh
# POSIX sh; also works when invoked with bash. Keep execution in main so a
# fast-forward that replaces this file cannot change the running procedure.
set -eu

usage() {
    cat <<'EOF'
Usage: sh scripts/update.sh [OPTIONS]

Update an installed APM deployment. Run as the checkout owner with Docker access.
  --variant a|b|c       A: Compose Angie (default), B: system Angie, C: Docker Desktop
  --ref REF             Fetch REF from origin and fast-forward AFTER the backup
  --extended            Build the extended OSS Angie image (A/C only)
  --analytics           Include compose.analytics.yaml (A only)
  --angie-image IMAGE   Override the base Angie image for this build (A/C only)
  --wait-timeout N      Startup/readiness timeout in seconds (default: 120)
  -h, --help            Show help

Shortcuts: scripts/update-existing.sh (B), scripts/update-local.sh (C).
The selected Compose files are used for EVERY operation. COMPOSE_PROJECT_NAME
and COMPOSE_PROFILES are respected; use the same values as at installation.
Set an archive password with 'apm backup-password' before the first update.
Without --ref, build the current checkout. No OS/Angie package upgrades or
automatic database downgrades are performed. See docs/DEPLOYMENT.md#maintenance.
EOF
}

die() { printf 'Ошибка: %s\n' "$*" >&2; exit 1; }
log() { printf '\n%s\n' "$*"; }

dc_base() {
    case "$variant" in
        a) set -- --env-file .env -f compose.yaml "$@" ;;
        b) set -- --env-file .env.existing -f compose.existing.yaml "$@" ;;
        c) set -- --env-file .env -f compose.yaml -f compose.local.yaml "$@" ;;
    esac
    docker compose "$@"
}

dc() {
    if [ "$analytics" = true ]; then set -- -f compose.analytics.yaml "$@"; fi
    if [ "$extended" = true ]; then set -- -f compose.extended.yaml "$@"; fi
    dc_base "$@"
}

as_root() {
    if [ "$(id -u)" = 0 ]; then "$@"; else sudo "$@"; fi
}

installed_image() {
    container=$(dc ps --all --quiet "$1")
    [ -n "$container" ] || die "Нет установленного контейнера $1; сначала выполните установку."
    # There must be a single installed instance, including if it is stopped.
    case "$container" in *'
'*) die "Найдено несколько контейнеров $1." ;; esac
    docker inspect --format '{{.Image}}' "$container"
}

old_manager() {
    # Pin one-off commands to the installed image, even if its mutable tag was
    # already rebuilt. Never build/pull or start dependencies during the backup.
    dc -f "$backup_override" run --rm --no-deps --pull never -T "$@"
}

cleanup() {
    result=$?
    trap - 0
    if [ "$result" -ne 0 ]; then
        printf '\nОбновление прервано: %s.\n' "$stage" >&2
        if [ "$stopped" = true ]; then
            printf '%s\n' 'Часть сервисов остановлена. Проверьте причину перед ручным запуском.' \
                'После смены версии возврат требует прежних исходников/образов и соответствующего архива; см. docs/DEPLOYMENT.md#maintenance.' >&2
        fi
    fi
    [ -z "$backup_override" ] || rm -f "$backup_override"
    rmdir "$project_root/.apm-update.lock"
    exit "$result"
}

main() {
    variant=a
    variant_set=false
    extended=false
    analytics=false
    target_ref=
    angie_image=
    wait_timeout=120
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --variant|--ref|--angie-image|--wait-timeout)
                [ "$#" -ge 2 ] && [ -n "$2" ] || die "Для $1 нужно значение."
                case "$1" in
                    --variant)
                        [ "$variant_set" = false ] || die 'Вариант уже выбран; не переопределяйте его в команде-обёртке.'
                        variant=$2
                        variant_set=true ;;
                    --ref) target_ref=$2 ;;
                    --angie-image) angie_image=$2 ;;
                    --wait-timeout) wait_timeout=$2 ;;
                esac
                shift 2 ;;
            --extended) extended=true; shift ;;
            --analytics) analytics=true; shift ;;
            -h|--help) usage; exit 0 ;;
            *) die "Неизвестный параметр: $1 (см. --help)." ;;
        esac
    done
    case "$variant" in a|A) variant=a ;; b|B) variant=b ;; c|C) variant=c ;; *) die 'Вариант должен быть a, b или c.' ;; esac
    case "$wait_timeout" in ''|*[!0-9]*|0) die '--wait-timeout должен быть положительным целым числом.' ;; esac
    case "$wait_timeout" in *[1-9]*) ;; *) die '--wait-timeout должен быть больше нуля.' ;; esac
    case "$target_ref" in -*) die 'REF не должен начинаться с дефиса.' ;; esac
    if [ "$variant" = b ]; then
        [ "$extended" = false ] && [ -z "$angie_image" ] || die 'В B используется системный Angie; параметры сборки Angie относятся к A/C.'
    fi
    [ "$analytics" = false ] || [ "$variant" = a ] || die 'Штатный compose.analytics.yaml рассчитан на хранилище варианта A.'

    project_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
    cd "$project_root"
    mkdir "$project_root/.apm-update.lock" 2>/dev/null || die 'Уже идёт обновление (.apm-update.lock). После прерванного процесса проверьте его завершение перед удалением lock-каталога.'
    backup_override=
    stage='проверка установки'
    stopped=false
    trap cleanup 0
    trap 'exit 130' INT
    trap 'exit 143' TERM

    command -v docker >/dev/null 2>&1 || die 'Не найден docker.'
    dc config --quiet
    if [ -n "$target_ref" ]; then
        command -v git >/dev/null 2>&1 || die 'Не найден git.'
        [ -z "$(git status --porcelain)" ] || die 'Для --ref нужен чистый checkout. Сохраните изменения и новые файлы.'
        git rev-parse --verify HEAD
    fi
    if [ "$variant" = b ]; then
        command -v uv >/dev/null 2>&1 || die 'Не найден uv для обновления хостового агента.'
        command -v systemctl >/dev/null 2>&1 || die 'Вариант B требует systemd.'
        systemctl cat apm-agent.service apm-safety-watchdog.service >/dev/null
        if [ "$(id -u)" != 0 ]; then sudo -v; fi
    fi

    manager_image=$(installed_image manager)
    case "$manager_image" in sha256:*) ;; *) die 'Не удалось определить установленный образ manager.' ;; esac
    if [ "$variant" != b ]; then
        installed_angie_image=$(installed_image angie)
        case "$installed_angie_image" in sha256:*) ;; *) die 'Не удалось определить установленный образ Angie.' ;; esac
    fi
    backup_override=$(mktemp "${TMPDIR:-/tmp}/apm-update.XXXXXX")
    printf 'services:\n  manager:\n    image: "%s"\n    build: !reset null\n' "$manager_image" > "$backup_override"
    preflight='from apm.config import Settings
root = Settings().data_dir
for path, message in (
    ("apm.sqlite3", "Installed database is missing"),
    ("backup.password", "Run apm backup-password before updating"),
):
    if not (root / path).is_file():
        raise SystemExit(message)
for path in ("run/apply-journal.json", ".restore-journal.json"):
    if (root / path).exists():
        raise SystemExit("Finish safe apply/restore recovery before updating: " + path)'
    old_manager --entrypoint python manager -c "$preflight"

    snapshot=$(date -u +%Y%m%dT%H%M%SZ)-$$
    docker image tag "$manager_image" "apm-manager:before-update-$snapshot"
    log "Прежний manager: apm-manager:before-update-$snapshot"
    if [ "$variant" != b ]; then
        docker image tag "$installed_angie_image" "apm-angie:before-update-$snapshot"
        log "Прежний Angie: apm-angie:before-update-$snapshot"
    fi

    stage='остановка сервисов и резервное копирование старой версией'
    stopped=true
    dc stop worker manager
    if [ "$analytics" = true ]; then dc stop goaccess; fi
    # Recheck after the worker stops: it may have started a trial since preflight.
    # Keep the agent/watchdog alive until this check succeeds.
    old_manager --entrypoint python manager -c "$preflight"
    if [ "$variant" = b ]; then
        as_root systemctl stop apm-agent apm-safety-watchdog
    else
        dc stop angie
    fi
    log 'Создание зашифрованной резервной копии…'
    old_manager manager backup

    stage='обновление исходников и сборка'
    if [ -n "$target_ref" ]; then
        git fetch --no-tags origin "$target_ref"
        git merge --ff-only FETCH_HEAD
    fi
    # Validate again: the selected revision may have changed Compose files.
    dc config --quiet
    dc build manager
    if [ "$variant" = b ]; then
        UV_PROJECT_ENVIRONMENT="$project_root/.venv" uv sync --frozen --no-dev --no-editable \
            --reinstall-package angie-proxy-manager
    else
        # Extended Angie depends on a newly built *base* apm-angie:dev image.
        if [ -n "$angie_image" ]; then
            dc_base build --build-arg "ANGIE_IMAGE=$angie_image" angie
        else
            dc_base build angie
        fi
        if [ "$extended" = true ]; then dc build angie; fi
    fi

    stage='запуск и проверка готовности'
    if [ "$variant" = b ]; then
        as_root systemctl daemon-reload
        as_root systemctl start apm-agent apm-safety-watchdog
        systemctl is-active --quiet apm-agent
        systemctl is-active --quiet apm-safety-watchdog
    fi
    dc up -d --no-build --wait --wait-timeout "$wait_timeout"
    dc exec -T manager python -c 'import sys, time, urllib.error, urllib.request
import httpx
from apm.config import Settings
client = httpx.Client(transport=httpx.HTTPTransport(uds=str(Settings().socket)), base_url="http://agent", timeout=3)
deadline = time.monotonic() + int(sys.argv[1])
while time.monotonic() < deadline:
    try:
        with urllib.request.urlopen("http://127.0.0.1:8181/health/ready", timeout=3) as response:
            status = client.get("/status")
            status.raise_for_status()
            if response.status == 200 and status.json().get("available"):
                break
    except (OSError, urllib.error.URLError, httpx.HTTPError):
        pass
    time.sleep(2)
else:
    raise SystemExit("APM /health/ready did not become ready")' "$wait_timeout"
    stopped=false
    log 'Обновление завершено. Проверьте «Операции», HTTPS панели и важные маршруты.'
}

main "$@"
