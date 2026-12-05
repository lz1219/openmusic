from typing import cast

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from psycopg import Error
from psycopg_pool import PoolTimeout, TooManyRequests
from pydantic import BaseModel, Field, ValidationError

from wanwan.modules.accounts.device_proof import DeviceProofError
from wanwan.modules.accounts.email_auth import EmailAuthError
from wanwan.modules.accounts.email_code_api import AuthRequestError, read_auth_request
from wanwan.modules.accounts.session_api import AccountSessionEndpoint
from wanwan.modules.accounts.sessions import AccountSessionError
from wanwan.modules.memberships.models import PLATFORMS, MembershipError, Platform
from wanwan.modules.memberships.operations import Action, OperationError
from wanwan.modules.memberships.repository import MembershipRepository
from wanwan.modules.memberships.service import MembershipMutations

router = APIRouter()
mutations_router = APIRouter()
_HEADERS = {"Cache-Control": "no-store, private", "Vary": "Cookie"}


class ShareRequest(BaseModel):
    shared: bool = Field(strict=True)


@mutations_router.post("/api/account/music-accounts/{platform}/shared")
async def set_shared(request: Request, platform: str) -> JSONResponse:
    return await _change(request, platform, False)


@mutations_router.delete("/api/account/music-accounts/{platform}")
async def remove_membership(request: Request, platform: str) -> JSONResponse:
    return await _change(request, platform, True)


async def _change(request: Request, platform: str, delete: bool) -> JSONResponse:
    auth: AccountSessionEndpoint = request.app.state.account_session_endpoint
    repository: MembershipRepository = request.app.state.membership_repository
    mutations: MembershipMutations = request.app.state.membership_mutations
    try:
        body, _ = await read_auth_request(
            request, auth.origin, json_required=not delete
        )
        account_id = await run_in_threadpool(auth.require_signed_account, request, body)
        if platform not in PLATFORMS:
            raise OperationError("INVALID_MUSIC_PLATFORM", "不支持的音源平台", 400)
        action: Action = (
            "delete"
            if delete
            else (
                "share" if ShareRequest.model_validate_json(body).shared else "revoke"
            )
        )
        await mutations.change(account_id, cast(Platform, platform), action)
        accounts = await run_in_threadpool(repository.list_public, account_id)
        return JSONResponse(
            {"success": True, "accounts": accounts}
            if delete
            else {"success": True, "account": accounts[platform]},
            headers=_HEADERS,
        )
    except AuthRequestError as error:
        return error.response()
    except ValidationError:
        return _failure("INVALID_REQUEST", "共享状态参数无效", 400)
    except OperationError as error:
        return _failure(error.code, str(error), error.status)
    except (AccountSessionError, EmailAuthError, DeviceProofError) as error:
        return _failure(
            error.code,
            "会员操作未获授权",
            error.status if not isinstance(error, DeviceProofError) else 401,
        )
    except (Error, PoolTimeout, TooManyRequests, MembershipError):
        return _failure("ACCOUNT_MUSIC_WRITE_FAILED", "会员服务暂不可用", 503)


def _failure(code: str, message: str, status: int) -> JSONResponse:
    return JSONResponse(
        {"success": False, "error": message, "code": code},
        status_code=status,
        headers=_HEADERS,
    )


@router.get("/api/account/music-accounts")
def list_memberships(request: Request) -> JSONResponse:
    auth: AccountSessionEndpoint = request.app.state.account_session_endpoint
    repository: MembershipRepository = request.app.state.membership_repository
    try:
        account_id = auth.require_signed_account(request, b"")
        result = repository.list_public(account_id)
    except (AccountSessionError, EmailAuthError, DeviceProofError) as error:
        status = error.status if not isinstance(error, DeviceProofError) else 401
        return JSONResponse(
            {"error": "会员信息读取失败", "code": error.code},
            status_code=status,
            headers=_HEADERS,
        )
    except (Error, PoolTimeout, TooManyRequests):
        return JSONResponse(
            {"error": "会员服务暂不可用", "code": "ACCOUNT_MUSIC_READ_FAILED"},
            status_code=503,
            headers=_HEADERS,
        )
    return JSONResponse({"accounts": result}, headers=_HEADERS)
