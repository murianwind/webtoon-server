"""
백업 / 복원 (읽음 진행률 + 검색/정렬/필터 설정 + 라이브러리 등록 상태 + 기억된 기기 +
공유 프로필 전체(프로필 자체·허용 시리즈·둘러보기 필터·진행률·설정·접속 시간대·요청
내역·등록 기기)) 라우트.
"""

import json
import logging
import sqlite3
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

from .. import (
    access_control,
    access_requests,
    auth,
    db,
    profile_devices,
    profile_progress,
    profile_settings,
    profile_time_restrictions,
    profiles,
    services,
)

log = logging.getLogger("webtoon-server")
# 백업/복원은 관리자 전용 데이터(공용 진행률·설정)를 다루므로, 공유 프로필에게는
# 이 기능 자체가 존재하지 않아야 한다 - library.py와 같은 이유로 라우터 전체에 적용.
router = APIRouter(dependencies=[Depends(access_control.require_admin)])


@router.get("/api/backup")
def export_backup(include_sessions: bool = False):
    data = db.export_backup_data()
    profiles_data = profiles.export_all()
    profile_progress_data = profile_progress.export_all()
    profile_devices_data = profile_devices.export_all()
    payload = {
        "version": services.BACKUP_VERSION,
        "exported_at": db.utc_now_iso(),
        "progress": data["progress"],
        "app_settings": data["app_settings"],
        "read_chapters": data["read_chapters"],
        "legacy_progress_migrated": data["legacy_progress_migrated"],
        # PROFILES_ENABLED를 지금 껐다 켰다 하는 것과 무관하게, 프로필 관련 데이터는
        # 항상 백업에 포함한다 - 나중에 다시 켰을 때 프로필 링크(토큰)를 포함한 모든
        # 설정이 그대로 복원되어야 하기 때문이다.
        "profiles": profiles_data["profiles"],
        "profile_browse_filters": profiles_data["profile_browse_filters"],
        "profile_allowed_series": profiles_data["profile_allowed_series"],
        "profile_blocked_series": profiles_data["profile_blocked_series"],
        "profile_progress": profile_progress_data["profile_progress"],
        "profile_read_chapters": profile_progress_data["profile_read_chapters"],
        "profile_settings": profile_settings.export_all(),
        "profile_time_windows": profile_time_restrictions.export_all(),
        "access_requests": access_requests.export_all(),
        # 프로필 기기 ID는 쿠키 값의 해시라 파일이 유출돼도 쿠키로 쓸 수 없고, 복원 후에도 가족은 재승인이 필요 없다.
        "profile_devices": profile_devices_data["profile_devices"],
        "profile_device_requests": profile_devices_data["profile_device_requests"],
    }
    if include_sessions:
        # 기억된 기기 ID는 관리자 로그인 세션 쿠키 값이라, 이 파일을 가진 사람은 비밀번호 없이 관리자가 될 수 있다.
        # 그래서 기본 백업에는 넣지 않고, 같은 배포를 DB만 복구하면서 로그인 상태까지 유지하려는 경우에만 켠다.
        # (관리자 비밀번호 해시 자체는 재시작마다 새로 만드는 설계라 어느 경우에도 포함하지 않는다.)
        payload["remembered_devices"] = auth.export_remembered_devices()
    body = json.dumps(payload, ensure_ascii=False, indent=2)
    filename = f"webtoon-server-backup-{date.today().isoformat()}.json"
    log.info(
        f"백업 생성 - progress {len(data['progress'])}건, settings {len(data['app_settings'])}건, "
        f"읽은 회차 {len(data['read_chapters'])}건, 프로필 {len(payload['profiles'])}개, "
        f"프로필 진행률 {len(payload['profile_progress'])}건"
    )
    return Response(
        content=body,
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


class RestorePayload(BaseModel):
    # 항목이 없으면(None) "그 데이터는 이 백업에 없다"는 뜻이다 - 빈 목록([])으로 바꿔 기존 데이터를 지우지 않고 그대로 둔다.
    # 옛 버전 백업에는 뒤에 생긴 항목이 없고, 엉뚱한 JSON을 올렸을 때 데이터가 통째로 지워지면 안 되기 때문이다.
    # version·progress·app_settings는 첫 버전부터 있던 항목이라 없으면 백업 파일이 아닌 것으로 보고 거절한다.
    version: int | None = None
    progress: list[dict] | None = None
    app_settings: list[dict] | None = None
    read_chapters: list[dict] | None = None
    legacy_progress_migrated: list[str] | None = None
    # None(키 없음)이면 현재 로그인된 기기들을 그대로 둔다. 지우면 복원한 관리자가 바로 로그아웃된다.
    remembered_devices: list[dict] | None = None
    profiles: list[dict] | None = None
    profile_browse_filters: list[dict] | None = None
    profile_allowed_series: list[dict] | None = None
    profile_blocked_series: list[dict] | None = None
    profile_progress: list[dict] | None = None
    profile_read_chapters: list[dict] | None = None
    profile_settings: list[dict] | None = None
    profile_time_windows: list[dict] | None = None
    access_requests: list[dict] | None = None
    profile_devices: list[dict] | None = None
    profile_device_requests: list[dict] | None = None


# 백업 파일 내용이 잘못됐을 때 import 함수에서 나는 예외들(형식/타입/제약 조건 위반).
_BAD_BACKUP_ERRORS = (ValueError, TypeError, KeyError, AttributeError, sqlite3.IntegrityError)


@router.post("/api/restore")
async def import_backup(body: RestorePayload):
    if body.version is None or body.progress is None or body.app_settings is None:
        raise HTTPException(
            400,
            "백업 파일이 아닙니다(version, progress, app_settings 항목이 필요합니다). 기존 데이터는 바뀌지 않았습니다.",
        )
    # 테이블 생성(DDL)은 트랜잭션 밖에서 먼저 보장한다(연결을 받은 import 함수는 스키마를 다시 만들지 않는다).
    for module in (auth, profiles, profile_progress, profile_settings, profile_time_restrictions,
                   access_requests, profile_devices):
        module.init_schema()

    # 모든 테이블을 연결 하나, 트랜잭션 하나로 복원한다. 모듈마다 따로 커밋하면 중간에 실패했을 때 앞쪽 테이블만
    # 새 값으로 바뀌고 뒤쪽은 옛 값이 남는데, 복원은 기존 데이터를 지우는 동작이라 되돌릴 방법이 없다.
    # 커밋 전에 예외가 나면 연결이 닫히면서 SQLite가 변경을 전부 롤백한다(그래서 명시적 rollback은 두지 않는다).
    try:
        with db.db_connection() as conn:
            progress_count, settings_count, read_count = db.import_backup_data(
                body.progress, body.app_settings, body.read_chapters, conn=conn,
                migrated_series_ids=body.legacy_progress_migrated,
            )
            remembered_devices_count = (
                0
                if body.remembered_devices is None
                else auth.import_remembered_devices(body.remembered_devices, conn=conn)
            )
            # 함께 저장되는 묶음(프로필+필터+허용목록 등)은 대표 항목이 백업에 있을 때만 교체한다. 대표 항목은 있는데
            # 딸린 항목만 없으면 그 딸린 항목은 비어 있던 것으로 본다(내보내기는 항상 묶음을 함께 쓴다).
            profiles_count = (
                0 if body.profiles is None
                else profiles.import_all(
                    body.profiles, body.profile_browse_filters or [], body.profile_allowed_series or [],
                    body.profile_blocked_series, conn=conn,
                )
            )
            profile_progress_count = (
                0 if body.profile_progress is None
                else profile_progress.import_all(body.profile_progress, body.profile_read_chapters or [], conn=conn)
            )
            profile_settings_count = (
                0 if body.profile_settings is None else profile_settings.import_all(body.profile_settings, conn=conn)
            )
            profile_time_windows_count = (
                0 if body.profile_time_windows is None
                else profile_time_restrictions.import_all(body.profile_time_windows, conn=conn)
            )
            profile_time_restrictions.migrate_overnight_windows(conn=conn)  # 예전 백업의 자정 넘김 구간
            access_requests_count = (
                0 if body.access_requests is None else access_requests.import_all(body.access_requests, conn=conn)
            )
            access_requests.move_rejected_to_blocked(conn=conn)  # 예전 백업의 "거부됨" 기록
            profile_devices_count = (
                0 if body.profile_devices is None
                else profile_devices.import_all(body.profile_devices, body.profile_device_requests or [], conn=conn)
            )
            conn.commit()
    except _BAD_BACKUP_ERRORS:
        # 입력(백업 파일 내용) 때문에 난 오류만 400으로 바꾼다. DB 잠김/디스크 오류 같은 서버 쪽 원인은 그대로 500.
        log.exception("백업 복원 실패 - 커밋 전이라 기존 데이터는 바뀌지 않았습니다")
        raise HTTPException(
            400,
            "백업 파일을 복원하지 못했습니다(항목 형식이 올바르지 않거나 제약 조건에 어긋납니다). 기존 데이터는 바뀌지 않았습니다.",
        )

    # 라이브러리 등록(제외 목록) 상태도 복원됐을 수 있으니 다시 스캔해서 반영
    # 진행 중인 스캔에 합류하면 이미 훑은 폴더는 다시 읽지 않으므로, 제외 플래그는 먼저 직접 맞춘다
    services.reapply_excluded_flags()
    await services.scan_all_platforms_incrementally()
    services.reapply_excluded_flags()  # 커밋과 겹쳐 옛 제외 목록으로 반영된 폴더까지 맞춘다

    log.info(
        f"백업 복원 완료 - progress {progress_count}건, settings {settings_count}건, "
        f"읽은 회차 {read_count}건, 프로필 {profiles_count}개, 프로필 진행률 {profile_progress_count}건, "
        f"프로필 설정 {profile_settings_count}건, 접속 시간대 {profile_time_windows_count}건, "
        f"요청 내역 {access_requests_count}건, 등록 기기(관리자) {remembered_devices_count}건, "
        f"등록 기기(프로필) {profile_devices_count}건"
    )
    return {
        "ok": True,
        "progress_count": progress_count,
        "settings_count": settings_count,
        "read_chapters_count": read_count,
        "remembered_devices_count": remembered_devices_count,
        "profiles_count": profiles_count,
        "profile_progress_count": profile_progress_count,
        "profile_settings_count": profile_settings_count,
        "profile_time_windows_count": profile_time_windows_count,
        "access_requests_count": access_requests_count,
        "profile_devices_count": profile_devices_count,
    }
