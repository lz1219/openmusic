import json
import re
from hmac import compare_digest

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from wanwan.infrastructure.providers.meting_catalog import (
    MetingCatalogUnavailable,
    PublicMetingCatalog,
)
from wanwan.modules.catalog.lyrics import (
    normalize_plain_lyrics,
    normalize_structured_lyrics,
)
from wanwan.modules.catalog.playback import normalize_netease_playback
from wanwan.modules.catalog.snapshot import ToplistSnapshotService, ToplistUnavailable

router = APIRouter()
meting_router = APIRouter()

_ACCOUNT_ID = re.compile(r"acct_[A-Za-z0-9_-]{16,64}")
_LYRIC_ID = re.compile(r"[A-Za-z0-9_-]{1,256}")
_NETEASE_TRACK_ID = re.compile(r"[0-9]{1,32}")
_QUALITY = re.compile(r"[A-Za-z0-9_-]{1,32}")
_PAGING_MINIMUM = {"page": 1, "offset": 0, "limit": 1}
_NO_STORE = {"Cache-Control": "no-store"}


@meting_router.get("/internal/catalog/netease-search")
async def netease_search(request: Request) -> Response:
    if rejection := _meting_rejection(request):
        return rejection

    params = dict(request.query_params)
    account = request.headers.get("X-Wanwan-Account", "")
    if (
        len(params) != len(request.query_params.multi_items())
        or set(params) - {"id", *_PAGING_MINIMUM}
        or not 0 < len(params.get("id", "").strip()) <= 120
        or (account and not _ACCOUNT_ID.fullmatch(account))
        or not _valid_paging(params)
    ):
        return JSONResponse(
            {"error": "搜索参数无效"}, status_code=400, headers=_NO_STORE
        )
    service: PublicMetingCatalog = request.app.state.meting_catalog
    try:
        body = await service.search(params, account)
    except MetingCatalogUnavailable:
        return JSONResponse(
            {"error": "音源搜索暂不可用"}, status_code=502, headers=_NO_STORE
        )
    return Response(body, media_type="application/json", headers=_NO_STORE)


@meting_router.get("/internal/catalog/netease-lyrics")
async def netease_lyrics(request: Request) -> Response:
    if rejection := _meting_rejection(request):
        return rejection
    params = dict(request.query_params)
    account = request.headers.get("X-Wanwan-Account", "")
    if (
        len(params) != len(request.query_params.multi_items())
        or set(params) - {"id", "format"}
        or not _LYRIC_ID.fullmatch(params.get("id", ""))
        or params.get("format") not in (None, "json")
        or (account and not _ACCOUNT_ID.fullmatch(account))
    ):
        return JSONResponse(
            {"error": "歌词参数无效"}, status_code=400, headers=_NO_STORE
        )
    service: PublicMetingCatalog = request.app.state.meting_catalog
    try:
        lyrics = await service.lyrics(params, account)
    except MetingCatalogUnavailable:
        return JSONResponse(
            {"error": "音源歌词暂不可用"}, status_code=502, headers=_NO_STORE
        )
    if params.get("format") == "json":
        return Response(
            json.dumps(normalize_structured_lyrics(lyrics), ensure_ascii=True),
            media_type="application/json",
            headers=_NO_STORE,
        )
    return Response(
        normalize_plain_lyrics(lyrics).encode("utf-8", errors="replace"),
        media_type="text/plain",
        headers=_NO_STORE,
    )


@meting_router.get("/internal/catalog/netease-playback")
async def netease_playback(request: Request) -> Response:
    if rejection := _meting_rejection(request):
        return rejection
    params = dict(request.query_params)
    account = request.headers.get("X-Wanwan-Account", "")
    if (
        len(params) != len(request.query_params.multi_items())
        or set(params) - {"id", "quality"}
        or not _NETEASE_TRACK_ID.fullmatch(params.get("id", ""))
        or ("quality" in params and not _QUALITY.fullmatch(params["quality"]))
        or (account and not _ACCOUNT_ID.fullmatch(account))
    ):
        return JSONResponse(
            {"error": "播放参数无效"}, status_code=400, headers=_NO_STORE
        )
    service: PublicMetingCatalog = request.app.state.meting_catalog
    try:
        body, upstream_host = await service.playback(params, account)
    except MetingCatalogUnavailable:
        return JSONResponse(
            {"error": "音源播放暂不可用"}, status_code=502, headers=_NO_STORE
        )
    playback = normalize_netease_playback(body, upstream_host)
    if playback is None:
        return JSONResponse(
            {"error": "无法确认媒体地址"}, status_code=502, headers=_NO_STORE
        )
    return JSONResponse(playback, headers=_NO_STORE)


def _meting_rejection(request: Request) -> JSONResponse | None:
    if not _authorized(request):
        return JSONResponse(
            {"error": "需要服务授权"}, status_code=401, headers=_NO_STORE
        )
    proof = request.headers.get("X-Wanwan-Meting-Configuration", "").encode()
    if not compare_digest(proof, request.app.state.meting_configuration_proof):
        return JSONResponse(
            {"error": "音源配置不一致"}, status_code=409, headers=_NO_STORE
        )
    return None


def _valid_paging(params: dict[str, str]) -> bool:
    for key, minimum in _PAGING_MINIMUM.items():
        if key not in params:
            continue
        value = params[key]
        if not re.fullmatch(r"[0-9]{1,16}", value):
            return False
        maximum = 100 if key == "limit" else 2**53 - 1
        if not minimum <= int(value) <= maximum:
            return False
    return True


def _authorized(request: Request) -> bool:
    authorization = request.headers.get("Authorization", "").encode()
    return compare_digest(authorization, request.app.state.catalog_authorization)


@router.get("/internal/catalog/netease-hot")
async def netease_hot(request: Request) -> JSONResponse:
    headers = {"Cache-Control": "no-store"}
    if not _authorized(request):
        return JSONResponse({"error": "需要服务授权"}, status_code=401, headers=headers)

    service: ToplistSnapshotService = request.app.state.catalog_snapshot_service
    try:
        snapshot = await service.read()
    except ToplistUnavailable:
        return JSONResponse({"error": "获取热榜失败"}, status_code=502, headers=headers)

    headers.update(
        {
            "X-Wanwan-Toplist-Date": snapshot.date.isoformat(),
            "X-Wanwan-Toplist-Updated-At": snapshot.updated_at.isoformat(),
            "X-Wanwan-Toplist-Fresh": "1" if snapshot.fresh else "0",
        }
    )
    return JSONResponse(
        snapshot.toplist.model_dump(mode="json", exclude_none=True), headers=headers
    )
