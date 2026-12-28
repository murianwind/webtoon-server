"""
SQLite 영속 계층. 읽음 진행률, 앱 설정(검색/정렬/필터 등), 시리즈 폴더 제외 목록,
회차 간 겹침(리캡) 캐시, 백업/복원까지 이 모듈에서만 SQL을 다룬다.

스키마 생성은 init_schema()로 앱 시작 시 한 번만 실행한다 - 예전에는 커넥션을 열 때마다
CREATE TABLE IF NOT EXISTS를 반복 실행했는데(매 요청마다 불필요한 반복), 이제는 시작 시
한 번만 만들고 이후에는 연결만 열고 닫는다.
"""

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

DB_PATH = os.environ.get("DB_PATH", "/data/progress.db")

# 회차의 page_index로 이 값이 저장되어 있으면 "그 회차까지 다 읽었다"는 뜻.
# /continue 조회 시 이 값을 만나면 실제 페이지 수와 비교해 다음 화로 자동 이동시킨다.
PAGE_FINISHED_SENTINEL = 1_000_000

_EXCLUDED_SERIES_SETTING_KEY = "excluded_series"
_LATER_SERIES_SETTING_KEY = "later_series"


def utc_now_iso() -> str:
    """DB에 저장할 현재 시각. 기존에 저장된 값과 같은 형식(시간대 표시 없는 UTC ISO 문자열)을 유지한다.
    폐기 예정인 `datetime.utcnow()` 대신 시간대가 있는 UTC 시각을 만든 뒤 표시만 뗀다."""
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat()


def init_schema() -> None:
    """앱 시작 시 한 번만 호출. 테이블이 없으면 만든다."""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS progress (
                series_id TEXT PRIMARY KEY,
                chapter_id TEXT NOT NULL,
                chapter_index INTEGER NOT NULL,
                page_index INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chapter_overlap (
                next_chapter_id TEXT PRIMARY KEY,
                prev_chapter_id TEXT NOT NULL,
                skip_pages INTEGER NOT NULL,
                computed_at TEXT NOT NULL,
                file_signature TEXT
            )
            """
        )
        if "file_signature" not in {row[1] for row in conn.execute("PRAGMA table_info(chapter_overlap)")}:
            conn.execute("ALTER TABLE chapter_overlap ADD COLUMN file_signature TEXT")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS read_chapters (
                series_id TEXT NOT NULL,
                chapter_id TEXT NOT NULL,
                PRIMARY KEY (series_id, chapter_id)
            )
            """
        )
        # 예전 단일 커서 진행률을 회차별 읽음 기록으로 옮기는 작업(services.migrate_legacy_progress_if_needed)을 이미 한
        # 시리즈. 읽음 기록이 비어 있는지로 판단하면 사용자가 나중에 회차를 전부 안 읽음으로 돌렸을 때 다시 옮겨져서
        # 안 읽은 앞 회차들이 읽음으로 바뀌었다. 읽음 기록이 있는 시리즈는 이미 옮긴 것이므로 표시를 채워 둔다.
        conn.execute("CREATE TABLE IF NOT EXISTS legacy_progress_migrated (series_id TEXT PRIMARY KEY)")
        _mark_series_with_read_chapters_migrated(conn)
        conn.commit()
    finally:
        conn.close()


def _mark_series_with_read_chapters_migrated(conn) -> None:
    conn.execute("INSERT OR IGNORE INTO legacy_progress_migrated (series_id) SELECT DISTINCT series_id FROM read_chapters")


def is_legacy_progress_migrated(series_id: str) -> bool:
    with db_connection() as conn:
        row = conn.execute("SELECT 1 FROM legacy_progress_migrated WHERE series_id = ?", (series_id,)).fetchone()
    return row is not None


def mark_legacy_progress_migrated(series_id: str) -> None:
    with db_connection() as conn:
        conn.execute("INSERT OR IGNORE INTO legacy_progress_migrated (series_id) VALUES (?)", (series_id,))
        conn.commit()


@contextmanager
def transaction(conn=None):
    """conn이 주어지면 그 연결을 그대로 쓴다(커밋/롤백은 호출한 쪽이 한다 - 여러 모듈의 작업을 하나의 트랜잭션으로
    묶으려는 복원이 쓴다). 없으면 단발성 연결을 열고, 블록이 예외 없이 끝났을 때만 커밋한다."""
    if conn is not None:
        yield conn
        return
    with db_connection() as own:
        yield own
        own.commit()


@contextmanager
def db_connection():
    """단발성 커넥션을 열고 블록이 끝나면 자동으로 닫는다.
    init_schema()가 이미 테이블을 만들어뒀다고 가정한다."""
    conn = sqlite3.connect(DB_PATH)
    try:
        yield conn
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 읽음 진행률
# ---------------------------------------------------------------------------


def get_progress(series_id: str) -> dict | None:
    with db_connection() as conn:
        row = conn.execute(
            "SELECT chapter_id, chapter_index, page_index FROM progress WHERE series_id = ?",
            (series_id,),
        ).fetchone()
    if not row:
        return None
    return {"chapter_id": row[0], "chapter_index": row[1], "page_index": row[2]}


def set_progress(series_id: str, chapter_id: str, chapter_index: int, page_index: int) -> None:
    with db_connection() as conn:
        conn.execute(
            """
            INSERT INTO progress (series_id, chapter_id, chapter_index, page_index, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(series_id) DO UPDATE SET
                chapter_id = excluded.chapter_id,
                chapter_index = excluded.chapter_index,
                page_index = excluded.page_index,
                updated_at = excluded.updated_at
            """,
            (series_id, chapter_id, chapter_index, page_index, utc_now_iso()),
        )
        conn.commit()


def delete_progress(series_id: str) -> None:
    with db_connection() as conn:
        conn.execute("DELETE FROM progress WHERE series_id = ?", (series_id,))
        conn.commit()


# ---------------------------------------------------------------------------
# 회차별 명시적 읽음 기록
#
# "몇 번째까지 읽었다"는 인덱스 하나로 뭉뚱그리면, 나중에 빠졌던 회차가 사이사이에
# 채워질 때 "그 시점의 경계선보다 앞이니 이미 읽은 것"이라고 잘못 취급해버리는 문제가
# 있다 (실제로는 한 번도 안 본 회차인데도). 그래서 회차 하나하나를 chapter_id로
# 명시적으로 기록해서, 나중에 순서가 바뀌거나 사이에 새 회차가 끼어들어도 그 회차
# 자체의 읽음 여부는 흔들리지 않게 한다.
# ---------------------------------------------------------------------------


def get_read_chapter_ids(series_id: str) -> set[str]:
    with db_connection() as conn:
        rows = conn.execute(
            "SELECT chapter_id FROM read_chapters WHERE series_id = ?", (series_id,)
        ).fetchall()
    return {row[0] for row in rows}


def mark_chapters_read(series_id: str, chapter_ids: list[str]) -> None:
    if not chapter_ids:
        return
    with db_connection() as conn:
        conn.executemany(
            "INSERT OR IGNORE INTO read_chapters (series_id, chapter_id) VALUES (?, ?)",
            [(series_id, chapter_id) for chapter_id in chapter_ids],
        )
        conn.commit()


def mark_chapters_unread(series_id: str, chapter_ids: list[str]) -> None:
    if not chapter_ids:
        return
    with db_connection() as conn:
        conn.executemany(
            "DELETE FROM read_chapters WHERE series_id = ? AND chapter_id = ?",
            [(series_id, chapter_id) for chapter_id in chapter_ids],
        )
        conn.commit()


def clear_all_read_chapters(series_id: str) -> None:
    with db_connection() as conn:
        conn.execute("DELETE FROM read_chapters WHERE series_id = ?", (series_id,))
        conn.commit()


# ---------------------------------------------------------------------------
# 앱 설정 (검색/정렬/필터 등 기기 간 동일하게 유지할 값)
# ---------------------------------------------------------------------------


def get_setting(key: str, default=None):
    with db_connection() as conn:
        row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def set_setting(key: str, value: str) -> None:
    with db_connection() as conn:
        conn.execute(
            """
            INSERT INTO app_settings (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, value),
        )
        conn.commit()


# ---------------------------------------------------------------------------
# 시리즈 폴더 스캔 제외 목록 (플랫폼 폴더 안에 웹툰 아닌 폴더가 섞여 있을 때
# 특정 폴더만 스캔에서 뺐다가 다시 넣을 수 있게 함. 실제 파일은 절대 건드리지 않음)
# ---------------------------------------------------------------------------


def get_excluded_series() -> set[tuple[str, str]]:
    """제외된 (platform, series_name) 튜플 집합."""
    raw = get_setting(_EXCLUDED_SERIES_SETTING_KEY)
    if not raw:
        return set()
    try:
        data = json.loads(raw)
        return {(item["platform"], item["series"]) for item in data if "platform" in item and "series" in item}
    except Exception:
        return set()


def set_excluded_series(pairs: set[tuple[str, str]]) -> None:
    data = [{"platform": p, "series": s} for p, s in sorted(pairs)]
    set_setting(_EXCLUDED_SERIES_SETTING_KEY, json.dumps(data, ensure_ascii=False))


def get_later_series_ids() -> set[str]:
    """"나중에 읽기"로 옮겨둔 시리즈 ID 집합. 여기에 없는 시리즈는 전부 "정주행 중"이다
    (기본값이 정주행 중이라, 아무것도 안 한 기존/신규 시리즈는 따로 저장할 게 없다).
    app_settings에 JSON으로 저장하므로 백업/복원에 자동으로 포함된다."""
    raw = get_setting(_LATER_SERIES_SETTING_KEY)
    if not raw:
        return set()
    try:
        return {str(series_id) for series_id in json.loads(raw)}
    except Exception:
        return set()


def set_later_series_ids(series_ids: set[str]) -> None:
    set_setting(_LATER_SERIES_SETTING_KEY, json.dumps(sorted(series_ids), ensure_ascii=False))


# ---------------------------------------------------------------------------
# 회차 간 겹침(리캡) 캐시
# ---------------------------------------------------------------------------


def get_cached_overlap(next_chapter_id: str, prev_chapter_id: str, file_signature: str | None = None) -> int | None:
    """저장된 겹침 값. 계산할 때의 이전 회차가 지금 이전 회차(prev_chapter_id)와 다르면 없는 것으로 본다 - 사이에 빠졌던
    회차가 채워지거나 이전 회차가 지워지면 비교 대상이 바뀌었으므로 다시 계산해야 한다.

    file_signature(scan.pair_signature)를 주면 두 파일의 크기·수정 시각도 비교한다 - 같은 이름으로 다시 받은 파일은
    회차 ID가 같아서 ID만으로는 알 수 없다."""
    with db_connection() as conn:
        row = conn.execute(
            "SELECT skip_pages, file_signature, computed_at FROM chapter_overlap "
            "WHERE next_chapter_id = ? AND prev_chapter_id = ?",
            (next_chapter_id, prev_chapter_id),
        ).fetchone()
        if not row:
            return None
        skip_pages, stored, computed_at = row
        if file_signature is None or stored == file_signature:
            return skip_pages
        if stored is not None or not _unchanged_since(file_signature, computed_at):
            return None
        # 파일 값을 저장하기 전의 캐시. 계산한 뒤로 두 파일이 안 바뀌었으면 다시 계산하지 않고 값을 채워 둔다
        # (업데이트 직후 라이브러리 전체를 다시 계산하지 않도록).
        conn.execute(
            "UPDATE chapter_overlap SET file_signature = ? WHERE next_chapter_id = ?", (file_signature, next_chapter_id)
        )
        conn.commit()
    return skip_pages


def _unchanged_since(file_signature: str, computed_at: str) -> bool:
    """두 파일의 수정 시각이 모두 computed_at(시간대 표시 없는 UTC) 이전인지."""
    computed = datetime.fromisoformat(computed_at).replace(tzinfo=timezone.utc).timestamp()
    return all(int(part.split(":")[1]) / 1e9 <= computed for part in file_signature.split("|"))


def set_cached_overlap(
    next_chapter_id: str, prev_chapter_id: str, skip_pages: int, file_signature: str | None = None
) -> None:
    with db_connection() as conn:
        conn.execute(
            """
            INSERT INTO chapter_overlap (next_chapter_id, prev_chapter_id, skip_pages, computed_at, file_signature)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(next_chapter_id) DO UPDATE SET
                prev_chapter_id = excluded.prev_chapter_id,
                skip_pages = excluded.skip_pages,
                computed_at = excluded.computed_at,
                file_signature = excluded.file_signature
            """,
            (next_chapter_id, prev_chapter_id, skip_pages, utc_now_iso(), file_signature),
        )
        conn.commit()


# ---------------------------------------------------------------------------
# 백업 / 복원 (여러 행을 한 트랜잭션으로 다루는 벌크 작업이라 raw 커넥션을 직접 씀)
# ---------------------------------------------------------------------------


def export_backup_data() -> dict:
    with db_connection() as conn:
        progress_rows = conn.execute(
            "SELECT series_id, chapter_id, chapter_index, page_index, updated_at FROM progress"
        ).fetchall()
        settings_rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
        read_rows = conn.execute("SELECT series_id, chapter_id FROM read_chapters").fetchall()
        migrated_rows = conn.execute("SELECT series_id FROM legacy_progress_migrated").fetchall()
    return {
        "progress": [
            {
                "series_id": row[0],
                "chapter_id": row[1],
                "chapter_index": row[2],
                "page_index": row[3],
                "updated_at": row[4],
            }
            for row in progress_rows
        ],
        "app_settings": [{"key": row[0], "value": row[1]} for row in settings_rows],
        "read_chapters": [{"series_id": row[0], "chapter_id": row[1]} for row in read_rows],
        # 옛 진행률 옮기기를 이미 한 시리즈. 읽음 기록이 정상적으로 비어 있는 시리즈(회차를 전부 안 읽음으로 돌림)도
        # 있어서 읽음 기록만으로는 다시 만들 수 없다 - 그대로 담아 두지 않으면 복원 뒤 옮기기가 다시 돌았다.
        "legacy_progress_migrated": [row[0] for row in migrated_rows],
    }


def import_backup_data(
    progress_rows: list,
    settings_rows: list,
    read_chapter_rows: list | None = None,
    conn=None,
    migrated_series_ids: list | None = None,
) -> tuple[int, int, int]:
    """기존 progress/app_settings/read_chapters를 전부 지우고 주어진 내용으로 교체.
    read_chapter_rows가 None이면(그 항목이 없는 옛 백업) read_chapters는 지우지 않고 그대로 둔다.
    migrated_series_ids(옛 진행률 옮기기를 한 시리즈)가 None이면(그 항목이 없는 옛 백업) 읽음 기록 기준으로 다시 만든다.
    conn을 주면 그 연결에서 작업하고 커밋하지 않는다(다른 테이블 복원과 한 트랜잭션으로 묶기 위함).
    반환값은 (저장된 progress 건수, 저장된 settings 건수, 저장된 read_chapters 건수)."""
    keep_read_chapters = read_chapter_rows is None
    read_chapter_rows = read_chapter_rows or []
    progress_count = 0
    settings_count = 0
    read_count = 0
    with transaction(conn) as conn:
        conn.execute("DELETE FROM progress")
        conn.execute("DELETE FROM app_settings")
        if not keep_read_chapters:
            conn.execute("DELETE FROM read_chapters")

        for row in progress_rows:
            series_id = row.get("series_id")
            chapter_id = row.get("chapter_id")
            if not series_id or not chapter_id:
                continue
            conn.execute(
                """
                INSERT INTO progress (series_id, chapter_id, chapter_index, page_index, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    series_id,
                    chapter_id,
                    int(row.get("chapter_index", 0)),
                    int(row.get("page_index", 0)),
                    row.get("updated_at") or utc_now_iso(),
                ),
            )
            progress_count += 1

        for row in settings_rows:
            key = row.get("key")
            if not key:
                continue
            conn.execute(
                "INSERT INTO app_settings (key, value) VALUES (?, ?)",
                (key, row.get("value", "")),
            )
            settings_count += 1

        for row in read_chapter_rows:
            series_id = row.get("series_id")
            chapter_id = row.get("chapter_id")
            if not series_id or not chapter_id:
                continue
            conn.execute(
                "INSERT OR IGNORE INTO read_chapters (series_id, chapter_id) VALUES (?, ?)",
                (series_id, chapter_id),
            )
            read_count += 1

        # 옮김 표시는 백업에 있으면 그대로, 없으면(이 항목이 생기기 전 백업) 복원한 읽음 기록 기준으로 다시 만든다 -
        # 옛 백업(읽음 기록 없이 단일 커서만 있는 진행률)을 복원하면 그 시리즈들은 다시 한 번 옮겨져야 한다.
        conn.execute("DELETE FROM legacy_progress_migrated")
        if migrated_series_ids is not None:
            conn.executemany(
                "INSERT OR IGNORE INTO legacy_progress_migrated (series_id) VALUES (?)",
                [(series_id,) for series_id in migrated_series_ids if isinstance(series_id, str) and series_id],
            )
        _mark_series_with_read_chapters_migrated(conn)

    return progress_count, settings_count, read_count
