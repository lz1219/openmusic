import os
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import JSONResponse

router = APIRouter(prefix="/api")
_PRIVATE_HEADERS = {"Cache-Control": "no-store, private", "Vary": "Cookie"}
_PUBLIC_HEADERS = {"Cache-Control": "public, max-age=30"}
_DEFAULT_SEO = {
    "siteName": "万万",
    "title": "一起听歌 - 和喜欢的人 听同一首歌 | 万万",
    "description": (
        "万万 是一款免费的在线一起听歌平台，支持多人实时同步播放、共同点歌与边听边聊。"
        "支持全网曲库搜索与歌词实时滚动，打开浏览器即可使用。"
    ),
    "keywords": "一起听歌,多人听歌,在线一起听歌,情侣一起听歌,异地一起听歌,万万",
    "canonicalUrl": "",
    "baiduVerification": "",
    "ogImage": "/og-cover.jpg",
    "heroHeadline": "和喜欢的人",
    "heroSubline": "听同一首歌",
    "aboutTitle": "关于 万万",
    "aboutText": "万万 是免费的在线音乐同步平台，在浏览器中创建房间并邀请好友实时同播。",
    "featureList": [
        "多人房间进度实时同步",
        "支持轮流点歌与播放列表",
        "异地远程也能同听一首歌",
        "边听边聊，宿舍聚会也适用",
    ],
    "faqs": [
        {
            "q": "怎么和朋友一起听歌？",
            "a": "创建房间并分享房间号或链接，好友加入后即可同步播放。",
        },
        {"q": "异地怎么同步播放？", "a": "双方进入同一在线房间，歌曲进度会实时对齐。"},
    ],
}


@router.get("/setup/status")
def setup_status() -> JSONResponse:
    return JSONResponse(
        {"setupRequired": os.environ.get("WANWAN_SETUP_REQUIRED") == "1"},
        headers=_PRIVATE_HEADERS,
    )


@router.get("/site-seo")
def site_seo() -> JSONResponse:
    result = dict(_DEFAULT_SEO)
    canonical = os.environ.get("WANWAN_PUBLIC_ORIGIN", "").strip().rstrip("/")
    if canonical:
        result["canonicalUrl"] = canonical
    return JSONResponse(result, headers=_PUBLIC_HEADERS)


@router.get("/site-announcement")
def site_announcement() -> JSONResponse:
    title = (
        os.environ.get("WANWAN_ANNOUNCEMENT_TITLE", "站点公告").strip() or "站点公告"
    )
    text = os.environ.get("WANWAN_ANNOUNCEMENT_TEXT", "").strip()
    announcement_id = os.environ.get("WANWAN_ANNOUNCEMENT_ID", "").strip()
    enabled = bool(text and announcement_id)
    return JSONResponse(
        {
            "enabled": enabled,
            "id": announcement_id if enabled else "",
            "title": title,
            "text": text if enabled else "",
        },
        headers=_PRIVATE_HEADERS,
    )


@router.get("/donations")
def donations() -> JSONResponse:
    return JSONResponse({"donations": []}, headers=_PUBLIC_HEADERS)


@router.get("/app-version")
def app_version() -> JSONResponse:
    version = os.environ.get("WANWAN_RELEASE_VERSION", "development").strip()
    dist_version = os.environ.get("WANWAN_WEB_DIST", "").strip()
    build_id = version
    if dist_version:
        file = Path(dist_version) / "version.json"
        try:
            import json

            payload = json.loads(file.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and payload.get("buildId"):
                build_id = str(payload["buildId"])
        except (OSError, ValueError):
            pass
    return JSONResponse(
        {
            "buildId": build_id,
            "version": version,
            "notes": [],
            "forcePrompt": False,
            "builtAt": datetime.now(UTC).isoformat(),
        },
        headers=_PRIVATE_HEADERS,
    )
