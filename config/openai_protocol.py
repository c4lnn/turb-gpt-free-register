# -*- coding: utf-8 -*-
"""
OpenAI / ChatGPT OAuth 协议固定参数

来自抓包，OpenAI 自己的 client_id 是固定值。
SENTINEL_SV 是 sdk.js 的版本号，会随 OpenAI 更新而变化，
更新时去 https://sentinel.openai.com/sentinel/<version>/sdk.js 找当前版本。
"""
from config.env_loader import apply_env_overrides

# OAuth 客户端 ID（固定）
OPENAI_CLIENT_ID = "app_X8zY6vW2pQ9tR3dE7nK1jL5gH"

# OAuth scopes
OPENAI_SCOPE = (
    "openid email profile offline_access "
    "model.request model.read "
    "organization.read organization.write"
)

# OAuth audience
OPENAI_AUDIENCE = "https://api.openai.com/v1"

# OAuth 回调（chatgpt.com 端）
OPENAI_REDIRECT_URI = "https://chatgpt.com/api/auth/callback/openai"

# Sentinel SDK 版本号（影响 sentinel iframe URL 与 referer header）
SENTINEL_SV = "20260810913b"

# ChatGPT 页面 build 标识（用于 Sentinel p[6] / documentElement data-build 模拟）
OPENAI_BUILD_ID = "prod-d4e40d432de549a66bf9feb61d43c262b258386f"

# ChatGPT 前端 CES / API 上报头，来自 2026-07-19 抓包。
OAI_CLIENT_BUILD_NUMBER = "10762726"
OAI_CLIENT_VERSION = OPENAI_BUILD_ID

# Statsig / Analytics SDK 版本，纯协议补齐前端同形态链路时使用。
STATSIG_CLIENT_KEY = "client-nb0qtYlZuy2tCMN5s5ncnuIBCJncjRViT0IzFm7GqST"
STATSIG_SDK_VERSION = "3.33.1"
STATSIG_SDK_TYPE = "javascript-client"
AB_CLIENT_KEY = "client-tN5GMyzpIPKXd3KNv7ANIfiqjRSvNNTTWbZdbdabF58"
AB_SDK_VERSION = "3.32.7"

# 2026-09-14 成功样本中 email-otp/validate 同时携带 Sentinel 与 SO。
SEND_SENTINEL_ON_EMAIL_OTP_VALIDATE = True

# 是否补齐 HAR 中 ChatGPT Web 首屏 bootstrap 预热链路。
CHATGPT_ANON_BOOTSTRAP_ENABLED = True
CHATGPT_AUTH_BOOTSTRAP_ENABLED = True
# True 时预热失败会中断主流程；默认 False，仅记录日志并继续。
CHATGPT_BOOTSTRAP_STRICT = False

# 纯协议注册遇到代理连接、TLS、超时、连接重置等临时网络故障时的重试配置。
# 总尝试次数包含首次请求；退避间隔依次为 delay、delay*2、delay*4……
OPENAI_PROXY_RETRY_MAX_ATTEMPTS = 3
OPENAI_PROXY_RETRY_DELAY = 1.0
# 登录页预检使用独立的短超时。代理端口可连接并不代表其上游 TLS 链路可用，
# 避免失效节点按全局 30 秒超时长时间占住注册 worker。
OPENAI_PREFLIGHT_TIMEOUT = 12.0
# 注册专用：总尝试次数含首次请求，不再嵌套通用代理重试。
OPENAI_REGISTRATION_WARMUP_ATTEMPTS = 20
OPENAI_REGISTRATION_WARMUP_TIMEOUT = 40.0

# 正式 CSRF（GET /api/auth/csrf）收到 403 时的同会话重试。
# 总尝试次数含首次；间隔依次为 base、base*2……（默认 5s、10s）。
OPENAI_CSRF_403_RETRY_MAX_ATTEMPTS = 3
OPENAI_CSRF_403_RETRY_BASE_DELAY = 5.0

# 传输层（WreqSession）链路瞬断的同会话重试：连接建立失败、超时、代理连接失败。
# 重试次数不含首次；间隔依次为 base、base*2（默认 1.5s、3s）。设为 0 即关闭重试。
WREQ_TRANSIENT_RETRY_MAX_ATTEMPTS = 2
WREQ_TRANSIENT_RETRY_BASE_DELAY = 1.5

# 整轮重试：设密提交前，符合条件的网络失败与正常导航后的未知落点共用同一邮箱和轮次预算。
# 总轮数含首轮；第 N 轮失败后等待 base*N。设为 1 即关闭整轮重试。
OPENAI_REGISTRATION_ROUND_MAX_ATTEMPTS = 3
OPENAI_REGISTRATION_ROUND_RETRY_DELAY = 5.0


apply_env_overrides(globals(), {
    "OPENAI_PROXY_RETRY_MAX_ATTEMPTS": "int",
    "OPENAI_PROXY_RETRY_DELAY": "float",
    "OPENAI_PREFLIGHT_TIMEOUT": "float",
    "OPENAI_REGISTRATION_WARMUP_ATTEMPTS": "int",
    "OPENAI_REGISTRATION_WARMUP_TIMEOUT": "float",
    "OPENAI_CSRF_403_RETRY_MAX_ATTEMPTS": "int",
    "OPENAI_CSRF_403_RETRY_BASE_DELAY": "float",
    "WREQ_TRANSIENT_RETRY_MAX_ATTEMPTS": "int",
    "WREQ_TRANSIENT_RETRY_BASE_DELAY": "float",
    "OPENAI_REGISTRATION_ROUND_MAX_ATTEMPTS": "int",
    "OPENAI_REGISTRATION_ROUND_RETRY_DELAY": "float",
})
