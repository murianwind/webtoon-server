"""
네트워크 드라이브 연결 상태 조회. 관리자 전용이며 원격 경로 같은 마운트 정보는 내보내지 않는다.
"""

from fastapi import APIRouter, Depends

from .. import access_control, storage_status

router = APIRouter(dependencies=[Depends(access_control.require_admin)])


@router.get("/api/storage-status")
def read_storage_status():
    return {"drives": storage_status.snapshot()}
