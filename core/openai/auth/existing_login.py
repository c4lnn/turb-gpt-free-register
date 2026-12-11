"""已有账号授权后的登录推进；会话初始化、握手及业务落库由调用入口负责。"""
from dataclasses import dataclass
import time
from typing import Callable
from urllib.parse import urlsplit

from core.infra.job_context import check_stop_requested
from core.openai.auth import openai_auth as auth
from core.openai.transport.session import HeaderProfile


class LoginFlowError(RuntimeError):
    def __init__(self, message: str, stage: str = "auth_transition", category: str = "auth_step_unknown"):
        super().__init__(message)
        self.stage = stage
        self.category = category


@dataclass
class LoginResult:
    state: dict
    callback_referer: str
    session_info: dict | None = None
    access_token: str = ""


def _prioritize_password(state: dict, password: str) -> bool:
    if not password:
        return False
    if auth.get_auth_step(state) == "password":
        return True
    source = state.get("classification_source")
    if source == "landing_url":
        return "/log-in" in str(state.get("continue_url") or "").lower()
    if source != "client_auth_session_dump":
        return False
    methods = state.get("login_methods")
    if isinstance(methods, list) and methods:
        return any(
            str(item.get("type") if isinstance(item, dict) else item).strip().lower() == "password"
            for item in methods
        )
    return "password" in (state.get("login_method_types") or [])


def _deliver_otp(session, state: dict, *, passwordless: bool) -> tuple[dict, float, str]:
    after_ts = time.time()
    if passwordless:
        state = auth.send_passwordless_otp(session, include_high_entropy=True)
        referer = auth.get_auth_continue_url(state) or "https://auth.openai.com/email-verification"
    else:
        auth.send_email_otp(
            session, referer="https://auth.openai.com/create-account/password", include_high_entropy=True,
        )
        state = {
            **state, "kind": "existing", "step": "otp",
            "page": {"type": "email_otp_verification", "payload": {}},
            "continue_url": "https://auth.openai.com/email-verification",
            "otp_delivery_required": False, "classification_source": "existing_otp_sent",
        }
        referer = "https://auth.openai.com/email-verification"
    return state, after_ts, referer


def continue_existing_login(
    session,
    state: dict,
    *,
    password: str,
    otp_after_ts: float,
    validate_otp: Callable[[dict, float, str | None], dict],
    finalize: Callable[[str, str], tuple[dict, str]],
    otp_code: str | None = None,
    totp_secret: str | None = None,
    reauth: bool = False,
    progress: dict | None = None,
    on_state: Callable[[dict], None] | None = None,
) -> LoginResult:
    """沿用当前授权；profile 交回注册方，其余终态完成个人选区及回调。"""
    progress = progress if progress is not None else {}
    referer = auth.get_auth_continue_url(state) or "https://auth.openai.com/"
    if on_state is not None:
        on_state(state)
    pending_passwordless = bool(state.get("passwordless_email_otp_send_pending"))
    entry_step = auth.get_auth_step(state)
    if entry_step == "unknown" and state.get("classification_source") in (
        "landing_url", "client_auth_session_dump",
    ):
        entry_step = str(state.get("step") or "unknown").strip().lower()
    otp_sent = False
    visited = set()

    if not reauth:
        if _prioritize_password(state, password) and entry_step in ("password", "otp"):
            check_stop_requested()
            progress["auth_step"] = "password"
            visited.add("password")
            try:
                state = auth.verify_login_password(
                    session, password, header_profile=HeaderProfile.STANDARD, include_high_entropy=True,
                )
            except auth.PasswordRejectedError as exc:
                progress["password_state"] = "rejected"
                rejected = exc.result if isinstance(exc.result, dict) else {}
                progress["auth_step"] = "otp"
                if pending_passwordless and urlsplit(auth.get_auth_continue_url(rejected)).path != "/api/accounts/email-otp/send":
                    state, otp_after_ts, referer = _deliver_otp(session, state, passwordless=True)
                else:
                    otp_after_ts = time.time()
                    state = auth.request_login_otp(session, rejected, include_high_entropy=True)
                    referer = auth.get_auth_continue_url(state) or "https://auth.openai.com/email-verification"
                otp_sent = True
            else:
                progress["password_state"] = "verified"
                progress["password_effective"] = True
                if on_state is not None:
                    on_state(state)
        elif pending_passwordless or state.get("otp_delivery_required"):
            progress["auth_step"] = "otp"
            state, otp_after_ts, referer = _deliver_otp(session, state, passwordless=pending_passwordless)
            otp_sent = True
        elif auth.get_auth_step(state) == "password":
            progress["auth_step"] = "otp"
            otp_after_ts = time.time()
            state = auth.request_login_otp(session, state, include_high_entropy=True)
            referer = auth.get_auth_continue_url(state) or "https://auth.openai.com/email-verification"
            otp_sent = True

        if auth.get_auth_step(state) == "otp":
            if urlsplit(auth.get_auth_continue_url(state)).path == "/api/accounts/email-otp/send":
                progress["auth_step"] = "otp"
                otp_after_ts = time.time()
                state = auth.request_login_otp(session, state, include_high_entropy=True)
            elif not otp_sent and (
                state.get("passwordless_email_otp_send_pending") or state.get("otp_delivery_required")
            ):
                progress["auth_step"] = "otp"
                state, otp_after_ts, referer = _deliver_otp(
                    session, state, passwordless=bool(state.get("passwordless_email_otp_send_pending")),
                )

    while True:
        check_stop_requested()
        step = auth.get_auth_step(state)
        progress["auth_step"] = step
        if step in visited or step == "unknown":
            raise LoginFlowError("服务端后续认证步骤未知、冲突或重复")
        visited.add(step)
        if step == "password" and reauth:
            if not str(password or "").strip():
                raise LoginFlowError("服务端要求密码验证，但账号没有已保存的 OpenAI 登录密码", "password")
            state = auth.verify_login_password(
                session, password.strip(), header_profile=HeaderProfile.STANDARD,
            )
            if auth.get_auth_step(state) == "otp" and otp_code is None:
                state = auth.request_login_otp(session, state, resend=False)
        elif step == "otp":
            if reauth and state.get("otp_delivery_required") and otp_code is None:
                state = auth.request_login_otp(session, state, resend=False)
            state = validate_otp(state, otp_after_ts, otp_code)
            otp_code = None
            referer = "https://auth.openai.com/email-verification"
            if on_state is not None:
                on_state(state)
        elif step == "totp" and not reauth:
            state = auth.verify_login_totp(
                session, state, totp_secret, header_profile=HeaderProfile.STANDARD, include_high_entropy=True,
            )
            referer = "https://auth.openai.com/mfa"
        elif step == "profile" and not reauth:
            return LoginResult(state, referer)
        elif step == "workspace":
            page = state.get("page") or {}
            payload = page.get("payload") or {}
            workspace_id = auth.select_personal_workspace_id(payload.get("workspaces"))
            next_url = auth.select_workspace_continue_url(
                session, workspace_id, referer="https://auth.openai.com/",
                require_personal=True,
            )
            state = {"continue_url": next_url}
            referer = "https://auth.openai.com/workspace"
        elif step == "callback":
            continue_url = auth.get_auth_continue_url(state)
            if not continue_url:
                raise LoginFlowError("缺少 continue_url，无法完成 OAuth 回调", "callback")
            session_info, access_token = finalize(continue_url, referer)
            return LoginResult(state, referer, session_info, access_token)
        else:
            raise LoginFlowError("重认证返回未知或不支持的认证落点", step)
