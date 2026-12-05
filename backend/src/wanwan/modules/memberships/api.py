from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from psycopg import Error
from psycopg_pool import PoolTimeout, TooManyRequests

from wanwan.modules.accounts.device_proof import DeviceProofError
from wanwan.modules.accounts.email_auth import EmailAuthError
from wanwan.modules.accounts.session_api import AccountSessionEndpoint
from wanwan.modules.accounts.sessions import AccountSessionError
from wanwan.modules.memberships.repository import MembershipRepository

router = APIRouter()
_HEADERS = {"Cache-Control": "no-store, private", "Vary": "Cookie"}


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
