# -*- coding: utf-8 -*-
"""
注册后处理模块：
    1. 拉取 /api/auth/session，从中抽取 accessToken / user 信息
    2. 设置 2FA（TOTP），返回 secret
    3. 把账号信息（邮箱 + accessToken + TOTP secret）落盘成 JSON

整体复用注册阶段的 BrowserSession（同一 cookie jar / 同一 IP / 同一 UA），
避免再起新会话被风控关联或缺失登录态。
"""
import json
import logging
import random
import re
import time
from datetime import datetime
from pathlib import Path
import threading
from urllib.parse import urlencode, urljoin, urlparse

from requests.exceptions import HTTPError, TooManyRedirects

from core.openai.account.totp_enrollment import EnrollmentRefusal, enroll_totp, twofa_stage
from core.openai.auth.auth_flow import AuthActions, AuthContext, AuthEntry, AuthFlowError, AuthPurpose, run_auth_flow

from core.openai.transport.session import BrowserSession, HeaderProfile, attach_sentinel_credentials, reset_retryable_circuit
from core.infra.humanize import delay as human_delay
from core.infra.http_diagnostics import exception_summary, safe_url
from core.infra.job_context import StopRequested, check_stop_requested

logger = logging.getLogger(__name__)

# 输出目录（与项目根 .claude/ 工作区分离，单独放在 accounts/）
_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_ACCOUNTS_DIR = _PROJECT_ROOT / "accounts"
_BATCH_ARCHIVE_LOCK = threading.RLock()


def normalize_chatgpt_session(session_info: dict, *, expected_email: str | None = None) -> dict:
    """校验并转换 /api/auth/session，供注册与已有账户刷新共用。"""
    if not isinstance(session_info, dict):
        raise ValueError("ChatGPT session 必须是对象")

    access_token = str(session_info.get("accessToken") or "").strip()
    user = session_info.get("user")
    account = session_info.get("account")
    expires = session_info.get("expires")
    if not access_token:
        raise ValueError("ChatGPT session 缺少 accessToken")
    if not isinstance(user, dict):
        raise ValueError("ChatGPT session.user 结构无效")
    if not isinstance(account, dict):
        raise ValueError("ChatGPT session.account 结构无效")
    if not isinstance(expires, str) or not expires.strip():
        raise ValueError("ChatGPT session.expires 结构无效")

    session_email = str(user.get("email") or "").strip()
    expected = str(expected_email or "").strip()
    if expected:
        if not session_email:
            raise ValueError("ChatGPT session.user 缺少 email，无法确认目标账户")
        if session_email.casefold() != expected.casefold():
            raise ValueError("ChatGPT session 邮箱与目标账户不一致")

    return {
        "access_token": access_token,
        "user_id": user.get("id"),
        "user_name": user.get("name"),
        "plan_type": account.get("planType"),
        "expires_at": expires.strip(),
        "session_email": session_email,
        "extra": {
            "user": dict(user),
            "account": dict(account),
            "expires": expires.strip(),
        },
    }


def _post_register_dwell_seconds() -> float:
    try:
        from config import register as _register_cfg

        raw = str(getattr(_register_cfg, "POST_REGISTER_DWELL_SECONDS_RANGE", "18,45") or "0,0").strip()
    except Exception:
        raw = "0,0"
    try:
        parts = [float(x.strip()) for x in raw.replace(";", ",").replace("|", ",").split(",") if x.strip()]
        if not parts:
            lo = hi = 0.0
        elif len(parts) == 1:
            lo = hi = parts[0]
        else:
            lo, hi = parts[0], parts[1]
    except Exception:
        lo = hi = 0.0
    lo, hi = max(0.0, lo), max(0.0, hi)
    if hi < lo:
        lo, hi = hi, lo
    seconds = random.uniform(lo, hi) if hi > lo else lo
    return max(0.0, min(300.0, seconds))


def post_register_dwell(email: str, *, label: str = "注册后") -> None:
    """注册成功后随机停留一段时间；供不同浏览器驱动复用。"""
    seconds = _post_register_dwell_seconds()
    if seconds <= 0:
        return
    logger.info("[%s] 注册成功后随机停留 %.1fs：%s", label, seconds, email)
    time.sleep(seconds)


def _account_material_line(email: str, row: dict | None = None) -> str:
    """优先输出 Outlook 原始素材；没有素材时退回邮箱地址。"""
    if row:
        return row.get("original_email_line") or row.get("email") or email
    return email


def _account_copy_line(material_line: str, access_token: str, totp_secret: str | None = None) -> str:
    """生成包含 token 的整行归档，方便从批次汇总文件里复制。"""
    return f"{material_line}----{access_token}----{totp_secret}" if totp_secret else f"{material_line}----{access_token}"


def create_batch_archive_dir(count: int, workers: int = 1) -> Path:
    """为一次运行创建批次归档目录，例如 accounts/20260509-10个-3线程。"""
    day = datetime.now().strftime("%Y%m%d")
    base_name = f"{day}-{count}个" if workers <= 1 else f"{day}-{count}个-{workers}线程"
    folder = _ACCOUNTS_DIR / base_name
    suffix = 2
    while folder.exists():
        folder = _ACCOUNTS_DIR / f"{base_name}-{suffix}"
        suffix += 1
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "注册成功的邮箱.txt").write_text("", encoding="utf-8")
    (folder / "注册成功的token.txt").write_text("", encoding="utf-8")
    (folder / "注册成功整行.txt").write_text("", encoding="utf-8")
    (folder / "注册成功账号.json").write_text("[]\n", encoding="utf-8")
    return folder


def _append_line(path: Path, line: str) -> None:
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(line + "\n")


def _append_batch_archive(
    *,
    row_id: int,
    email: str,
    access_token: str,
    totp_secret: str | None,
    email_source: str | None,
    proxy_used: str | None,
    extra: dict,
    batch_dir: Path | None,
) -> Path:
    """把注册成功账号追加到本次批次目录的 TXT/JSON 文件中。"""
    from core.infra import db

    folder = batch_dir or create_batch_archive_dir(count=1)
    row = db.get_account(row_id) or {}
    folder.mkdir(parents=True, exist_ok=True)
    material_line = _account_material_line(email, row)
    copy_line = _account_copy_line(material_line, access_token, totp_secret)
    archive = {
        "id": row_id,
        "email": email,
        "email_source": email_source,
        "proxy_used": proxy_used,
        "access_token": access_token,
        "totp_secret": totp_secret,
        "material_line": material_line,
        "copy_line": copy_line,
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        "row": row,
        "extra": extra,
    }

    with _BATCH_ARCHIVE_LOCK:
        _append_line(folder / "注册成功的邮箱.txt", material_line)
        _append_line(folder / "注册成功的token.txt", access_token)
        _append_line(folder / "注册成功整行.txt", copy_line)

        json_path = folder / "注册成功账号.json"
        try:
            rows = json.loads(json_path.read_text(encoding="utf-8")) if json_path.exists() else []
        except Exception:
            rows = []
        if not isinstance(rows, list):
            rows = []
        rows.append(archive)
        json_path.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return folder


_CALLBACK_REDIRECT_STATUSES = (301, 302, 303, 307, 308)
_STREAM_SKIP_EXCLUDED_PATHS = ("/workspace", "/consent", "/sign-in-with-chatgpt/")


def _is_chatgpt_url(url: str) -> bool:
    return (urlparse(str(url or "")).hostname or "").lower() == "chatgpt.com"


def _should_stream_callback_target(url: str) -> bool:
    parsed = urlparse(str(url or ""))
    if (parsed.hostname or "").lower() != "chatgpt.com":
        return False
    low_path = (parsed.path or "").lower()
    return not any(token in low_path for token in _STREAM_SKIP_EXCLUDED_PATHS)


def _header_get_case_insensitive(headers, name: str) -> str:
    if not headers:
        return ""
    target = name.lower()
    if hasattr(headers, "items"):
        for key, value in headers.items():
            if str(key).lower() == target:
                text = str(value or "").strip()
                if text:
                    return text
    return ""


def follow_oauth_callback(
    session: BrowserSession, continue_url: str, referer: str = "https://auth.openai.com/about-you",
    *, user_initiated: bool = True, include_high_entropy: bool = False,
    raise_for_status: bool = False, personal_workspace: bool = False,
    preserve_fetch_user_on_redirects: bool = False,
) -> str:
    """
    步骤12.5: 跟随 create_account 返回的 continue_url，完成 OAuth 回调。

    create_account 成功后返回的 continue_url 一般指向
        https://auth.openai.com/authorize/continue?...
    它会再 302 到
        https://chatgpt.com/api/auth/callback/openai?code=...&state=...
    回调请求会让 chatgpt.com 设置 `__Secure-next-auth.session-token` cookie，
    之后 /api/auth/session 才能返回 accessToken。

    Returns:
        重定向链最终落点 URL（一般是 chatgpt.com 站内地址）
    """
    if not continue_url:
        raise ValueError("continue_url 为空，无法完成 OAuth 回调")

    from core.openai.auth.openai_auth import (
        extract_workspace_id, extract_personal_workspace_id, select_workspace_continue_url,
    )

    logger.info("[OAuth回调] 跟随 continue_url 完成 OAuth 回调...")
    current_url = continue_url
    hop_user_initiated = bool(user_initiated)
    resp = None
    for redirect_count in range(31):
        if _is_chatgpt_url(current_url):
            headers = session.get_chatgpt_navigate_headers(
                referer=referer, user_initiated=hop_user_initiated,
                include_high_entropy=include_high_entropy,
            )
        else:
            headers = session.get_auth_navigate_headers(
                referer=referer, user_initiated=hop_user_initiated,
                include_high_entropy=include_high_entropy,
            )
        get_kwargs = {"headers": headers, "allow_redirects": False}
        if _should_stream_callback_target(current_url):
            get_kwargs["stream"] = True
        resp = session.get(current_url, **get_kwargs)

        status_code = int(getattr(resp, "status_code", 0) or 0)
        if status_code in _CALLBACK_REDIRECT_STATUSES:
            location = _header_get_case_insensitive(getattr(resp, "headers", None), "location")
            if not location:
                break
            if redirect_count == 30:
                raise TooManyRedirects("OAuth callback 重定向超过 30 次")
            current_url = urljoin(current_url, location)
            if not preserve_fetch_user_on_redirects:
                hop_user_initiated = False
            continue

        effective_url = str(getattr(resp, "url", "") or current_url)
        effective_path = (urlparse(effective_url).path or "").lower()
        if status_code == 200 and "/workspace" in effective_path:
            if redirect_count == 30:
                raise TooManyRedirects("OAuth callback 重定向超过 30 次")
            if personal_workspace:
                workspace_id = extract_personal_workspace_id(session)
            else:
                workspace_id = extract_workspace_id(
                    session, url=effective_url, html_text=str(getattr(resp, "text", "") or ""),
                )
            if not workspace_id:
                raise RuntimeError("OAuth 回调落入 /workspace 页面但无法提取 workspace_id")
            select_referer = effective_url if effective_url.startswith("https://auth.openai.com") else "https://auth.openai.com/"
            current_url = select_workspace_continue_url(
                session,
                workspace_id,
                referer=select_referer,
                **({"require_personal": True} if personal_workspace else {}),
            )
            hop_user_initiated = False
            continue
        break

    status_code = int(getattr(resp, "status_code", 0) or 0)
    if raise_for_status and status_code >= 400:
        raise_fn = getattr(resp, "raise_for_status", None)
        if callable(raise_fn):
            raise_fn()
        raise RuntimeError(f"OAuth callback 失败: HTTP {status_code}")

    final_url = str(getattr(resp, "url", "") or current_url)
    logger.info("[OAuth回调] 完成, 最终落点: %s", safe_url(final_url))
    return getattr(resp, "url", final_url)


def fetch_session(session: BrowserSession, *, include_high_entropy: bool = False) -> dict:
    """
    GET https://chatgpt.com/api/auth/session
    注册成功后立刻调用，拿到 accessToken / user / account / expires。

    Returns:
        完整 session JSON，包含字段:
            - accessToken: str (Bearer token, 用于 backend-api 调用)
            - user: {id, name, email, idp, iat, mfa}
            - account: {id, planType, structure, ...}
            - expires: ISO 时间字符串
    """
    url = "https://chatgpt.com/api/auth/session"
    headers = session.get_nextauth_headers(
        referer="https://chatgpt.com/", include_high_entropy=include_high_entropy,
    )
    headers.pop("content-type", None)
    headers.pop("Content-Type", None)

    logger.info("[Session] 拉取 ChatGPT session 信息...")
    resp = session.get(url, headers=headers)
    resp.raise_for_status()
    data = resp.json()

    if not data.get("accessToken"):
        response_headers = getattr(resp, "headers", {}) or {}
        content_type = response_headers.get("Content-Type") or response_headers.get("content-type") or "<missing>"
        response_target = safe_url(getattr(resp, "url", "") or url)
        user = data.get("user")
        account = data.get("account")
        payload_keys = ",".join(sorted(str(key) for key in data)) or "<empty>"
        user_fields = ",".join(sorted(str(key) for key in user)) if isinstance(user, dict) else type(user).__name__
        account_fields = ",".join(sorted(str(key) for key in account)) if isinstance(account, dict) else type(account).__name__
        logger.error(
            "[Session] 响应缺少 accessToken: status=%s url=%s content_type=%s "
            "payload_type=%s payload_keys=%s user_fields=%s account_fields=%s expires_present=%s",
            getattr(resp, "status_code", "<unknown>"), response_target, content_type,
            type(data).__name__, payload_keys, user_fields, account_fields, bool(data.get("expires")),
        )
        raise RuntimeError("未拿到 accessToken，登录态可能未建立")

    user = data.get("user") or {}
    account = data.get("account") or {}
    logger.info(
        f"[Session] 成功，user_id={user.get('id')}, email={user.get('email')}, "
        f"plan={account.get('planType')}, mfa={user.get('mfa')}"
    )
    return data


class AuthSessionError(RuntimeError):
    def __init__(self, message: str, stage: str):
        super().__init__(message)
        self.stage = stage


def complete_auth_session(
    session: BrowserSession, continue_url: str, *, referer: str,
    user_initiated: bool = True, include_high_entropy: bool = False,
    personal_workspace: bool = False, session_attempts: int = 1,
    post_auth_delay: bool = False,
    preserve_fetch_user_on_redirects: bool = False,
) -> tuple[dict, str]:
    """回调仅启动一次；各入口只改变回调选区规则与 session 读取预算。"""
    if not str(continue_url or "").strip():
        raise AuthSessionError("缺少 continue_url，无法完成 OAuth 回调", "callback")
    check_stop_requested()
    try:
        follow_oauth_callback(
            session, continue_url, referer=referer, user_initiated=user_initiated,
            include_high_entropy=include_high_entropy, raise_for_status=True,
            personal_workspace=personal_workspace,
            preserve_fetch_user_on_redirects=preserve_fetch_user_on_redirects,
        )
    except (StopRequested, TooManyRedirects, ValueError):
        raise
    except Exception as exc:
        raise AuthSessionError(f"OAuth 回调失败：{exception_summary(exc)}", "callback") from exc
    if post_auth_delay:
        human_delay("post_auth")
    for attempt in range(1, session_attempts + 1):
        check_stop_requested()
        try:
            info = fetch_session(session, include_high_entropy=include_high_entropy)
        except (StopRequested, TooManyRedirects):
            raise
        except Exception as exc:
            if attempt == session_attempts:
                raise AuthSessionError(f"拉取 Session Token 重试耗尽：{exception_summary(exc)}", "session") from exc
            reset_retryable_circuit(session)
            time.sleep(2.0 ** (attempt - 1))
        else:
            return info, info["accessToken"]


def _clear_twofa_session_circuit(
    session: BrowserSession, *, source: str = "可选预热"
) -> None:
    """清理 2FA 可恢复步骤产生的熔断状态。"""
    blocked_reason = str(getattr(session, "blocked_reason", "") or "")
    reset = getattr(session, "reset_circuit_breaker", None)
    if callable(reset):
        reset()
    elif getattr(session, "blocked_until", 0.0):
        session.blocked_until = 0.0
        session.blocked_reason = ""
    if blocked_reason:
        logger.info("[2FA] 已清理%s产生的熔断状态", source)


_RETRYABLE_REAUTH_HINTS = (
    "403", "408", "425", "429", "500", "502", "503", "504",
    "proxy", "socks", "timeout", "timed out", "connection", "closed",
    "reset", "temporarily unavailable", "熔断冷却",
)


class TwofaDeviceContextError(RuntimeError):
    """重认证设备身份错误，仅携带固定原因，不含 Cookie 或设备值。"""

    def __init__(self, reason: str):
        super().__init__("重认证缺少唯一有效设备 Cookie" if reason == "cookie_unavailable"
                         else "重认证设备身份发生变化")
        self.reason = reason
        self.twofa_stage = "reauth"


def _is_retryable_reauth_error(exc: BaseException) -> bool:
    """仅重试限流、服务端错误和传输故障，不重试普通业务 4xx。"""
    if isinstance(exc, TwofaDeviceContextError):
        return False
    response = getattr(exc, "response", None)
    try:
        status = int(getattr(response, "status_code", 0) or 0)
    except (TypeError, ValueError):
        status = 0
    if status:
        return status in (403, 408, 425, 429) or status >= 500
    text = str(exc or "").lower()
    return any(hint in text for hint in _RETRYABLE_REAUTH_HINTS)


def _trigger_reauth_with_retry(
    session: BrowserSession, email: str, *, bind_device_from_csrf: bool = False,
) -> str:
    """对 CSRF + signin 阶段的临时故障执行有限指数退避重试。"""
    from config import twofa as _twofa_cfg

    max_attempts = max(1, min(8, int(
        getattr(_twofa_cfg, "TWOFA_REAUTH_MAX_ATTEMPTS", 3) or 3
    )))
    base_delay = max(0.0, min(60.0, float(
        getattr(_twofa_cfg, "TWOFA_REAUTH_RETRY_DELAY", 3.0) or 0.0
    )))
    last_exc: BaseException | None = None
    if bind_device_from_csrf:
        bound_device_id: str | None = None

        def prepare_device() -> None:
            nonlocal bound_device_id
            check_stop_requested()
            device_id = session.get_server_device_id()
            if bound_device_id is None:
                if not device_id:
                    raise TwofaDeviceContextError("cookie_unavailable")
                bound_device_id = device_id
                session.device_id = device_id
                logger.info("[2FA] 重认证设备身份已绑定（来源=ChatGPT Cookie）")
            elif device_id != bound_device_id:
                raise TwofaDeviceContextError("identity_changed")

    for attempt in range(1, max_attempts + 1):
        try:
            auth_url = _trigger_reauth(
                session, email, before_signin=prepare_device if bind_device_from_csrf else None,
            )
            if attempt > 1:
                logger.info("[2FA] 重认证发起重试成功：attempt=%s/%s", attempt, max_attempts)
            return auth_url
        except StopRequested:
            raise
        except Exception as exc:
            last_exc = exc
            retryable = _is_retryable_reauth_error(exc)
            response = getattr(exc, "response", None)
            status = getattr(response, "status_code", None)
            if str(status) == "403" or (status is None and re.search(r"\b403\b", str(exc))):
                retryable = False
            if attempt >= max_attempts or not retryable:
                logger.warning(
                    "[2FA] 重认证发起失败且不再重试：attempt=%s/%s retryable=%s error=%s",
                    attempt, max_attempts, retryable, exception_summary(exc),
                )
                raise
            _clear_twofa_session_circuit(session, source="重认证请求")
            delay = min(120.0, base_delay * (2 ** (attempt - 1)))
            logger.warning(
                "[2FA] 重认证发起临时失败：attempt=%s/%s error=%s；%.1fs 后重试",
                attempt, max_attempts, exception_summary(exc), delay,
            )
            if delay > 0:
                time.sleep(delay)

    assert last_exc is not None
    raise last_exc


def _follow_reauth_with_retry(session: BrowserSession, auth_url: str) -> str:
    """重试跨站 authorize 导航；首个 403 下发的 CF Cookie 可供下一轮复用。"""
    from config import twofa as _twofa_cfg

    max_attempts = max(1, min(8, int(
        getattr(_twofa_cfg, "TWOFA_REAUTH_MAX_ATTEMPTS", 3) or 3
    )))
    base_delay = max(0.0, min(60.0, float(
        getattr(_twofa_cfg, "TWOFA_REAUTH_RETRY_DELAY", 3.0) or 0.0
    )))

    _warm_auth_document_for_reauth(session)

    for attempt in range(1, max_attempts + 1):
        try:
            result = _follow_reauth(session, auth_url)
            if attempt > 1:
                logger.info("[2FA] authorize 导航重试成功：attempt=%s/%s", attempt, max_attempts)
            return result
        except StopRequested:
            raise
        except Exception as exc:
            retryable = _is_retryable_reauth_error(exc)
            if attempt >= max_attempts or not retryable:
                logger.warning(
                    "[2FA] authorize 导航失败且不再重试：attempt=%s/%s retryable=%s error=%s",
                    attempt, max_attempts, retryable, exception_summary(exc),
                )
                raise
            _clear_twofa_session_circuit(session, source="authorize 导航")
            delay = min(120.0, base_delay * (2 ** (attempt - 1)))
            logger.warning(
                "[2FA] authorize 导航临时失败：attempt=%s/%s error=%s；"
                "%.1fs 后复用 CF Cookie 重试",
                attempt, max_attempts, exception_summary(exc), delay,
            )
            if delay > 0:
                time.sleep(delay)

    raise RuntimeError("authorize 导航重试耗尽")


def _warm_auth_document_for_reauth(session: BrowserSession) -> None:
    """预热 auth.openai.com 顶层文档；403 时保留新 Cookie 后有限重试。"""
    get_headers = getattr(session, "get_auth_navigate_headers", None)
    request_get = getattr(session, "get", None)
    if not callable(get_headers) or not callable(request_get):
        return
    headers = get_headers(referer="", user_initiated=False)
    for attempt in range(1, 3):
        try:
            resp = request_get(
                "https://auth.openai.com/log-in",
                headers=headers,
                allow_redirects=True,
            )
            status = int(getattr(resp, "status_code", 0) or 0)
            if status < 400:
                logger.info("[2FA] Auth document 预热完成")
                return
            logger.info("[2FA] Auth document 预热返回 HTTP %s，保留响应 Cookie", status)
        except StopRequested:
            raise
        except Exception as exc:
            logger.debug("[2FA] Auth document 预热异常：%s", exception_summary(exc))
        _clear_twofa_session_circuit(session, source="Auth document 预热")
        if attempt < 2:
            time.sleep(float(attempt))
    logger.info("[2FA] Auth document 预热未通过，继续正式 authorize 重试链")


def _trigger_reauth(session: BrowserSession, email: str, *, before_signin=None) -> str:
    """
    步骤2-3: 发起密码重认证，返回 OpenAI authorize URL。
    重定向链会自动触发邮箱发送一份新的 OTP（用于 2FA 重认证）。
    """
    # 重新拿一次 csrf（旧的可能已过期）
    csrf_url = "https://chatgpt.com/api/auth/csrf"
    csrf_resp = session.get(csrf_url, headers=session.get_nextauth_csrf_headers(referer="https://chatgpt.com/"))
    csrf_resp.raise_for_status()
    csrf_token = csrf_resp.json()["csrfToken"]
    logger.info("[2FA] 重认证 CSRF token 已获取")
    if before_signin is not None:
        before_signin()
        check_stop_requested()

    # POST /api/auth/signin/openai 带 reauth 参数
    query = {
        "connection": "password",
        "login_hint": email,
        "reauth": "password",
        "max_age": "0",
        "ext-oai-did": session.device_id,
    }
    signin_url = "https://chatgpt.com/api/auth/signin/openai?" + urlencode(query)

    headers = session.get_nextauth_signin_headers(referer="https://chatgpt.com/")

    body = urlencode({
        "callbackUrl": "https://chatgpt.com/?action=enable&factor=totp",
        "csrfToken": csrf_token,
        "json": "true",
    })

    logger.info("[2FA] 发起重认证 signin/openai...")
    resp = session.post(signin_url, headers=headers, data=body)
    resp.raise_for_status()
    auth_url = resp.json().get("url")
    if not auth_url:
        raise RuntimeError("未拿到 reauth authorize URL")
    return auth_url


def _follow_reauth(session: BrowserSession, auth_url: str) -> str:
    """
    步骤3: 跟随 authorize URL 触发邮箱 OTP 发送。
    auth.openai.com 会重定向到 /email-verification 页面，期间发送 OTP 邮件。
    """
    from core.openai.auth.openai_auth import _rotate_document_navigation_id

    headers = session.get_auth_navigate_headers(referer="https://chatgpt.com/")
    logger.info("[2FA] 跟随 authorize URL，触发 OTP 发送...")
    resp = session.get(auth_url, headers=headers, allow_redirects=True)
    _rotate_document_navigation_id(session)
    resp.raise_for_status()
    logger.info("[2FA] 落点 URL: %s", safe_url(resp.url))
    return str(getattr(resp, "url", "") or "")


class TwofaOtpRequestError(RuntimeError):
    """保留响应供上层识别，但不将响应体或凭证写入错误日志。"""

    def __init__(self, response, *, code: str, challenge: bool, business_error: bool = False):
        self.response = response
        self.status_code = int(response.status_code)
        self.error_code = code
        self.challenge = challenge
        self.business_error = business_error
        headers = {str(k).lower(): str(v) for k, v in (getattr(response, "headers", {}) or {}).items()}
        request_id = headers.get("cf-ray") or headers.get("x-request-id") or ""
        request_id = re.sub(r"[^a-zA-Z0-9_-]", "", request_id)[:80]
        hint = ("服务端要求交互验证，自动重试已停止，可在官方页面完成设置" if challenge else
                "服务端明确拒绝重认证，请检查账号或登录权限" if code or business_error else
                "重认证 OTP 请求被拒绝，未返回明确错误码")
        super().__init__(f"{hint}（HTTP {self.status_code}，阶段=OTP 验证" +
                         (f"，error_code={code}" if code else "") +
                         (f"，request_id={request_id}" if request_id else "") + "）")


def _otp_request_error(response) -> TwofaOtpRequestError:
    try:
        payload = response.json()
    except Exception:
        payload = {}
    error = payload.get("error") if isinstance(payload, dict) else None
    code = (error.get("code") or error.get("type") or "") if isinstance(error, dict) else ""
    if not code and isinstance(payload, dict):
        code = payload.get("code") or payload.get("error_code") or ""
    # 仅允许短错误标识，避免把服务端回显的敏感内容混入日志。
    code = str(code)
    code = code if re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", code) else ""
    headers = {str(k).lower(): str(v) for k, v in (getattr(response, "headers", {}) or {}).items()}
    body = str(getattr(response, "text", "") or "")[:8192].lower()
    challenge = (headers.get("cf-mitigated", "").lower() == "challenge" or
                 any(marker in body for marker in ("cf-chl-", "challenge-platform", "captcha")))
    return TwofaOtpRequestError(response, code=code, challenge=challenge, business_error=bool(error))


def _validate_twofa_otp_with_retry(
    session: BrowserSession,
    code: str,
    sentinel_header: str | None = None,
    so_header: str | None = None,
) -> dict:
    """只重试无业务拒绝的 403/429；复用当前 email_otp_validate 凭据。"""
    from config import twofa as cfg
    attempts = max(1, min(8, int(getattr(cfg, "TWOFA_REAUTH_MAX_ATTEMPTS", 3) or 3)))
    delay = max(0.0, min(60.0, float(getattr(cfg, "TWOFA_REAUTH_RETRY_DELAY", 3.0) or 0.0)))
    for attempt in range(1, attempts + 1):
        try:
            return _validate_reauth_otp(session, code, sentinel_header, so_header)
        except TwofaOtpRequestError as exc:
            if exc.challenge or exc.error_code or exc.business_error or attempt >= attempts:
                raise
            headers = {str(k).lower(): str(v) for k, v in (getattr(exc.response, "headers", {}) or {}).items()}
            retry_after = headers.get("retry-after", "").strip()
            if retry_after and (not retry_after.isdigit() or len(retry_after) > 3 or int(retry_after) > 120):
                raise
            wait = max(min(120.0, delay * 2 ** (attempt - 1)), int(retry_after or 0))
            logger.warning("[2FA] OTP 请求临时拒绝 HTTP %s，%.1fs 后复用原会话重试（%s/%s），不重新发码",
                           exc.status_code, wait, attempt, attempts)
            if wait:
                time.sleep(wait)
            _clear_twofa_session_circuit(session, source="OTP 临时拒绝")
    raise RuntimeError("2FA OTP 重试耗尽")


def _validate_reauth_otp(
    session: BrowserSession,
    code: str,
    sentinel_header: str | None = None,
    so_header: str | None = None,
) -> dict:
    """提交邮箱 OTP，保留完整认证状态供登录或查活入口消费。"""
    url = "https://auth.openai.com/api/accounts/email-otp/validate"
    headers = session.get_auth_headers(referer="https://auth.openai.com/email-verification")
    if sentinel_header:
        attach_sentinel_credentials(headers, sentinel_header, so_header)
    body = json.dumps({"code": code})

    logger.info("[2FA] 提交重认证 OTP，code_present=%s", bool(code))
    resp = session.post(url, headers=headers, data=body)


    if resp.status_code in (403, 429):
        raise _otp_request_error(resp)
    resp.raise_for_status()
    data = resp.json()
    from core.openai.auth.openai_auth import _sync_auth_page_from_data
    _sync_auth_page_from_data(session, data)
    return data





def setup_2fa_inline(
    session: BrowserSession,
    access_token: str,
    *,
    on_pending_secret=None,
    include_high_entropy: bool = False,
) -> str:
    """注册业务入口：借用当前授权，pending 交付失败直接阻断绑定。"""
    return enroll_totp(
        session, access_token, on_pending_secret=on_pending_secret,
        include_high_entropy=include_high_entropy,
    )


class MissingTotpSecretError(RuntimeError):
    """远端已启用，无法从本地恢复凭据。"""


def setup_2fa(
    session: BrowserSession,
    email: str,
    otp_code: str | None = None,
    access_token: str | None = None,
    password: str | None = None,
    *,
    on_pending_secret=None,
    on_access_token=None,
    try_existing_access_token: bool = False,
    skip_if_mfa_enabled: bool = False,
    on_already_enabled=None,
    bind_device_from_csrf: bool = False,
) -> str:
    """
    完整的 2FA 设置流程。
    会触发再发一份邮箱验证码：
        - USE_EMAIL_SERVICE=True 时自动从 Outlook 账号池拉取
        - 否则需要用户手动输入

    Args:
        session: 已完成注册的会话
        email: 账号邮箱（用作 login_hint）
        otp_code: 邮箱验证码（None 则按上述策略获取）
        access_token: 主动设置优先用现有令牌查询；未启用优先查询的调用方可用它预热。
        bind_device_from_csrf: 主动设置重认证在正式 CSRF 后绑定真实设备，其他入口保持原策略。

    Returns:
        TOTP secret（Base32 字符串），可直接用于 pyotp.TOTP() 生成 6 位动态码
    """
    # 用模块属性读，支持 WebUI 热加载
    from config import email as _email_cfg
    from core.openai.auth.chatgpt_bootstrap import authenticated_bootstrap

    logger.info("=" * 60)
    logger.info("开始设置 2FA")
    logger.info("=" * 60)

    # 独立补设先用账号现有 AT；注册回退不启用该分支，避免改变注册快路径边界。
    from core.openai.auth.openai_auth import (
        get_mfa_enabled, probe_registration_state, request_login_otp,
        request_sentinel_token, build_sentinel_header,
    )

    def recover_secret() -> str:
        with twofa_stage("recover_secret"):
            secret = str(on_already_enabled() or "").strip() if on_already_enabled else ""
            if not secret:
                raise MissingTotpSecretError("已确认 TOTP 启用，但本地没有可恢复 secret")
            return secret

    if try_existing_access_token and access_token:
        logger.info("[2FA] 使用现有 AT 初查 MFA 状态")
        try:
            with twofa_stage("mfa_initial"):
                enabled = get_mfa_enabled(session, access_token, require_http_200=True)
        except HTTPError as exc:
            if exc.response is None or exc.response.status_code != 401:
                raise
            logger.info("[2FA] MFA 初查收到 HTTP 401，跳过旧 AT 预热，进入重认证")
        else:
            if enabled:
                logger.info("[2FA] MFA 初查 HTTP 200：已启用，恢复本地密钥")
                return recover_secret()
            logger.info("[2FA] MFA 初查 HTTP 200：未启用，使用现有 AT 绑定")
            try:
                return enroll_totp(session, access_token, on_pending_secret=on_pending_secret,
                                   require_http_200=True)
            except EnrollmentRefusal as exc:
                if (getattr(exc, "twofa_stage", None) != "enroll" or exc.response is None
                        or exc.recent_auth_required is not True or exc.all_attempts_unwritten is not True):
                    raise
                logger.info("[2FA] 首次登记明确未写入且要求近期认证")
        # 两个分支共用下方唯一一次认证；不预热旧 AT，不在新 AT 路径捕获回退条件。
        _clear_twofa_session_circuit(session, source="现有 AT MFA 尝试")
    elif access_token:
        try:
            logger.info("[2FA] 使用现有 accessToken 预热登录态...")
            authenticated_bootstrap(session, access_token, strict=False)
            human_delay("navigate")
            logger.info("[2FA] accessToken 可选预热流程结束")
        except StopRequested:
            raise
        except Exception as exc:
            logger.warning("[2FA] accessToken 预热失败，继续重认证：%s", type(exc).__name__)
        finally:
            _clear_twofa_session_circuit(session, source="可选预热")


    reauth_otp_after_ts = 0.0

    def initialize(ctx):
        nonlocal reauth_otp_after_ts
        logger.info("[2FA] 阶段1：发起密码重认证")
        reauth_otp_after_ts = time.time()
        auth_url = _trigger_reauth_with_retry(session, email, bind_device_from_csrf=bind_device_from_csrf)
        human_delay("api")
        _follow_reauth_with_retry(session, auth_url)
        # 2FA 重认证即使已知 authorize 落点，也必须严格探测。
        state = probe_registration_state(session, email)
        ctx.callback_referer = get_auth_continue_url(state) or "https://auth.openai.com/"
        return state

    def validate_otp(state: dict, after_ts: float, code: str | None) -> dict:
        if code is None:
            if _email_cfg.USE_EMAIL_SERVICE:
                from core.mail.email_provider import wait_for_otp
                logger.info("[2FA] 等待当前重认证 challenge 的邮箱 OTP")
                try:
                    code = wait_for_otp(email, after_ts=after_ts, direct=True)
                except StopRequested:
                    raise
                except Exception as exc:
                    logger.warning("[2FA] 当前 challenge 取码失败，按既有策略重发：%s", exception_summary(exc))
                    after_ts = time.time()
                    request_login_otp(session, state, resend=True)
                    code = wait_for_otp(email, after_ts=max(0.0, after_ts - 120.0), direct=True)
            else:
                code = input(">>> 2FA 验证码: ").strip()
        proof = request_sentinel_token(session, "email_otp_validate")
        header, so_header = build_sentinel_header(session, proof, "email_otp_validate")
        human_delay("otp_input")
        try:
            return _validate_twofa_otp_with_retry(session, code, header, so_header)
        except StopRequested:
            raise
        except Exception as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status != 401 or not _email_cfg.USE_EMAIL_SERVICE:
                raise
            from core.mail.email_provider import wait_for_otp
            fresh = wait_for_otp(
                email, after_ts=after_ts,
                settle_seconds=max(8, int(getattr(_email_cfg, "OTP_SETTLE_SECONDS", 5) or 5)), direct=True,
            )
            return _validate_twofa_otp_with_retry(session, fresh, header, so_header)

    from core.openai.auth.openai_auth import (
        get_auth_continue_url, get_auth_step, select_personal_workspace_id,
        select_workspace_continue_url, verify_login_password,
    )

    def verify_password(ctx):
        logger.info("[2FA] 重认证进入密码验证")
        if not str(password or "").strip():
            raise AuthFlowError("服务端要求密码验证，但账号没有已保存的 OpenAI 登录密码", stage="password")
        state = verify_login_password(session, password.strip(), header_profile=HeaderProfile.STANDARD)
        if get_auth_step(state) == "otp" and otp_code is None:
            state = request_login_otp(session, state, resend=False)
        return state

    def verify_otp(ctx):
        logger.info("[2FA] 重认证进入邮箱验证")
        state = ctx.state
        if state.get("otp_delivery_required") and otp_code is None:
            state = request_login_otp(session, state, resend=False)
        state = validate_otp(state, reauth_otp_after_ts, otp_code)
        ctx.callback_referer = "https://auth.openai.com/email-verification"
        return state

    def workspace(ctx):
        payload = (ctx.state.get("page") or {}).get("payload") or {}
        workspace_id = select_personal_workspace_id(payload.get("workspaces"))
        url = select_workspace_continue_url(
            session, workspace_id, referer="https://auth.openai.com/", require_personal=True,
        )
        ctx.callback_referer = "https://auth.openai.com/workspace"
        return {"continue_url": url}

    def finalize(ctx):
        info, _token = complete_auth_session(
            session, get_auth_continue_url(ctx.state), referer=ctx.callback_referer,
            personal_workspace=True,
        )
        return info

    with twofa_stage("reauth"):
        result = run_auth_flow(
            AuthContext(session, email, AuthPurpose.TWOFA_REAUTH, AuthEntry.TWOFA_REAUTH),
            AuthActions(initialize=initialize, password=verify_password, otp=verify_otp,
                        workspace=workspace, finalize=finalize),
        )
    new_token = result.access_token
    if on_access_token is not None:
        with twofa_stage("persist_token"):
            on_access_token(str(new_token).strip())
    human_delay("api")
    if try_existing_access_token or skip_if_mfa_enabled:
        logger.info("[2FA] 重认证完成，使用新 AT 复查 MFA 状态")
        with twofa_stage("mfa_recheck"):
            enabled = (get_mfa_enabled(session, new_token, require_http_200=True)
                       if try_existing_access_token else get_mfa_enabled(session, new_token))
        if enabled:
            logger.info("[2FA] MFA 复查已启用，恢复本地密钥")
            return recover_secret()

    logger.info("[2FA] 阶段2：开始 enroll TOTP")
    return enroll_totp(session, new_token, on_pending_secret=on_pending_secret,
                       require_http_200=try_existing_access_token)


def save_account_data(
    email: str,
    access_token: str,
    totp_secret: str | None = None,
    extra: dict | None = None,
    output_path: Path | None = None,  # 兼容老接口，已废弃
    email_source: str | None = None,
    proxy_used: str | None = None,
    batch_dir: Path | None = None,
    auto_plan_check: bool | None = None,
) -> int:
    """
    将账号信息保存到本地 JSON/TXT 文件存储。
    返回新插入/更新的 row id。
    """
    from core.infra.db import insert_account
    extra = extra or {}
    normalized = normalize_chatgpt_session(
        {
            "accessToken": access_token,
            "user": extra.get("user"),
            "account": extra.get("account"),
            "expires": extra.get("expires"),
        },
        expected_email=email,
    )
    user = normalized["extra"]["user"]
    account = normalized["extra"]["account"]
    # 从 extra.codex 抽出顶层 codex 状态/错误，方便 WebUI 直接读账号字段
    codex = extra.get("codex") or {}
    codex_status = codex.get("status")  # success / failed / skipped
    codex_error = None
    if codex_status == "failed":
        codex_error = codex.get("message")

    row_id = insert_account(
        email=email,
        access_token=normalized["access_token"],
        totp_secret=totp_secret,
        user_id=user.get("id"),
        user_name=user.get("name"),
        plan_type=account.get("planType"),
        expires_at=normalized["expires_at"],
        device_id=extra.get("device_id"),
        proxy_used=proxy_used,
        email_source=email_source,
        extra=extra,
        codex_status=codex_status,
        codex_error=codex_error,
    )
    batch_folder = _append_batch_archive(
        row_id=row_id,
        email=email,
        access_token=access_token,
        totp_secret=totp_secret,
        email_source=email_source,
        proxy_used=proxy_used,
        extra=extra,
        batch_dir=batch_dir,
    )
    logger.info(f"[Save] 账号已写入 DB, id={row_id}, email={email}")
    logger.info(f"[Save] 批次归档目录: {batch_folder}")
    if auto_plan_check is None:
        try:
            from config import register as _register_cfg

            auto_plan_check = bool(getattr(_register_cfg, "AUTO_PLAN_CHECK_AFTER_REGISTER", False))
        except Exception:
            auto_plan_check = False
    if not auto_plan_check:
        logger.info(f"[Plan] 注册后自动套餐查询已跳过: id={row_id}, email={email}")
        return row_id
    # session 中的 account.planType 不能说明 Plus 试用资格。账号落库后只负责
    # 入队，由专用线程池异步查询并回写，避免占用注册工作线程。
    try:
        from core.openai.commerce.plan_check_service import enqueue_account_plan_check

        queued = enqueue_account_plan_check(
            account_id=row_id,
            email=email,
            access_token=access_token,
            trigger="registration_auto",
        )
        if queued.get("accepted"):
            logger.info(f"[Plan] 注册后自动查询已入队: id={row_id}, email={email}")
        elif queued.get("busy"):
            logger.info(f"[Plan] 账号已有套餐查询，注册流程不重复入队: id={row_id}, email={email}")
        else:
            logger.warning(f"[Plan] 注册后自动查询入队失败（不影响注册结果）: {email}, {queued.get('error')}")
    except Exception as exc:
        logger.warning(
            f"[Plan] 注册后自动查询入队异常（不影响注册结果）: "
            f"{email}, {type(exc).__name__}: {str(exc)[:180]}"
        )
    return row_id
