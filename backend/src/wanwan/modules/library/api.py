from collections.abc import Callable
from dataclasses import dataclass

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError

from wanwan.modules.accounts.device_proof import DeviceProofError
from wanwan.modules.accounts.email_auth import EmailAuthError
from wanwan.modules.accounts.email_code_api import AuthRequestError, read_auth_request
from wanwan.modules.accounts.email_verification import VerificationUnavailable
from wanwan.modules.accounts.session_api import AccountSessionEndpoint
from wanwan.modules.accounts.sessions import AccountSessionError
from wanwan.modules.library.models import FavoriteKey, FavoriteTrack, LibraryError
from wanwan.modules.library.repository import PostgresFavorites

router = APIRouter(prefix="/api/account/favorites")


class ToggleFavorite(BaseModel):
    song: FavoriteTrack
    favorite: bool = Field(strict=True)


class NewCategory(BaseModel):
    name: str = Field(max_length=128)


class AssignCategory(BaseModel):
    song: FavoriteKey
    category: str = Field(max_length=128)


class RenameCategory(BaseModel):
    old_name: str = Field(alias="oldName", max_length=128)
    new_name: str = Field(alias="newName", max_length=128)


class DeleteCategory(NewCategory):
    keep_songs: bool = Field(default=True, alias="keepSongs", strict=True)


@dataclass(frozen=True)
class FavoritesEndpoint:
    repository: PostgresFavorites
    limit: Callable[[str, str], int]


@router.get("")
def list_tracks(request: Request) -> JSONResponse:
    return _list(request, "favorites")


@router.get("/categories")
def list_categories(request: Request) -> JSONResponse:
    return _list(request, "categories")


def _list(request: Request, field: str) -> JSONResponse:
    auth: AccountSessionEndpoint = request.app.state.account_session_endpoint
    endpoint: FavoritesEndpoint = request.app.state.favorites_endpoint
    try:
        account_id = auth.require_signed_account(request, b"")
        items = (
            endpoint.repository.list_tracks(account_id)
            if field == "favorites"
            else endpoint.repository.list_categories(account_id)
        )
    except (
        AccountSessionError,
        DeviceProofError,
        EmailAuthError,
        LibraryError,
    ) as error:
        return _from_error(error)
    return _json({"success": True, field: items})


@router.put("")
async def toggle_track(request: Request) -> JSONResponse:
    return await _write(
        request,
        ToggleFavorite,
        "favorite",
        lambda repo, user, item: repo.set_track(user, item.song, item.favorite),
    )


@router.post("/categories")
async def create_category(request: Request) -> JSONResponse:
    return await _write(
        request,
        NewCategory,
        "favorite-category",
        lambda repo, user, item: repo.create_category(user, item.name),
    )


@router.put("/categories")
async def assign_category(request: Request) -> JSONResponse:
    return await _write(
        request,
        AssignCategory,
        "favorite-category",
        lambda repo, user, item: repo.assign_category(user, item.song, item.category),
    )


@router.post("/categories/rename")
async def rename_category(request: Request) -> JSONResponse:
    return await _write(
        request,
        RenameCategory,
        "favorite-category",
        lambda repo, user, item: repo.rename_category(
            user, item.old_name, item.new_name
        ),
    )


@router.delete("/categories")
async def delete_category(request: Request) -> JSONResponse:
    return await _write(
        request,
        DeleteCategory,
        "favorite-category",
        lambda repo, user, item: repo.delete_category(user, item.name, item.keep_songs),
    )


async def _write[Payload: BaseModel](
    request: Request,
    schema: type[Payload],
    quota: str,
    operation: Callable[[PostgresFavorites, str, Payload], dict],
) -> JSONResponse:
    auth: AccountSessionEndpoint = request.app.state.account_session_endpoint
    endpoint: FavoritesEndpoint = request.app.state.favorites_endpoint
    try:
        body, _ = await read_auth_request(request, auth.origin)
        payload = schema.model_validate_json(body)
    except AuthRequestError as error:
        return error.response()
    except ValidationError:
        return _json(
            {"success": False, "error": "收藏请求参数无效", "code": "INVALID_REQUEST"},
            400,
        )

    def apply() -> JSONResponse:
        try:
            account_id = auth.require_signed_account(request, body)
            retry = endpoint.limit(account_id, quota)
            if retry:
                response = _json(
                    {
                        "success": False,
                        "error": "收藏操作过于频繁，请稍后重试",
                        "code": "ACCOUNT_RATE_LIMITED",
                    },
                    429,
                )
                response.headers["Retry-After"] = str(retry)
                return response
            return _json(
                {"success": True, **operation(endpoint.repository, account_id, payload)}
            )
        except (
            AccountSessionError,
            DeviceProofError,
            EmailAuthError,
            LibraryError,
        ) as error:
            return _from_error(error)
        except VerificationUnavailable:
            return _json(
                {
                    "success": False,
                    "error": "收藏服务暂不可用",
                    "code": "REDIS_UNAVAILABLE",
                },
                503,
            )

    return await run_in_threadpool(apply)


def _from_error(
    error: AccountSessionError | DeviceProofError | EmailAuthError | LibraryError,
) -> JSONResponse:
    status = error.status if not isinstance(error, DeviceProofError) else 401
    message = (
        str(error)
        if isinstance(error, LibraryError)
        else ("请先登录账户" if status == 401 else "收藏操作暂不可用")
    )
    return _json({"success": False, "error": message, "code": error.code}, status)


def _json(payload: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(
        payload,
        status_code=status,
        headers={"Cache-Control": "no-store, private", "Vary": "Cookie"},
    )
