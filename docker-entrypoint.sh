#!/bin/sh
# 컨테이너 시작 시 실행 사용자를 정한다 (이슈 #17).
#
#  - PUID/PGID 미지정: 예전과 같이 root로 실행하고 경고만 남긴다(기존 배포가 깨지지 않도록).
#  - PUID/PGID 지정:   /data(진행 상황 DB 볼륨)의 소유권을 맞춘 뒤 그 사용자로 권한을 낮춰 실행한다.
#  - 처음부터 비특권(docker run --user 등): 아무것도 건드리지 않고 그대로 실행한다.
#
# /library 아래 웹툰 폴더는 바꾸지 않는다. 읽기 전용으로 붙이는 경우가 많고, 원본 파일의
# 소유권을 컨테이너가 마음대로 바꾸면 안 되기 때문이다. PUID 사용자가 읽을 수 있게 호스트에서 맞춘다.
set -eu

DATA_DIR="${DATA_DIR:-/data}"

log() {
    echo "[entrypoint] $*" >&2
}

is_number() {
    case "$1" in
        '' | *[!0-9]*) return 1 ;;
        *) return 0 ;;
    esac
}

run_as_root() {
    log "WARNING: root 권한으로 실행합니다. 환경변수 PUID/PGID(예: 1000)를 지정하면 비특권 사용자로 실행합니다."
    exec "$@"
}

if [ "$(id -u)" != "0" ]; then
    exec "$@"
fi

if [ -z "${PUID:-}" ] && [ -z "${PGID:-}" ]; then
    run_as_root "$@"
fi

uid="${PUID:-${PGID}}"
gid="${PGID:-${PUID}}"

for pair in "PUID:$uid" "PGID:$gid"; do
    if ! is_number "${pair#*:}"; then
        log "ERROR: ${pair%%:*}는 0 이상의 숫자여야 합니다: '${pair#*:}'"
        exit 1
    fi
done

if [ "$uid" = "0" ] || [ "$gid" = "0" ]; then
    run_as_root "$@"
fi

if [ "$(stat -c '%u:%g' "$DATA_DIR")" != "$uid:$gid" ]; then
    log "$DATA_DIR 소유권을 $uid:$gid 로 맞춥니다."
    chown -R "$uid:$gid" "$DATA_DIR"
fi

exec setpriv --reuid="$uid" --regid="$gid" --clear-groups "$@"
