"""将 wreq 的同步客户端适配为 BrowserSession 使用的 requests 风格接口。"""
import logging
import time
from datetime import timedelta
from http.client import HTTPMessage, responses
from collections.abc import Mapping
from urllib.parse import unquote, urlparse, urlsplit

from requests import Request, Response, exceptions
from requests.cookies import MockRequest, MockResponse, RequestsCookieJar, create_cookie
from requests.structures import CaseInsensitiveDict
from requests.utils import get_encoding_from_headers

from core.infra.http_diagnostics import safe_url

logger = logging.getLogger(__name__)


class WreqCookies:
    def __init__(self, native, wreq):
        self.native = native
        self._wreq = wreq
        self._host_cookies = RequestsCookieJar()

    def remember_response(self, url, headers):
        """原生 Jar 不暴露 host-only 来源；从真实响应及重定向恢复该元数据。"""
        message = HTTPMessage()
        for name, value in headers:
            if bytes(name).lower() == b"set-cookie":
                message.add_header("Set-Cookie", bytes(value).decode("latin-1"))
        if message.get_all("Set-Cookie"):
            self._host_cookies.extract_cookies(
                MockResponse(message), MockRequest(Request("GET", str(url)).prepare())
            )

    def set(self, name, value, domain="", path="/", secure=False, **kwargs):
        if not domain:
            raise ValueError("wreq Cookie 必须指定 domain")
        origin = f"{'https' if secure else 'http'}://{domain.lstrip('.')}{path}"
        self.native.add(self._wreq.Cookie(
            name, str(value), domain=domain, path=path, secure=secure, **kwargs
        ), origin)

    @property
    def jar(self):
        # 仅用于现有代码枚举 Cookie；原生 Jar 负责重定向中的 Cookie 更新及发送。
        jar = RequestsCookieJar()
        for cookie in self.native.get_all():
            if not cookie.domain:
                matches = [known for known in self._host_cookies
                           if not known.domain_specified and known.name == cookie.name
                           and known.value == cookie.value and known.path == (cookie.path or "/")]
                if matches:
                    for known in matches:
                        origin = f"{'https' if known.secure else 'http'}://{known.domain}{known.path}"
                        current = self.native.get(known.name, origin)
                        if current is not None and not current.domain and current.value == known.value:
                            jar.set_cookie(known)
                    continue
            jar.set_cookie(create_cookie(
                cookie.name, cookie.value, domain=cookie.domain or "",
                path=cookie.path or "/", secure=cookie.secure,
                expires=int(cookie.expires.timestamp()) if cookie.expires else None,
            ))
        return jar

    def get(self, name, default=None, domain=None, path=None):
        return self.jar.get(name, default, domain=domain, path=path)

    def clear(self):
        self.native.clear()
        self._host_cookies.clear()


_TRANSIENT_WREQ_ERRORS = None


def _is_transient_failure(exc):
    """判断 wreq 原生异常是否为链路瞬断（连接建立失败、超时、代理连接失败）。

    按异常类判定，不解析消息文本。wreq 的异常类与失败阶段有对应关系：
    连接建立失败是 ConnectionError，代理在隧道建立前失败是 ProxyConnectionError，
    超时是 TimeoutError。ConnectionResetError / RequestError / DecodingError 只在
    请求已发出之后出现，重试它们等于重发一个可能已被处理的请求，因此不重试。
    TlsError 在实测中未出现过，保留它是与 OSS 的重试集合一致。
    """
    global _TRANSIENT_WREQ_ERRORS
    if _TRANSIENT_WREQ_ERRORS is None:
        import wreq
        _TRANSIENT_WREQ_ERRORS = (wreq.ConnectionError, wreq.TlsError,
                                  wreq.ProxyConnectionError, wreq.TimeoutError)
    return isinstance(exc, _TRANSIENT_WREQ_ERRORS)


class WreqSession:
    def __init__(self, impersonate, *, default_headers: bool = True,
                 retry_max_attempts=None, retry_base_delay=None):
        try:
            import wreq
            from wreq.blocking import Client
        except ImportError as exc:
            raise RuntimeError("使用 wreq 需要 Python >=3.11，并安装 requirements.txt 中的 wreq") from exc
        profile_name = next((name for name in dir(wreq.Profile)
                             if name.lower() == impersonate.lower()), "")
        profile = getattr(wreq.Profile, profile_name, None)
        if profile is None:
            raise ValueError(f"wreq 不支持指纹 {impersonate}，请检查浏览器配置及 wreq 版本")
        self.impersonate = profile_name
        self._wreq = wreq
        # default_headers 只在逐请求配置里生效；Client 层传入会被静默忽略。
        # 默认头的抑制统一在 request() 中施加，见该方法内的说明。
        # 旁路模块（邮箱 / 接码 / 管理 API）要完整浏览器头，故构造期默认保留。
        self._default_headers = bool(default_headers)
        jar = wreq.Jar()
        self._client = Client(emulation=profile, cookie_provider=jar, no_proxy=True)
        self.cookies = WreqCookies(jar, wreq)
        self.proxies = {}
        self.timeout = 30
        # 会话级默认头，语义同 requests.Session.headers：逐请求可覆盖。
        # 旁路模块习惯用 s.headers.update({...}) 固化 UA/Origin/Referer。
        self.headers = CaseInsensitiveDict()
        # 链路瞬断重试参数。未显式传入时惰性读取 config：本模块此前不在导入期依赖
        # config，旁路模块（邮箱 / 接码）单独构造本类，保持这一约定。
        if retry_max_attempts is None or retry_base_delay is None:
            import config
            retry_max_attempts = config.WREQ_TRANSIENT_RETRY_MAX_ATTEMPTS if retry_max_attempts is None else retry_max_attempts
            retry_base_delay = config.WREQ_TRANSIENT_RETRY_BASE_DELAY if retry_base_delay is None else retry_base_delay
        self.retry_max_attempts = max(0, int(retry_max_attempts))
        self.retry_base_delay = max(0.0, float(retry_base_delay))

    def _build_proxy(self, proxy):
        """把 requests 风格的代理 URL 转成 wreq Proxy，并保留账号密码。

        wreq.Proxy.all 不会从 URL 中解析 ``user:pass@``，会把账号密码当作
        主机名的一部分导致连接失败；这里拆出账号密码作为单独参数传入。
        """
        parsed = urlsplit(str(proxy).strip())
        kwargs = {}
        if parsed.username is not None:
            kwargs["username"] = unquote(parsed.username)
        if parsed.password is not None:
            kwargs["password"] = unquote(parsed.password)
        if not kwargs:
            return self._wreq.Proxy.all(str(proxy))
        host = parsed.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        if parsed.port is not None:
            host = f"{host}:{parsed.port}"
        clean = parsed._replace(netloc=host).geturl()
        return self._wreq.Proxy.all(clean, **kwargs)

    def request(self, method, url, **kwargs):
        if self._client is None:
            raise RuntimeError("wreq 会话已关闭")
        # 关闭传输层默认头注入。否则 wreq 会给所有请求补上
        # upgrade-insecure-requests 与 sec-fetch-user；这两个头浏览器只在文档
        # 导航时发送，出现在 XHR 上属于明显的非浏览器特征。导航头由
        # BrowserSession 的导航头构造函数显式写入，不受此处影响。
        # 注意：只能逐请求传 False；传空串会发出空值头，传 None 会抛 TypeError。
        # 旁路模块保留默认头，因为它们的站点不做导航/XHR 区分，且普遍缺少显式 UA。
        options = {"default_headers": self._default_headers}
        # 会话级默认头先铺底，逐请求 headers 覆盖同名项。值为 None 表示显式
        # 移除该头（requests 约定），wreq 不接受 None，故在此滤掉。
        merged_headers = {k: v for k, v in self.headers.items() if v is not None}
        if "headers" in kwargs:
            for key, value in (kwargs.pop("headers") or {}).items():
                if value is None:
                    merged_headers.pop(key, None)
                else:
                    merged_headers[key] = value
        if merged_headers:
            options["headers"] = merged_headers
        for key in ("json", "cookies"):
            if key in kwargs:
                options[key] = kwargs.pop(key)
        if "params" in kwargs:
            options["query"] = kwargs.pop("params")
        if "data" in kwargs:
            data = kwargs.pop("data")
            options["form" if isinstance(data, (Mapping, list, tuple)) else "body"] = data
        timeout = kwargs.pop("timeout", self.timeout)
        if timeout is not None:
            options["timeout"] = timedelta(seconds=float(timeout))
        allow_redirects = kwargs.pop("allow_redirects", True)
        options["redirect"] = (self._wreq.redirect.Policy.limited(30) if allow_redirects
                               else self._wreq.redirect.Policy.none())
        stream = bool(kwargs.pop("stream", False))
        proxies = kwargs.pop("proxies", self.proxies) or {}
        proxy = proxies.get(urlparse(url).scheme) or proxies.get("all")
        if proxy:
            options["proxy"] = self._build_proxy(proxy)
        if kwargs:
            raise TypeError(f"wreq 暂不支持请求参数: {', '.join(sorted(kwargs))}")
        # 自动重定向可能在首跳已发送后才遇到连接建立失败。
        request_not_sent = not allow_redirects
        try:
            for attempt in range(self.retry_max_attempts + 1):
                try:
                    raw_response = self._client.request(getattr(self._wreq.Method, method.upper()), url, **options)
                    request_not_sent = False
                    with raw_response as raw:
                        response = Response()
                        for hop in raw.history:
                            self.cookies.remember_response(hop.previous, hop.headers)
                            redirect = Response()
                            redirect.status_code = hop.status
                            redirect.url = str(hop.previous)
                            redirect.headers = CaseInsensitiveDict(
                                (bytes(k).decode("ascii"), bytes(v).decode("latin-1"))
                                for k, v in hop.headers)
                            response.history.append(redirect)
                        self.cookies.remember_response(raw.url, raw.headers)
                        response.status_code = raw.status.as_int()
                        response.reason = responses.get(response.status_code, "")
                        response.url = str(raw.url)
                        response.headers = CaseInsensitiveDict(
                            (bytes(k).decode("ascii"), bytes(v).decode("latin-1"))
                            for k, v in raw.headers)
                        if stream and response.status_code < 400:
                            response._content = b""
                        else:
                            response._content = bytes(raw.bytes())
                        response._content_consumed = True
                        response.encoding = get_encoding_from_headers(response.headers)
                        response.cookies = self.cookies.jar
                        return response
                except Exception as exc:
                    if request_not_sent:
                        request_not_sent = isinstance(exc, (
                            self._wreq.ConnectionError, self._wreq.TlsError, self._wreq.ProxyConnectionError,
                        ))
                    if not (_is_transient_failure(exc) and attempt < self.retry_max_attempts):
                        raise
                    logger.warning(
                        "[传输] 链路瞬断重试 (第 %s/%s 次) %s url=%s",
                        attempt + 1, self.retry_max_attempts, type(exc).__name__, safe_url(url),
                    )
                    time.sleep(self.retry_base_delay * (attempt + 1))
        except self._wreq.TimeoutError as exc:
            raise exceptions.Timeout(str(exc)) from exc
        except (self._wreq.ProxyConnectionError, self._wreq.TlsError, self._wreq.ConnectionError) as exc:
            if isinstance(exc, self._wreq.ProxyConnectionError):
                error = exceptions.ProxyError(str(exc))
            elif isinstance(exc, self._wreq.TlsError):
                error = exceptions.SSLError(str(exc))
            else:
                error = exceptions.ConnectionError(str(exc))
            error.request_not_sent = request_not_sent
            raise error from exc
        except (self._wreq.ConnectionResetError, self._wreq.RequestError,
                self._wreq.DecodingError, self._wreq.BodyError) as exc:
            raise exceptions.ConnectionError(str(exc)) from exc

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self.request("POST", url, **kwargs)

    def close(self):
        # blocking.Client.close() 取消挂起请求并拒绝新请求，释放连接池。
        client, self._client = self._client, None
        if client is not None:
            client.close()
