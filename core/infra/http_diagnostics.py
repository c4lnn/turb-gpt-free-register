"""仅记录响应元数据，不记录正文、Cookie、URL 查询参数或认证信息。"""
import re
from urllib.parse import urlsplit


# 只展示短路由名。动态段及其后缀可能是邮箱、一次性凭据或其他业务标识。
_ROUTE_SEGMENT = re.compile(r"[a-z]{1,20}(?:[-_][a-z]{1,20}){0,3}(?:-?[0-9]{1,2})?")
_VALUE_ROUTE = re.compile(r"(?:^|[-_])(?:challenge|token|code|key|secret|ticket|state|session|user|email|reset|invite|id)$")


def safe_url(url) -> str:
    """只展示主机和可安全记录的路径，不回退到原始地址。"""
    raw = str(url or "")
    if not raw.isprintable():
        return "<unknown-url>"
    try:
        parts = urlsplit(raw)
        host = parts.hostname
        _ = parts.port  # 非法端口也视为解析失败。
        if parts.scheme and parts.scheme not in {"http", "https"}:
            return "<unknown-url>"
        if host:
            if not re.fullmatch(r"[a-z0-9.:-]{1,253}", host):
                return "<unknown-url>"
        elif parts.scheme or parts.netloc or not parts.path.startswith("/"):
            return "<unknown-url>"
    except ValueError:
        return "<unknown-url>"
    prefix = f"[{host}]" if host and ":" in host else host or ""
    segments = parts.path.split("/")
    for i, segment in enumerate(segments):
        if not segment:
            continue
        if (i > 8 or not _ROUTE_SEGMENT.fullmatch(segment)
                or re.match(r"(?:token|secret|bearer|credential|private)[-_]", segment)):
            return prefix + "/".join(segments[:i]) + "/<redacted>"
        if i + 1 < len(segments) and _VALUE_ROUTE.search(segment):
            return prefix + "/".join(segments[:i + 1]) + "/<redacted>"
    return prefix + parts.path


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
