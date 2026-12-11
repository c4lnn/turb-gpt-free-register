# -*- coding: utf-8 -*-
"""
OpenAI Auth 模块
处理 auth.openai.com 域名下的注册请求（步骤4-5、7-8、10、12）
以及 sentinel.openai.com 的 sentinel token 请求（步骤6、9、11）
"""
import base64
import inspect
import json
import logging
import random
import re
import secrets
import time
from collections.abc import Mapping
from urllib.parse import parse_qs, urlparse, urljoin, urlsplit

import pyotp

from config import openai_protocol as _protocol_cfg
from core.infra import job_context
from core.openai.transport.session import (
    BrowserSession, HeaderProfile, attach_sentinel_credentials, reset_retryable_circuit,
)
from core.openai.auth.sentinel import build_sentinel_request_body
from core.openai.auth.sentinel_runner import SentinelSDK

logger = logging.getLogger(__name__)


def _rotate_document_navigation_id(session: BrowserSession) -> None:
    rotate = getattr(session, "rotate_document_navigation_id", None)
    if callable(rotate):
        rotate()


def _reset_auth_document_navigation_context(session: BrowserSession) -> None:
    reset = getattr(session, "reset_auth_document_navigation_context", None)
    if callable(reset):
        reset()
        return
    _rotate_document_navigation_id(session)
    if hasattr(session, "auth_page"):
        session.auth_page = ""


def _extract_auth_page_from_url(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
    except Exception:
        return ""
    for value in parse_qs(parsed.query).get("auth_page") or []:
        cleaned = str(value or "").strip()
        if cleaned:
            return cleaned
    return ""


def _resolve_auth_page(session) -> str:
    raw = getattr(session, "auth_page", "")
    return raw.strip() if isinstance(raw, str) else ""


def _sync_auth_page_from_urls(session, *urls: str) -> str:
    latest = ""
    for candidate in urls:
        found = _extract_auth_page_from_url(candidate)
        if found:
            latest = found
    if latest:
        session.auth_page = latest
    return _resolve_auth_page(session)


def _iter_response_urls(resp) -> list[str]:
    urls: list[str] = []
    history = getattr(resp, "history", None)
    if isinstance(history, (list, tuple)):
        for item in history:
            item_url = str(getattr(item, "url", "") or "").strip()
            if item_url:
                urls.append(item_url)
            item_headers = getattr(item, "headers", None)
            if isinstance(item_headers, Mapping):
                for k, v in item_headers.items():
                    if str(k).lower() == "location" and str(v or "").strip():
                        urls.append(urljoin(item_url or "https://auth.openai.com/", str(v).strip()))
    final_url = str(getattr(resp, "url", "") or "").strip()
    if final_url:
        urls.append(final_url)
    return urls


def _sync_auth_page_from_response(session, resp) -> str:
    return _sync_auth_page_from_urls(session, *_iter_response_urls(resp))


def _sync_auth_page_from_data(session, data) -> str:
    if not isinstance(data, dict):
        return _resolve_auth_page(session)
    continue_url = get_auth_continue_url(data)
    return _sync_auth_page_from_urls(session, continue_url)


def _accepts_kwarg(fn, name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    if name in params:
        return True
    return any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


def _build_auth_headers(
    session,
    *,
    referer: str = "https://auth.openai.com/",
    header_profile: HeaderProfile = HeaderProfile.STANDARD,
    include_high_entropy: bool = False,
    accept: str | None = None,
    content_type: str | None = "application/json",
    auth_page: str | None = None,
    pass_default_header_profile: bool = False,
    include_trace: bool = True,
) -> dict:
    """Construct Auth JSON headers while preserving compatibility with minimal session stubs."""
    getter = session.get_auth_headers
    kwargs = {"referer": referer}
    if (pass_default_header_profile or header_profile is not HeaderProfile.STANDARD) and _accepts_kwarg(getter, "header_profile"):
        kwargs["header_profile"] = header_profile
    if accept is not None and _accepts_kwarg(getter, "accept"):
        kwargs["accept"] = accept
    if include_high_entropy and _accepts_kwarg(getter, "include_high_entropy"):
        kwargs["include_high_entropy"] = True
    if not include_trace:
        kwargs["include_trace"] = False
    ap = _resolve_auth_page(session) if auth_page is None else str(auth_page or "").strip()
    if ap and _accepts_kwarg(getter, "auth_page"):
        kwargs["auth_page"] = ap
    if content_type is None and _accepts_kwarg(getter, "content_type"):
        kwargs["content_type"] = None
    headers = getter(**kwargs)
    if isinstance(headers, dict):
        if ap and not any(str(k).lower() == "openai-auth-page" for k in headers):
            headers["openai-auth-page"] = ap
        if content_type is None:
            headers.pop("content-type", None)
            headers.pop("Content-Type", None)
    return headers


def _build_auth_session_dump_headers(
    session,
    *,
    referer: str = "https://auth.openai.com/",
    include_high_entropy: bool = False,
    auth_page: str | None = None,
) -> dict:
    ap = _resolve_auth_page(session) if auth_page is None else str(auth_page or "").strip()
    getter = getattr(session, "get_auth_session_dump_headers", None)
    if callable(getter):
        kwargs = {"referer": referer, "include_high_entropy": include_high_entropy}
        if auth_page is not None and _accepts_kwarg(getter, "auth_page"):
            kwargs["auth_page"] = ap
        elif ap and _accepts_kwarg(getter, "auth_page"):
            kwargs["auth_page"] = ap
        headers = getter(**kwargs)
        if isinstance(headers, dict) and auth_page == "":
            headers.pop("openai-auth-page", None)
        return headers
    headers = {"accept": "*/*", "referer": referer}
    if ap:
        headers["openai-auth-page"] = ap
    return headers


class SentinelRequestError(RuntimeError):
    """安全的 challenge 阶段诊断，不包含原始请求或响应。"""

    stage = "sentinel_challenge"

    def __init__(self, message: str, category: str = "sentinel_challenge_failed"):
        super().__init__(message)
        self.category = category


class EmailOtpInvalidError(RuntimeError):
    """邮箱验证码无效/过期，可重新发送后重试。"""


class AccountUnusableError(Exception):
    """
    邮箱对应的 OpenAI 账号已废（删除/停用/封禁），再试也是同样结果。

    与普通网络/风控错误区分：这类错误意味着这个邮箱素材本身不可用，
    上层应把邮箱标成 failed 直接剔除，而不是放回 available 反复重试。

    携带 error_code 便于日志与排查（如 account_deactivated）。
    """

    def __init__(self, message: str, error_code: str = ""):
        super().__init__(message)
        self.error_code = error_code


class PasswordRejectedError(RuntimeError):
    """已有账号登录密码被服务端明确拒绝。

    仅当服务端响应明确表示密码不正确时抛出；429/403/5xx、网络错误以及
    未知的 4xx 不得归入此类，以免误触发邮箱 OTP 回退。携带解析后的结构化
    result（可能含服务端 advertise 的继续路径），供上层选择支持的 OTP 切换。
    """

    def __init__(self, message: str, result: dict | None = None):
        super().__init__(message)
        self.result = result or {}


class PasswordRegistrationRejectedError(RuntimeError):
    """新号设密被服务端明确拒绝（例如 registration_disallowed）。"""


# 远端返回这些 error code 时，判定邮箱素材已废，不再重试。
_ACCOUNT_DEAD_CODES = frozenset({
    "account_deactivated",   # 账号已删除/停用
    "account_deleted",
    "account_banned",
})

_ACCOUNT_DEAD_TEXT_MARKERS = (
    "account_deactivated",
    "account_deleted",
    "account_banned",
    "account deactivated",
    "account deleted",
    "account banned",
    "account has been deactivated",
    "account has been deleted",
    "account was deactivated",
    "account was deleted",
    "your account has been deactivated",
    "your account has been deleted",
    "your account was deactivated",
    "your account was deleted",
    "账号已停用",
    "账号已禁用",
    "账号已删除",
    "账户已停用",
    "账户已禁用",
    "账户已删除",
)


def detect_account_unusable_text(text: str) -> str:
    """从浏览器页面/异常文本里识别账号已废，返回规范 error_code；未命中返回空串。"""
    low = str(text or "").lower()
    for code in _ACCOUNT_DEAD_CODES:
        if code in low:
            return code
    if any(marker in low for marker in _ACCOUNT_DEAD_TEXT_MARKERS):
        if "delete" in low or "删除" in low:
            return "account_deleted"
        if "ban" in low or "封" in low:
            return "account_banned"
        return "account_deactivated"
    return ""


def detect_account_unusable_response_body(body: str) -> str:
    """
    按纯协议模式同源逻辑，从接口响应 JSON 的 error.code 识别账号已废。

    这不是页面文字识别；用于浏览器/指纹浏览器拦截
    /api/accounts/email-otp/validate 响应后，读取响应体里的结构化错误码。
    """
    try:
        payload = json.loads(body or "")
    except Exception:
        return ""
    err = payload.get("error") if isinstance(payload, dict) else None
    code = ""
    if isinstance(err, dict):
        code = str(err.get("code") or "")
    elif isinstance(payload, dict):
        code = str(payload.get("code") or payload.get("error_code") or "")
    return code if code in _ACCOUNT_DEAD_CODES else ""


def _extract_error_code(resp) -> str:
    """从响应体 JSON 里抽 error.code（拿不到返回空串）。"""
    try:
        payload = resp.json()
    except Exception:
        return ""
    err = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(err, dict):
        return str(err.get("code") or "")
    return ""

def _raise_for_account_unusable_response(resp) -> None:
    """在通用 HTTP 异常前保留结构化账号废弃结果。"""
    code = _extract_error_code(resp)
    if code in _ACCOUNT_DEAD_CODES:
        raise AccountUnusableError(
            f"账号已废弃（{code}）", error_code=code,
        )



def _response_text(resp) -> str:
    return str(getattr(resp, "text", "") or "")


def _try_response_json(resp) -> dict:
    try:
        payload = resp.json()
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _looks_like_json(resp) -> bool:
    """按响应 Content-Type 判断是否为结构化 JSON，避免把 HTML 落地误当 page 状态。"""
    ctype = str(getattr(getattr(resp, "headers", None), "get", lambda *_: "")("Content-Type") or "")
    return "json" in ctype.lower()


# 登录密码被明确拒绝的结构化 error.code（保守集合；精确码待真实运行确认）。
# 不含 invalid_credentials（也可能是非密码原因），不按"password+invalid"泛化正文。
_PASSWORD_REJECTION_CODES = frozenset({
    "invalid_password",
    "password_incorrect",
    "incorrect_password",
    "wrong_password",
    "password_rejected",
})

# 设置密码（user/register）被明确拒绝的结构化 error.code（保守集合）。
# 不含 already exists（属账号已存在冲突，不是"可回退 OTP"的拒绝），不含 409 invalid_state。
_REGISTRATION_REJECTION_CODES = frozenset({
    "registration_disallowed",
    "registration_not_allowed",
    "signup_disallowed",
})


def _is_explicit_password_rejection(status: int, body: str, code: str) -> bool:
    """仅把明确的密码拒绝归为密码错误；限流/CF/5xx/网络/未知 4xx 一律不归。"""
    if status not in (400, 401, 422):
        return False
    if code and code.strip().lower() in _PASSWORD_REJECTION_CODES:
        return True
    low = (body or "").lower()
    return "incorrect password" in low or "wrong password" in low


def _is_explicit_registration_rejection(status: int, body: str, code: str) -> bool:
    """区分明确拒绝设密与账号已存在或认证状态冲突。"""
    if status not in (400, 401, 403, 409, 422):
        return False
    if code and code.strip().lower() in _REGISTRATION_REJECTION_CODES:
        return True
    low = (body or "").lower()
    return "registration_disallowed" in low or "registration not allowed" in low


def _proxy_retry_config() -> tuple[int, float]:
    """读取可热加载的代理网络重试配置，并约束异常配置值。"""
    attempts = max(1, int(getattr(_protocol_cfg, "OPENAI_PROXY_RETRY_MAX_ATTEMPTS", 3)))
    delay = max(0.0, float(getattr(_protocol_cfg, "OPENAI_PROXY_RETRY_DELAY", 1.0)))
    return attempts, delay


def _is_transient_network_error(exc: Exception) -> bool:
    """识别可重试的临时性网络错误（TLS / 连接超时 / 连接重置 / 代理拒绝）。"""
    name = type(exc).__name__
    msg = str(exc).lower()
    transient_classes = ("SSLError", "ConnectionError", "Timeout", "CurlError", "ProxyError")
    if any(t.lower() in name.lower() for t in transient_classes):
        return True
    transient_keywords = (
        "wrong_version_number",      # 代理给了非 TLS 响应
        "tls connect",
        "ssl",
        "connection reset",
        "connection refused",
        "timed out",
        "proxy",
        "curl: (97)",                # SOCKS5 连接目标主机失败
        "curl: (35)",
        "curl: (52)",                # empty reply from server
        "curl: (56)",                # network recv failure
    )
    return any(k in msg for k in transient_keywords)


def _is_retryable_authorize_error(exc: Exception) -> bool:
    """authorize 导航的 403/429/5xx 可在同一会话内复用新 CF Cookie 重试。"""
    response = getattr(exc, "response", None)
    try:
        status = int(getattr(response, "status_code", 0) or 0)
    except (TypeError, ValueError):
        status = 0
    if status in (403, 408, 425, 429) or status >= 500:
        return True
    text = str(exc or "").lower()
    return _is_transient_network_error(exc) or any(
        marker in text for marker in (
            "http 403", "http error 403", "status=403",
            "http 429", "http error 429", "status=429", "熔断冷却",
        )
    )


def _exception_http_status(exc: Exception) -> int:
    """尽量从 curl/requests 风格异常中读取 HTTP 状态码。"""
    try:
        return int(getattr(getattr(exc, "response", None), "status_code", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _request_with_proxy_retry(session: BrowserSession, label: str, fn):
    """对代理/TLS/超时及可恢复 HTTP 错误进行有限指数退避重试。"""
    max_attempts, retry_delay = _proxy_retry_config()
    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        job_context.check_stop_requested()
        try:
            response = fn()
            response.raise_for_status()
            if attempt > 1:
                logger.info("[%s] 代理链路重试成功 (%s/%s)", label, attempt, max_attempts)
            return response
        except Exception as exc:
            last_exc = exc
            if not _is_retryable_authorize_error(exc) or attempt >= max_attempts:
                raise
            reset_retryable_circuit(session)
            backoff = retry_delay * (2 ** (attempt - 1))
            logger.warning(
                "[%s] 代理链路临时失败 (%s/%s): %s HTTP=%s，保留当前会话，%.1fs 后重试",
                label, attempt, max_attempts, type(exc).__name__, _exception_http_status(exc), backoff,
            )
            job_context.interruptible_sleep(backoff)
    raise last_exc if last_exc else RuntimeError(f"{label} 重试耗尽但无异常记录")


def network_preflight(session: BrowserSession) -> None:
    """OAuth authorize 前的连通性预检；注册会话不走这里，见 registration_preflight。"""
    # 成功链路在 OAuth authorize 前只访问 ChatGPT 登录页；提前直打
    # auth/log-in 和 Sentinel frame 会制造浏览器中不存在的跨站访问序列。
    timeout = max(1.0, float(getattr(_protocol_cfg, "OPENAI_PREFLIGHT_TIMEOUT", 12.0)))
    checks = [
        ("chatgpt-auth-login", lambda: session.get(
            "https://chatgpt.com/auth/login",
            # 成功浏览器样本是地址栏级顶层导航：无 Referer、
            # Sec-Fetch-Site=none。伪造同源 Referer/缓存刷新头会触发 CF challenge。
            headers=session.get_chatgpt_navigate_headers(referer=""),
            allow_redirects=True,
            timeout=timeout,
        )),
    ]
    for label, fn in checks:
        resp = _request_with_proxy_retry(session, f"预检:{label}", fn)
        observe = getattr(session, "observe_chatgpt_document", None)
        if callable(observe):
            observe(resp)

    # 预检通过后再补齐 oai-did/oai-locale 一方 Cookie。预检阶段携带这些主动 Cookie
    # 会被 Cloudflare 判定异常返回 403，故在连通性确认后再写入，保持 OAuth/Sentinel
    # 设备 ID 一致性的同时不污染预检。
    seed = getattr(session, "seed_oai_cookies", None)
    if callable(seed):
        seed()


def follow_authorize(
    session: BrowserSession,
    authorize_url: str,
    *,
    user_initiated: bool = True,
    header_profile: HeaderProfile = HeaderProfile.STANDARD,
    include_high_entropy: bool = False,
) -> str:
    """跟随 authorize URL 重定向；允许注册导航省略 user-initiated 请求头。

    只导航一次，任何错误（含 403 与网络错误）原样抛出，由调用方决定是否放弃本轮。
    """
    logger.info("[步骤4] 跟随 authorize URL 重定向...")
    headers = session.get_auth_navigate_headers(
        referer="https://chatgpt.com/", user_initiated=user_initiated,
        header_profile=header_profile,
        include_high_entropy=include_high_entropy,
    )
    current_url = authorize_url
    hop_urls = [authorize_url]
    for redirect_count in range(31):
        resp = session.get(current_url, headers=headers, allow_redirects=False)
        status = int(getattr(resp, "status_code", 0) or 0)
        if status not in (301, 302, 303, 307, 308):
            break
        location = (getattr(resp, "headers", {}) or {}).get("location")
        if not location:
            break
        if redirect_count == 30:
            raise RuntimeError("authorize 重定向超过 30 次")
        current_url = urljoin(current_url, location)
        hop_urls.append(current_url)
    _reset_auth_document_navigation_context(session)
    resp.raise_for_status()
    final_url = str(getattr(resp, "url", "") or "")
    _sync_auth_page_from_urls(session, *hop_urls, *_iter_response_urls(resp), final_url)
    # 保留本次已取得的最终响应的可安全解析状态，供注册专用分类入口使用；
    # 不新增第二次 authorize 导航。落地为 HTML 文档时无结构化 page.type/mode，
    # 仅记录落地 URL 与状态码，由 get_registration_state 按路径严格判定。
    session.registration_authorize_state = {
        "landing_url": final_url,
        "status": int(getattr(resp, "status_code", 0) or 0),
        "page": _try_response_json(resp) if _looks_like_json(resp) else {},
    }
    landing = urlparse(final_url)
    logger.info(
        "[步骤4] 重定向完成, 最终落点: %s%s",
        landing.netloc, landing.path,
    )
    return final_url


def request_sentinel_token(
    session: BrowserSession, flow: str, *,
    header_profile: HeaderProfile = HeaderProfile.STANDARD,
) -> dict:
    """当前步骤单 flow 采集、请求和求解，始终使用同一个 SDK 上下文。"""
    if not session.device_id:
        raise SentinelRequestError("Sentinel 设备上下文尚未初始化")

    profile = dict(getattr(session, "browser_profile", None) or {})
    cookie = session.auth_cookie_header() if hasattr(session, "auth_cookie_header") else ""
    with SentinelSDK(
        flow=flow, device_id=session.device_id, browser_profile=profile,
        cookie=cookie, check_stop_requested=job_context.check_stop_requested,
    ) as sdk:
        request_p = sdk.requirements()
        body = build_sentinel_request_body(request_p, session.device_id, flow)
        try:
            response = _request_with_proxy_retry(
                session, f"Sentinel challenge:{flow}",
                lambda: session.post(
                    "https://sentinel.openai.com/backend-api/sentinel/req",
                    headers=session.get_sentinel_headers(header_profile=header_profile), data=body,
                ),
            )
        except job_context.StopRequested:
            raise
        except Exception as exc:
            status = _exception_http_status(exc)
            category = "sentinel_service_failed" if status else "sentinel_network_failed"
            raise SentinelRequestError(
                f"Sentinel challenge 请求失败（{type(exc).__name__}，HTTP={status}）", category
            ) from None
        try:
            challenge = response.json()
        except (TypeError, ValueError):
            raise SentinelRequestError("Sentinel challenge 响应解析失败") from None
        if not isinstance(challenge, dict) or not isinstance(challenge.get("token"), str) or not challenge["token"].strip():
            raise SentinelRequestError("Sentinel challenge 响应缺少有效 token")
        header, so_header = sdk.solve(challenge)

    result = dict(challenge)
    result.update({
        "_sentinel_flow": flow,
        "_sentinel_device_id": session.device_id,
        "_sentinel_header": header,
        "_sentinel_so_header": so_header,
    })
    logger.info("[Sentinel] 当前单 flow 已求解，flow=%s so_present=%s", flow, bool(so_header))
    return result




def build_sentinel_header(
    session: BrowserSession, sentinel_resp: dict, flow: str, *, consume_so: bool = True,
) -> tuple:
    """校验当前主凭据；按调用点策略消费 SO。"""
    if (sentinel_resp.get("_sentinel_flow") != flow
            or sentinel_resp.get("_sentinel_device_id") != session.device_id):
        raise SentinelRequestError("Sentinel 凭据与当前 flow 或设备不一致")
    header = sentinel_resp.get("_sentinel_header")
    so_header = sentinel_resp.get("_sentinel_so_header")
    try:
        parsed = json.loads(header) if isinstance(header, str) and header else None
    except (TypeError, ValueError):
        parsed = None
    if (not isinstance(parsed, dict)
            or parsed.get("flow") != flow or parsed.get("id") != session.device_id
            or parsed.get("c") != sentinel_resp.get("token")):
        raise SentinelRequestError("Sentinel 主 token 缺失或不属于当前 challenge")
    pow_info = sentinel_resp.get("proofofwork")
    proof_required = not (isinstance(pow_info, dict) and pow_info.get("required") is False)
    if proof_required and (not isinstance(parsed.get("p"), str) or not parsed["p"].strip()):
        raise SentinelRequestError("Sentinel 当前 challenge 所需 proof 缺失")
    if not consume_so:
        return header, None
    so_required = (sentinel_resp.get("so") or {}).get("required") is True
    if so_header:
        try:
            parsed_so = json.loads(so_header)
        except (TypeError, ValueError):
            raise SentinelRequestError("Sentinel SO token 无效") from None
        if (not isinstance(parsed_so, dict) or not parsed_so.get("so")
                or parsed_so.get("flow") != flow or parsed_so.get("id") != session.device_id
                or parsed_so.get("c") != sentinel_resp.get("token")):
            raise SentinelRequestError("Sentinel SO token 不属于当前 challenge")
    elif so_required:
        raise SentinelRequestError("Sentinel 服务端要求 SO token，但当前结果缺失")
    return header, so_header or None


def generate_registration_password(length: int = 14) -> str:
    """生成强密码；配置 REGISTER_PASSWORD 时优先使用。"""
    try:
        from config import register as register_cfg
        configured = str(getattr(register_cfg, "REGISTER_PASSWORD", "") or "").strip()
        if configured:
            logger.info("[密码] 使用已配置的注册密码")
            return configured
    except Exception:
        pass
    length = max(8, min(int(length), 64))
    groups = (
        "ABCDEFGHJKLMNPQRSTUVWXYZ",
        "abcdefghjkmnpqrstuvwxyz",
        "23456789",
        "!@#$%^&*?_-+=",
    )
    chars = [secrets.choice(group) for group in groups]
    alphabet = "".join(groups)
    chars.extend(secrets.choice(alphabet) for _ in range(length - len(chars)))
    random.SystemRandom().shuffle(chars)
    password = "".join(chars)
    logger.info("[密码] 已生成注册密码")
    return password


def navigate_create_account_password(
    session: BrowserSession,
    current_url: str | None = None,
    *,
    include_high_entropy: bool = False,
) -> str:
    """进入注册密码页，确保协议注册不再走无密码 OTP 分支。"""
    current = str(current_url or "")
    if "/create-account/password" in current:
        return current

    url = "https://auth.openai.com/create-account/password"
    referer = current if current.startswith("https://auth.openai.com/") else "https://auth.openai.com/"
    headers = session.get_auth_navigate_headers(referer=referer, include_high_entropy=include_high_entropy)
    logger.info("[步骤5] 切换到创建账号密码页...")
    resp = session.get(url, headers=headers, allow_redirects=True)
    resp.raise_for_status()
    _rotate_document_navigation_id(session)
    final_url = str(getattr(resp, "url", "") or url)
    if "/create-account/password" not in final_url:
        raise RuntimeError(f"无法进入注册密码页，最终落点: {final_url}")
    logger.info("[步骤5] 已进入创建账号密码页")
    return final_url


def register_user(
    session: BrowserSession,
    email: str,
    password: str,
    sentinel_header: str,
    so_header: str | None = None,
    *,
    include_high_entropy: bool = False,
) -> dict:
    """提交邮箱和密码，返回确认设密成功的后续认证状态。"""
    url = "https://auth.openai.com/api/accounts/user/register"
    headers = _build_auth_headers(
        session, referer="https://auth.openai.com/", include_high_entropy=include_high_entropy,
    )
    attach_sentinel_credentials(headers, sentinel_header, so_header)
    body = json.dumps({"password": password, "username": email}, separators=(",", ":"))
    logger.info("[步骤7] 提交邮箱和密码：%s", email)
    resp = session.post(url, headers=headers, data=body, allow_redirects=False)
    status = resp.status_code
    if status != 200:
        if status >= 400:
            data = _try_response_json(resp)
            error = data.get("error")
            code = str(error.get("code") or "") if isinstance(error, dict) else ""
            if _is_explicit_registration_rejection(status, _response_text(resp), code):
                _sync_auth_page_from_data(session, data)
                raise PasswordRegistrationRejectedError(
                    f"设置密码被服务端明确拒绝: status={status} code={code or 'unknown'}",
                )
        logger.error("[步骤7] user/register 失败 status=%s", status)
        resp.raise_for_status()
        raise RuntimeError(f"user/register 返回 HTTP {status}，需要 HTTP 200")
    try:
        data = resp.json()
    except ValueError as exc:
        raise RuntimeError("user/register 响应无法解析") from exc
    if not isinstance(data, dict):
        raise RuntimeError("user/register 响应结构无效")
    if data.get("error") or data.get("success") is False:
        raise RuntimeError("user/register 返回业务失败")
    _sync_auth_page_from_data(session, data)
    return data


def navigate_email_otp_send(
    session: BrowserSession,
    continue_url: str | None = None,
    *,
    include_high_entropy: bool = False,
) -> str:
    """跟随 user/register 返回地址发送 OTP，并建立新的验证页 document 状态。"""
    url = str(continue_url or "https://auth.openai.com/api/accounts/email-otp/send")
    if url.startswith("/"):
        url = "https://auth.openai.com" + url
    _sync_auth_page_from_urls(session, url)
    headers = session.get_auth_navigate_headers(
        referer="https://auth.openai.com/",
        include_high_entropy=include_high_entropy,
    )
    _rotate_document_navigation_id(session)
    resp = session.get(url, headers=headers, allow_redirects=True)
    resp.raise_for_status()
    final_url = str(getattr(resp, "url", "") or "")
    _sync_auth_page_from_response(session, resp)
    if "/email-verification" not in final_url:
        raise RuntimeError(f"OTP 发送导航落点异常: {final_url}")
    return final_url





def send_email_otp(
    session: BrowserSession, referer: str = "https://auth.openai.com/email-verification",
    *, include_high_entropy: bool = False,
) -> None:
    """重新发送邮箱验证码。用于验证码错误/过期后重新取码。"""
    url = "https://auth.openai.com/api/accounts/email-otp/send"
    headers = session.get_auth_navigate_headers(referer=referer, include_high_entropy=include_high_entropy)
    logger.info("[OTP] 请求重新发送邮箱验证码...")
    _rotate_document_navigation_id(session)
    resp = session.get(url, headers=headers, allow_redirects=True)
    if resp.status_code >= 400:
        logger.warning("[OTP] 重新发送验证码失败 status=%s", resp.status_code)
        resp.raise_for_status()
    _sync_auth_page_from_response(session, resp)
    logger.info("[OTP] 重新发送验证码请求完成，status=%s", resp.status_code)


def validate_email_otp(
    session: BrowserSession,
    code: str,
    sentinel_header: str | None = None,
    so_header: str | None = None,
    *,
    referer: str = "https://auth.openai.com/email-verification",
    include_high_entropy: bool = False,
) -> dict:
    """
    步骤10: 提交邮箱验证码验证。
    POST https://auth.openai.com/api/accounts/email-otp/validate

    Args:
        session: 浏览器会话
        code: 6位数字验证码
        sentinel_header: openai-sentinel-token 头的值（email_otp_validate flow）

    Returns:
        验证响应 JSON，例如:
        {
            "continue_url": "https://auth.openai.com/about-you",
            "method": "GET",
            "page": {"type": "about_you", "backstack_behavior": "default"}
        }
    """
    url = "https://auth.openai.com/api/accounts/email-otp/validate"

    headers = _build_auth_headers(session, referer=referer, include_high_entropy=include_high_entropy)
    attach_sentinel_credentials(headers, sentinel_header, so_header)
    if so_header:
        logger.info("[步骤10] 已添加 openai-sentinel-so-token 头")

    body = json.dumps({"code": code})

    logger.info(
        "[步骤10] 提交邮箱验证码: present=%s length=%s",
        bool(code), len(code) if code else 0,
    )
    resp = session.post(url, headers=headers, data=body)

    if resp.status_code != 200:
        logger.error(f"[步骤10] 请求失败, 状态码: {resp.status_code}")
        # 先看是不是"账号已废"——这类邮箱再试也没用，单独抛出让上层标 failed
        err_code = _extract_error_code(resp)
        if err_code in _ACCOUNT_DEAD_CODES:
            raise AccountUnusableError(
                f"账号已废弃（{err_code}），邮箱不可再用", error_code=err_code,
            )
        low = (resp.text or '').lower()
        if resp.status_code in (400, 401, 422) and any(k in low for k in (
            'invalid', 'incorrect', 'expired', 'code', 'otp', 'verification',
            '验证码', '認証コード', '確認コード', 'コード'
        )):
            raise EmailOtpInvalidError(f"邮箱验证码无效或已过期: status={resp.status_code}")
        resp.raise_for_status()

    data = resp.json()
    _sync_auth_page_from_data(session, data)
    page_type = data.get('page', {}).get('type')
    logger.info(f"[步骤10] 验证码验证成功: {page_type}")
    logger.info("[步骤10] 后续地址存在: %s", bool(data.get("continue_url")))
    return data


def create_account(
    session: BrowserSession,
    name: str,
    birthday: str,
    sentinel_header: str,
    so_header: str = None,
    *,
    include_high_entropy: bool = False,
) -> dict:
    """
    步骤12: 提交用户信息，完成注册。
    POST https://auth.openai.com/api/accounts/create_account

    Args:
        session: 浏览器会话
        name: 用户显示名称
        birthday: 生日，格式 "YYYY-MM-DD"
        sentinel_header: openai-sentinel-token 头的值
        so_header: openai-sentinel-so-token 头的值

    Returns:
        创建账号响应 JSON
    """
    url = "https://auth.openai.com/api/accounts/create_account"

    headers = _build_auth_headers(
        session, referer="https://auth.openai.com/", include_high_entropy=include_high_entropy,
    )
    attach_sentinel_credentials(headers, sentinel_header, so_header)
    if so_header:
        logger.info(f"[步骤12] 已添加 openai-sentinel-so-token 头")

    body = json.dumps({
        "name": name,
        "birthdate": birthday,
    })

    logger.info(f"[步骤12] 提交用户信息, 名称: {name}, 生日: {birthday}")
    resp = session.post(url, headers=headers, data=body)

    if resp.status_code != 200:
        logger.error(f"[步骤12] 请求失败, 状态码: {resp.status_code}")
        resp.raise_for_status()

    data = resp.json()
    _sync_auth_page_from_data(session, data)
    log_cookies = getattr(session, "log_cookie_names", None)
    if callable(log_cookies):
        log_cookies("create_account_complete")
    logger.info("[步骤12] 创建接口返回成功，等待 OAuth 回调建立登录态")
    return data


# ============================================================
# 账号状态识别与已有账号登录（协议分流）
# ============================================================

_AUTH_HOSTS = frozenset({"auth.openai.com", "chatgpt.com"})


def _url_host_path(url: str) -> tuple[str, str]:
    try:
        parsed = urlparse(str(url or ""))
    except Exception:
        return "", ""
    return (parsed.hostname or "").lower(), (parsed.path or "")


def get_auth_continue_url(result) -> str:
    """从 auth step 响应统一提取继续地址；main 只调用此处，不复制字段探测。"""
    if not isinstance(result, dict):
        return ""
    page = result.get("page") or {}
    page = page if isinstance(page, dict) else {}
    return str(
        result.get("continue_url")
        or result.get("external_url")
        or result.get("url")
        or page.get("continue_url")
        or page.get("external_url")
        or page.get("url")
        or ""
    ).strip()


def _step_from_page_type(page_type: str) -> str:
    pt = (page_type or "").strip().lower()
    if pt == "mfa_challenge":
        return "totp"
    if pt in ("email_otp_verification", "email_otp_send"):
        return "otp"
    if pt in ("login_password", "create_account_password"):
        return "password"
    if pt in ("about_you", "about-you"):
        return "profile"
    if pt == "workspace":
        return "workspace"
    if pt == "external_url":
        return "callback"
    return "unknown"


def _step_from_continue_url(continue_url: str) -> str:
    cu = str(continue_url or "").strip()
    if not cu:
        return "unknown"
    host, path = _url_host_path(cu)
    if host and host not in _AUTH_HOSTS:
        return "unknown"
    low_path = path.lower()
    if low_path.rstrip("/") == "/workspace":
        return "workspace" if _is_auth_workspace_url(cu) else "unknown"
    if "/mfa-challenge/" in low_path:
        return "totp"
    if ("/email-verification" in low_path
            or "/email-otp/send" in low_path
            or "/email-otp/resend" in low_path):
        return "otp"
    if "/log-in/password" in low_path or "/create-account/password" in low_path:
        return "password"
    if "/about-you" in low_path:
        return "profile"
    if host == "chatgpt.com" or "/authorize/continue" in low_path:
        return "callback"
    return "unknown"


_WORKSPACE_HTML_PATTERNS = (
    re.compile(
        r'(?:\\?["\'])(?:workspace_id|workspaceId)(?:\\?["\'])\s*:\s*(?:\\?["\'])([^"\'\\\s<>]+)(?:\\?["\'])',
    ),
    re.compile(
        r'(?:\\?["\'])workspaces(?:\\?["\'])\s*:\s*\[\s*\{[^{}]*?(?:\\?["\'])id(?:\\?["\'])\s*:\s*(?:\\?["\'])([^"\'\\\s<>]+)(?:\\?["\'])',
        re.DOTALL,
    ),
)


def decode_jwt_segment(seg: str) -> dict:
    """base64url 解码一个 JWT/cookie 段为 JSON dict（失败返回 {}）。"""
    try:
        text = str(seg or "").strip().strip('"')
        if not text:
            return {}
        padding = "=" * (-len(text) % 4)
        parsed = json.loads(base64.urlsafe_b64decode(text + padding))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def read_session_cookie_values(session, cookie_name: str) -> list[str]:
    """从 BrowserSession / WreqSession / requests 风格替身的 Cookie 容器收集同名非空值。"""
    containers = []
    inner = getattr(session, "session", None)
    for candidate in (getattr(inner, "cookies", None), getattr(session, "cookies", None)):
        if candidate is not None and all(candidate is not seen for seen in containers):
            containers.append(candidate)

    values: list[str] = []

    def _push(val) -> None:
        if isinstance(val, str):
            cleaned = val.strip()
            if cleaned and cleaned not in values:
                values.append(cleaned)

    for cookies in containers:
        jar = getattr(cookies, "jar", None)
        iterable = jar if jar is not None else (None if isinstance(cookies, Mapping) else cookies)
        if iterable is not None:
            try:
                for cookie in iterable:
                    if getattr(cookie, "name", None) == cookie_name:
                        _push(getattr(cookie, "value", None))
            except Exception:
                pass
        getter = getattr(cookies, "get", None)
        if callable(getter):
            try:
                _push(getter(cookie_name))
            except Exception:
                pass
    return values


def select_personal_workspace_id(workspaces) -> str:
    """从有类型候选中选择唯一有效个人工作区；缺失或歧义均失败。"""
    ids = set()
    if isinstance(workspaces, list):
        for workspace in workspaces:
            if not isinstance(workspace, dict) or workspace.get("kind") != "personal":
                continue
            wid = workspace.get("id")
            if isinstance(wid, str) and wid.strip():
                ids.add(wid.strip())
    if len(ids) != 1:
        raise ValueError("无法确定唯一有效的个人工作区 ID")
    return next(iter(ids))


def extract_personal_workspace_id(session) -> str:
    """仅从当前认证 Cookie 的有类型 workspaces 候选选择个人工作区。"""
    workspaces = []
    for raw in read_session_cookie_values(session, "oai-client-auth-session"):
        for segment in raw.split(".")[:2]:
            candidates = decode_jwt_segment(segment).get("workspaces")
            if isinstance(candidates, list):
                workspaces.extend(candidates)
    return select_personal_workspace_id(workspaces)


def _validated_auth_url(url: str):
    """将相对地址按 Auth 根解析；拒绝非 HTTPS、凭据和非标准端口。"""
    try:
        parsed = urlparse(urljoin("https://auth.openai.com", url))
        if (parsed.scheme != "https" or parsed.username is not None
                or parsed.password is not None or parsed.port not in (None, 443)):
            return None
        return parsed
    except ValueError:
        return None


def _is_auth_workspace_url(url: str) -> bool:
    parsed = _validated_auth_url(url)
    return bool(parsed and parsed.hostname == "auth.openai.com"
                and parsed.path.lower().rstrip("/") == "/workspace")


def _is_personal_workspace_next_url(url: str) -> bool:
    parsed = _validated_auth_url(url)
    if parsed is None:
        return False
    path = parsed.path.lower().rstrip("/")
    if parsed.hostname == "auth.openai.com":
        return path in ("/authorize/continue", "/api/accounts/authorize/continue")
    if parsed.hostname == "chatgpt.com":
        return not any(token in path for token in (
            "/workspace", "/consent", "/sign-in-with-chatgpt/", "/password",
            "/email-verification", "/email-otp", "/mfa-challenge", "/about-you",
        ))
    return False


def _extract_workspace_id_from_cookie(session) -> str:
    for raw in read_session_cookie_values(session, "oai-client-auth-session"):
        for seg in raw.split(".")[:2]:
            payload = decode_jwt_segment(seg)
            if not payload:
                continue
            wid = str(payload.get("workspace_id") or "").strip()
            if wid:
                return wid
            workspaces = payload.get("workspaces") or []
            if isinstance(workspaces, list) and workspaces and isinstance(workspaces[0], dict):
                wid = str(workspaces[0].get("id") or "").strip()
                if wid:
                    return wid
    return ""


def extract_workspace_id(session, *, url: str = "", html_text: str = "") -> str:
    """按 Cookie → URL query → HTML 正文的优先级提取 workspace_id。"""
    wid = _extract_workspace_id_from_cookie(session)
    if wid:
        return wid

    if url:
        try:
            qs = parse_qs(urlsplit(str(url)).query)
        except Exception:
            qs = {}
        for key in ("workspace_id", "id"):
            for candidate in qs.get(key) or ():
                cleaned = str(candidate or "").strip()
                if cleaned:
                    return cleaned

    if html_text:
        text = str(html_text)
        for pattern in _WORKSPACE_HTML_PATTERNS:
            match = pattern.search(text)
            if match:
                cleaned = str(match.group(1) or "").strip()
                if cleaned:
                    return cleaned
    return ""


def select_workspace_continue_url(
    session,
    workspace_id: str,
    *,
    referer: str = "https://auth.openai.com/",
    require_personal: bool = False,
) -> str:
    """提交工作区选择；个人模式使用本次 Sentinel 凭据并严格校验下一跳。"""
    wid = str(workspace_id or "").strip()
    if not wid:
        raise ValueError("workspace_id 为空，无法选择工作区")

    url = "https://auth.openai.com/api/accounts/workspace/select"
    headers = _build_auth_headers(session, referer=referer)
    if require_personal:
        sentinel_resp = request_sentinel_token(session, "authorize_continue")
        sentinel_header, _ = build_sentinel_header(
            session, sentinel_resp, "authorize_continue", consume_so=False,
        )
        attach_sentinel_credentials(headers, sentinel_header)
    resp = session.post(
        url, headers=headers, data=json.dumps({"workspace_id": wid}), allow_redirects=False,
    )
    status = int(getattr(resp, "status_code", 0) or 0)
    if status >= 400:
        logger.error("[Workspace] workspace/select 失败: status=%s", status)
        raise_for_status = getattr(resp, "raise_for_status", None)
        if callable(raise_for_status):
            raise_for_status()
        raise RuntimeError(f"workspace/select 失败: HTTP {status}")

    next_url = ""
    resp_headers = getattr(resp, "headers", None) or {}
    if hasattr(resp_headers, "items"):
        for key, value in resp_headers.items():
            if str(key).lower() == "location" and str(value or "").strip():
                next_url = str(value).strip()
                break
    if not next_url:
        try:
            data = resp.json()
        except Exception:
            data = {}
        if isinstance(data, dict):
            for key in ("continue_url", "redirect_url", "url", "next", "location"):
                candidate = data.get(key)
                if isinstance(candidate, str) and candidate.strip():
                    next_url = candidate.strip()
                    break
    if not next_url:
        raise RuntimeError(f"workspace/select 响应缺少下一跳地址: status={status}")
    resolved_url = urljoin("https://auth.openai.com", next_url)
    if require_personal and not _is_personal_workspace_next_url(resolved_url):
        raise RuntimeError("workspace/select 返回无效的个人工作区下一跳地址")
    _sync_auth_page_from_urls(session, resolved_url)
    return resolved_url


def get_auth_step(result) -> str:
    """从 auth step 响应判定下一步认证因子，并校验 host/path 与证据冲突。

    返回 password/otp/totp/profile/workspace/callback/unknown；page.type 与 continue_url
    都明确但指向不同因子时判 unknown（证据冲突），不猜测。
    """
    if not isinstance(result, dict):
        return "unknown"
    page = result.get("page") or {}
    page = page if isinstance(page, dict) else {}
    page_type = str(page.get("type") or "").strip().lower()
    continue_url = get_auth_continue_url(result)

    # continue_url 存在但主机不在允许域内 → 严格 unknown，不允许已知 page.type 独断。
    if continue_url:
        host, _path = _url_host_path(continue_url)
        if host and host not in _AUTH_HOSTS:
            return "unknown"

    page_step = _step_from_page_type(page_type)
    url_step = _step_from_continue_url(continue_url)
    if continue_url:
        _, path = _url_host_path(continue_url)
        if path.lower().rstrip("/") == "/workspace" and url_step != "workspace":
            return "unknown"
    if page_step == "workspace" and continue_url and url_step != "workspace":
        return "unknown"
    if page_step != "unknown" and url_step != "unknown" and page_step != url_step:
        return "unknown"
    return page_step if page_step != "unknown" else url_step


def _classify_landing_path(landing_url: str, intent: str = "signup") -> tuple[str, str, bool]:
    """按 OSS 的 authorize 落地 URL 子串及 intent 分类。"""
    low_url = str(landing_url or "").strip().lower()
    if "/create-account" in low_url or "/about-you" in low_url:
        return "new_password", "password", False
    if "/log-in" in low_url:
        if "/log-in/password" in low_url:
            return "existing", "password", False
        return "existing", "otp", True
    if "/email-verification" in low_url:
        if (str(intent or "signup").strip().lower() or "signup") == "signup":
            return "new_password", "password", False
        return "existing", "otp", True
    return "unknown", "unknown", False


def _registration_state(
    kind: str, step: str, page: dict, continue_url: str, source: str,
    otp_delivery_required: bool = False,
) -> dict:
    return {
        "kind": kind,
        "step": step,
        "page": page,
        "continue_url": continue_url,
        "classification_source": source,
        "otp_delivery_required": otp_delivery_required,
    }


def get_registration_state(session, landing_url, intent="signup", page_state=None) -> dict:
    """仅按 OSS 落地 URL 分类；未知落地由 authorize_continue 探测。"""
    authorize_state = getattr(session, "registration_authorize_state", None)
    authorize_state = authorize_state if isinstance(authorize_state, dict) else {}
    page = page_state if isinstance(page_state, dict) else authorize_state.get("page") or {}
    page = page if isinstance(page, dict) else {}
    landing = str(landing_url or authorize_state.get("landing_url") or "").strip()
    kind, step, otp_delivery_required = _classify_landing_path(landing, intent)
    source = "landing_url" if kind != "unknown" else "unclassified_landing"
    return _registration_state(kind, step, page, landing, source, otp_delivery_required)


def _extract_login_method_types(login_methods) -> list[str]:
    methods: list[str] = []
    if not isinstance(login_methods, list):
        return methods
    for item in login_methods:
        if isinstance(item, dict):
            mtype = str(item.get("type") or "").strip().lower()
        elif isinstance(item, str):
            mtype = item.strip().lower()
        else:
            mtype = ""
        if mtype and mtype not in methods:
            methods.append(mtype)
    return methods


def fetch_client_auth_session_dump(
    session: BrowserSession,
    *,
    referer: str = "https://auth.openai.com/",
    include_high_entropy: bool = False,
    auth_page: str | None = None,
) -> dict:
    """读取 Auth 服务端权威 client_auth_session_dump 状态。"""
    url = "https://auth.openai.com/api/accounts/client_auth_session_dump"
    headers = _build_auth_session_dump_headers(
        session,
        referer=referer,
        include_high_entropy=include_high_entropy,
        auth_page=auth_page,
    )
    resp = session.get(url, headers=headers, allow_redirects=False)
    status = int(getattr(resp, "status_code", 0) or 0)
    if status >= 400:
        _raise_for_account_unusable_response(resp)
        resp.raise_for_status()
    if status != 200:
        raise RuntimeError(f"client_auth_session_dump 返回 HTTP {status}，需要 HTTP 200")
    try:
        data = resp.json()
    except Exception as exc:
        raise RuntimeError("client_auth_session_dump 响应无法解析") from exc
    if not isinstance(data, dict):
        raise RuntimeError("client_auth_session_dump 响应结构无效")
    _sync_auth_page_from_data(session, data)
    return data


def classify_email_verification_session_dump(dump_data: dict, fallback_url: str = "") -> dict:
    """依据 client_auth_session_dump 对 /email-verification 落点进行精准分类。"""
    if not isinstance(dump_data, dict):
        raise RuntimeError("client_auth_session_dump 响应结构无效")
    if "client_auth_session" in dump_data:
        cas = dump_data.get("client_auth_session")
        if not isinstance(cas, dict):
            raise RuntimeError("client_auth_session 字段结构无效")
    else:
        cas = dump_data

    mode = str(cas.get("email_verification_mode") or "").strip().lower()
    if not mode:
        raise RuntimeError("client_auth_session_dump 缺少 email_verification_mode")

    signup_mode = str(cas.get("signup_mode") or "").strip().lower()
    raw_login_methods = cas.get("login_methods")
    preserved_login_methods = list(raw_login_methods) if isinstance(raw_login_methods, list) else []
    method_types = _extract_login_method_types(raw_login_methods)
    otp_send_pending = bool(cas.get("passwordless_email_otp_send_pending"))
    landing = str(fallback_url or "").strip() or "https://auth.openai.com/email-verification"
    payload = {"email_verification_mode": mode}
    if signup_mode:
        payload["signup_mode"] = signup_mode
    if preserved_login_methods:
        payload["login_methods"] = preserved_login_methods
    page = {"type": "email_otp_verification", "payload": payload}

    if mode == "passwordless_signup":
        if "password" in method_types:
            raise RuntimeError("client_auth_session_dump 状态冲突: passwordless_signup 不应包含 password 登录方式")
        state = _registration_state(
            "new_password", "password", page, landing, "client_auth_session_dump", False,
        )
    elif mode == "passwordless_login":
        state = _registration_state(
            "existing", "otp", page, landing, "client_auth_session_dump", otp_send_pending,
        )
    else:
        raise RuntimeError(f"client_auth_session_dump 返回不支持的 email_verification_mode: {mode}")

    state.update({
        "email_verification_mode": mode,
        "signup_mode": signup_mode,
        "login_methods": preserved_login_methods,
        "login_method_types": method_types,
        "passwordless_email_otp_send_pending": otp_send_pending,
        "passwordless_signup_from_default_redirect": bool(cas.get("passwordless_signup_from_default_redirect")),
    })
    return state


def _classify_authorize_probe(data: dict, *, strict: bool = False) -> dict:
    """按 OSS authorize_continue 响应映射认证状态；strict 用于拒绝未知慢路径落点。"""
    page = data.get("page") if isinstance(data.get("page"), dict) else {}
    payload = page.get("payload") if isinstance(page.get("payload"), dict) else {}
    page_type = str(page.get("type") or "").strip().lower()
    mode = str(payload.get("email_verification_mode") or "").strip().lower()
    continue_url = get_auth_continue_url(data)
    low_url = continue_url.lower()
    auth_step = get_auth_step(data)
    if auth_step == "workspace":
        return {
            **data,
            **_registration_state("existing", "workspace", page, continue_url, "authorize_continue"),
        }
    if strict and auth_step == "unknown":
        return _registration_state("existing", "unknown", page, continue_url, "authorize_continue")

    if page_type == "create_account_password" or "/create-account/password" in low_url:
        kind, step, otp_delivery_required = "new_password", "password", False
    elif page_type == "email_otp_verification":
        if mode == "passwordless_signup":
            kind, step, otp_delivery_required = "new_passwordless", "otp", False
        else:
            kind, step = "existing", "otp"
            otp_delivery_required = mode != "passwordless_login"
    elif page_type == "login_password" or "/log-in/password" in low_url:
        kind, step, otp_delivery_required = "existing", "password", False
    elif page_type == "mfa_challenge":
        kind, step, otp_delivery_required = "existing", "totp", False
    elif strict:
        kind, step, otp_delivery_required = "existing", "unknown", False
    else:
        # 注册兼容路径保留 OSS 对未知 page.type 的 OTP 处理方式。
        kind, step, otp_delivery_required = "existing", "otp", True

    return _registration_state(
        kind, step, page, continue_url, "authorize_continue", otp_delivery_required,
    )


def probe_registration_state(
    session,
    email: str,
    *,
    strict: bool = False,
    referer: str = "https://auth.openai.com/create-account",
    screen_hint: str | None = None,
    include_high_entropy: bool = False,
) -> dict:
    """用 authorize_continue 探测落点；strict 慢路径拒绝无效或未知响应。"""
    sentinel_resp = request_sentinel_token(session, "authorize_continue")
    sentinel_header, _ = build_sentinel_header(
        session, sentinel_resp, "authorize_continue", consume_so=False,
    )
    headers = _build_auth_headers(session, referer=referer, include_high_entropy=include_high_entropy)
    attach_sentinel_credentials(headers, sentinel_header)
    payload = {"username": {"kind": "email", "value": email}}
    if screen_hint is not None:
        payload["screen_hint"] = screen_hint
    response = session.post(
        "https://auth.openai.com/api/accounts/authorize/continue",
        headers=headers,
        data=json.dumps(payload),
        allow_redirects=False,
    )
    status = int(getattr(response, "status_code", 0) or 0)
    if not strict and status >= 400:
        response.raise_for_status()
    if status not in (200, 204):
        raise RuntimeError(f"authorize_continue 状态探测失败: HTTP {status}")

    try:
        data = response.json()
    except Exception:
        if strict:
            raise RuntimeError("authorize_continue 响应无法解析") from None
        return _registration_state("new_password", "password", {}, "", "probe_parse_fallback")
    if not isinstance(data, dict):
        if strict:
            raise RuntimeError("authorize_continue 响应结构无效")
        return _registration_state("new_password", "password", {}, "", "probe_parse_fallback")
    _sync_auth_page_from_data(session, data)
    state = _classify_authorize_probe(data, strict=strict)
    if strict and state["step"] == "unknown":
        raise RuntimeError("authorize_continue 返回未知登录落点")
    return state




def _extract_factor_id(result, continue_url: str) -> str:
    """从 step 响应提取 MFA factor_id：优先 page.payload.factor_id，回退 continue_url。"""
    if isinstance(result, dict):
        page = result.get("page") or {}
        if isinstance(page, dict):
            payload = page.get("payload") or {}
            if isinstance(payload, dict):
                factor_id = str(payload.get("factor_id") or "").strip()
                if factor_id:
                    return factor_id
    cu = str(continue_url or "")
    if "/mfa-challenge/" in cu:
        return cu.rstrip("/").rsplit("/", 1)[-1]
    return ""


def _totp_code(secret: str) -> str:
    try:
        return pyotp.TOTP(str(secret or "")).now()
    except Exception:
        return ""


def _build_login_auth_headers(
    session,
    *,
    header_profile: HeaderProfile = HeaderProfile.STANDARD,
    include_high_entropy: bool = False,
    accept: str | None = None,
    content_type: str | None = "application/json",
    include_trace: bool = True,
) -> dict:
    """Construct auth headers for login/MFA calls while preserving stub compatibility."""
    extra_kwargs = {}
    if not include_trace:
        extra_kwargs["include_trace"] = False
    return _build_auth_headers(
        session,
        referer="https://auth.openai.com/",
        header_profile=header_profile,
        include_high_entropy=include_high_entropy,
        accept=accept,
        content_type=content_type,
        pass_default_header_profile=True,
        **extra_kwargs,
    )


def send_passwordless_otp(
    session,
    *,
    header_profile: HeaderProfile = HeaderProfile.STANDARD,
    include_high_entropy: bool = False,
) -> dict:
    """在 passwordless_login 待发码状态调用 POST /api/accounts/passwordless/send-otp。"""
    flow = "authorize_continue"
    sentinel_resp = request_sentinel_token(session, flow, header_profile=header_profile)
    sentinel_header, _ = build_sentinel_header(session, sentinel_resp, flow, consume_so=False)
    headers = _build_login_auth_headers(
        session,
        header_profile=header_profile,
        include_high_entropy=include_high_entropy,
        accept="*/*",
        content_type=None,
        include_trace=False,
    )
    attach_sentinel_credentials(headers, sentinel_header)
    resp = session.post(
        "https://auth.openai.com/api/accounts/passwordless/send-otp",
        headers=headers,
        allow_redirects=False,
    )
    status = int(getattr(resp, "status_code", 0) or 0)
    if status >= 400:
        _raise_for_account_unusable_response(resp)
        resp.raise_for_status()
    data = _try_response_json(resp)
    if isinstance(data, dict) and data:
        _sync_auth_page_from_data(session, data)
        return data
    return {
        "page": {"type": "email_otp_verification", "payload": {"email_verification_mode": "passwordless_login"}},
        "continue_url": "https://auth.openai.com/email-verification",
    }


def _mfa_issue_challenge(
    session, factor_id: str, *, header_profile: HeaderProfile = HeaderProfile.STANDARD,
    include_high_entropy: bool = False,
) -> dict:
    headers = _build_login_auth_headers(
        session,
        accept="*/*",
        header_profile=header_profile,
        include_high_entropy=include_high_entropy,
    )
    resp = session.post(
        "https://auth.openai.com/api/accounts/mfa/issue_challenge",
        headers=headers,
        data=json.dumps({"id": factor_id, "type": "totp", "force_fresh_challenge": False}),
        allow_redirects=False,
    )
    if resp.status_code >= 400:
        _raise_for_account_unusable_response(resp)
        resp.raise_for_status()
    return resp.json()


def _mfa_verify(
    session, factor_id: str, code: str, *,
    header_profile: HeaderProfile = HeaderProfile.STANDARD,
    include_high_entropy: bool = False,
) -> dict:
    flow = "verify_mfa"
    sentinel_resp = request_sentinel_token(session, flow, header_profile=header_profile)
    sentinel_header, so_header = build_sentinel_header(session, sentinel_resp, flow)
    headers = _build_login_auth_headers(
        session,
        header_profile=header_profile,
        include_high_entropy=include_high_entropy,
    )
    attach_sentinel_credentials(
        headers, sentinel_header,
        so_header if (sentinel_resp.get("so") or {}).get("required") is True else None,
    )
    resp = session.post(
        "https://auth.openai.com/api/accounts/mfa/verify",
        headers=headers,
        data=json.dumps({"id": factor_id, "type": "totp", "code": code}),
        allow_redirects=False,
    )
    if resp.status_code >= 400:
        _raise_for_account_unusable_response(resp)
        resp.raise_for_status()
    data = resp.json()
    _sync_auth_page_from_data(session, data)
    return data


def verify_login_password(
    session, password: str, *, header_profile: HeaderProfile = HeaderProfile.STANDARD,
    include_high_entropy: bool = False,
) -> dict:
    """密码验证；每次为 password_verify flow 取得独立 Sentinel 凭据。"""
    flow = "password_verify"
    sentinel_resp = request_sentinel_token(session, flow, header_profile=header_profile)
    sentinel_header, so_header = build_sentinel_header(session, sentinel_resp, flow)
    headers = _build_login_auth_headers(
        session,
        header_profile=header_profile,
        include_high_entropy=include_high_entropy,
    )
    attach_sentinel_credentials(
        headers, sentinel_header,
        so_header if (sentinel_resp.get("so") or {}).get("required") is True else None,
    )
    resp = session.post(
        "https://auth.openai.com/api/accounts/password/verify",
        headers=headers,
        data=json.dumps({"password": password}),
        allow_redirects=False,
    )
    if resp.status_code >= 400:
        body_text = _response_text(resp)
        code = _extract_error_code(resp)
        _raise_for_account_unusable_response(resp)
        if _is_explicit_password_rejection(resp.status_code, body_text, code):
            err_result = _try_response_json(resp)
            _sync_auth_page_from_data(session, err_result)
            raise PasswordRejectedError(
                f"登录密码被服务端明确拒绝: status={resp.status_code} code={code or 'unknown'}",
                result=err_result,
            )
        resp.raise_for_status()
    data = resp.json()
    _sync_auth_page_from_data(session, data)
    return data




def _login_otp_resend(session, *, include_high_entropy: bool = False) -> dict:
    """POST /api/accounts/email-otp/resend：复用当前 challenge 重发，不切换 state。"""
    url = "https://auth.openai.com/api/accounts/email-otp/resend"
    headers = _build_auth_headers(
        session,
        referer="https://auth.openai.com/email-verification",
        include_high_entropy=include_high_entropy,
    )
    logger.info("[登录] 复用当前 challenge 重发邮箱 OTP")
    resp = session.post(url, headers=headers, allow_redirects=False)
    if resp.status_code >= 400:
        resp.raise_for_status()
    return {
        "page": {"type": "email_otp_verification", "payload": {}},
        "continue_url": "https://auth.openai.com/email-verification",
    }


def _login_otp_follow_send(session, continue_url: str, *, include_high_entropy: bool = False) -> dict:
    """跟随服务端指示的 email-otp/send 继续路径触发新发码（password/verify 后）。"""
    url = str(continue_url or "")
    if url.startswith("/"):
        url = urljoin("https://auth.openai.com", url)
    _sync_auth_page_from_urls(session, url)
    headers = session.get_auth_navigate_headers(
        referer="https://auth.openai.com/log-in/password", include_high_entropy=include_high_entropy,
    )
    logger.info("[登录] 跟随服务端指示的 email-otp/send 发送验证码")
    _rotate_document_navigation_id(session)
    resp = session.get(url, headers=headers, allow_redirects=True)
    resp.raise_for_status()
    final_url = str(getattr(resp, "url", "") or "")
    _sync_auth_page_from_response(session, resp)
    return {
        "page": {"type": "email_otp_verification", "payload": {}},
        "continue_url": final_url or "https://auth.openai.com/email-verification",
    }


def _is_login_otp_send_path(continue_url: str) -> bool:
    """continue_url 是否明确指向登录路径的 email-otp/send（校验 host + 精确 path）。

    相对路径（无 host）视为 auth.openai.com 同源，同样按精确 path 校验。
    """
    cu = str(continue_url or "").strip()
    if not cu:
        return False
    host, path = _url_host_path(cu)
    if host and host != "auth.openai.com":
        return False
    return path.rstrip("/").endswith("/email-otp/send")


def request_login_otp(
    session, result, *, resend: bool = False, include_high_entropy: bool = False,
) -> dict:
    """登录路径邮箱 OTP 投递/重发，返回规范化下一步状态。

    - resend=True：POST /api/accounts/email-otp/resend（复用当前 challenge）。
    - resend=False：仅当 continue_url 明确指向 /email-otp/send 时才 GET 该地址
      （服务端指示的新发码）；否则仅对已知 password/otp 步骤 POST resend 复用
      challenge，绝不无条件新建 challenge。
    - unknown/profile/callback 或无可支持路径 → 明确失败，不发任何请求。
    """
    continue_url = get_auth_continue_url(result)
    step = get_auth_step(result)
    has_send_path = _is_login_otp_send_path(continue_url)

    if resend:
        if step not in ("password", "otp") and not has_send_path:
            raise RuntimeError(f"OTP 重发不支持当前步骤: step={step}")
        return _login_otp_resend(session, include_high_entropy=include_high_entropy)

    if has_send_path:
        return _login_otp_follow_send(session, continue_url, include_high_entropy=include_high_entropy)

    if step in ("password", "otp"):
        return _login_otp_resend(session, include_high_entropy=include_high_entropy)

    raise RuntimeError(f"OTP 投递无支持路径: step={step}")


def verify_login_totp(
    session, result, secret: str, *, header_profile: HeaderProfile = HeaderProfile.STANDARD,
    include_high_entropy: bool = False,
) -> dict:
    """密码/邮箱 OTP 后识别并完成 TOTP 校验。缺 factor_id 或缺 secret 即失败。"""
    continue_url = get_auth_continue_url(result)
    factor_id = _extract_factor_id(result, continue_url)
    if not factor_id:
        raise RuntimeError("进入 MFA 但未拿到 factor_id")
    secret = str(secret or "").strip()
    if not secret:
        raise RuntimeError("进入 MFA 但账号没有 totp_secret，无法生成动态码")
    extra_kwargs = {"include_high_entropy": True} if include_high_entropy else {}
    _mfa_issue_challenge(session, factor_id, header_profile=header_profile, **extra_kwargs)
    code = _totp_code(secret)
    if not code:
        raise RuntimeError("无法生成 TOTP 动态码")
    logger.info("[登录] 提交 TOTP 动态码，factor_id_present=%s", bool(factor_id))
    return _mfa_verify(session, factor_id, code, header_profile=header_profile, **extra_kwargs)


def get_mfa_enabled(
    session, access_token: str, *, include_high_entropy: bool = False,
) -> bool:
    """读取服务端 MFA 状态。仅接受布尔 true/false；其他类型/缺失/解析失败 raise 未知。"""
    token = str(access_token or "").strip()
    if not token:
        raise RuntimeError("查询 MFA 状态缺少 access_token")
    url = "https://chatgpt.com/backend-api/accounts/mfa_info"
    headers = session.get_chatgpt_headers(
        referer="https://chatgpt.com/",
        include_high_entropy=include_high_entropy,
        content_type=None,
    )
    headers.pop("content-type", None)
    headers.pop("Content-Type", None)
    headers["authorization"] = f"Bearer {token}"
    headers["oai-device-id"] = session.device_id
    headers["oai-language"] = session.navigator_language()
    resp = session.get(url, headers=headers)
    if resp.status_code != 200:
        resp.raise_for_status()
    try:
        payload = resp.json()
    except Exception:
        raise RuntimeError("mfa_info 响应无法解析，无法确认 2FA 状态") from None
    if not isinstance(payload, dict) or "mfa_enabled" not in payload:
        raise RuntimeError("mfa_info 响应缺少 mfa_enabled 字段，无法确认 2FA 状态")
    value = payload.get("mfa_enabled")
    if value is True:
        return True
    if value is False:
        return False
    raise RuntimeError("mfa_info 的 mfa_enabled 值不明确，无法确认 2FA 状态")
