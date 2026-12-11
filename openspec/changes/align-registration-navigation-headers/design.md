# Design

## Context

动机与范围见 [proposal.md](proposal.md)。导航媒体类型由 `core/openai/transport/session.py:745–762` 的 `_attach_navigation_headers()` 统一构造，Auth 与 ChatGPT 两个导航入口均复用它（同文件 `879–903`）。注册三类账号最终均经过 `_finalize_registration_session()`，但已有账号的共享登录仍向其传入具体页面来源（`core/openai/register/registration_flow.py:72–99, 536–549, 567–615`）。

### 捕获范围与证据

以下各份 NetLog 独立取证。比较从响应 CSRF token 被后续 signin 消费的正式 CSRF 开始，到 callback 及其重定向落地页截止；不重做已确认的请求序列审计。正式 CSRF 前的预热、入口与设备请求，以及登录后初始化不纳入主链；密码注册设密前的首次发码按既有约定省略，不计为缺失。

| 分支 | NetLog | 正式 CSRF → signin | 截止点 | 本次使用的导航请求 ID |
| --- | --- | --- | --- | --- |
| 全新号 | `captures/register-password(全新号).json` | `18411 → 18420` | `19353 callback → /` | `18425` authorize/落页、`18900` 发码/落页、`19353` callback/首页 |
| 已设密续建 | `captures/register-password-2fa(auth侧设过密码).json` | `7402 → 7411` | `8251 callback → /` | `7418` authorize/落页、`8251` callback/首页 |
| 已有账号密码 + TOTP 登录 | `captures/login-password-2fa.json` | `8929 → 8947` | `9680 callback → /` | `8952` authorize/落页、`9680` callback/首页 |
| 已有账号个人选区登录 | `captures/login-password-2fa-workspace.json` | `4371 → 4379` | `5582 callback → /` | `4394` authorize/落页、`5582` callback/首页 |

同一 ID 下以路径区分重定向各跳。下表只使用 `HTTP_TRANSACTION_HTTP2_SEND_REQUEST_HEADERS` 的请求头，不将响应中的缓存字段当作请求证据。

| 请求 | 位置 / 字段 | NetLog 值或来源证据 | 本地值及构造来源 | 结论 |
| --- | --- | --- | --- | --- |
| 上表各导航 | `Accept` | 全新号 `18425/18900/19353`、续建 `7418/8251`、登录 `8952/9680`、选区登录 `4394/5582` 均含 `application/xml;q=0.9,image/jxl,image/avif`；完整值见导航增量规范 | `core/openai/transport/session.py:749–752` 缺 `image/jxl`，其余媒体类型顺序和权重与所列捕获对应 | 在共享导航模板补齐 |
| 注册入口 callback / 首页 | `Referer` | 全新号 `19353`、续建 `8251`、登录 `9680`、选区登录 `5582` 的两跳均为 `https://auth.openai.com/` | `core/openai/auth/existing_login.py:81, 162–186` 维护页面来源；`core/openai/register/registration_flow.py:543–549, 576–615` 向注册收尾传递来源。新号已传根路径，已有账号及续建仍可能传具体页面 | 在注册收尾统一固定根路径，不改共享登录的来源记录 |
| 续建的辅助 session 请求 | 四项头 | `9475 GET /api/auth/session` 带 `Cache-Control: no-cache`、`Pragma: no-cache`，以及值均为 `/api/auth/session` 的 `x-openai-target-path`、`x-openai-target-route` | `core/openai/account/account_export.py:318–338` 使用 NextAuth fetch 并移除 `Content-Type`；`core/openai/transport/session.py:784–792` 未构造这四项头，`930–952` 的自动 target 规则不覆盖 `/api/auth/*` | 本次保留静态构造差异，只补文档说明 |

`9475` 位于续建的 callback 落地之后，仅作为后续同会话 2FA 的 session/token 辅助来源；既有内容匹配证据见 `doc/registration-2fa-flow-summary.md`，首个对应鉴权消费者为 `9931 mfa_info`。不得将其补进其他样本的注册主链，也不得由此声称新号、普通登录或选区登录都捕获了独立 session GET。

## Goals / Non-Goals

**Goals:**

- 将媒体类型列表的维护点保留在共享导航模板，将注册来源策略的维护点收口到注册专用 helper；不让共享登录编排承担入口专属头策略。
- 请求头修改与业务流程分离：沿用相同会话、继续地址和跳转状态，只调整已确认的两个字段。
- 文档区分浏览器实发、源码静态构造和本地测试结果；保留 session 四项差异的适用样本与来源边界。

**Non-Goals:**

- 不调整 UA/Client Hints 的画像值、SDK JS 环境、传输指纹、Cookie、Sentinel、账号分类、设密或 OTP 策略。
- 不调整 workspace/select 的个人候选规则、低熵例外或 POST 来源；不调整 `Sec-Fetch-User`、Priority、正文省流、回调错误处理及 session 重试预算。
- 不改变查活与 2FA 慢路径的 `Referer`，包括注册绑定失败后触发的重认证；它们通过共享导航模板继承新的 `Accept`，但来源策略仍由各入口管理。
- 不给 `/api/auth/session` 添加上述四项头，不增加页面、探测或 session 请求，不将静态差异解释为 Cloudflare / MFA 403 的原因。

## Decisions

### 1. 在共享导航模板维护完整 Accept

只修改 `_attach_navigation_headers()` 中的现有媒体类型字符串，按增量规范将 `image/jxl` 放在 XML 与 AVIF 之间。两个导航构造入口及现有调用方自然继承，不增加注册专用模板、参数或配置分支，避免不同入口产生列表漂移。

fetch 使用独立构造路径，保持端点原有内容协商。验证同时检查 Auth 与 ChatGPT 导航，以及同一会话的 session、Sentinel 和 Auth fetch，防止将修改放入浏览器公共基础头而污染非导航请求。

### 2. 在注册专用收尾固定根 Referer

`_finalize_registration_session()` 委托 `complete_auth_session()` 时固定传入 `https://auth.openai.com/`。移除注册专用 helper 的 `callback_referer` 参数、所有调用实参，以及注册编排中仅为该参数服务的落页来源变量和赋值。

注册传给 `continue_existing_login()` 的 finalize 适配器不再转发步骤提供的页面来源；共享 finalize 接口、`LoginResult.callback_referer` 和共享登录内部的来源维护继续服务其他入口，不做全局替换。这样无需修改 `complete_auth_session()` 或 `follow_oauth_callback()` 的默认来源，也不会把注册策略传播到查活或 2FA 慢路径。

共享逐跳回调已经在各导航中保留入口 `referer`，按目标重建 `Sec-Fetch-Site`。回调内 `/workspace` HTTP 200 的 POST 使用自己的页面来源，取得新地址后导航仍读取入口来源（`core/openai/account/account_export.py:254–303`）；根路径从注册入口传入即可覆盖该边界，不改选区 POST。

### 3. session 四项头只记录为保留差异

不修改 `fetch_session()`、`get_nextauth_headers()` 或自动 target 规则。文档逐项列出 `9475` 的四个字段、固定值、本地未显式构造的位置，以及该请求的辅助来源身份。

“源码未显式构造”不是本地真实发包结果；现有捕获与源码也不能证明这些字段是否为服务端必要条件。文档不得将保留策略写成字段已经对齐、捕获未记录或已经获得线上接受。

### 4. 使用独立增量要求，保留已实施规则

`openai-navigation-headers` 负责文档导航的媒体类型契约；现有 `openai-oauth-callback-session` 只新增注册入口来源要求，不重写整段手动重定向规范。共享登录与个人选区，以及选区低熵、passwordless 发码 trace 排除和新号回调 `Sec-Fetch-User` 规则仍由其既有规范增量管理。

文档同步直接替换当前行为表格中的过时来源描述：密码注册总结补完整导航列表及适用范围；OSS 对照的注册 callback 行改为所有注册分支统一根路径；2FA 总结明确注册收尾与慢路径的来源隔离，并将 `9475` 四项差异放在辅助来源说明附近。根 `README.md` 和相关现行文档中的同义描述一并检查，不新增实现日志或过程记录。

## Risks / Trade-offs

- **共享导航模板影响其他入口的 `Accept`** → 这是统一模板的明确适用范围；构造器与现有消费者做定向回归，其他请求字段和顺序保持不变。
- **注册 helper 参数删除后遗漏调用或旧断言** → 一次性迁移注册调用与相关测试；不保留兼容参数或分支来源变量，不改其他入口仍需消费的共享来源数据。
- **根 Referer 传播到选区 POST 或 session** → 在实际请求记录中分别断言回调根来源、选区自身来源和 session 的 ChatGPT 根来源。
- **捕获只支持样本中的实际跳转，不覆盖所有条件分支** → 将额外 Auth 中转、回调内选区和 `new_passwordless` 的覆盖明确为本地契约与离线回归，不描述为每种路径均有浏览器捕获。
- **HTTP 字段对齐被误认为完整浏览器等价或修复 403** → 文档继续保留画像、SDK、传输层和真实站点接受情况的证据边界，不执行真实注册来宣称线上通过。
- **主规范尚未合入前置增量** → 后续获准同步时按 `share-existing-account-login-flow` → `align-registration-header-exceptions` → 本变更的顺序处理，保留各自已实施要求；本次不执行同步或归档。

## Migration Plan

无数据库、配置或账号数据迁移。实施时在同一次变更中更新两个源码维护点、全部直接受影响的调用和断言、三份现行文档；所有修改完成后统一运行定向回归和本变更的严格规范校验。回滚时将对应实现、测试、文档作为同一组回滚，不改动现有账号凭据或邮箱状态。
