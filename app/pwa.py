"""
공유 프로필 화면을 "홈 화면에 추가"했을 때 그 프로필로 열리게 하는 처리.

홈 화면 웹앱은 화면이 가리키는 manifest의 start_url에서 시작한다. 정적 파일의 manifest는 start_url이 "/"(관리자
화면)라서, 공유 프로필에는 start_url/scope가 "/p/<토큰>/"인 manifest를 만들어 주고 화면의 manifest 링크도 그쪽으로 바꾼다.
브라우저가 manifest를 읽는 시점에 확실히 반영되도록 화면 스크립트가 아니라 서버가 내려줄 때 바꾼다.
"""

import html
import json
import os

from fastapi.responses import HTMLResponse, JSONResponse

MANIFEST_PATH = "/manifest.json"
_ADMIN_MANIFEST_LINK = f'<link rel="manifest" href="{MANIFEST_PATH}">'
# 공유 프로필 안의 경로(“/p/<토큰>”을 뗀 뒤) -> manifest 링크가 있는 화면 파일
_PAGES = {"/": "index.html", "/index.html": "index.html", "/reader.html": "reader.html"}


def _profile_root(token: str) -> str:
    return f"/p/{token}/"


def manifest_response(static_dir: str, token: str) -> JSONResponse:
    """관리자 manifest에서 시작 주소·범위·식별자만 그 프로필의 것으로 바꿔 돌려준다."""
    with open(os.path.join(static_dir, "manifest.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    root = _profile_root(token)
    manifest.update(id=root, start_url=root, scope=root)
    return JSONResponse(manifest, media_type="application/manifest+json")


def page_response(static_dir: str, token: str, path: str) -> HTMLResponse | None:
    """path가 manifest를 가리키는 화면이면 링크를 프로필 manifest로 바꾼 HTML, 아니면 None(평소대로 처리)."""
    filename = _PAGES.get(path)
    if filename is None:
        return None
    with open(os.path.join(static_dir, filename), encoding="utf-8") as f:
        page = f.read()
    href = html.escape(f"{_profile_root(token)}manifest.json")
    return HTMLResponse(page.replace(_ADMIN_MANIFEST_LINK, f'<link rel="manifest" href="{href}">'))
