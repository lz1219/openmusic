import asyncio
import json
import re
from collections.abc import Callable
from hashlib import sha256

import httpx2
from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from wanwan.infrastructure.providers.meting_catalog import (
    MetingCatalogUnavailable,
    PublicMetingCatalog,
    is_missing_playback,
)
from wanwan.infrastructure.providers.netease_playlists import (
    PLAYLIST_ID,
    NeteasePlaylistDetails,
    NeteasePlaylistUnavailable,
    parse_playlist_id,
    playlist_search_items,
)
from wanwan.modules.accounts.device_proof import DeviceProofError
from wanwan.modules.accounts.email_code_api import AuthRequestError, read_auth_request
from wanwan.modules.accounts.email_verification import VerificationUnavailable
from wanwan.modules.accounts.session_api import AccountSessionEndpoint
from wanwan.modules.accounts.sessions import AccountSessionError
from wanwan.modules.catalog.api import _valid_paging
from wanwan.modules.catalog.browser_metadata import (
    catalog_songs,
    imported_playlist_songs,
)
from wanwan.modules.catalog.lyrics import (
    normalize_plain_lyrics,
    normalize_structured_lyrics,
)
from wanwan.modules.catalog.media import (
    MediaTicketInvalid,
    MediaUnavailable,
    RedisMediaTickets,
    normalize_kugou_stream_url,
    normalize_stream_url,
    stream_netease_media,
)
from wanwan.modules.catalog.playback import (
    normalize_kugou_playback,
    normalize_netease_playback,
)
from wanwan.modules.catalog.playlist_snapshots import (
    PlaylistSnapshots,
    PlaylistSnapshotsUnavailable,
)
from wanwan.modules.catalog.snapshot import (
    MAX_SONGS,
    ToplistSnapshotService,
    ToplistUnavailable,
)

router = APIRouter(prefix="/api")
_PRIVATE = {"Cache-Control": "no-store, private", "Vary": "Cookie"}
_COVER = {
    "Cache-Control": "public, max-age=300",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}
_QUERY_PARAMETERS = {
    "search": {"page", "offset", "limit"},
    "search_playlist": set(),
    "song": set(),
    "pic": {"size"},
    "lrc": {"format"},
    "url": {"quality"},
}
_TRACK = re.compile(r"[0-9]{1,32}")
_LYRIC = re.compile(r"[A-Za-z0-9_-]{1,256}")
_QUALITY = re.compile(r"[A-Za-z0-9_-]{1,32}")
_KUGOU_ID = re.compile(r"[A-Za-z0-9]{1,64}")
_NETEASE_SOURCE = {
    "id": "netease",
    "name": "网易",
    "shortName": "网易",
    "color": "#ec4141",
    "supportsSearch": True,
    "supportsIdLookup": True,
}


class CatalogRateLimited(RuntimeError):
    def __init__(self, retry_after: int) -> None:
        self.retry_after = retry_after


class PlaylistImportBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    platform: str = Field(min_length=1, max_length=16)
    input: str = Field(min_length=1, max_length=4096)


async def _reserve(request: Request, scope: str, principal: str) -> None:
    reserve: Callable[[str, str], int] = request.app.state.browser_catalog_limit
    if retry := await run_in_threadpool(reserve, scope, principal):
        raise CatalogRateLimited(retry)


def _error(
    message: str, status: int, *, code: str = "", retry_after: int = 0
) -> JSONResponse:
    body = {"error": message}
    headers = dict(_PRIVATE)
    if code:
        body["code"] = code
    if retry_after:
        headers["Retry-After"] = str(retry_after)
    return JSONResponse(body, status_code=status, headers=headers)


def _catalog_error(
    error: AccountSessionError
    | DeviceProofError
    | CatalogRateLimited
    | VerificationUnavailable,
) -> JSONResponse:
    if isinstance(error, CatalogRateLimited):
        return _error("请求过于频繁，请稍后重试", 429, retry_after=error.retry_after)
    if isinstance(error, VerificationUnavailable):
        return _error("会话服务暂不可用", 503)
    if isinstance(error, DeviceProofError):
        return _error("设备验证失败", 401, code=error.code)
    return _error("请重新登录", error.status, code=error.code)


def _valid_query(
    operation: str, params: dict[str, str], *, source: str = "netease"
) -> bool:
    identifier = params.get("id", "")
    if operation == "search":
        return 0 < len(identifier.strip()) <= 120 and _valid_paging(params)
    if operation == "search_playlist":
        return 0 < len(identifier.strip()) <= 120
    if operation == "lrc":
        return bool(_LYRIC.fullmatch(identifier)) and params.get("format") in (
            None,
            "json",
        )
    identifier_pattern = _KUGOU_ID if source == "kugou" else _TRACK
    if not identifier_pattern.fullmatch(identifier):
        return False
    if operation == "pic" and (size := params.get("size")) is not None:
        return bool(re.fullmatch(r"[0-9]{1,4}", size)) and 1 <= int(size) <= 2048
    if operation == "url" and (quality := params.get("quality")) is not None:
        return bool(_QUALITY.fullmatch(quality))
    return True


def _auth(request: Request) -> AccountSessionEndpoint:
    return request.app.state.account_session_endpoint


@router.get("/meting")
async def meting(request: Request) -> Response:
    params = dict(request.query_params)
    if len(params) != len(request.query_params.multi_items()):
        return _error("音源参数无效", 400)
    source = params.pop("server", "")
    operation = params.pop("type", "")
    if source == "netease" and operation == "dj_hot":
        return JSONResponse([], headers=_PRIVATE)
    if source == "tencent" and operation == "search_playlist":
        return JSONResponse([], headers=_PRIVATE)
    if source not in {"netease", "kugou"} or operation not in _QUERY_PARAMETERS:
        return _error("音源或操作暂未接入", 503)
    if source == "kugou" and operation != "url":
        return _error("音源或操作暂未接入", 503)
    if params.keys() - {"id", *_QUERY_PARAMETERS[operation]} or not _valid_query(
        operation, params, source=source
    ):
        return _error("音源参数无效", 400)

    service: PublicMetingCatalog = request.app.state.meting_catalog
    try:
        if operation == "pic":
            await _reserve(
                request, "cover", request.client.host if request.client else ""
            )
            picture = await service.picture(params)
            if picture.redirect_url:
                return RedirectResponse(
                    picture.redirect_url, status_code=302, headers=_COVER
                )
            return Response(picture.data, media_type=picture.media_type, headers=_COVER)
        auth = _auth(request)
        session = await run_in_threadpool(auth.require_signed_session, request, b"")
        await _reserve(request, "query", session.account_id)
        if operation == "search":
            body = await service.search(params, session.account_id)
            headers = {
                **_PRIVATE,
                "X-OpenMusic-Upstream-Count": str(len(json.loads(body))),
                "X-OpenMusic-Upstream-Page": sha256(body).hexdigest(),
            }
            return JSONResponse(catalog_songs(body), headers=headers)
        if operation == "search_playlist":
            body = await service.search_playlists(
                params["id"].strip(), session.account_id
            )
            return JSONResponse(playlist_search_items(body), headers=_PRIVATE)
        if operation == "song":
            body = await service.song(params, session.account_id)
            return JSONResponse(catalog_songs(body, single=True), headers=_PRIVATE)
        if operation == "lrc":
            output_format = params.pop("format", None)
            lyrics = await service.lyrics(params, session.account_id)
            if output_format == "json":
                return JSONResponse(
                    normalize_structured_lyrics(lyrics), headers=_PRIVATE
                )
            return Response(
                normalize_plain_lyrics(lyrics),
                media_type="text/plain",
                headers=_PRIVATE,
            )

        body, upstream_host = await service.playback(
            {"server": source, **params}, session.account_id
        )
        if is_missing_playback(body):
            return _error("no url", 403)
        playback = (
            normalize_kugou_playback(body)
            if source == "kugou"
            else normalize_netease_playback(body, upstream_host)
        )
        if playback is None or normalize_stream_url(playback["url"]) is None:
            return _error("无法确认媒体地址", 502)
        tickets: RedisMediaTickets = request.app.state.browser_media_tickets
        ticket = await run_in_threadpool(
            tickets.issue, session.account_id, session.id, playback["url"]
        )
        playback["url"] = f"{auth.origin}/api/music/stream/{ticket}"
        return JSONResponse(playback, headers=_PRIVATE)
    except (
        AccountSessionError,
        DeviceProofError,
        CatalogRateLimited,
        VerificationUnavailable,
    ) as error:
        return _catalog_error(error)
    except (MetingCatalogUnavailable, NeteasePlaylistUnavailable):
        return _error("音乐源暂不可用", 502)
    except MediaUnavailable:
        return _error("音频服务暂不可用", 503)


@router.api_route("/music/stream/{ticket}", methods=["GET", "HEAD"])
async def stream_media(ticket: str, request: Request) -> Response:
    if request.query_params or request.headers.get("sec-fetch-site") == "cross-site":
        return _error("播放链接无效", 404)
    try:
        session = await run_in_threadpool(
            _auth(request).require_active_cookie_session, request
        )
        await _reserve(request, "audio", session.account_id)
        tickets: RedisMediaTickets = request.app.state.browser_media_tickets
        url = await run_in_threadpool(
            tickets.resolve, ticket, session.account_id, session.id
        )
    except (AccountSessionError, CatalogRateLimited, VerificationUnavailable) as error:
        return _catalog_error(error)
    except MediaTicketInvalid:
        return _error("播放链接无效或已过期", 404)
    except MediaUnavailable:
        return _error("音频服务暂不可用", 503)

    client: httpx2.AsyncClient = request.app.state.browser_audio_client
    ranges = request.headers.getlist("range")
    try:
        return await stream_netease_media(
            client,
            url,
            ",".join(ranges) if ranges else None,
            head=request.method == "HEAD",
        )
    except MediaUnavailable:
        return _error("音频暂不可用", 502)


@router.get("/music/kugou/song")
async def kugou_song(request: Request) -> Response:
    params = dict(request.query_params)
    song_id = params.get("id", "")
    if params.keys() != {"id"} or not _KUGOU_ID.fullmatch(song_id):
        return _error("酷狗歌曲参数无效", 400)
    service: PublicMetingCatalog = request.app.state.meting_catalog
    try:
        auth = _auth(request)
        session = await run_in_threadpool(auth.require_signed_session, request, b"")
        await _reserve(request, "query", session.account_id)
        raw_song = await service.source_song(
            "kugou", {"id": song_id}, session.account_id
        )
        rows = json.loads(raw_song.decode("utf-8"))
        if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
            return _error("酷狗歌曲不存在", 404)
        row = rows[0]
        raw_playback, _upstream_host = await service.source_playback(
            "kugou", song_id, session.account_id
        )
        try:
            playback = json.loads(raw_playback)
            media_url = playback.get("url") if isinstance(playback, dict) else None
        except (ValueError, RecursionError):
            raise MetingCatalogUnavailable("Invalid Kugou playback") from None
        if (
            not isinstance(media_url, str)
            or normalize_kugou_stream_url(media_url) is None
        ):
            return _error("酷狗音源暂无地址", 403)
        tickets: RedisMediaTickets = request.app.state.browser_media_tickets
        ticket = await run_in_threadpool(
            tickets.issue, session.account_id, session.id, media_url
        )
        lyrics = ""
        try:
            lyrics = normalize_plain_lyrics(
                await service.source_lyrics("kugou", song_id, session.account_id)
            )
        except MetingCatalogUnavailable:
            pass
        raw_duration = row.get("duration")
        duration = (
            round(float(raw_duration) * 1000)
            if type(raw_duration) in {int, float} and 0 < raw_duration <= 86_400
            else None
        )
        return JSONResponse(
            {
                "id": song_id,
                "name": str(row.get("title") or row.get("name") or "未知歌曲"),
                "artist": str(row.get("author") or row.get("artist") or "未知歌手"),
                "url": f"{auth.origin}/api/music/stream/{ticket}",
                "pic": "",
                "duration": duration,
                "lrc": lyrics,
            },
            headers=_PRIVATE,
        )
    except (
        AccountSessionError,
        DeviceProofError,
        CatalogRateLimited,
        VerificationUnavailable,
    ) as error:
        return _catalog_error(error)
    except (MetingCatalogUnavailable, ValueError, RecursionError):
        return _error("音乐源暂不可用", 502)


async def _authorize_catalog_read(request: Request, scope: str = "query") -> None:
    session = await run_in_threadpool(
        _auth(request).require_signed_session, request, b""
    )
    await _reserve(request, scope, session.account_id)


@router.get("/music/netease/playlists/meta")
async def netease_playlist_details(request: Request) -> Response:
    params = request.query_params
    if len(params.multi_items()) > 1 or params.keys() - {"ids"}:
        return _error("歌单参数无效", 400)
    raw_ids = params.get("ids", "").split(",") if params.get("ids") else []
    if len(raw_ids) > 12 or any(not PLAYLIST_ID.fullmatch(item) for item in raw_ids):
        return _error("歌单参数无效", 400)
    try:
        await _authorize_catalog_read(request, "playlist")
    except (
        AccountSessionError,
        DeviceProofError,
        CatalogRateLimited,
        VerificationUnavailable,
    ) as error:
        return _catalog_error(error)

    ids = tuple(dict.fromkeys(raw_ids))
    curated_ids = request.app.state.curated_playlist_ids
    snapshots: PlaylistSnapshots | None = request.app.state.curated_playlist_snapshots
    details: NeteasePlaylistDetails = request.app.state.netease_playlist_details
    headers = dict(_PRIVATE)
    results = {}
    if snapshots is not None and curated_ids.intersection(ids):
        try:
            snapshot = await snapshots.read()
        except PlaylistSnapshotsUnavailable:
            pass
        else:
            results.update((item["id"], item) for item in snapshot.items)
            headers["X-Wanwan-Playlists-Updated-At"] = snapshot.updated_at.isoformat()
            headers["X-Wanwan-Playlists-Fresh"] = "1" if snapshot.fresh else "0"
    if other := tuple(item for item in ids if item not in curated_ids):
        results.update((item["id"], item) for item in await details.read_many(other))
    available = [results[item] for item in ids if item in results]
    if ids and not available:
        return _error("获取歌单信息失败", 502)
    return JSONResponse({"playlists": available}, headers=headers)


@router.post("/music/playlist/import")
async def import_playlist(request: Request) -> Response:
    auth = _auth(request)
    try:
        body, _ = await read_auth_request(request, auth.origin, max_body_bytes=8192)
        session = await run_in_threadpool(auth.require_signed_session, request, body)
        await _reserve(request, "playlist", session.account_id)
        payload = PlaylistImportBody.model_validate_json(body)
    except AuthRequestError as error:
        return error.response()
    except (
        AccountSessionError,
        DeviceProofError,
        CatalogRateLimited,
        VerificationUnavailable,
    ) as error:
        return _catalog_error(error)
    except ValidationError:
        return _error("歌单导入参数无效", 400)
    if payload.platform != "netease":
        return _error("该平台暂未接入歌单导入", 503)
    playlist_id = parse_playlist_id(payload.input)
    if playlist_id is None:
        return _error("无法识别网易歌单链接，请粘贴完整分享链接", 400)
    service: PublicMetingCatalog = request.app.state.meting_catalog
    details: NeteasePlaylistDetails = request.app.state.netease_playlist_details
    try:
        body, meta = await asyncio.gather(
            service.playlist(playlist_id, session.account_id),
            details.read(playlist_id),
            return_exceptions=True,
        )
        if isinstance(body, BaseException):
            raise body
        if isinstance(meta, BaseException):
            raise meta
        songs, total = imported_playlist_songs(body)
    except (MetingCatalogUnavailable, NeteasePlaylistUnavailable):
        return _error("网易歌单暂不可用", 502)
    return JSONResponse(
        {
            "name": meta["name"] if meta else "网易歌单",
            "playlistId": playlist_id,
            "source": "netease",
            "songs": songs,
            "total": total,
            "failed": total - len(songs),
        },
        headers=_PRIVATE,
    )


@router.get("/music/sources")
async def sources(request: Request) -> Response:
    try:
        await _authorize_catalog_read(request)
    except (
        AccountSessionError,
        DeviceProofError,
        CatalogRateLimited,
        VerificationUnavailable,
    ) as error:
        return _catalog_error(error)
    return JSONResponse([_NETEASE_SOURCE], headers=_PRIVATE)


@router.get("/music/toplist/netease")
async def netease_toplist(request: Request) -> Response:
    params = request.query_params
    limit = params.get("limit", str(MAX_SONGS))
    if (
        len(params.multi_items()) > 1
        or params.keys() - {"limit"}
        or not re.fullmatch(r"[0-9]{1,3}", limit)
        or not 1 <= int(limit) <= MAX_SONGS
    ):
        return _error("榜单参数无效", 400)
    try:
        await _authorize_catalog_read(request)
        service: ToplistSnapshotService = request.app.state.catalog_snapshot_service
        snapshot = await service.read()
    except (
        AccountSessionError,
        DeviceProofError,
        CatalogRateLimited,
        VerificationUnavailable,
    ) as error:
        return _catalog_error(error)
    except ToplistUnavailable:
        return _error("获取热榜失败", 502)
    body = snapshot.toplist.model_dump(mode="json", exclude_none=True)
    body["songs"] = body["songs"][: int(limit)]
    return JSONResponse(
        body,
        headers={
            **_PRIVATE,
            "X-Wanwan-Toplist-Date": snapshot.date.isoformat(),
            "X-Wanwan-Toplist-Updated-At": snapshot.updated_at.isoformat(),
            "X-Wanwan-Toplist-Fresh": "1" if snapshot.fresh else "0",
        },
    )
