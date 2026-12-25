"""
공유 프로필 전용 "둘러보기"(연령 필터 통과했지만 아직 허용 안 된 시리즈) + "보여주세요"
요청 제출 라우트. 관리자에게는 의미가 없는 개념이라(관리자는 항상 전체를 다 보므로),
profile이 없는 요청(관리자)은 전부 404로 처리한다.
"""

from fastapi import APIRouter, HTTPException, Request

from .. import access_control, access_requests, catalog, covers, discord_notify, profiles, services

router = APIRouter()


def _require_profile(request: Request) -> dict:
    profile = access_control.get_profile(request)
    if profile is None:
        raise HTTPException(404, "browse is only available for shared profiles")
    return profile


@router.get("/api/browse")
def browse(request: Request):
    """
    이 프로필의 연령 필터(platform, age_rating)를 통과하면서 아직 허용 목록에는 없는
    시리즈들을 반환한다. 표지/제목/요청 상태만 포함하고, 회차/진행률 등 실제 콘텐츠
    관련 정보는 전혀 포함하지 않는다(둘러보기는 미리보기일 뿐, 실제로 읽는 건
    허용된 뒤에만 가능해야 하므로).
    """
    profile = _require_profile(request)
    allowed_ids = profiles.get_allowed_series_ids(profile["id"])

    result = []
    blocked_ids = profiles.get_blocked_series_ids(profile["id"])
    for series in catalog.get_series_map().values():
        if series["id"] in allowed_ids:
            continue
        if not profiles.is_browsable(series, profile["id"], blocked_ids):
            continue

        status = access_requests.get_request_status(profile["id"], series["id"])
        result.append(
            {
                "id": series["id"],
                "platform": series["platform"],
                "title": series["title"],
                "cover_url": covers.cover_url(series, access_control.profile_path_prefix(profile)),
                "request_status": status,  # None | "pending"
            }
        )
    result.sort(key=lambda item: (item["platform"], item["title"]))
    return result


@router.post("/api/browse/{series_id}/request")
async def request_access(series_id: str, request: Request):
    """
    "보여주세요" 버튼. 이미 허용된 시리즈이거나 둘러보기에 나오지 않는 시리즈면 막는다.
    """
    profile = _require_profile(request)

    if series_id in profiles.get_allowed_series_ids(profile["id"]):
        raise HTTPException(400, "already allowed")

    series = catalog.get_series(series_id)
    # 연령 필터를 통과하지 않거나 차단한 시리즈는 둘러보기에도 안 보이므로, ID를 알아도 요청할 수 없다(있는지조차
    # 알리지 않도록 없는 시리즈와 같은 404).
    if not series or not profiles.is_browsable(series, profile["id"]):
        raise HTTPException(404, "series not found")

    # 이미 대기 중인 요청을 다시 보내면 새로 만들지 않으므로 알림도 보내지 않는다(같은 알림이 반복되지 않게)
    if access_requests.create_request(profile["id"], series_id):
        services.spawn_background(
            discord_notify.send(f"📬 '{profile['name']}' 프로필이 '{series['title']}' 공개를 요청했습니다.")
        )
    return {"ok": True}
