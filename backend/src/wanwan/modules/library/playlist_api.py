from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from wanwan.modules.accounts.device_proof import DeviceProofError
from wanwan.modules.accounts.email_auth import EmailAuthError
from wanwan.modules.accounts.email_code_api import AuthRequestError, read_auth_request
from wanwan.modules.accounts.email_verification import VerificationUnavailable
from wanwan.modules.accounts.sessions import AccountSessionError
from wanwan.modules.library.api import _json
from wanwan.modules.library.models import FavoriteTrack, LibraryError
from wanwan.modules.library.playlists import MAX_PLAYLIST_TRACKS, PostgresPlaylists

router = APIRouter(prefix="/api/account/playlists")


class AccountBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    account_id: str = Field(alias="accountId", pattern=r"^acct_[A-Za-z0-9_-]{16,64}$")


class CreateBody(AccountBody):
    name: str = Field(min_length=1, max_length=60)
    songs: list[FavoriteTrack] = Field(max_length=MAX_PLAYLIST_TRACKS)


class AppendBody(AccountBody):
    song: FavoriteTrack


@dataclass(frozen=True)
class PlaylistsEndpoint:
    repository: PostgresPlaylists
    limit: Callable[[str, str], int]


@router.get("")
def list_playlists(request: Request) -> JSONResponse:
    return _call(
        request, b"", lambda repo, account: {"playlists": repo.list_summaries(account)}
    )


@router.get("/{playlist_id}")
def read_playlist(request: Request, playlist_id: UUID) -> JSONResponse:
    return _call(
        request, b"", lambda repo, account: {"playlist": repo.get(account, playlist_id)}
    )


@router.put("/{playlist_id}")
async def create(request: Request, playlist_id: UUID) -> JSONResponse:
    def write(repo: PostgresPlaylists, account: str, body: CreateBody) -> dict:
        name = body.name.strip()
        if not name or "\x00" in name:
            raise LibraryError("INVALID_REQUEST", "歌单名称无效")
        return {"playlist": repo.create(account, playlist_id, name, body.songs)}

    return await _write(request, CreateBody, write, max_body_bytes=1024 * 1024)


@router.post("/{playlist_id}/tracks")
async def append(request: Request, playlist_id: UUID) -> JSONResponse:
    return await _write(
        request,
        AppendBody,
        lambda repo, account, body: {
            "playlist": repo.append(account, playlist_id, body.song)
        },
    )


@router.delete("/{playlist_id}")
async def delete(request: Request, playlist_id: UUID) -> JSONResponse:
    def write(repo: PostgresPlaylists, account: str, _body: AccountBody) -> dict:
        repo.delete(account, playlist_id)
        return {}

    return await _write(request, AccountBody, write)


async def _write[Payload: AccountBody](
    request: Request,
    schema: type[Payload],
    operation: Callable[[PostgresPlaylists, str, Payload], dict],
    *,
    max_body_bytes: int = 8192,
) -> JSONResponse:
    try:
        raw, _ = await read_auth_request(
            request,
            request.app.state.account_session_endpoint.origin,
            max_body_bytes=max_body_bytes,
        )
    except AuthRequestError as error:
        return error.response()

    def apply(repo: PostgresPlaylists, account: str) -> dict:
        body = schema.model_validate_json(raw)
        if body.account_id != account:
            raise LibraryError("ACCOUNT_CHANGED", "账户已变化，请重新操作", 409)
        songs = (
            body.songs
            if isinstance(body, CreateBody)
            else [body.song]
            if isinstance(body, AppendBody)
            else []
        )
        if any(
            "\x00" in value
            for song in songs
            for value in (song.name, song.artist, song.album)
        ):
            raise LibraryError("INVALID_REQUEST", "曲目文字包含无效字符")
        return operation(repo, account, body)

    return await run_in_threadpool(_call, request, raw, apply, True)


def _call(
    request: Request,
    raw: bytes,
    operation: Callable[[PostgresPlaylists, str], dict],
    write: bool = False,
) -> JSONResponse:
    auth = request.app.state.account_session_endpoint
    endpoint: PlaylistsEndpoint = request.app.state.playlists_endpoint
    try:
        account = auth.require_signed_account(request, raw)
        quota = "playlist-write" if write else "playlist-read"
        if retry := endpoint.limit(account, quota):
            response = _json(
                {
                    "success": False,
                    "code": "ACCOUNT_RATE_LIMITED",
                    "error": "歌单操作过于频繁",
                },
                429,
            )
            response.headers["Retry-After"] = str(retry)
            return response
        return _json({"success": True, **operation(endpoint.repository, account)})
    except ValidationError:
        return _json(
            {"success": False, "code": "INVALID_REQUEST", "error": "歌单参数无效"}, 400
        )
    except LibraryError as error:
        return _json(
            {"success": False, "code": error.code, "error": str(error)}, error.status
        )
    except (AccountSessionError, DeviceProofError, EmailAuthError) as error:
        status = 401 if isinstance(error, DeviceProofError) else error.status
        return _json(
            {"success": False, "code": error.code, "error": "歌单会话不可用"}, status
        )
    except VerificationUnavailable:
        return _json(
            {
                "success": False,
                "code": "REDIS_UNAVAILABLE",
                "error": "歌单服务暂不可用",
            },
            503,
        )
