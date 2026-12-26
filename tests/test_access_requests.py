"""
app/access_requests.py 회귀 테스트.
"""

from app import access_requests as reqs
from app import profiles


def test_new_request_is_pending(library):
    """GIVEN 요청이 없을 때"""
    reqs.init_schema()
    assert reqs.get_request_status("p1", "s1") is None

    """WHEN 요청을 만들면"""
    reqs.create_request("p1", "s1")

    """THEN 대기중 상태가 된다"""
    assert reqs.get_request_status("p1", "s1") == reqs.STATUS_PENDING


def test_duplicate_request_is_not_created_twice(library):
    """GIVEN 대기중인 요청"""
    reqs.init_schema()
    assert reqs.create_request("p1", "s1") is True

    """WHEN 같은 (프로필, 시리즈)로 다시 요청하면 THEN 새로 만들지 않는다"""
    assert reqs.create_request("p1", "s1") is False


def test_deleted_request_can_be_made_again(library):
    """GIVEN 대기중인 요청"""
    reqs.init_schema()
    reqs.create_request("p1", "s1")

    """WHEN 관리자가 처리해 기록을 지우면(허용·거부)"""
    reqs.delete_request("p1", "s1")

    """THEN 기록이 없어져 다시 요청할 수 있다"""
    assert reqs.get_request_status("p1", "s1") is None
    assert reqs.create_request("p1", "s1") is True


def test_old_rejected_records_move_to_the_blocked_list(library):
    """GIVEN 예전 버전이 남긴 "거부됨" 기록과 대기중 요청"""
    profiles.init_schema()
    reqs.init_schema()
    reqs.import_all([
        {"profile_id": "p1", "series_id": "old", "status": "rejected", "requested_at": "t"},
        {"profile_id": "p1", "series_id": "waiting", "status": "pending", "requested_at": "t"},
    ])

    """WHEN 옮기면(서버 시작 때)"""
    reqs.move_rejected_to_blocked()

    """THEN 거부 건만 차단 목록으로 옮겨지고 대기 요청은 남는다. 두 번 해도 같다"""
    reqs.move_rejected_to_blocked()
    assert profiles.get_blocked_series_ids("p1") == {"old"}
    assert [r["series_id"] for r in reqs.list_requests_for_profile("p1")] == ["waiting"]


def test_list_requests_for_profile(library):
    """GIVEN 한 프로필에 요청이 여러 개 있을 때"""
    reqs.init_schema()
    reqs.create_request("p1", "s1")
    reqs.create_request("p1", "s2")

    """WHEN 그 프로필의 요청 목록을 조회하면"""
    items = reqs.list_requests_for_profile("p1")

    """THEN 둘 다 나오고, 다른 프로필 요청은 안 섞인다"""
    assert {item["series_id"] for item in items} == {"s1", "s2"}
    assert reqs.list_requests_for_profile("p2") == []
