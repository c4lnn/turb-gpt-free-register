# -*- coding: utf-8 -*-
"""账号 2FA/TOTP 后台设置队列。"""
from __future__ import annotations

import logging
import threading
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from requests import exceptions as http_errors

from config import email as _email_cfg
from config import twofa as _twofa_cfg
from core.infra import db
from core.openai.account.account_export import MissingTotpSecretError, TwofaDeviceContextError, setup_2fa
from core.openai.account.totp_enrollment import EnrollmentRefusal
from core.openai.auth.sentinel_runner import SentinelSDKError
from core.openai.transport.session import BrowserSession, close_browser_session
from core.infra.job_context import StopRequested

logger = logging.getLogger(__name__)


def _int_setting(name: str, default: int, lower: int, upper: int) -> int:
    try:
        value = int(getattr(_twofa_cfg, name, default) or default)
    except (TypeError, ValueError):
        value = default
    return max(lower, min(upper, value))


_MAX_WORKERS = 16
_WORKERS = _int_setting("TWOFA_WORKERS", 4, 1, _MAX_WORKERS)
_QUEUE_LIMIT = _int_setting("TWOFA_QUEUE_LIMIT", 200, _WORKERS, 5000)
_EXECUTOR = ThreadPoolExecutor(max_workers=_MAX_WORKERS, thread_name_prefix="twofa")
_RUNNING: set[int] = set()
_OUTSTANDING = 0
_LOCK = threading.Condition()
_LOG_DIR = Path(__file__).resolve().parents[3] / "注册日志"


def apply_settings() -> dict:
    """Apply freshly loaded config values to the live queue service."""
    global _WORKERS, _QUEUE_LIMIT
    workers = _int_setting("TWOFA_WORKERS", 4, 1, _MAX_WORKERS)
    queue_limit = _int_setting("TWOFA_QUEUE_LIMIT", 200, workers, 5000)
    with _LOCK:
        _WORKERS = workers
        _QUEUE_LIMIT = queue_limit
        _LOCK.notify_all()
        return {
            "workers": _WORKERS,
            "queue_limit": _QUEUE_LIMIT,
            "running": len(_RUNNING),
            "outstanding": _OUTSTANDING,
        }


def _release_outstanding() -> None:
    global _OUTSTANDING
    with _LOCK:
        _OUTSTANDING = max(0, _OUTSTANDING - 1)
        _LOCK.notify_all()


def log_path(email: str) -> Path:
    safe = str(email or "").replace("/", "_").replace("\\", "_").replace(":", "_")
    return _LOG_DIR / f"twofa-{safe}.log"


def _normalize_proxy(proxy: str | None) -> str | None:
    """
    2FA 入口只接受真实代理地址。

    注册流程里有些 `proxy_used` 字段保存的是环境标签，例如 `skyvern:jp`、
    `browser_use:jp`，这类不是 HTTP 代理，会导致 Unsupported proxy syntax。
    """
    text = str(proxy or "").strip()
    if not text:
        return None
    low = text.lower()
    if low.startswith(("http://", "https://", "socks5://", "socks5h://", "socks4://", "socks4a://")):
        return text
    return None


def _resolve_twofa_proxy(proxy: str | None):
    """按 TWOFA_PROXY_MODE 解析传输代理。"""
    mode = str(getattr(_twofa_cfg, "TWOFA_PROXY_MODE", "saved") or "saved").strip().lower()
    if mode not in {"saved", "pool"}:
        raise ValueError(f"TWOFA_PROXY_MODE={mode!r} 无效，可选 saved / pool")
    if mode == "pool":
        from core.infra.proxy_chain import open_proxy_pool_proxy
        transport, relay = open_proxy_pool_proxy(None)
        return transport or None, relay, "pool"
    target = _normalize_proxy(proxy)
    if not target:
        # 没有可复用的目标代理时交给 BrowserSession 从代理池选择；
        # BrowserSession 会自行管理代理池链式中继生命周期。
        return None, None, "pool"
    from core.infra.proxy_chain import open_proxy_pool_proxy

    transport, relay = open_proxy_pool_proxy(target)
    return transport, relay, "saved"


def is_running(acc_id: int) -> bool:
    with _LOCK:
        return int(acc_id) in _RUNNING


def _append_log(email: str, line: str, *, clear: bool = False, level: int = logging.INFO) -> None:
    p = log_path(email)
    p.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%H:%M:%S")
    mode = "w" if clear else "a"
    with p.open(mode, encoding="utf-8") as f:
        f.write(f"{stamp} [{logging.getLevelName(level)}] {line}\n")


_SDK_CATEGORIES = frozenset({
    "sdk_missing", "node_missing", "sdk_incompatible", "sdk_exec_failed", "closed", "timeout",
    "protocol_error", "invalid_json", "unknown_message", "reuse", "invalid_flow", "flow_mismatch",
    "requirements_missing", "no_requirements", "invalid_challenge", "solve_invalid",
    "empty_main_token", "token_context_mismatch",
})


def _failure_result(exc: Exception, stage: str) -> dict:
    """只交付本地分类和已知枚举；不序列化异常、响应或 SDK 消息。"""
    failure_stage = getattr(exc, "twofa_stage", None)
    if failure_stage in ("mfa_initial", "recover_secret", "enroll", "pending_secret", "activate",
                         "reauth", "persist_token", "mfa_recheck"):
        stage = failure_stage
    fields = {"error_stage": stage, "exception_type": type(exc).__name__}
    # 认证收尾可能用业务异常包装 HTTP 错误。只沿显式 cause 取证，不混入已处理的初查 401。
    cause = exc
    seen = set()
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        status = getattr(getattr(cause, "response", None), "status_code", None)
        if type(status) is int and 100 <= status <= 599:
            fields.setdefault("http_status", status)
        if isinstance(cause, SentinelSDKError):
            fields["sdk_stage"] = cause.stage if cause.stage in ("requirements", "solve", "protocol") else "unknown"
            fields["sdk_category"] = cause.category if cause.category in _SDK_CATEGORIES else "unknown"
            fields.update({
                f"sdk_{key}": value for key, value in cause.diagnostics.items()
                if key in SentinelSDKError.DIAGNOSTIC_FIELDS and type(value) is bool
            })
            break
        cause = cause.__cause__

    status = fields.get("http_status")
    if "sdk_stage" in fields:
        category = "sdk"
    elif isinstance(exc, TwofaDeviceContextError):
        category = "device_context"
        if exc.reason in ("cookie_unavailable", "identity_changed"):
            fields["device_context_reason"] = exc.reason
    elif stage == "enroll" and isinstance(exc, EnrollmentRefusal) and exc.all_attempts_unwritten is True:
        category = "rejected"
    elif stage == "activate" and status is not None and status != 200:
        category = "activation_failed"
    elif stage in ("enroll", "activate"):
        category = "write_unknown"
    elif isinstance(exc, MissingTotpSecretError):
        category = "local_secret_missing"
    elif stage in ("persist_token", "pending_secret", "persist_secret", "recover_secret"):
        category = "credential"
    elif status in (401, 403):
        category = "unauthorized" if status == 401 else "forbidden"
    elif status == 429:
        category = "rate_limit"
    elif status is not None and status >= 500:
        category = "server"
    elif isinstance(exc, (http_errors.Timeout, http_errors.ConnectionError, TimeoutError, ConnectionError)):
        category = "transport"
    elif stage in ("mfa_initial", "mfa_recheck"):
        category = "state_unknown"
    else:
        category = "unknown"

    fields["failure_category"] = category
    fields["error_code"] = f"{stage}_{category}"
    fields["retryable"] = (stage in ("mfa_initial", "mfa_recheck")
                           and category in ("rate_limit", "server", "transport"))
    message = {
        "write_unknown": "写入结果未知，请先核对远端状态",
        "local_secret_missing": "远端已启用，但本地没有可恢复密钥",
    }.get(category, "2FA 设置失败")
    summary = " ".join(f"{key}={value}" for key, value in fields.items())
    return {"ok": False, "status": "failed", "error": f"{message}（{summary}）", **fields}


def _log_outcome(email: str, message: str, level: int = logging.INFO) -> None:
    try:
        _append_log(email, f"[2FA] {message}", level=level)
    except Exception:
        logger.warning("[2FA] 写入任务日志失败")


def _run_twofa(
    *, account_id: int, email: str, access_token: str, proxy: str | None,
    trigger: str, claim_id: str,
) -> dict:
    global _OUTSTANDING
    session: BrowserSession | None = None
    relay = None
    progress_logger = logging.getLogger(__package__)
    handler = None
    stage = "initialize"
    try:
        with _LOCK:
            while len(_RUNNING) >= _WORKERS or account_id in _RUNNING:
                _LOCK.wait()
            _RUNNING.add(int(account_id))
        if not db.mark_account_totp_setup_running(account_id, claim_id=claim_id):
            return {"ok": False, "status": "failed", "error": "账号已删除或 2FA 状态已被重置"}
        _append_log(email, "[2FA] 开始后台设置")
        # 只收录本任务的业务过程，排除会话详情、异常正文及其他并发任务。
        thread_id = threading.get_ident()
        handler = logging.FileHandler(log_path(email), encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S"))
        handler.addFilter(lambda record: (
            record.thread == thread_id and record.name != __name__
            and not record.exc_info and not record.stack_info
            and isinstance(record.msg, str) and record.msg.startswith(("[2FA]", "[OAuth回调]"))
        ))
        progress_logger.addHandler(handler)
        real_proxy, relay, _ = _resolve_twofa_proxy(proxy)
        identity = email.strip().lower()
        session = BrowserSession(proxy=real_proxy, fingerprint_seed=f"account:{identity}")
        _append_log(email, "[2FA] 会话创建完成")
        credentials = db.get_account_credentials(email)
        registration_password = str(credentials.get("registration_password") or "").strip()

        def persist_access_token(new_token: str) -> None:
            if not db.update_account_access_token(account_id, new_token):
                raise RuntimeError("账号不存在，无法持久化 2FA 慢路径新 access token")

        def recover_existing_secret() -> str:
            saved = db.get_account_credentials(email)
            return saved.get("pending_tfa_secret") or saved.get("totp_secret") or ""

        stage = "setup"
        secret = setup_2fa(
            session,
            email,
            access_token=access_token,
            password=registration_password,
            on_access_token=persist_access_token,
            try_existing_access_token=True,
            skip_if_mfa_enabled=True,
            on_already_enabled=recover_existing_secret,
            bind_device_from_csrf=True,
        )
        stage = "persist_secret"
        if not db.update_account_totp_secret(
            account_id,
            {"ok": True, "status": "success", "totp_secret": secret, "message": "2FA 设置完成"},
            claim_id=claim_id,
        ):
            return {"ok": False, "status": "failed", "error": "账号已删除或 2FA 状态已被重置"}
        _log_outcome(email, "设置完成")
        return {"ok": True, "status": "success", "message": "2FA 设置完成"}
    except StopRequested:
        try:
            db.update_account_totp_secret(
                account_id, {"ok": False, "status": "failed", "error": "2FA 设置已停止"}, claim_id=claim_id,
            )
        except Exception as write_exc:
            logger.error("[2FA] 写回停止状态失败: type=%s", type(write_exc).__name__)
        _log_outcome(email, "设置已停止", logging.WARNING)
        raise
    except Exception as exc:
        result = _failure_result(exc, stage)
        try:
            db.update_account_totp_secret(account_id, result, claim_id=claim_id)
        except Exception as write_exc:
            logger.error("[2FA] 写回失败状态失败: type=%s", type(write_exc).__name__)
        _log_outcome(email, result["error"], logging.ERROR)
        logger.error("[2FA] %s", result["error"])
        return result
    finally:
        if handler is not None:
            progress_logger.removeHandler(handler)
            try:
                handler.close()
            except OSError:
                logger.warning("[2FA] 关闭任务日志失败")
        if session is not None:
            try:
                close_browser_session(session)
            except Exception:
                pass
        if relay is not None:
            try:
                relay.close()
            except Exception:
                pass
        with _LOCK:
            _RUNNING.discard(int(account_id))
            _OUTSTANDING = max(0, _OUTSTANDING - 1)
            _LOCK.notify_all()


def queue_settings() -> dict:
    apply_settings()
    with _LOCK:
        return {
            "workers": _WORKERS,
            "queue_limit": _QUEUE_LIMIT,
            "running": len(_RUNNING),
            "outstanding": _OUTSTANDING,
        }


def enqueue_account_totp_setup(
    *,
    account_id: int,
    email: str,
    access_token: str,
    trigger: str = "manual",
    proxy: str | None = None,
) -> dict:
    global _OUTSTANDING
    apply_settings()
    account_id = int(account_id)
    email = str(email or "").strip()
    access_token = str(access_token or "").strip()
    if not email:
        return {"accepted": False, "busy": False, "error": "email 为空"}
    if not access_token:
        return {"accepted": False, "busy": False, "error": "缺少 access_token"}
    if not bool(getattr(_email_cfg, "USE_EMAIL_SERVICE", False)):
        return {"accepted": False, "busy": False, "error": "启用 2FA 需要先开启 USE_EMAIL_SERVICE 自动收取邮箱验证码"}
    with _LOCK:
        if _OUTSTANDING >= _QUEUE_LIMIT:
            return {"accepted": False, "busy": False, "queue_full": True, "error": "2FA 队列已满，请稍后重试"}
        _OUTSTANDING += 1
    claim_id = None
    submitted = False
    try:
        claim_id = db.claim_account_totp_setup(acc_id=account_id, trigger=trigger)
        if claim_id is None:
            return {"accepted": False, "busy": True, "error": "该账号状态已变化或正在设置 2FA"}
        _append_log(email, "[2FA] 已入队", clear=True)
        future = _EXECUTOR.submit(
            _run_twofa,
            account_id=account_id,
            email=email,
            access_token=access_token,
            proxy=proxy,
            trigger=str(trigger or "manual"),
            claim_id=claim_id,
        )
        submitted = True
    except Exception as exc:
        error = f"2FA 任务入队失败（{type(exc).__name__}）"
        if claim_id is not None:
            db.update_account_totp_secret(
                account_id, {"ok": False, "status": "failed", "error": error}, claim_id=claim_id,
            )
        return {"accepted": False, "busy": False, "error": error}
    finally:
        if not submitted:
            _release_outstanding()
    return {"accepted": True, "busy": False, "future": future, "log_path": str(log_path(email))}
