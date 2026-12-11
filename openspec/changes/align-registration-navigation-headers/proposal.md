# Proposal

## Why

四份现存 Chrome NetLog 的文档导航均包含 `image/jxl`，callback 与首页均使用 Auth 根 `Referer`；本地导航模板缺少该媒体类型，注册入口的已有账号、续建及个人选区后回调仍可能使用具体 Auth 页面作为来源。需要对齐这两项字段，并明确续建样本中辅助 session 请求的四项头差异继续保留，避免将局部对齐表述为全量一致。

## What Changes

- 在共享文档导航 `Accept` 中，将 `image/jxl` 插入 `application/xml;q=0.9` 与 `image/avif` 之间，保留其他媒体类型、顺序与权重；Auth 和 ChatGPT 导航及其现有调用方统一继承，fetch 不变。
- 注册入口的 `new_password`、`new_passwordless`、`existing`、获准续建及个人选区后回调统一使用 `Referer: https://auth.openai.com/`，实际重定向到首页时继续使用该来源。不改共享登录为其他调用方维护的来源信息，不改变查活和 2FA 慢路径的 `Referer`。
- 不增加任何请求，不强制请求首页，不改变请求 URL、body、query、Cookie、重试预算、选区规则、Client Hints 或 `Sec-Fetch-User` 策略。
- 在既有流程文档中列明续建 NetLog `9475 GET /api/auth/session` 的 `Cache-Control: no-cache`、`Pragma: no-cache`、`x-openai-target-path`、`x-openai-target-route` 与本地构造的差异；本次不补这四项头，不改变 session 读取流程。该捕获仅作为快路径 2FA 的 session/token 辅助来源，不补入其他样本的注册主链。

## Capabilities

### New Capabilities

- `openai-navigation-headers`：定义 Auth 与 ChatGPT 共享文档导航的完整 `Accept` 媒体类型列表及其与 fetch 头的隔离边界。

### Modified Capabilities

- `openai-oauth-callback-session`：补充注册入口回调及实际重定向落地导航统一使用 Auth 根 `Referer` 的要求，保留其他消费者的来源策略与既有收尾契约。

## Impact

- 实现范围：`core/openai/transport/session.py` 的共享导航头，以及 `core/openai/register/registration_flow.py` 的注册专用收尾和调用方；无需新增接口、依赖或配置开关。
- 回归范围：导航头构造、Auth 导航与回调消费者、注册三类账号和续建/选区收尾，以及查活、2FA 慢路径等共享调用方的隔离行为。
- 文档范围：同步 `doc/registration-password-flow-summary.md`、`doc/registration-2fa-flow-summary.md` 和 `doc/registration-2fa-oss-comparison.md` 中相关表格与当前行为说明，检查根 `README.md` 的相关引用；不新增普通说明文档。
- 以前置变更 `share-existing-account-login-flow` 和 `align-registration-header-exceptions` 的已实施行为为基础；后续规范同步须保留共享登录、个人选区、选区低熵、passwordless 发码 trace 排除及新号回调 `Sec-Fetch-User` 规则。本次不归档或同步这些变更。
