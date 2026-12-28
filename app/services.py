"""
여러 라우터(app/routers/*.py)가 공유하는 백그라운드 작업/헬퍼 로직을 모아둔 모듈.
라우트 정의는 여기 없다 - "여러 도메인에서 같이 쓰는 것"만 담당하는 게 이 파일의 유일한
책임이다(라우트별 세부 동작은 각 라우터 파일에 있음).

이름 앞에 밑줄이 없는 함수/상수는 다른 모듈에서도 쓰는 공개 API, 밑줄이 붙은 건 이
파일 안에서만 쓰는 내부 구현이다.
"""

import asyncio
import concurrent.futures
import logging
import os
import re
from datetime import datetime, timedelta, timezone

from croniter import croniter

from . import catalog, chapter_gaps, covers, db, overlap, scan

log = logging.getLogger("webtoon-server")

# 외부(디스코드 등)에 공개되는 URL을 만들 때 쓰는 기준 주소. 예: https://your-domain.example.com
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")

# 라이브러리 자동 재스캔 주기(초). 기본 2시간. 0 이하로 설정하면 자동 재스캔을 끈다.
RESCAN_INTERVAL_SECONDS = int(os.environ.get("RESCAN_INTERVAL_SECONDS", "7200"))

# RESCAN_INTERVAL_SECONDS와 별개의 추가 옵션 - 특정 시각에(예: 새벽에만) 재스캔하고
# 싶을 때 쓴다. 값이 순수 숫자면 RESCAN_INTERVAL_SECONDS와 똑같이 "몇 초 간격"으로
# 해석하고, 숫자가 아니면 크론(cron) 표현식으로 해석해서 그 일정에 맞춰 실행한다.
# 비워두면(기본값) 기존 RESCAN_INTERVAL_SECONDS만 그대로 쓴다 - 기존 배포에 영향 없음.
RESCAN_SCHEDULE = os.environ.get("RESCAN_SCHEDULE", "").strip()

BACKUP_VERSION = 3  # v2부터 read_chapters, v3부터 공유 프로필 전체(프로필/허용목록/
# 진행률/설정/시간대/요청내역) 포함

SERIES_SCAN_TIMEOUT_SECONDS = int(os.environ.get("SERIES_SCAN_TIMEOUT_SECONDS", "30"))

# SLOW_PLATFORMS(rclone 등 원격 마운트)는 콜드 리드 하나가 30초를 넘기는 일이 흔해서,
# 로컬과 같은 타임아웃을 쓰면 "정말 멈춘 것"과 "그냥 좀 느린 것"을 구분 못 하고 항목
# 하나 느리다는 이유로 그 플랫폼의 남은 스캔을 전부 포기해버리는 일이 잦아진다.
# 원격 마운트에는 훨씬 넉넉한 시간을 따로 준다(필요하면 환경변수로 조정 가능).
SLOW_PLATFORM_SCAN_TIMEOUT_SECONDS = int(os.environ.get("SLOW_PLATFORM_SCAN_TIMEOUT_SECONDS", "120"))


def scan_timeout_for(platform: str) -> int:
    return SLOW_PLATFORM_SCAN_TIMEOUT_SECONDS if scan.is_slow_platform(platform) else SERIES_SCAN_TIMEOUT_SECONDS

# SLOW_PLATFORMS(네트워크 드라이브)로 지정된 플랫폼의 파일 I/O는 이 전용 스레드풀로만
# 보낸다. asyncio.to_thread()가 쓰는 기본 스레드풀은 앱 전체가 공유하는 자원이라, 응답
# 없는 네트워크 호출 하나가 스레드를 계속 붙잡고 있으면(타임아웃으로 "기다리는 걸
# 포기"해도 그 스레드 자체는 여전히 멈춰있을 수 있음) 그 풀을 나눠 쓰는 로컬 파일
# 읽기까지 차례를 못 받아 전체 서비스가 느려진다. 완전히 분리된 풀을 쓰면, 네트워크
# 쪽이 전부 막혀버려도 로컬 쪽 작업은 전혀 영향을 안 받는다.
_NETWORK_IO_WORKERS = int(os.environ.get("NETWORK_IO_WORKERS", "4"))
_network_executor = concurrent.futures.ThreadPoolExecutor(
    max_workers=_NETWORK_IO_WORKERS, thread_name_prefix="network-io"
)


async def run_platform_io(platform: str, func, *args):
    """
    platform이 SLOW_PLATFORMS(네트워크 드라이브)면 격리된 전용 스레드풀로, 아니면
    평소처럼 asyncio.to_thread()(기본 스레드풀)로 보낸다.
    """
    if scan.is_slow_platform(platform):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_network_executor, func, *args)
    return await asyncio.to_thread(func, *args)


def chapter_number_part(label: str) -> str:
    """라벨에서 부제/덧붙임을 떼고 회차 번호 부분만 반환한다(목록 카드의 "1화/32화" 표시용).

    라벨은 "[번호 앞 부제] N화 [뒤 부제]" 형태라서(예: "Extra story 1화", "100화 아스라이
    스러지는"), 첫 "N화"까지가 번호 부분이다. "N화"가 없는 라벨("프롤로그", "Ep 1-1. BRAVE
    MAN")은 통째로가 번호 부분이다. 예전에는 번호와 부제 사이의 " · "를 기준으로 잘랐지만,
    이제 라벨에 구분점이 없으므로 번호 패턴으로 찾는다.
    """
    match = re.match(r".*?\d+화", label)
    return match.group(0) if match else label


def resolve_read_index(chapters: list, prog: dict | None) -> int:
    """
    저장된 진행률(prog)의 chapter_id가 "지금" 스캔 결과에서 몇 번째 위치인지 다시 찾는다.
    (레거시 마이그레이션과 "현재 읽는 중" 위치 판단에만 쓰인다 - 읽음/안읽음 자체는 이제
    회차별 명시 기록(read_chapters)으로 판단하므로 인덱스 밀림 문제에서 자유롭다.)
    """
    if not prog:
        return -1
    for i, chapter in enumerate(chapters):
        if chapter["id"] == prog["chapter_id"]:
            return i
    return -1  # 저장된 회차가 더 이상 없으면(파일 삭제 등) 진행 없음으로 취급


def reading_chapter(chapters: list, prog: dict | None) -> dict | None:
    """지금 읽고 있는 회차(이어보기 위치가 가리키는 회차)를 돌려준다. 없으면 None.

    회차 목록(사이드바)의 "읽는 중" 표시와 목록 화면의 "읽는 중" 필터가 같은 판단을 쓰도록 이 한
    곳에서만 정한다 - 따로 판단하다가 사이드바는 "읽는 중"인데 필터에는 안 나오는 어긋남이 있었다.

    "읽고 있다"로 보지 않는 경우 둘:
      - 저장된 위치의 회차가 지금 목록에 없을 때(파일 이름이 바뀌어 옛 ID를 가리킴)
      - 그 회차를 끝까지 읽은 상태(PAGE_FINISHED_SENTINEL)일 때. 완독 처리는 포인터가 그 회차를
        가리킨 채로 남으므로, 이걸 걸러내지 않으면 마지막 화를 완독한 뒤에도(또는 새 화가 추가돼도)
        완독된 회차가 계속 "읽는 중"으로 보이게 된다.
    읽음 기록과는 무관하다: 이미 읽음 처리된 회차라도 다시 열어서 보는 중이면 "읽고 있는" 것이다.
    """
    index = resolve_read_index(chapters, prog)
    if index < 0 or prog["page_index"] >= db.PAGE_FINISHED_SENTINEL:
        return None
    return chapters[index]


def resume_chapter_index(chapters: list, prog: dict | None) -> int:
    """시리즈를 열었을 때(continue) 열릴 회차의 위치. 진행률이 없으면 첫 회차, 끝까지 읽은 회차는 이어지는 다음
    회차가 있으면 그 회차, 없으면(마지막 화, 회차 번호가 건너뛰기 직전 회차) 그 회차 자신이다."""
    index = resolve_read_index(chapters, prog)
    if index < 0:
        return 0
    finished = prog["page_index"] >= db.PAGE_FINISHED_SENTINEL
    return index + 1 if finished and chapter_gaps.continues_after(chapters, index) else index


def unread_only_detached(chapters: list, prog: dict | None, read_ids: set) -> bool:
    """안 읽은 회차가 남아 있고, 그게 전부 이어보기 위치보다 뒤에서 끊긴 구간(chapter_gaps)에 있으면 True.

    목록 카드의 안 읽은 회차 수 배지를 무채색으로 그리는 기준이다. 이어서 읽을 회차가 하나라도 남아 있으면
    False - 끊긴 회차가 같이 남아 있어도 이어 읽을 게 있으니 평소 색을 쓴다. 사이드바가 연하게 칠하는 기준
    (이어보기 구간보다 뒤)과 같은 판단이다.
    """
    unread_indexes = [i for i, chapter in enumerate(chapters) if chapter["id"] not in read_ids]
    if not unread_indexes:
        return False
    segments = chapter_gaps.segment_numbers(chapters)
    resume_segment = segments[resume_chapter_index(chapters, prog)]
    return all(segments[i] > resume_segment for i in unread_indexes)


def stopped_at_gap_chapter(chapters: list, prog: dict | None) -> dict | None:
    """회차 번호가 건너뛰기 직전 회차(chapter_gaps)를 끝까지 읽고 멈춘 상태면 그 회차를 돌려준다. 아니면 None.

    이 상태에서 시리즈를 열면(continue) 다음 구간이 아니라 이 회차가 열리므로, 목록 카드의 "N화"도 이 회차를
    적어야 눌렀을 때와 어긋나지 않는다. 마지막 회차를 다 읽은 경우는 여기에 해당하지 않는다(완독).
    """
    index = resolve_read_index(chapters, prog)
    if index < 0 or prog["page_index"] < db.PAGE_FINISHED_SENTINEL or index == len(chapters) - 1:
        return None
    return None if chapter_gaps.continues_after(chapters, index) else chapters[index]


def migrate_legacy_progress_if_needed(series_id: str, chapters: list, prog: dict | None) -> None:
    """
    예전 버전은 "몇 번째 회차까지 읽었다"는 단일 커서(chapter_index)만 저장했다. 그 방식은
    나중에 빠졌던 회차가 사이사이에 채워지면, 그 순간의 커서보다 앞이라는 이유만으로 실제로는
    한 번도 안 본 회차까지 "이미 읽음"으로 잘못 취급해버리는 문제가 있었다. 그래서 회차별로
    명시적으로 기록하는 방식(read_chapters)으로 바꿨는데, 기존에 이미 진행률이 쌓여있던
    사용자의 데이터가 갑자기 전부 안읽음으로 보이면 안 되니, 최초 1회만 예전 커서를 기준으로
    read_chapters를 채워 넣어 자연스럽게 이어지게 한다.
    """
    # 시리즈마다 한 번만 한다. "읽음 기록이 비어 있는지"만 보면 나중에 회차를 전부 안 읽음으로 돌렸을 때 다시 실행돼서
    # 안 읽은 앞 회차들이 읽음으로 바뀌었다 - 그래서 한 번 판단한 시리즈는 표시를 남긴다(db.legacy_progress_migrated).
    if db.is_legacy_progress_migrated(series_id):
        return
    if prog and not db.get_read_chapter_ids(series_id):
        idx = resolve_read_index(chapters, prog)
        if idx < 0:
            return  # 가리키는 회차가 지금 목록에 없다 - 다시 나타나면 그때 옮길 수 있게 표시를 남기지 않는다
        if prog["page_index"] >= db.PAGE_FINISHED_SENTINEL:
            ids_to_mark = [chapter["id"] for chapter in chapters[: idx + 1]]
        else:
            ids_to_mark = [chapter["id"] for chapter in chapters[:idx]]
        db.mark_chapters_read(series_id, ids_to_mark)
    db.mark_legacy_progress_migrated(series_id)


def log_scan_result(prefix: str, series_map: dict, chapters_map: dict, added: int | None = None, removed: int | None = None) -> None:
    if added is None:
        log.info(f"{prefix} - 시리즈 {len(series_map)}개, 회차 {len(chapters_map)}개")
    elif added or removed:
        log.info(f"{prefix} - 시리즈 {len(series_map)}개 (신규 {added}, 제거 {removed}), 회차 {len(chapters_map)}개")
    else:
        log.info(f"{prefix} - 변경 없음 (시리즈 {len(series_map)}개, 회차 {len(chapters_map)}개)")


def _advance_generator(gen):
    """제너레이터를 한 칸 진행시켜서 다음 값을 반환하거나, 끝났으면 None을 반환한다.
    스레드에서 실행하기 위한 평범한 동기 함수(제너레이터 자체는 동기 코드이므로)."""
    return next(gen, None)


# ── 스캔 범위(scope): "fast"=로컬 플랫폼, "slow"=SLOW_PLATFORMS(네트워크 드라이브), "all"=둘 다 ──
# 다운로드는 로컬 폴더에 떨어지고 아카이빙만 네트워크 드라이브로 옮기므로, 외부 연동(webtoon-manager)이 "로컬만 훑어라"고 시킬 수 있어야
# 30분짜리 네트워크 스캔이 도는 동안에도 다운로드 리포트가 기다리는 로컬 스캔은 몇 분 안에 끝난다. 두 범위는 서로 다른 레인(lane)으로 동시에 돈다.
SCAN_LANES = ("fast", "slow")
SCAN_SCOPES = SCAN_LANES + ("all",)


def lanes_for(scope: str) -> tuple[str, ...]:
    """범위가 실제로 돌리는 레인들 — all은 두 레인 모두."""
    return SCAN_LANES if scope == "all" else (scope,)


def platforms_in_scope(scope: str) -> list[str]:
    """이 범위가 훑는 플랫폼 폴더들(스캔 순서: 로컬 먼저). fast는 SLOW_PLATFORMS가 아닌 것, slow는 SLOW_PLATFORMS인 것."""
    return _filter_platforms(scan.list_platforms_in_scan_order(), scope)


def _filter_platforms(platforms: list[str], scope: str) -> list[str]:
    if scope == "all":
        return platforms
    return [p for p in platforms if scan.is_slow_platform(p) == (scope == "slow")]


async def _scan_platforms_impl(lane: str, platforms: list[str]) -> None:
    """
    주어진 플랫폼을 하나씩 스캔한다(한 레인 안에서는 순서대로). 플랫폼 안에서도
    "폴더 구조를 전부 훑고 나서 하나씩 스캔"이 아니라 "폴더 하나를 발견하는 즉시 그
    자리에서 스캔해서 반영"하는 스트리밍 방식이다 - 네트워크 드라이브에 폴더가 아주
    많으면 "폴더 구조 전체를 훑는 것" 자체가 오래 걸릴 수 있는데, 그걸 다 기다렸다가
    스캔을 시작하면 첫 결과가 나오기까지도 그만큼 오래 걸리기 때문이다.

    시리즈 하나(정확히는 "다음 항목을 찾는 것")가 응답 없이 멈춰버리면 시간 제한을 걸어
    포기하고 그 플랫폼의 나머지는 다음 재스캔에서 이어서 시도한다. (이 시간 제한은
    asyncio 쪽에서 "기다리는 걸 그만두는" 것이라, 정말로 응답이 안 오는 네트워크 호출
    자체는 스레드 안에서 계속 멈춰있을 수 있다 - 그래서 네트워크 플랫폼의 파일 I/O는
    run_platform_io()로 로컬과 격리된 전용 스레드풀에 보내서, 이런 일이 반복돼도 로컬
    플랫폼 작업까지 덩달아 느려지지 않게 한다.)
    범위를 좁혀 스캔해도 다른 범위의 플랫폼은 건드리지 않는다(정리는 플랫폼 단위로만 한다).
    """
    log.info(f"'{lane}' 레인 스캔 시작: {platforms}")
    for platform in platforms:
        gen = scan.iter_platform_series_streaming(platform)
        seen_ids = set()
        seen_refs = set()
        completed = False
        item_timeout = scan_timeout_for(platform)
        while True:
            try:
                item = await asyncio.wait_for(
                    run_platform_io(platform, _advance_generator, gen),
                    timeout=item_timeout,
                )
            except asyncio.TimeoutError:
                log.warning(
                    f"'{platform}' 탐색 중 한 항목이 {item_timeout}초를 넘겨 "
                    f"이번 스캔은 여기서 중단 (마운트 상태 확인 필요, 다음 재스캔에서 처음부터 재시도됨)"
                )
                break
            except scan.PlatformWalkIncomplete as e:
                # 찾은 시리즈는 모두 반영됐지만 못 읽은 폴더가 있다. 그 폴더 아래의 기존 시리즈·폴더 목록만 남기고 나머지는 평소처럼
                # 정리한다(lost+found처럼 늘 못 읽는 폴더가 하나 있어도 지운 시리즈가 정리되게). 위치를 모르면 정리하지 않는다.
                if e.unreadable_refs is None:
                    log.warning(f"{e} - 이번 스캔은 정리(목록에서 빼기)를 하지 않습니다. 폴더 권한·마운트 상태를 확인하세요")
                    break
                kept_refs = catalog.folder_refs_under(platform, e.unreadable_refs)
                seen_refs.update(kept_refs)
                seen_ids.update(scan.make_id(platform, ref) for ref in kept_refs)
                log.warning(f"{e} - 그 폴더 아래 기존 시리즈 {len(kept_refs)}개는 그대로 둡니다. 폴더 권한·마운트 상태를 확인하세요")
                completed = True
                break
            except Exception:
                log.exception(f"'{platform}' 탐색 중 오류 발생 - 이번 스캔은 여기서 중단")
                break
            if item is None:
                completed = True  # 이 플랫폼은 끝까지 다 훑었음(중단이 아니라)
                break
            series_ref, series_entry, chapters_map = item
            seen_refs.add(series_ref)  # 이번 스캔에서 발견된 폴더 기록(완주 시 정리용)
            catalog.add_platform_folder_ref(platform, series_ref)  # 목록엔 추가만(교체 아님)
            if series_entry is scan.SERIES_READ_FAILED:
                # 폴더는 있는데 이번에 읽지 못했다 - 기존 항목을 그대로 두도록 정리 대상에서 뺀다
                seen_ids.add(scan.make_id(platform, series_ref))
                continue
            if series_entry:  # 실제로 스캔에 성공한 경우만 카탈로그에 반영(제외된 폴더도 포함됨 -
                # "제외"는 이제 스캔 자체를 막는 게 아니라 excluded 플래그만 남기고, 관리자
                # 메인 목록(list_series)에서 그 플래그를 보고 걸러내는 방식으로 바뀌었다)
                catalog.add_series(series_entry, chapters_map)
                seen_ids.add(series_entry["id"])

        # 이번 스캔에서 다시 나타나지 않은(삭제되었거나 새로 제외된) 기존 시리즈/폴더
        # 목록은 정리. 중간에 타임아웃/오류로 멈췄다면 seen_ids/seen_refs가 이번에
        # 실제로 확인된 것까지만 담고 있어서, 아직 못 훑은 뒷부분까지 정리해버리면
        # 안 되므로, 끝까지 완주했을 때만(completed) 안전하게 정리한다.
        if completed:
            catalog.prune_platform_series(platform, seen_ids)
            catalog.prune_platform_folder_refs(platform, seen_refs)
        log.info(f"  - '{platform}' 스캔 완료 (시리즈 {len(seen_ids)}개, 폴더 발견 즉시 반영됨)")


async def _run_lane(lane: str) -> None:
    """레인 하나의 스캔 한 번: 플랫폼 목록(폴더 이름)은 전부 다시 읽어 기록하고, 이 레인의 플랫폼만 훑는다."""
    all_platforms, listing_complete = await asyncio.to_thread(scan.list_platforms_with_status)
    # 폴더 이름만 훑는 거라 거의 즉시 끝남 - 실제 시리즈 스캔이 끝나기 전에 먼저 기록해둬서,
    # 프론트엔드가 "이런 플랫폼이 있다"를 미리 보여줄 수 있게 한다(플랫폼 필터 탭 등). 범위와 상관없이 전체 목록이다.
    catalog.set_known_platforms(all_platforms)
    # 지우거나 이름을 바꾼 플랫폼의 시리즈는 그 플랫폼을 다시 훑을 일이 없어 계속 남았다. 목록을 빠짐없이 읽었을 때만
    # 정리한다. 목록이 통째로 비면(마운트가 잠깐 빠진 경우 등) 전부 지우는 대신 다음 스캔을 기다린다.
    if listing_complete and all_platforms:
        for platform in catalog.prune_missing_platforms(all_platforms):
            log.info(f"라이브러리에 '{platform}' 플랫폼 폴더가 없어 그 시리즈를 목록에서 정리했습니다")
    await _scan_platforms_impl(lane, _filter_platforms(all_platforms, lane))


# ── 스캔은 레인마다 한 번에 하나만: 진행 중에 같은 레인이 또 요청되면(수동/자동 재스캔, 외부 연동) 그 스캔에 합류한다 ──
# 네트워크 드라이브는 한 번 훑는 데 15~30분이 걸릴 수 있어서, 같은 폴더를 겹쳐서 훑는 것은 낭비일 뿐 아니라 서로 느리게 만든다.
# 스캔은 별도 작업(task)으로 돌리고 요청은 그 결과를 기다리기만 한다(shield) — 요청이 끊겨도(연결 끊김 등) 스캔은 계속된다.
_lane_tasks: dict[str, asyncio.Task | None] = {lane: None for lane in SCAN_LANES}
_lane_finished_at: dict[str, str | None] = {lane: None for lane in SCAN_LANES}


def is_scan_running(scope: str = "all") -> bool:
    """이 범위의 레인 중 하나라도 도는 중인가."""
    return any(_lane_tasks[lane] is not None and not _lane_tasks[lane].done() for lane in lanes_for(scope))


def last_scan_finished_at(scope: str = "all") -> str | None:
    """이 범위에서 가장 최근에 끝난 스캔의 종료 시각(ISO, UTC). 서버가 시작한 뒤 한 번도 끝나지 않았으면 None."""
    finished = [t for lane in lanes_for(scope) if (t := _lane_finished_at[lane])]
    return max(finished) if finished else None


def scan_lane_status() -> dict[str, dict]:
    """외부 연동에 돌려주는 레인별 상태: 도는 중인지, 마지막 종료 시각, 이 레인이 훑는 플랫폼."""
    return {
        lane: {"running": is_scan_running(lane), "last_scan_finished_at": _lane_finished_at[lane], "platforms": platforms_in_scope(lane)}
        for lane in SCAN_LANES
    }


_background_tasks: set[asyncio.Task] = set()  # create_task가 돌려준 작업은 참조를 들고 있어야 끝나기 전에 사라지지 않는다


def _on_background_done(task: asyncio.Task) -> None:
    _background_tasks.discard(task)
    if not task.cancelled() and task.exception() is not None:  # 아무도 기다리지 않는 작업이라 안 남기면 "확인되지 않은 예외" 경고로만 묻힌다
        log.error("백그라운드 작업 중 오류 발생", exc_info=task.exception())


def spawn_background(coro) -> None:
    """기다리는 쪽이 없는 백그라운드 작업을 띄운다. 이벤트 루프는 작업을 약한 참조로만 들고 있어서, asyncio.create_task의
    반환값을 버리면 끝나기 전에 작업이 사라질 수 있다 - 여기서 참조를 끝날 때까지 들고 있고, 오류는 로그로 남긴다."""
    task = asyncio.ensure_future(coro)
    _background_tasks.add(task)
    task.add_done_callback(_on_background_done)


def _on_lane_done(lane: str, task: asyncio.Task) -> None:
    _lane_finished_at[lane] = datetime.now(timezone.utc).isoformat()
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:  # 아무도 결과를 기다리지 않는 백그라운드 스캔의 오류도 흔적을 남긴다(확인하지 않은 예외 경고 방지)
        log.error(f"'{lane}' 레인 재스캔 중 오류 발생", exc_info=error)
        return  # 오류로 끝난 스캔은 결과가 불완전하니 후처리를 예약하지 않는다
    # 스캔 뒤 후처리(커버·겹침 사전계산)는 시작한 경로(수동/자동/초기/외부 연동)와 상관없이 여기서 한 번에 예약한다. 예전에는
    # 경로마다 따로 불러서, 외부 연동(start_background_scan)만 후처리를 건너뛰었다.
    spawn_background(_precompute_after_scan())


def _start_lane(lane: str) -> asyncio.Task:
    if not is_scan_running(lane):
        task = asyncio.ensure_future(_run_lane(lane))
        task.add_done_callback(lambda t, lane=lane: _on_lane_done(lane, t))
        _lane_tasks[lane] = task
    return _lane_tasks[lane]


async def scan_platforms(scope: str = "all") -> tuple[dict, dict]:
    """범위의 레인들을 스캔하고(이미 도는 레인에는 합류) 모두 끝나면 카탈로그를 돌려준다. 한 레인이 오류로 끝나면 다른 레인은 계속 돌고 오류는 그대로 올라간다."""
    await asyncio.shield(asyncio.gather(*(_start_lane(lane) for lane in lanes_for(scope))))
    return catalog.get_series_map(), catalog.get_chapters_map()


def reapply_excluded_flags() -> None:
    """카탈로그에 이미 있는 시리즈의 excluded 플래그를 지금 제외 목록에 맞춘다(디스크를 읽지 않는다)."""
    excluded_ids = {scan.make_id(platform, ref) for platform, ref in db.get_excluded_series()}
    for series_id, series in catalog.get_series_map().items():
        series["excluded"] = series_id in excluded_ids


async def scan_all_platforms_incrementally() -> tuple[dict, dict]:
    """라이브러리 전체를 스캔한다(로컬·네트워크 레인 모두). 이미 스캔 중이면 새로 시작하지 않고 그 스캔이 끝나기를 기다려 같은 결과를 받는다."""
    return await scan_platforms("all")


def start_background_scan(scope: str = "all") -> bool:
    """범위의 스캔을 시작하고 기다리지 않고 돌아온다. 레인을 하나라도 새로 시작했으면 True, 모두 이미 돌고 있었으면 False(진행 중인 스캔이 그대로 계속된다)."""
    started = False
    for lane in lanes_for(scope):
        if not is_scan_running(lane):
            _start_lane(lane)
            started = True
    return started


_global_precompute_lock = asyncio.Lock()


async def _run_precompute(cover_work) -> None:
    """겹침 계산과 커버 생성(어떤 형태든)을 절대 동시에, 그리고 이전 세대의 사전계산이
    아직 안 끝난 채로 다음 세대가 겹쳐 시작되지 않게 한다.

    overlap.py/precompute_covers 각자의 자체 락은 "같은 종류"의 중복 실행(예: 커버
    생성이 이미 돌고 있는데 커버 생성이 또 시작되는 것)만 막아준다. 하지만
    RESCAN_INTERVAL_SECONDS가 짧고 라이브러리가 크거나 rclone 같은 원격 마운트라
    한 번의 사전계산이 그 주기보다 오래 걸리면, "이전 재스캔의 커버 생성(Pillow)이
    아직 끝나기 전에 다음 재스캔의 겹침 계산(OpenCV)이 시작"되는 경우가 생긴다 -
    이러면 서로 다른 스레드에서 네이티브 이미지 처리 코드가 동시에 실행되는 것과
    똑같아서 세그폴트가 날 수 있다(실제로 이 문제로 배포 환경에서 몇 시간 뒤에
    크래시가 반복됐다).

    그래서 모든 사전계산(스캔 후 전체, 폴더 재포함 시 개별 커버)이 이 모듈 전체에 걸친
    단 하나의 락(_global_precompute_lock)을 공유한다. 이 함수는 폴더 재포함 같은 개별 작업용이라
    "지금 뭐든 사전계산이 진행 중이면 새로 시작하지 않고 조용히 건너뛴다" - 건너뛰어도 다음 스캔 때
    다시 시도되므로 실질적으로 누락되지 않는다. 스캔 후처리(_precompute_after_scan)는 건너뛰지 않고
    락을 기다린다(그 요청이 사라지면 새 시리즈가 후처리에서 빠지므로)."""
    if _global_precompute_lock.locked():
        return
    async with _global_precompute_lock:
        await _precompute_work(cover_work)


async def _precompute_work(cover_work) -> None:
    """락을 잡은 상태에서 부르는 사전계산 본체: 겹침 계산 다음에 cover_work."""
    if db.get_setting("overlap_precompute_enabled", "true") == "true":
        await overlap.precompute_overlaps()
    # 꺼져있어도 리더가 화를 열 때 실시간으로 그 자리에서 계산해서 캐싱하므로
    # (GET /api/chapters/{id}/overlap) 회차 겹침 건너뛰기 기능 자체는 계속 정상
    # 동작한다 - 이 설정은 순전히 "미리 계산해서 처음 열 때도 안 기다리게" 하는
    # 최적화만 끄는 것이다.
    await cover_work()


_post_scan_precompute_waiting = False


async def _precompute_after_scan() -> None:
    """겹침 계산(overlap, OpenCV)과 커버 생성(Pillow)을 순서대로 실행한다(스캔 후처리).

    레인(로컬/네트워크)마다 끝날 때 한 번씩 요청되는데, 락(_global_precompute_lock)을 다른 사전계산이 잡고 있다고
    요청을 버리면 그 레인의 새 시리즈가 후처리에서 빠진다. 그래서 개별 커버 작업(_run_precompute)처럼 건너뛰지 않고
    락이 풀릴 때까지 기다렸다가 돈다. 기다리는 요청이 이미 있으면 새 요청은 그 요청이 나중에 돌면서 함께 처리하므로
    합친다(여러 번 와도 한 번). 동시에 두 개가 도는 일은 없다.

    알려진 한계: 락을 기다리던 요청이 락을 얻기 전에 취소되면, 그 요청이 대신 처리하기로 한 합쳐진 요청도 함께 사라진다.
    취소는 서버를 종료하는 중에만 생기고 다음 스캔 때 다시 요청되므로 그대로 둔다(상태는 finally로 정리해서 이후
    요청은 정상적으로 돈다).
    """
    global _post_scan_precompute_waiting
    if _post_scan_precompute_waiting:
        return
    _post_scan_precompute_waiting = True
    started = False
    try:
        async with _global_precompute_lock:
            started = True
            _post_scan_precompute_waiting = False  # 지금부터는 이 실행이 못 보는 뒤늦은 요청이 새로 기다릴 수 있다
            await _precompute_work(precompute_covers)
    finally:
        if not started:  # 락을 얻기 전에 취소/실패한 경우에만(얻은 뒤에는 위에서 이미 내렸고, 그 사이 새 대기자를 지우면 안 된다)
            _post_scan_precompute_waiting = False


async def initial_scan() -> None:
    """서버 시작 시 백그라운드로 실행되는 첫 스캔."""
    log.info(f"라이브러리 스캔 시작 (경로: {scan.LIBRARY_ROOT}) - 백그라운드로 진행, 서버는 이미 요청을 받고 있음")
    try:
        series_map, chapters_map = await scan_all_platforms_incrementally()
        log_scan_result(f"라이브러리 스캔 완료 (경로: {scan.LIBRARY_ROOT})", series_map, chapters_map)
    except Exception:
        log.exception("초기 스캔 중 오류 발생")


def _rescan_schedule_is_plain_number(value: str) -> bool:
    return value.lstrip("-").isdigit()


def _cron_expressions(schedule: str) -> list[str]:
    """RESCAN_SCHEDULE을 ";"나 줄바꿈 기준으로 나눈 크론 표현식 목록(빈 항목은 버림)."""
    return [part.strip() for part in re.split(r"[;\n]", schedule) if part.strip()]


def is_rescan_enabled() -> bool:
    """자동 재스캔이 켜져 있는지. RESCAN_SCHEDULE이 비어있으면 RESCAN_INTERVAL_SECONDS
    기준(0 이하면 꺼짐)이고, RESCAN_SCHEDULE이 순수 숫자면 그 값 기준(역시 0 이하면
    꺼짐), 크론 표현식이면 항상 켜진 것으로 본다(끄고 싶으면 그냥 비워두면 됨)."""
    if not RESCAN_SCHEDULE:
        return RESCAN_INTERVAL_SECONDS > 0
    if _rescan_schedule_is_plain_number(RESCAN_SCHEDULE):
        return int(RESCAN_SCHEDULE) > 0
    return True


def seconds_until_next_rescan() -> float:
    """다음 재스캔까지 몇 초 남았는지 계산한다.

    RESCAN_SCHEDULE이 비어있으면 기존 그대로 RESCAN_INTERVAL_SECONDS를 쓴다(기존
    배포 동작에 전혀 영향 없음). RESCAN_SCHEDULE에 값이 있으면, 그 값이 순수
    숫자(예: "300")면 RESCAN_INTERVAL_SECONDS와 똑같이 "몇 초 간격"으로 해석하고,
    숫자가 아니면 크론 표현식(예: "0 3 * * *" = 매일 새벽 3시)으로 해석해서 다음
    실행 시각까지 남은 초를 돌려준다. 크론 표현식이 잘못됐으면 croniter가 예외를
    던지는데, 이건 호출하는 쪽(auto_rescan_loop)에서 잡아서 기본 주기로 대체한다(기본 주기가 0 이하면 자동 재스캔을 끈다).

    크론 표현식은 ";"나 줄바꿈으로 여러 개를 이어 쓸 수 있고, 그중 가장 가까운 다음 시각을
    쓴다. 크론 한 줄은 분 필드와 시 필드가 독립적으로 곱해져서 "00:40, 03:47, 06:55"처럼
    시각마다 분이 다른 일정은 한 줄로 못 쓰기 때문이다."""
    if not RESCAN_SCHEDULE:
        return RESCAN_INTERVAL_SECONDS
    if _rescan_schedule_is_plain_number(RESCAN_SCHEDULE):
        return int(RESCAN_SCHEDULE)
    now = datetime.now()
    next_time = min(croniter(expression, now).get_next(datetime) for expression in _cron_expressions(RESCAN_SCHEDULE))
    return max((next_time - now).total_seconds(), 1)


def describe_next_rescan(wait_seconds: float, now: datetime | None = None) -> str:
    """다음 자동 재스캔이 언제인지 사람이 읽기 좋은 한 줄로 만든다(로그용).

    일정 간격이 몇 시간씩일 수 있어서, 이 줄이 없으면 RESCAN_SCHEDULE이 제대로 읽혔는지
    알려면 첫 실행까지 한참 기다려야 한다."""
    now = now or datetime.now()
    next_time = now + timedelta(seconds=wait_seconds)
    hours, remainder = divmod(int(wait_seconds), 3600)
    minutes = remainder // 60
    if hours:
        waited = f"{hours}시간 {minutes}분"
    elif minutes:
        waited = f"{minutes}분"
    else:
        waited = "1분 미만"
    return f"다음 자동 재스캔: {next_time:%Y-%m-%d %H:%M} ({waited} 뒤)"


async def auto_rescan_loop() -> None:
    """RESCAN_SCHEDULE(설정했으면) 또는 RESCAN_INTERVAL_SECONDS 주기로 반복되는 자동
    재스캔 루프."""
    while True:
        try:
            wait_seconds = seconds_until_next_rescan()
        except Exception:
            # 크론 표현식이 잘못 입력된 경우 등 - 서버가 죽거나 재스캔이 아예 멈추면
            # 안 되니, 기본 주기로 대체해서 계속 동작하게 한다. 다만 기본 주기가 0 이하(끔)면
            # 대체할 주기가 없다 - 그대로 쓰면 대기 없이 재스캔이 무한 반복되므로 자동 재스캔을 끝낸다.
            if RESCAN_INTERVAL_SECONDS <= 0:
                log.exception(
                    f"RESCAN_SCHEDULE 값이 올바르지 않고({RESCAN_SCHEDULE!r}) "
                    f"RESCAN_INTERVAL_SECONDS가 {RESCAN_INTERVAL_SECONDS}라 자동 재스캔을 끕니다"
                )
                return
            log.exception(
                f"RESCAN_SCHEDULE 값이 올바르지 않아({RESCAN_SCHEDULE!r}) "
                f"기본 주기({RESCAN_INTERVAL_SECONDS}초)로 대체합니다"
            )
            wait_seconds = RESCAN_INTERVAL_SECONDS
        log.info(describe_next_rescan(wait_seconds))
        await asyncio.sleep(wait_seconds)
        try:
            old_ids = set(catalog.get_series_map().keys())
            series_map, chapters_map = await scan_all_platforms_incrementally()
            added = len(set(series_map.keys()) - old_ids)
            removed = len(old_ids - set(series_map.keys()))
            log_scan_result("자동 재스캔 완료", series_map, chapters_map, added, removed)
        except Exception:
            # 한 번 실패해도 다음 주기에 다시 시도 - 서버가 죽으면 안 됨
            log.exception("자동 재스캔 중 오류 발생 - 다음 주기에 재시도")


def _any_file_exists(paths) -> bool:
    return any(os.path.isfile(path) for path in paths)


async def ensure_cover_cached(series: dict) -> tuple[bytes, str] | None:
    """
    이 시리즈의 커버가 캐시에 없으면 지금 만들어서 캐시해두고, 결과를 반환한다
    (실패하거나 커버로 쓸 이미지가 아예 없으면 None). 실제 커버 응답 라우트와
    스캔 후 사전계산 작업이 이 로직을 그대로 공유해서 중복을 없앤다.

    캐시 유효성 판단 기준(source_mtime)은 스캔할 때 이미 계산해서 series["cover_mtime"]에
    저장해둔 값을 그대로 쓴다 - 예전에는 요청이 올 때마다(캐시가 이미 있어도) 파일
    존재 확인+mtime 조회를, cover.jpg가 없는 시리즈는 zip을 직접 열어서 목록까지 다시
    읽어야 했다. 시리즈가 많으면(특히 오랜만에 접속해서 한꺼번에 몰릴 때) 이 불필요한
    파일 작업들이 쌓여서 캐시가 있어도 몇 초씩 걸리는 원인이었다. 이제 캐시가 있으면
    파일시스템 접근이 전혀 없이 메모리 조회 한 번으로 끝난다.
    """
    series_id = series["id"]
    platform = series["platform"]
    source_mtime = series.get("cover_mtime", 0)

    cached = covers.get_cached_cover(series_id, source_mtime)
    if cached:
        # 정상 표지는 파일을 전혀 확인하지 않고 바로 쓴다. 1화 등이 없어 대신 만든 표지만, 건너뛴 회차가 다시
        # 생겼는지 확인한다(수정 시각이 같게 복구되면 캐시 키가 그대로라 그냥 두면 대체 표지가 계속 나간다).
        skipped = covers.cached_cover_skipped_paths(series_id)
        if not skipped or not await run_platform_io(platform, _any_file_exists, skipped):
            return cached
        covers.drop_cached_cover(series_id)

    cover_path = series.get("cover_path")
    if cover_path:
        return await run_platform_io(
            platform, covers.generate_and_cache_cover_from_file, series_id, source_mtime, cover_path
        )

    # 표지 파일이 없으면 1화 첫 페이지를 쓴다. 1화가 읽은 회차라 아카이빙 등으로 옮겨졌는데 서버 목록은 재스캔
    # 전이면 그 파일이 없으므로(표지 캐시는 서버를 재시작하면 비어 있다), 열 수 있는 첫 회차로 대신한다. 열 수
    # 있는 회차가 하나도 없으면 표지가 없는 것으로 본다(None). 재스캔이 돌면 cover_mtime이 바뀌어 새로 만들어진다.
    skipped_paths = []
    for chapter in series["chapters"]:
        try:
            names = await run_platform_io(platform, scan.list_zip_image_names, chapter["path"])
            if not names:
                return None
            return await run_platform_io(
                platform,
                covers.generate_and_cache_cover_from_zip,
                series_id, source_mtime, chapter["path"], names[0], tuple(skipped_paths),
            )
        except FileNotFoundError:
            skipped_paths.append(chapter["path"])  # 이 회차 파일이 이미 없다: 기억해 두고 다음 회차로
    return None


_cover_precompute_lock = asyncio.Lock()


async def precompute_one_cover_with_timeout(series: dict) -> None:
    """폴더 재포함 등으로 시리즈 하나만 커버를 미리 만들 때 쓴다. create_task로 띄우는
    독립 작업이라 타임아웃 없이 멈춰버리면 그 스레드가 계속 남게 되므로 시간 제한을 둔다."""
    timeout = scan_timeout_for(series["platform"])
    try:
        await asyncio.wait_for(ensure_cover_cached(series), timeout=timeout)
    except asyncio.TimeoutError:
        log.warning(f"커버 사전 생성이 {timeout}초를 넘겨 건너뜀: {series['id']} ({series['title']})")
    except Exception:
        log.exception(f"커버 사전 생성 실패: {series['id']}")


_refreshing_folders: set[tuple[str, str]] = set()


async def refresh_series_folder(platform: str, series_ref: str) -> bool:
    """시리즈 폴더 하나만 디스크에서 다시 읽어 카탈로그에 반영하고(성공하면 True), 표지 사전계산을
    이어서 띄운다. 폴더가 없거나 zip이 없으면 아무것도 바꾸지 않고 False.

    경합 처리:
      - 같은 폴더의 갱신이 이미 진행 중이면 겹쳐서 또 읽지 않는다(제외/포함 연타 시 네트워크
        드라이브 낭비 방지). 그 진행 중인 갱신이 결과를 반영한다.
      - 폴더를 읽는 동안 사용자가 제외 상태를 바꿨을 수 있으므로, 반영 직전에 최신 제외 목록으로
        excluded를 정한다. 이 판단과 반영 사이에 await가 없어 이벤트 루프 안에서 한 번에 끝난다.
      - 전체 스캔과 겹쳐도 같은 폴더를 각자 읽은 결과를 덮어쓸 뿐이라 안전하다(회차 ID는 파일명
        기준이라 갱신해도 읽던 위치/진행률은 그대로).
    """
    key = (platform, series_ref)
    if key in _refreshing_folders:
        return False
    _refreshing_folders.add(key)
    try:
        result = await run_platform_io(platform, scan.scan_single_series, platform, series_ref)
        if not result:
            return False
        series_entry, chapters_map = result
        series_entry["excluded"] = key in db.get_excluded_series()
        catalog.add_series(series_entry, chapters_map)
    finally:
        _refreshing_folders.discard(key)
    # 전체 재스캔과 같은 전역 락을 공유해서, 그쪽 커버 생성이 진행 중일 때 겹쳐 시작되지 않게 한다
    spawn_background(_run_precompute(lambda: precompute_one_cover_with_timeout(series_entry)))
    return True


async def refresh_series_folder_in_background(platform: str, series_ref: str) -> None:
    """응답을 기다리는 사람이 없는 갱신용. 실패해도 기존 카탈로그 항목은 그대로 두고 로그만 남긴다."""
    try:
        await refresh_series_folder(platform, series_ref)
    except Exception:
        log.exception(f"시리즈 폴더 백그라운드 갱신 실패(기존 정보 유지): {platform}/{series_ref}")


# 커버 사전 생성이 제한 시간을 넘긴 시리즈 ID. 다음 실행에서는 맨 뒤에 시도한다 - 늘 느린 시리즈 하나가 앞에 있으면
# 그 플랫폼의 나머지가 매번 건너뛰어진다.
_slow_cover_ids: set[str] = set()


async def precompute_covers() -> None:
    """
    재스캔 직후 호출되는 백그라운드 작업. 모든 시리즈의 커버를 미리 만들어서 캐시해둔다.
    이렇게 미리 만들어두지 않으면, 첫 방문자가 목록 화면을 열 때(특히 컨테이너를 막
    띄워서 캐시가 텅 빈 상태일 때) 화면에 보이는 섬네일 수십 개가 한꺼번에
    "읽기+디코딩+리사이즈+압축" 작업을 동시에 요청하게 되어 첫 로딩이 유난히 느려진다.
    이미 캐시된 건 곧바로 건너뛰므로(ensure_cover_cached가 먼저 확인), 스캔마다
    반복 호출해도 새로 생긴/바뀐 것만 실제로 작업한다.
    """
    if _cover_precompute_lock.locked():
        return
    async with _cover_precompute_lock:
        series_list = sorted(catalog.get_series_map().values(), key=lambda s: s["id"] in _slow_cover_ids)
        if not series_list:
            return
        generated = 0
        # 파일 읽기가 멈춘 네트워크 플랫폼에는 더 보내지 않는다 - 제한 시간이 지나도 스레드는 계속 묶여서, 몇 개면 전용
        # 스레드풀이 가득 차 다른 네트워크 플랫폼의 열람·스캔까지 기다리게 된다
        stalled_platforms = overlap.hung_read_platforms()
        for series in series_list:
            if series["platform"] in stalled_platforms:
                continue
            timeout = scan_timeout_for(series["platform"])
            try:
                # 응답 없는 네트워크 파일 하나 때문에 이 작업 전체가 멈춰버리면 안 된다 -
                # 멈추면 이 lock을 영원히 붙잡고 있게 되어, 그 다음부터는 재스캔을 아무리
                # 해도 사전 생성 자체가 조용히 아무 일도 안 하게 되는 심각한 문제가 있었다.
                result = await asyncio.wait_for(ensure_cover_cached(series), timeout=timeout)
                _slow_cover_ids.discard(series["id"])
                if result is not None:
                    generated += 1
            except asyncio.TimeoutError:
                log.warning(
                    f"커버 사전 생성이 {timeout}초를 넘겨 건너뜀: "
                    f"{series['id']} ({series['title']}) - 다음 재스캔에서 다시 시도됨"
                )
                _slow_cover_ids.add(series["id"])
                if scan.is_slow_platform(series["platform"]):
                    stalled_platforms.add(series["platform"])
            except Exception:
                log.exception(f"커버 사전 생성 실패 (건너뛰고 계속): {series['id']}")
        log.info(f"커버 사전 생성 완료 - {generated}/{len(series_list)}건")


def read_chapter_page_bytes(zip_path: str, page_index: int) -> tuple[bytes, str] | None:
    """스레드에서 실행되는 부분: zip 목록 조회 + 실제 페이지 바이트 읽기를 한 번에 처리.
    zip은 한 번만 연다 - 네트워크 드라이브에서는 여는 것 자체가 원격 읽기라 두 번 열면 그만큼 느려진다."""
    import zipfile

    with zipfile.ZipFile(zip_path) as zf:
        names = scan.list_zip_image_names(zip_path, zf)
        if page_index < 0 or page_index >= len(names):
            return None
        name = names[page_index]
        data = zf.read(name)
    ext = os.path.splitext(name)[1].lower()
    return data, covers.IMAGE_MEDIA_TYPES.get(ext, "application/octet-stream")
