#!/bin/sh
# 컨테이너 시작 시 실행 사용자를 정한다 (이슈 #17).
#
#  - 기본:             /data(진행 상황 DB 볼륨)의 소유권을 맞춘 뒤 PUID:PGID(미지정 시 1000:1000)로
#                      권한을 낮춰 실행한다.
#  - RUN_AS_ROOT=true: 예전처럼 root로 실행한다(경고 로그). 웹툰 폴더나 rclone 볼륨을 그 사용자가
#                      읽지 못하는 환경에서 임시로 되돌리는 용도다.
#  - 처음부터 비특권(docker run --user 등): 아무것도 건드리지 않고 그대로 실행한다.
#
# /library 아래 웹툰 폴더는 바꾸지 않는다. 읽기 전용으로 붙이는 경우가 많고, 원본 파일의
# 소유권을 컨테이너가 마음대로 바꾸면 안 되기 때문이다. PUID 사용자가 읽을 수 있게 호스트에서 맞춘다.
set -eu

DEFAULT_ID=1000

# 소유권을 맞출 폴더. 앱이 쓰는 DB_PATH(기본 /data/progress.db)의 폴더를 기본값으로 삼아,
# DB_PATH를 바꿔도 같은 폴더가 대상이 되게 한다.
DATA_DIR="${DATA_DIR:-$(dirname "${DB_PATH:-/data/progress.db}")}"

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
    log "WARNING: $1"
    shift
    exec "$@"
}

if [ "$(id -u)" != "0" ]; then
    exec "$@"
fi

# 대소문자 구분 없이 true/1/yes면 root 실행. false/0/no/빈 값은 기본(비특권), 그 밖의 값은 오타일 수 있어 알린다.
case "$(printf '%s' "${RUN_AS_ROOT:-}" | tr '[:upper:]' '[:lower:]')" in
    true | 1 | yes)
        run_as_root "RUN_AS_ROOT=$RUN_AS_ROOT 이므로 root 권한으로 실행합니다. 가능하면 PUID/PGID로 비특권 실행을 권장합니다." "$@"
        ;;
    false | 0 | no | '') ;;
    *)
        log "WARNING: RUN_AS_ROOT 값 '$RUN_AS_ROOT'을(를) 알 수 없어 무시합니다(root로 실행하려면 true)."
        ;;
esac

if [ -z "${PUID:-}" ] && [ -z "${PGID:-}" ]; then
    log "PUID/PGID가 없어 기본 $DEFAULT_ID:$DEFAULT_ID 사용자로 실행합니다. 웹툰 폴더를 읽지 못하면 PUID/PGID를 맞추거나, 임시로 RUN_AS_ROOT=true 를 지정하세요."
fi

uid="${PUID:-$DEFAULT_ID}"
gid="${PGID:-$uid}"

for pair in "PUID:$uid" "PGID:$gid"; do
    if ! is_number "${pair#*:}"; then
        log "ERROR: ${pair%%:*}는 0 이상의 숫자여야 합니다: '${pair#*:}'"
        exit 1
    fi
done

if [ "$uid" = "0" ] || [ "$gid" = "0" ]; then
    run_as_root "PUID=$uid, PGID=$gid 에 0(root)이 지정되어 root 권한으로 실행합니다." "$@"
fi

# 상대 경로면 폴더가 작업 디렉터리(/app)로 풀려 앱 코드를 chown하게 되므로 거부한다.
case "$DATA_DIR" in
    /*) ;;
    *)
        log "ERROR: 데이터 폴더가 절대 경로가 아닙니다('$DATA_DIR'). DB_PATH를 /data/progress.db 처럼 절대 경로로 지정하세요."
        exit 1
        ;;
esac

# DB_PATH가 "/x.db"처럼 루트 바로 아래면 폴더가 "/"가 되어 chown -R 이 시스템 전체에 적용된다.
if [ "$DATA_DIR" = "/" ]; then
    log "ERROR: 소유권을 맞출 폴더가 '/' 입니다. DB_PATH를 /data 같은 전용 폴더 안으로 지정하세요."
    exit 1
fi

if ! mkdir -p "$DATA_DIR"; then
    log "ERROR: $DATA_DIR 폴더를 만들지 못했습니다(읽기 전용 파일시스템일 수 있습니다). 볼륨 설정을 확인하거나, 임시로 RUN_AS_ROOT=true 를 지정하세요."
    exit 1
fi

# 최상위 폴더만이 아니라 안쪽 파일(progress.db, -wal/-shm 등)까지 하나라도 다르면 고친다.
# 모두 맞으면 -quit 덕분에 첫 불일치에서 멈추므로 재시작마다 오래 걸리지 않는다.
if [ -n "$(find "$DATA_DIR" \( ! -user "$uid" -o ! -group "$gid" \) -print -quit)" ]; then
    log "$DATA_DIR 소유권을 $uid:$gid 로 맞춥니다."
    if ! chown -R "$uid:$gid" "$DATA_DIR"; then
        log "ERROR: $DATA_DIR 소유권을 바꾸지 못했습니다(읽기 전용 볼륨이나 NFS 등일 수 있습니다). 호스트에서 $uid:$gid 가 쓸 수 있게 맞추거나, 임시로 RUN_AS_ROOT=true 를 지정하세요."
        exit 1
    fi
fi

exec setpriv --reuid="$uid" --regid="$gid" --clear-groups "$@"
