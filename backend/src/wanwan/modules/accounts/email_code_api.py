from collections.abc import Callable
from dataclasses import dataclass
from ipaddress import ip_address

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError

from wanwan.infrastructure.providers.smtp import MailDeliveryError
from wanwan.infrastructure.providers.turnstile import HumanCheckError
from wanwan.modules.accounts.email_auth import EmailAuthError
from wanwan.modules.accounts.email_verification import (
    VerificationRateLimited,
    VerificationReceipt,
    VerificationUnavailable,
)

router = APIRouter(prefix="/api/auth/email")
_MAX_BODY_BYTES = 4096
_MESSAGES = {
    "INVALID_EMAIL": "请输入有效的邮箱地址",
    "EMAIL_DOMAIN_NOT_ALLOWED": "该邮箱域名暂不支持注册",
    "ACCOUNT_STORAGE_UNAVAILABLE": "账户服务暂不可用，请稍后重试",
    "HUMAN_CHECK_REQUIRED": "请先完成人机校验",
    "HUMAN_CHECK_FAILED": "人机校验未通过或已过期，请重新验证",
    "HUMAN_CHECK_UNAVAILABLE": "人机校验服务暂不可用，请稍后重试",
}


class EmailCodeInput(BaseModel):
    email: str = Field(min_length=1, max_length=254)
    turnstile_token: str = Field(default="", alias="turnstileToken", max_length=2048)


@dataclass(frozen=True)
class EmailCodeEndpoint:
    origin: str
    limit: Callable[[str, str], int]
    verify_challenge: Callable[[str, str], None]
    send_code: Callable[[str], VerificationReceipt]

    def send(self, source: str, payload: EmailCodeInput) -> JSONResponse:
        try:
            retry_after = self.limit(source, payload.email.strip().lower())
            if retry_after:
                return _error(
                    "EMAIL_CODE_RATE_LIMITED",
                    "验证码发送过于频繁，请稍后重试",
                    429,
                    retry_after,
                )
            self.verify_challenge(payload.turnstile_token, source)
            receipt = self.send_code(payload.email)
        except (EmailAuthError, HumanCheckError) as error:
            return _error(
                error.code, _MESSAGES.get(error.code, "验证码请求失败"), error.status
            )
        except VerificationRateLimited:
            return _error(
                "EMAIL_CODE_RATE_LIMITED", "验证码发送过于频繁，请稍后重试", 429
            )
        except VerificationUnavailable:
            return _error("REDIS_UNAVAILABLE", "验证码服务暂不可用，请稍后重试", 503)
        except MailDeliveryError:
            return _error("EMAIL_SEND_FAILED", "验证码发送失败，请稍后重试", 502)
        return JSONResponse(
            {
                "ok": True,
                "expiresInSec": receipt.expires_in_seconds,
                "resendAfterSec": receipt.resend_after_seconds,
            },
            headers={"Cache-Control": "no-store"},
        )


@router.post("/code")
async def request_email_code(request: Request) -> JSONResponse:
    return await _request_email_code(request, request.app.state.email_code_endpoint)


@router.post("/password-reset/code")
async def request_password_reset_code(request: Request) -> JSONResponse:
    endpoint = getattr(request.app.state, "password_reset_endpoint", None)
    if endpoint is None:
        return _error("AUTH_UNAVAILABLE", "找回密码暂不可用", 503)
    return await _request_email_code(request, endpoint)


async def _request_email_code(
    request: Request, endpoint: EmailCodeEndpoint
) -> JSONResponse:
    try:
        body, source = await read_auth_request(request, endpoint.origin)
        payload = EmailCodeInput.model_validate_json(body)
    except AuthRequestError as error:
        return error.response()
    except ValidationError:
        return _error("INVALID_REQUEST", "验证码请求格式不正确", 400)
    return await run_in_threadpool(endpoint.send, source, payload)


class AuthRequestError(RuntimeError):
    def __init__(self, code: str, message: str, status: int) -> None:
        super().__init__(code)
        self._response = _error(code, message, status)

    def response(self) -> JSONResponse:
        return self._response


async def read_auth_request(
    request: Request,
    origin: str,
    *,
    json_required: bool = True,
    require_request_header: bool = True,
    max_body_bytes: int = _MAX_BODY_BYTES,
) -> tuple[bytes, str]:
    if request.headers.get("origin") != origin or (
        require_request_header and request.headers.get("x-openmusic-request") != "1"
    ):
        raise AuthRequestError("AUTH_REQUEST_ORIGIN_DENIED", "请求来源无效", 403)
    content_type = (
        request.headers.get("content-type", "").partition(";")[0].strip().lower()
    )
    if json_required and content_type != "application/json":
        raise AuthRequestError("INVALID_CONTENT_TYPE", "请求必须使用 JSON", 415)

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > max_body_bytes:
            raise AuthRequestError("REQUEST_TOO_LARGE", "请求内容过大", 413)
        body.extend(chunk)
    try:
        address = ip_address(request.client.host if request.client else "")
    except ValueError:
        raise AuthRequestError(
            "AUTH_REQUEST_ORIGIN_DENIED", "请求来源无效", 403
        ) from None
    source = str(getattr(address, "ipv4_mapped", None) or address)
    return bytes(body), source


def _error(code: str, message: str, status: int, retry_after: int = 0) -> JSONResponse:
    headers = {"Cache-Control": "no-store"}
    if retry_after:
        headers["Retry-After"] = str(retry_after)
    return JSONResponse(
        {"error": message, "code": code}, status_code=status, headers=headers
    )
