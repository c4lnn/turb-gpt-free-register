"""仅记录响应元数据，不记录正文、Cookie、URL 查询参数或认证信息。"""
import re
from urllib.parse import urlsplit


def safe_url(url) -> str:
    """仅返回主机和路径，相对地址仅返回路径。"""
    try:
        parts = urlsplit(str(url or ""))
        host = parts.hostname
        if parts.scheme and (parts.scheme not in {"http", "https"} or not host):
            return "<unknown-url>"
        if parts.netloc and not host:
            return "<unknown-url>"
    except ValueError:
        return "<unknown-url>"
    if host:
        return f"[{host}]{parts.path}" if ":" in host else f"{host}{parts.path}"
    return parts.path or "<unknown-url>"


def response_summary(response) -> str:
    status = int(getattr(response, "status_code", 0) or 0)
    headers = {str(k).lower(): str(v) for k, v in (getattr(response, "headers", {}) or {}).items()}
    content_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if not re.fullmatch(r"[a-z0-9.+-]+/[a-z0-9.+-]+", content_type):
        content_type = "unknown"
    ray = headers.get("cf-ray", "")
    if not re.fullmatch(r"[A-Za-z0-9-]{1,80}", ray):
        ray = "unknown"
    challenge = headers.get("cf-mitigated", "").strip().lower() == "challenge"
    return f"status={status} content_type={content_type} cf_ray={ray} challenge={challenge}"


def exception_summary(exc: BaseException) -> str:
    """按类型和响应元数据记录异常及显式 cause 链。"""
    summaries = []
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        summary = type(exc).__name__
        response = getattr(exc, "response", None)
        if response is not None:
            summary += f" {response_summary(response)} url={safe_url(getattr(response, 'url', None))}"
        summaries.append(summary)
        exc = exc.__cause__
    return " <- ".join(summaries)
