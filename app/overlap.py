"""
회차 간 중복(리캡) 페이지 감지. 다음 화 맨 앞부분이 이전 화 끝부분과 픽셀 단위로
겹치는지 이미지 매칭(OpenCV 템플릿 매칭)으로 확인하고, 겹치는 페이지 수를 계산해 캐싱한다.

판단 기준: 처음에는 "매칭 점수가 0.9 이상이면 겹침"이라는 단일 기준을 썼는데, 서로 다른
세션/도구로 압축된 zip 두 개를 실제로 비교해보니 진짜 겹치는 페이지인데도 압축 차이 때문에
점수가 0.4~0.97까지 들쭉날쭉하게 나오는 경우가 있었다(반대로 완전히 무관한 페이지는
0.3~0.55 정도). 점수 하나만으로는 이 두 경우를 안정적으로 구분할 수 없어서, 대신
"연속된 페이지들의 매칭 위치가 페이지 높이만큼씩 순차적으로 이어지는지"를 주된 근거로
삼는다 - 진짜 겹침이면 다음 화의 1, 2, 3...페이지가 검색 이미지에서 정확히 그 순서/간격
그대로 이어지는 위치에서 발견되는데, 무관한 페이지 여러 장이 우연히 이런 정확한 순차
패턴을 만들어낼 가능성은 매우 낮다. 매칭 점수는 "완전히 무관한 매칭"만 걸러내는 낮은
하한선으로만 쓰고, 최소 OVERLAP_MIN_RUN장 이상 연속으로 이어져야만 겹침으로 인정해서
(우연한 한두 장짜리 오탐 방지) 오탐이 콘텐츠 유실로 이어지는 위험을 낮춘다.
"""

import asyncio
import gc
import io
import logging
import zipfile

import cv2
import numpy as np
from PIL import Image

from . import catalog, db, scan
from .scan import list_zip_image_names

log = logging.getLogger("webtoon-server")

# 이 밑이면 "완전히 무관한 매칭"으로 보고 배제한다. 실측 결과 무관한 페이지는 0.3~0.55
# 정도였는데, 압축 차이 때문에 진짜 겹치는 페이지도 낮으면 0.4대까지 나올 수 있어서,
# 이 값 자체는 "확실히 무관한" 것만 걸러내는 낮은 하한선으로만 쓰고 실제 판단은 아래
# 위치 순차성으로 한다.
OVERLAP_THRESHOLD = 0.35
OVERLAP_POSITION_TOLERANCE_RATIO = 0.05  # 페이지 높이의 5%까지는 위치 오차로 허용
OVERLAP_MIN_RUN = 2  # 최소 이 개수 이상 연속으로 이어져야 겹침으로 인정(우연한 오탐 방지)
OVERLAP_MAX_CHECK = 10  # 다음 화 맨 앞에서 최대 몇 장까지 검사할지
OVERLAP_TAIL_PAGES = 15  # 이전 화 끝에서 몇 장을 검색 대상으로 삼을지

# 라이브러리가 크면(수천 건) 한 번의 사전계산이 몇십 분~몇 시간씩 이어질 수 있는데, 그
# 안에서 OpenCV/Pillow가 만드는 이미지 객체들이 파이썬 레벨에서는 정상적으로 해제돼도
# 네이티브(C) 라이브러리 내부에 조금씩 메모리가 쌓이는 경우가 있다. 이 값 개수만큼
# 처리할 때마다 한 박자 쉬면서 가비지 컬렉션을 강제로 돌려서, 오래 걸리는 계산일수록
# 메모리가 무한정 누적되는 위험을 줄인다.
_GC_BATCH_SIZE = 200

# "이미 도는 중"인 사전계산을 설정으로 껐을 때 얼마나 빨리 반응해서 멈출지 - 너무
# 자주 확인하면 DB 조회가 잦아지고, 너무 뜸하면 꺼도 한참 더 돈다. 200건 단위인
# 메모리 정리보다는 훨씬 자주(20건마다) 확인해서 반응성을 확보한다.
_SETTING_CHECK_BATCH_SIZE = 20

_precompute_lock = asyncio.Lock()

# 사전계산에서 제한 시간을 넘긴 뒤 끝내 실패한 회차 전환(이전 회차 ID, 다음 회차 ID). 다음 사전계산부터는 건너뛴다 - 늘
# 그렇게 되는 전환이 하나 있으면(읽을 수 없는 큰 파일, 멈춘 NAS) 매번 거기서 멈춰 그 뒤 전환이 영영 미리 계산되지 않는다. 이 전환은
# 리더가 열 때 그 자리에서 계산된다. 서버를 다시 시작하면 비워진다(그때 다시 한 번 시도한다).
_timed_out_pairs: set[tuple[str, str]] = set()


def _stitch_gray_vertical(zip_path: str, image_names: list[str]):
    """zip 안의 이미지 여러 장을 세로로 이어붙여 흑백 numpy 배열로 반환."""
    if not image_names:
        return None
    images = []
    with zipfile.ZipFile(zip_path) as zf:
        for name in image_names:
            raw = zf.read(name)
            images.append(Image.open(io.BytesIO(raw)).convert("L"))
    width = images[0].width
    total_height = sum(image.height for image in images)
    canvas = Image.new("L", (width, total_height))
    y = 0
    for image in images:
        if image.width != width:
            image = image.resize((width, max(1, round(image.height * width / image.width))))
        canvas.paste(image, (0, y))
        y += image.height
    return np.array(canvas)


def compute_overlap_pages(prev_zip_path: str, next_zip_path: str) -> int | None:
    """다음 화 zip 맨 앞부터 몇 장이 이전 화 zip 끝부분과 겹치는지 계산. 계산 자체가 실패하면(파일을 못 읽음 등) None -
    "겹침 없음"(0)과 구분해서, 호출하는 쪽이 실패한 결과를 캐시에 영구히 남기지 않게 한다."""
    try:
        prev_names = list_zip_image_names(prev_zip_path)
        next_names = list_zip_image_names(next_zip_path)
        if not prev_names or not next_names:
            return 0

        search_image = _stitch_gray_vertical(prev_zip_path, prev_names[-OVERLAP_TAIL_PAGES:])
        if search_image is None:
            return 0

        # 먼저 각 페이지별로 "가장 비슷한 위치와 그때의 점수"를 전부 구해둔다 - 판단은
        # 그 다음 단계(위치 순차성 확인)에서 한다.
        candidates = []  # (매칭된 y 위치, 매칭 점수, 이 페이지의 높이)
        with zipfile.ZipFile(next_zip_path) as zf:
            for name in next_names[:OVERLAP_MAX_CHECK]:
                raw = zf.read(name)
                template = np.array(Image.open(io.BytesIO(raw)).convert("L"))
                if template.shape[0] > search_image.shape[0] or template.shape[1] != search_image.shape[1]:
                    break
                result = cv2.matchTemplate(search_image, template, cv2.TM_CCOEFF_NORMED)
                _, score, _, max_loc = cv2.minMaxLoc(result)
                candidates.append((max_loc[1], score, template.shape[0]))

        matched_count = 0
        expected_pos = None
        for pos, score, height in candidates:
            if score < OVERLAP_THRESHOLD:
                break
            if expected_pos is not None:
                tolerance = max(20, height * OVERLAP_POSITION_TOLERANCE_RATIO)
                if abs(pos - expected_pos) > tolerance:
                    break
            matched_count += 1
            expected_pos = pos + height

        if matched_count < OVERLAP_MIN_RUN:
            return 0

        # 회차 전체가 겹친다고 나오면 뭔가 잘못된 것 - 안전하게 최소 1장은 남김
        if matched_count >= len(next_names):
            matched_count = len(next_names) - 1
        return max(matched_count, 0)
    except Exception as e:
        log.warning(f"회차 간 겹침 감지 실패, 건너뛰지 않음(다음에 다시 계산): {e}")
        return None


async def precompute_overlaps() -> None:
    """
    재스캔 직후 호출되는 백그라운드 작업. 아직 계산된 적 없는 회차 전환(연속된 두 회차)만
    골라서 겹침을 미리 계산해 캐싱해둔다. 요청 처리를 막지 않도록 각 계산은 스레드로 돌리고,
    이미 실행 중이면 중복 실행하지 않는다.

    파일 작업은 services.run_platform_io로 보낸다 - 네트워크 드라이브 플랫폼은 전용 스레드풀에서 돌아 로컬 작업을 막지
    않는다. 네트워크 드라이브 플랫폼의 계산 하나는 스캔과 같은 제한 시간(services.scan_timeout_for)까지만 기다린다(로컬은
    제한 없음). 넘기면 이번 사전계산에서는 마운트가 멈췄을 가능성이 커서 그 플랫폼의 나머지를 건너뛴다(리더가 열 때 그
    자리에서 계산된다). 다만 기다리기를 그만둬도 스레드 안의 이미지 처리(OpenCV)는 계속 돌 수 있어서, 그 작업이 실제로
    끝날 때까지는 다음 이미지 작업(다른 계산, 커버 생성)을 시작하지 않는다 - 네이티브 이미지 처리가 동시에 돌면 세그폴트가
    날 수 있다(services._run_precompute 설명 참고). 늦게라도 끝까지 계산됐으면 그 값을 저장하고, 끝내 실패했으면 그 전환을
    기억해 다음 사전계산부터 건너뛴다.
    """
    from . import services  # services가 이 모듈을 불러오므로 실행 시점에 가져온다(순환 import 방지)

    if _precompute_lock.locked():
        return
    async with _precompute_lock:
        pending = []
        for series in catalog.get_series_map().values():
            chapters = series["chapters"]
            for i in range(1, len(chapters)):
                if (chapters[i - 1]["id"], chapters[i]["id"]) in _timed_out_pairs:
                    continue
                if db.get_cached_overlap(chapters[i]["id"], chapters[i - 1]["id"]) is None:
                    pending.append((series["platform"], chapters[i - 1], chapters[i]))

        if not pending:
            return

        log.info(f"회차 겹침 사전 계산 시작 - {len(pending)}건")
        computed = 0
        found_overlaps = 0
        stalled_platforms: set[str] = set()
        for platform, prev_chapter, next_chapter in pending:
            if computed % _SETTING_CHECK_BATCH_SIZE == 0 and not db.get_setting(
                "overlap_precompute_enabled", "true"
            ) == "true":
                # 이미 도는 중에 설정이 꺼졌으면, 다음 배치를 시작하지 않고 여기서
                # 바로 멈춘다 - 지금까지 계산된 것만 캐시에 남고, 나머지는 그대로
                # "아직 계산 안 됨" 상태로 남아 리더가 열 때 그 자리에서 계산된다.
                log.info(f"회차 겹침 사전 계산 중단됨(설정 꺼짐) - {computed}/{len(pending)}건까지 처리")
                return
            if platform in stalled_platforms:
                continue
            try:
                log.info(
                    f"겹침 계산 중 ({computed + 1}/{len(pending)}): "
                    f"'{prev_chapter['label']}' -> '{next_chapter['label']}' (회차ID {next_chapter['id']})"
                )
                timeout = services.scan_timeout_for(platform) if scan.is_slow_platform(platform) else None
                work = asyncio.ensure_future(
                    services.run_platform_io(platform, compute_overlap_pages, prev_chapter["path"], next_chapter["path"])
                )
                try:
                    skip_pages = await asyncio.wait_for(asyncio.shield(work), timeout=timeout)
                except asyncio.TimeoutError:
                    stalled_platforms.add(platform)
                    log.warning(
                        f"'{platform}' 겹침 계산 하나가 {timeout}초를 넘겨 이번 사전계산에서는 이 플랫폼의 나머지를 건너뜀"
                        f"(마운트 상태 확인 필요, 리더가 열 때 그 자리에서 계산됨): {next_chapter['id']}"
                    )
                    # 이미 돌고 있는 이미지 처리가 끝날 때까지는 다음 이미지 작업을 시작하지 않는다
                    (late_result,) = await asyncio.gather(work, return_exceptions=True)
                    if isinstance(late_result, int):
                        # 느렸지만 끝까지 계산됐다 - 저장하면 다음 사전계산의 대상에서 빠지고 리더도 다시 계산하지 않는다
                        db.set_cached_overlap(next_chapter["id"], prev_chapter["id"], late_result)
                    else:
                        _timed_out_pairs.add((prev_chapter["id"], next_chapter["id"]))  # 끝내 실패한 전환만 다음부터 건너뛴다
                    continue
                if skip_pages is not None:  # 실패(None)는 캐시에 남기지 않는다 - 다음 사전계산이나 리더가 다시 계산
                    db.set_cached_overlap(next_chapter["id"], prev_chapter["id"], skip_pages)
                computed += 1
                if skip_pages:
                    found_overlaps += 1
            except Exception:
                log.exception(f"겹침 사전 계산 실패 (건너뛰고 계속): {next_chapter['id']}")
            if computed % _GC_BATCH_SIZE == 0:
                # 오래 걸리는 계산(수천 건)일수록 네이티브 라이브러리 쪽에 메모리가
                # 조금씩 쌓일 위험이 커진다 - 주기적으로 강제 회수해서 그 위험을 줄인다.
                # await로 한 박자 쉬어주는 것도 겸해서, 이 계산이 너무 오래 다른 요청을
                # 굶기지 않게 한다(원래도 스레드로 돌리지만 완전히 막지는 않는다).
                gc.collect()
                await asyncio.sleep(0)
        log.info(
            f"회차 겹침 사전 계산 완료 - {computed}/{len(pending)}건 처리, "
            f"그중 겹침 발견 {found_overlaps}건"
        )
