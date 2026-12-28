"""
시리즈 커버(썸네일) 생성. 웹툰 첫 페이지는 세로로 아주 긴 원본 이미지(수 MB)인 경우가
흔해서, 그대로 내려주면 모바일에서 목록 화면이 매우 느려지고 무거워진다. 그래서
리사이즈+JPEG 압축한 결과를 원본 mtime 기준으로 캐싱해서 재사용한다.
"""

import hashlib
import io
import logging
import os
import threading
import zipfile

from PIL import Image

log = logging.getLogger("webtoon-server")

COVER_MAX_WIDTH = 320

# 네이티브 이미지 처리(Pillow, OpenCV)가 여러 스레드에서 동시에 돌면 세그폴트가 날 수 있어, 커버 생성과 겹침 비교의
# 이미지 처리 구간만 이 락으로 직렬화한다. 파일 읽기는 락 밖에서 한다(멈춘 마운트가 락을 붙잡지 않도록).
native_image_lock = threading.Lock()

IMAGE_MEDIA_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

# series_id -> (source_mtime, jpeg_bytes, media_type)
# 항목: (원본 수정시각, 이미지 바이트, 미디어 타입, 건너뛴 회차 파일 경로들). 마지막 값은 1화 등이 없어서 다른 회차로
# 대신 만든 표지일 때만 채운다(정상 표지는 빈 튜플) - 그 파일이 다시 생기면 대체 표지를 버리고 원래 것으로 만들기 위해서다.
_cache: dict[str, tuple[float, bytes, str, tuple[str, ...]]] = {}


def cover_version(series: dict) -> str:
    """커버가 바뀌었는지를 알려주는 짧은 값. 커버 주소에 ?v=로 붙여서, 커버가 바뀌면
    주소도 바뀌게 한다.

    커버 응답은 브라우저가 7일 동안 캐싱한다(main.py). 서버는 원본이 바뀌면 자기 캐시를
    정확히 갱신하지만, 브라우저는 그걸 알 수 없고 주소가 같으면 요청 자체를 안 한다 -
    그래서 새 cover.jpg를 넣고 재스캔해도 새로고침으로는 옛 커버가 계속 보였다. 주소가
    바뀌면 브라우저는 새 주소를 처음 보는 것으로 알고 바로 받아간다(안 바뀐 커버는 주소가
    그대로라 7일 캐시를 계속 쓴다).

    수정시각만 보면 새 cover.jpg가 첫 회차 zip과 우연히 같은 시각일 때 구분이 안 되므로,
    커버 원본 파일 경로도 같이 반영한다.
    """
    key = f"{series.get('cover_path') or ''}|{series.get('cover_mtime', 0)}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:8]


def cover_url(series: dict, path_prefix: str = "") -> str:
    """이 시리즈의 커버 주소(공유 프로필이면 /p/<토큰> 접두사 포함, 버전 포함)."""
    return f"{path_prefix}/api/series/{series['id']}/cover?v={cover_version(series)}"


def get_cached_cover(series_id: str, source_mtime: float) -> tuple[bytes, str] | None:
    """원본이 그 사이에 바뀌지 않았으면(mtime 동일) 캐시된 것을 반환, 아니면 None."""
    cached = _cache.get(series_id)
    if cached and cached[0] == source_mtime:
        return cached[1], cached[2]
    return None


def cached_cover_skipped_paths(series_id: str) -> tuple[str, ...]:
    """캐시된 표지가 대체 표지(1화 등이 없어 다른 회차로 만든 것)면 그때 건너뛴 회차 파일 경로들, 정상 표지면 빈 튜플."""
    cached = _cache.get(series_id)
    return cached[3] if cached else ()


def drop_cached_cover(series_id: str) -> None:
    _cache.pop(series_id, None)


def generate_and_cache_cover_from_zip(
    series_id: str, source_mtime: float, zip_path: str, image_name: str, skipped_paths: tuple[str, ...] = ()
) -> tuple[bytes, str] | None:
    """skipped_paths: 표지 후보였지만 파일이 없어서 건너뛴 앞쪽 회차 경로들(없으면 빈 튜플 = 정상 표지)."""
    with zipfile.ZipFile(zip_path) as zf:
        raw = zf.read(image_name)
    ext = os.path.splitext(image_name)[1].lower()
    result = _resize_and_compress(raw, ext, source_label=f"{zip_path}::{image_name}")
    if result is None:
        return None  # 원본을 읽다가 손상/일부만 읽힌 것으로 보여 캐시하지 않음(다음 시도에서 재시도)
    data, media_type = result
    _cache[series_id] = (source_mtime, data, media_type, skipped_paths)
    return data, media_type


def generate_and_cache_cover_from_file(series_id: str, source_mtime: float, file_path: str) -> tuple[bytes, str] | None:
    """cover.jpg처럼 zip 밖에 별도로 있는 대표 이미지 파일로 커버를 만든다."""
    with open(file_path, "rb") as f:
        raw = f.read()
    ext = os.path.splitext(file_path)[1].lower()
    result = _resize_and_compress(raw, ext, source_label=file_path)
    if result is None:
        return None
    data, media_type = result
    _cache[series_id] = (source_mtime, data, media_type, ())
    return data, media_type


def _resize_and_compress(raw: bytes, ext: str, source_label: str) -> tuple[bytes, str] | None:
    with native_image_lock:
        return _resize_and_compress_locked(raw, ext, source_label)


def _resize_and_compress_locked(raw: bytes, ext: str, source_label: str) -> tuple[bytes, str] | None:
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()  # 헤더만 읽고 실제 픽셀 데이터(본문)는 못 읽은 경우까지 여기서 확실히 걸러낸다.
    except Exception as e:
        # PIL이 열지도 못하면(또는 본문을 끝까지 못 읽으면) 이 raw 자체가 손상됐을 가능성이
        # 높다 - 특히 네트워크 드라이브에서 읽는 도중 연결이 끊기면 파일 앞부분만 읽히고
        # 뒷부분이 잘리는 경우가 실제로 있었다(원드라이브 탐색 타임아웃 로그로 확인됨).
        # 이걸 예전처럼 "원본이라도 보여주자"며 그대로 캐시해버리면, 캐시는 만료 시간이
        # 없어서 이 손상된 상태가 원본 mtime이 바뀌기 전까지 영원히 남아있게 된다.
        # 그래서 여기서는 캐시하지 않고 None을 반환해 다음 시도에서 다시 읽어보게 한다.
        log.warning(f"커버 이미지를 열 수 없음(읽는 중 손상/잘렸을 수 있음), 캐시하지 않고 다음에 재시도 - {source_label} ({e})")
        return None

    try:
        img = img.convert("RGB")
        if img.width > COVER_MAX_WIDTH:
            ratio = COVER_MAX_WIDTH / img.width
            new_height = max(1, round(img.height * ratio))
            img = img.resize((COVER_MAX_WIDTH, new_height), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=78, optimize=True)
        return buf.getvalue(), "image/jpeg"
    except Exception as e:
        # 여기까지 왔다면 이미지 자체는 정상적으로 다 읽혔다는 뜻이라(위 img.load()까지
        # 통과), 리사이즈/재인코딩 단계만의 문제로 보고 원본을 그대로 캐시해도 안전하다.
        log.warning(f"커버 이미지 리사이즈 실패, 원본으로 대체 - {source_label} ({e})")
        return raw, IMAGE_MEDIA_TYPES.get(ext, "application/octet-stream")
