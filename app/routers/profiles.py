"""
프로필 생성/수정/삭제 + 허용 시리즈/둘러보기 필터 설정 + 요청 허용/거부/차단 (전부 관리자 전용).
PROFILES_ENABLED가 꺼져있으면 main.py가 이 라우터 자체를 등록하지 않는다.
"""

import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import (
    access_control,
    access_requests,
    catalog,
    profile_devices,
    profile_progress,
    profile_settings,
    profile_time_restrictions as time_restrictions,
    profiles,
)

log = logging.getLogger("webtoon-server")
# 프로필 관리(생성/수정/삭제, 요청 허용/거부/차단 등)는 전부 관리자 전용이다 - 공유 프로필이
# 자기 링크로 이 라우트들을 직접 호출해서 다른 프로필을 보거나 조작하는 걸 막는다.
router = APIRouter(dependencies=[Depends(access_control.require_admin)])


@router.get("/api/admin/series-catalog")
def series_catalog():
    """
    프로필의 허용 시리즈 선택 화면에서만 쓰는 전체 시리즈 목록 - 플랫폼/저자/연령등급까지
    포함한다. 메인 목록 API(/api/series)는 기기마다 매번 받는 응답이라 여기에 안 쓰는
    필드를 끼워넣지 않고, 이 화면에서만 필요한 정보를 담은 별도 엔드포인트로 뺐다.
    """
    result = []
    for series in catalog.get_series_map().values():
        info = series.get("info") or {}
        result.append(
            {
                "id": series["id"],
                "platform": series["platform"],
                "title": series["title"],
                "writer": info.get("writer") or None,
                "age_rating": info.get("age_rating") or None,
            }
        )
    result.sort(key=lambda s: (s["platform"], s["title"]))
    return result


@router.get("/api/admin/age-ratings")
def age_ratings():
    """
    지금 라이브러리에 실제로 존재하는 플랫폼별 연령등급 값 목록. 프로필의 "둘러보기
    연령 필터" 화면에서 체크박스를 뭘로 그릴지 결정하는 용도 - DB에 저장하지 않고
    스캔 결과에서 매번 즉시 집계하므로 항상 최신 상태를 반영한다.

    has_unrated: 그 플랫폼에 연령정보가 없는 시리즈가 하나라도 있으면 true - 이때만
    화면에 "정보없음" 체크박스를 따로 보여주면 된다(profiles.NO_AGE_RATING 값으로 저장).
    """
    raw = catalog.get_platform_age_ratings()
    result = {}
    for platform, ratings in raw.items():
        result[platform] = {
            "ratings": sorted(r for r in ratings if r is not None),
            "has_unrated": None in ratings,
        }
    return result


class CreateProfileIn(BaseModel):
    name: str


@router.post("/api/admin/profiles")
def create_profile(body: CreateProfileIn):
    if not body.name.strip():
        raise HTTPException(400, "name is required")
    return profiles.create_profile(body.name.strip())


@router.get("/api/admin/profiles")
def list_profiles():
    result = []
    for profile in profiles.list_profiles():
        pending = [
            r for r in access_requests.list_requests_for_profile(profile["id"])
            if r["status"] == access_requests.STATUS_PENDING
        ]
        result.append(
            {
                **profile,
                "allowed_count": len(profiles.get_allowed_series_ids(profile["id"])),
                "pending_request_count": len(pending),
                "pending_device_request_count": len(profile_devices.list_pending_requests(profile["id"])),
            }
        )
    return result


class RenameProfileIn(BaseModel):
    name: str


@router.put("/api/admin/profiles/{profile_id}")
def rename_profile(profile_id: str, body: RenameProfileIn):
    if profiles.get_profile(profile_id) is None:
        raise HTTPException(404, "profile not found")
    if not body.name.strip():
        raise HTTPException(400, "name is required")
    profiles.rename_profile(profile_id, body.name.strip())
    return {"ok": True}


@router.delete("/api/admin/profiles/{profile_id}")
def delete_profile(profile_id: str):
    if profiles.get_profile(profile_id) is None:
        raise HTTPException(404, "profile not found")
    profiles.delete_profile(profile_id)
    # 프로필 단위로 저장하는 데이터를 모두 함께 지운다(빠진 모듈이 있으면 지운 프로필의 행이 DB와 백업에 남는다)
    for module in (profile_progress, profile_devices, profile_settings, time_restrictions, access_requests):
        module.delete_all_data_for_profile(profile_id)
    return {"ok": True}


@router.post("/api/admin/profiles/{profile_id}/reissue-token")
def reissue_token(profile_id: str):
    if profiles.get_profile(profile_id) is None:
        raise HTTPException(404, "profile not found")
    new_token = profiles.reissue_profile_token(profile_id)
    return {"token": new_token}


class BrowseFiltersIn(BaseModel):
    # [{"platform": "네이버", "age_rating": "전체 이용가"}, ...]
    filters: list[dict]


@router.put("/api/admin/profiles/{profile_id}/browse-filters")
def set_browse_filters(profile_id: str, body: BrowseFiltersIn):
    if profiles.get_profile(profile_id) is None:
        raise HTTPException(404, "profile not found")
    pairs = [(item["platform"], item["age_rating"]) for item in body.filters]
    profiles.set_browse_filters(profile_id, pairs)
    return {"ok": True}


@router.get("/api/admin/profiles/{profile_id}/browse-filters")
def get_browse_filters(profile_id: str):
    if profiles.get_profile(profile_id) is None:
        raise HTTPException(404, "profile not found")
    pairs = profiles.get_browse_filters(profile_id)
    return [{"platform": p, "age_rating": a} for p, a in pairs]


class TimeWindowsIn(BaseModel):
    # [{"day_of_week": 0-6(월=0), "start_minute": 0-1439, "end_minute": 1-1440(24:00)}, ...] - 시작 > 끝이면 다음 날로 넘어가는 구간
    windows: list[dict]


@router.put("/api/admin/profiles/{profile_id}/time-windows")
def set_time_windows(profile_id: str, body: TimeWindowsIn):
    """리더(회차 페이지)만 막는 접속 가능 시간대. 빈 목록이면 제한 없음. 자정을 넘기는 구간은 두 요일로 나눠 저장한다."""
    if profiles.get_profile(profile_id) is None:
        raise HTTPException(404, "profile not found")
    try:
        windows = time_restrictions.validate_windows(body.windows)
    except time_restrictions.InvalidTimeWindow as e:
        raise HTTPException(400, str(e))
    time_restrictions.set_time_windows(profile_id, windows)
    return {"ok": True}


@router.get("/api/admin/profiles/{profile_id}/time-windows")
def get_time_windows(profile_id: str):
    if profiles.get_profile(profile_id) is None:
        raise HTTPException(404, "profile not found")
    return time_restrictions.get_time_windows(profile_id)


class SeriesIdsIn(BaseModel):
    series_ids: list[str]


@router.get("/api/admin/profiles/{profile_id}/blocked-series")
def get_blocked_series(profile_id: str):
    if profiles.get_profile(profile_id) is None:
        raise HTTPException(404, "profile not found")
    return sorted(profiles.get_blocked_series_ids(profile_id))


@router.put("/api/admin/profiles/{profile_id}/blocked-series")
def set_blocked_series(profile_id: str, body: SeriesIdsIn):
    if profiles.get_profile(profile_id) is None:
        raise HTTPException(404, "profile not found")
    profiles.set_blocked_series(profile_id, body.series_ids)
    # 차단한 시리즈의 대기 요청은 처리된 것이다.
    for series_id in body.series_ids:
        access_requests.delete_request(profile_id, series_id)
    return {"ok": True}


@router.put("/api/admin/profiles/{profile_id}/allowed-series")
def set_allowed_series(profile_id: str, body: SeriesIdsIn):
    if profiles.get_profile(profile_id) is None:
        raise HTTPException(404, "profile not found")
    profiles.set_allowed_series(profile_id, body.series_ids)
    # 승인된 시리즈에 대한 대기중 요청은 더 이상 의미가 없으니 정리한다.
    for series_id in body.series_ids:
        access_requests.delete_request(profile_id, series_id)
    return {"ok": True}


@router.get("/api/admin/profiles/{profile_id}/allowed-series")
def get_allowed_series(profile_id: str):
    if profiles.get_profile(profile_id) is None:
        raise HTTPException(404, "profile not found")
    return list(profiles.get_allowed_series_ids(profile_id))


@router.get("/api/admin/profiles/{profile_id}/requests")
def list_requests(profile_id: str):
    if profiles.get_profile(profile_id) is None:
        raise HTTPException(404, "profile not found")
    return access_requests.list_requests_for_profile(profile_id)


@router.post("/api/admin/profiles/{profile_id}/requests/{series_id}/reject")
def reject_request(profile_id: str, series_id: str):
    """요청을 거절한다. 기록을 지우므로 그 프로필은 나중에 다시 요청할 수 있다."""
    if profiles.get_profile(profile_id) is None:
        raise HTTPException(404, "profile not found")
    access_requests.delete_request(profile_id, series_id)
    return {"ok": True}


@router.post("/api/admin/profiles/{profile_id}/requests/{series_id}/block")
def block_request(profile_id: str, series_id: str):
    """요청을 거절하고 그 시리즈를 차단한다 - 둘러보기에 더 이상 나오지 않는다."""
    if profiles.get_profile(profile_id) is None:
        raise HTTPException(404, "profile not found")
    profiles.block_series(profile_id, series_id)
    access_requests.delete_request(profile_id, series_id)
    return {"ok": True}


@router.get("/api/admin/profiles/{profile_id}/device-requests")
def list_device_requests(profile_id: str):
    if profiles.get_profile(profile_id) is None:
        raise HTTPException(404, "profile not found")
    return profile_devices.list_pending_requests(profile_id)


@router.post("/api/admin/profiles/{profile_id}/device-requests/{device_id}/approve")
def approve_device_request(profile_id: str, device_id: str):
    """이미 최대 대수(2대)라면 가장 오래(안 쓴) 기기를 자동으로 교체하고 새 기기를 등록한다."""
    if profiles.get_profile(profile_id) is None:
        raise HTTPException(404, "profile not found")
    profile_devices.approve_request(profile_id, device_id)
    return {"ok": True}


@router.post("/api/admin/profiles/{profile_id}/device-requests/{device_id}/reject")
def reject_device_request(profile_id: str, device_id: str):
    """그 기기는 이제 신청 화면에서도 "거부됨" 상태로 표시되고, 다시 요청을 눌러도
    바로 거부됨으로 처리된다(관리자가 승인하면 언제든 뒤집을 수 있음)."""
    if profiles.get_profile(profile_id) is None:
        raise HTTPException(404, "profile not found")
    profile_devices.reject_request(profile_id, device_id)
    return {"ok": True}
