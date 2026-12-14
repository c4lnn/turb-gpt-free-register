"""已授权会话的单次 TOTP 绑定；不认证、不拥有会话、不结算业务。"""
import json
import logging
from contextlib import contextmanager

import pyotp
from requests.exceptions import HTTPError

from core.infra.http_diagnostics import exception_summary
from core.infra.humanize import delay as human_delay
from core.infra.job_context import StopRequested, check_stop_requested
from core.openai.transport.session import BrowserSession

logger = logging.getLogger(__name__)


@contextmanager
def twofa_stage(stage: str):
    """标注业务阶段，原样抛出，保留 HTTP 响应、异常链和 SDK 自己的 stage。"""
    try:
        yield
    except StopRequested:
        raise
    except Exception as exc:
        exc.twofa_stage = stage
        raise


class EnrollmentRefusal(HTTPError):
    """只供有明确协议保证的登记适配器报告拒绝；普通 HTTP 响应不构成此证据。"""

    def __init__(self, *, response, recent_auth_required: bool, all_attempts_unwritten: bool):
        super().__init__("登记被明确拒绝", response=response)
        self.recent_auth_required = recent_auth_required
        self.all_attempts_unwritten = all_attempts_unwritten


def _build_mfa_post_headers(
    session: BrowserSession,
    access_token: str,
    *,
    include_high_entropy: bool = False,
) -> dict:
    """构造 ChatGPT MFA POST 请求头，显式携带同源 Origin 并按需透传高熵 CH。"""
    headers = session.get_chatgpt_headers(
        referer="https://chatgpt.com/",
        include_high_entropy=include_high_entropy,
        origin="https://chatgpt.com",
    )
    headers.setdefault("origin", "https://chatgpt.com")
    headers["authorization"] = f"Bearer {access_token}"
    return headers


def _enroll_totp(
    session: BrowserSession,
    access_token: str,
    *,
    include_high_entropy: bool = False,
    require_http_200: bool = False,
) -> tuple[str, str]:
    """
    步骤6: 注册 TOTP，返回 (secret, session_id)
    """
    url = "https://chatgpt.com/backend-api/accounts/mfa/enroll"
    headers = _build_mfa_post_headers(
        session, access_token, include_high_entropy=include_high_entropy,
    )

    body = json.dumps({"factor_type": "totp"})

    logger.info("[2FA] 注册 TOTP...")
    resp = session.post(url, headers=headers, data=body)
    if resp.status_code != 200:
        logger.error("[2FA] enroll 失败，status=%s", resp.status_code)
        # 末次响应无法排除传输层此前已提交写入，不从状态码或文案构造 EnrollmentRefusal。
        resp.raise_for_status()
        if require_http_200:
            raise HTTPError("enroll 未返回 HTTP 200", response=resp)
    try:
        data = resp.json()
        secret = data.get("secret")
        session_id = data.get("session_id")
        if not secret or not session_id:
            raise RuntimeError("enroll 响应缺少 secret 或 session_id")
    except StopRequested:
        raise
    except Exception as exc:
        if require_http_200:
            exc.response = resp
        raise
    logger.info("[2FA] TOTP secret 已获取，secret_present=%s", bool(secret))
    return secret, session_id


def _activate_totp(
    session: BrowserSession,
    access_token: str,
    secret: str,
    session_id: str,
    *,
    include_high_entropy: bool = False,
) -> bool:
    """
    步骤7: 用 secret 生成 6 位 TOTP 码，仅接受 HTTP 200，不校验响应 JSON。
    """
    url = "https://chatgpt.com/backend-api/accounts/mfa/user/activate_enrollment"
    headers = _build_mfa_post_headers(
        session, access_token, include_high_entropy=include_high_entropy,
    )

    totp_code = pyotp.TOTP(secret).now()
    body = json.dumps({
        "code": totp_code,
        "factor_type": "totp",
        "session_id": session_id,
    })

    logger.info("[2FA] 激活 enrollment，code_present=%s", bool(totp_code))
    resp = session.post(url, headers=headers, data=body)
    if resp.status_code != 200:
        logger.error("[2FA] activate 失败，status=%s", resp.status_code)
        resp.raise_for_status()
        raise HTTPError(f"TOTP 激活失败: HTTP {resp.status_code}", response=resp)
    return True


def _verify_mfa_after_activation(
    session: BrowserSession,
    access_token: str,
    *,
    include_high_entropy: bool = False,
) -> None:
    """HTTP 200 即接受 activation；复核失败只记诊断，不降级绑定结果。"""
    from core.openai.auth.openai_auth import get_mfa_enabled
    try:
        enabled = (
            get_mfa_enabled(session, access_token, include_high_entropy=True)
            if include_high_entropy
            else get_mfa_enabled(session, access_token)
        )
        if enabled:
            logger.info("[2FA] activation 后 mfa_info 确认已启用")
        else:
            logger.warning("[2FA] activation HTTP 200，但 mfa_info 仍报告未启用")
    except StopRequested:
        raise
    except Exception as exc:
        logger.warning("[2FA] activation HTTP 200，但 mfa_info 复核失败: %s", exception_summary(exc))


def enroll_totp(
    session: BrowserSession,
    access_token: str,
    *,
    on_pending_secret=None,
    include_high_entropy: bool = False,
    require_http_200: bool = False,
) -> str:
    """登记一次，按入口约定先交付 pending，再激活和诊断。"""
    token = str(access_token or "").strip()
    if not token:
        raise RuntimeError("TOTP 绑定缺少 access_token")
    kwargs = {"include_high_entropy": True} if include_high_entropy else {}
    check_stop_requested()
    with twofa_stage("enroll"):
        if require_http_200:
            secret, session_id = _enroll_totp(session, token, require_http_200=True, **kwargs)
        else:
            secret, session_id = _enroll_totp(session, token, **kwargs)
    if on_pending_secret is not None:
        with twofa_stage("pending_secret"):
            on_pending_secret(secret)
    with twofa_stage("activate"):
        human_delay("form")
        check_stop_requested()
        _activate_totp(session, token, secret, session_id, **kwargs)
    _verify_mfa_after_activation(session, token, **kwargs)
    return secret
