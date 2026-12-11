# Design

## Context

动机与范围见 `proposal.md`。当前共享登录在 `core/openai/auth/existing_login.py:172–181` 把注册高熵开关传给选区；通用回调在 `core/openai/account/account_export.py:282–301` 也透传导航的高熵开关。`core/openai/transport/session.py:605–614` 在同一方法中生成 trace、invocation ID 和文档关联头；`core/openai/auth/openai_auth.py:1485–1519` 的 passwordless 发码使用这套完整头。回调循环在 `core/openai/account/account_export.py:252–264` 强制非首跳关闭 `Sec-Fetch-User`，新号入口在 `core/openai/register/registration_flow.py:608–612` 关闭首跳。

### 捕获依据与边界

以下依据为仓库已有的 NetLog 对照记录，不是本次新增的线上实测。比较从各分支正式 CSRF → signin 开始，到建立登录会话的回调落地为止：工作区样本为 `4371 → 4379` 至 `5582`；已设密续建样本为 `7402 → 7411` 至 `8251`；已有账号登录样本为 `8929 → 8947` 至 `9680`；新号样本为 `18411 → 18420` 至 `19353`。正式 CSRF 前辅助请求、已确认无需对齐的请求及登录后初始化不再展开，不重新审计已确认的主链顺序。

| 请求 | 位置 / 字段 | NetLog 值或来源证据 | 本地值及构造来源 | 结论 |
| --- | --- | --- | --- | --- |
| `workspace/select` | 六项高熵 Client Hints | `captures/login-password-2fa-workspace.json` 的 `5570` 记录三项低熵，六项高熵均未记录；见 `doc/registration-2fa-flow-summary.md:65–73` | 注册调用在 `existing_login.py:176–179` 开启高熵；选区 helper 在 `openai_auth.py:1117–1133` 消费该开关 | 改为选区端点统一低熵；泛用选区路径采用同一规则属于本地约定，不冒充这些路径均被该样本捕获 |
| `passwordless/send-otp` | Datadog / W3C trace 与关联 ID | `captures/register-password-2fa(auth侧设过密码).json` 的 `7761`、`captures/login-password-2fa.json` 的 `9252` 未记录诊断 trace，但记录 invocation / document ID；见 `doc/registration-password-flow-summary.md:142` | `openai_auth.py:1495–1501` 使用通用 Auth 头，`session.py:605–614, 858–874` 同时构造 trace 和关联 ID | 仅排除该端点的 trace，保留关联 ID；浏览器的随机源与生成算法无法判断 |
| 新号 callback 与首页 | `Sec-Fetch-User` | `captures/register-password(全新号).json` 的 `19353` 在 callback 和首页路径均记录 `?1`；共享 source ID 按路径区分，见 `doc/registration-password-flow-summary.md:83` | 新号入口 `registration_flow.py:608–612` 关闭；`account_export.py:252–264` 对非首跳清零 | 新号导航链按本地策略发送 `?1`；捕获直接支持这两跳，不证明额外 Auth 中转跳已被捕获，也不证明本地发生真实点击 |

### 规范依赖

`share-existing-account-login-flow` 已实施但未归档。其高熵 requirement 和个人选区场景仍要求注册选区带高熵，主回调规范仍要求后续跳不带 `Sec-Fetch-User`；项目根 `AGENTS.md` 也尚未给选区端点留出高熵例外。这些冲突需要在实施和规范同步中显式处理，不能仅修改请求调用而保留相反约束。

## Goals / Non-Goals

**Goals:**
- 在请求构造处选择头策略，不改变会话画像或借助全局开关影响相邻请求。
- 区分 HTTP 3xx 链与 workspace POST 返回地址所启动的新导航链，使发送规则可逐跳验证。
- 保留已完成的共享登录、个人候选校验、错误分类、停止信号及 session 预算。

**Non-Goals:**
- 不调整 UA、平台、语言、TLS 指纹、快路径 MFA 观察态字段或宿主壳头。
- 不引入点击检测、人工确认、额外浏览器实例、额外认证请求或新的可配置策略框架。
- 不将单元测试通过或捕获字段一致表述为服务端接受证明。

## Decisions

### 1. 在选区 helper 固定低熵，而不是修改会话或仅改一个调用点

`select_workspace_continue_url()` 统一使用现有 Auth 头构造的低熵路径。删除该 helper 的 `include_high_entropy` 参数，并一次性迁移其在共享登录、通用回调、建档兜底及测试中的全部调用；不保留接受但忽略该参数的兼容分支。其余 helper 的高熵参数与默认值不变。

这样直接选区和间接选区不会因调用入口不同而漏掉例外。低熵字段仍取当前画像；不清空画像中的高熵数据，也不先计算再删除请求头。保留 `auth_page`、文档导航 ID、invocation ID、Origin、Referer、Priority 和既有 Sentinel 使用规则；个人候选校验与通用 ID 提取不变。选区后导航及 session 请求继续使用入口原有高熵策略。

### 2. Auth 头构造分别控制关联 ID 与 trace

在 `BrowserSession.get_auth_headers()` 及 `_build_auth_headers()`、`_build_login_auth_headers()` 增加默认开启的 `include_trace` 参数，仅 `send_passwordless_otp()` 显式关闭。保留现有 Auth 头合成入口，在内部将 invocation / document ID 的附加与 Datadog / W3C trace 的生成分开：关闭 trace 时不生成随机 trace/parent ID、不调用 trace 头构造，也不改写会话的 trace 字段；仍为请求生成 invocation ID 并读取当前文档 ID。

与构造后删除头相比，这避免无用随机数计算与中间数据，也能防止误删仍需要的关联 ID。默认调用不增加非必要的关键字透传；受影响的精简测试桩同步支持关闭 trace 的契约，其他默认调用方继续兼容。不允许因桩不支持新参数而静默恢复该端点的 trace。

### 3. 新号显式选择沿 HTTP 重定向保留发送状态

在 `_finalize_registration_session()` → `complete_auth_session()` → `follow_oauth_callback()` 之间传递默认关闭的 `preserve_fetch_user_on_redirects` 选项。仅 `kind` 为 `new_password` 或 `new_passwordless` 的入口显式启用首跳发送并启用此选项。已有账号、获准续建、查活和 2FA 慢路径保留默认行为，不按是否调用过建档接口推断新号身份。

现有 `user_initiated` 参数在此处只控制请求报文，不读取本地点击状态。回调循环维护当前导航链的发送状态：在 301/302/303/307/308 跳转中，新号策略保留该状态；默认策略在首跳后关闭；若首跳本来关闭，保留选项本身不能把它开启。到达 workspace HTTP 200 并经选区 POST 获得新地址后，关闭该状态，后续导航不继承原链的字段。

增加一个局部选项而不是全局修改导航模板，可以保留其他入口和前置 authorize、邮件发码的既有规则。继续逐跳构造目标站导航头，不把导航头字典复用于 session fetch；回调只启动一次、失败不读 session、注册最多读取五次和慢路径一次的预算均不变。

### 4. 规范同步顺序与文档更新必须一致

本变更三个 delta 以主规范叠加 `share-existing-account-login-flow` 后的有效契约为基线：保留该变更全部个人选区场景、共享消费者场景和 callback/session 隔离场景，只调整头策略。后续获准同步时，先同步 `share-existing-account-login-flow`，再同步本变更；尤其 `已有账号登录按认证响应选择个人工作区` 由前置变更新增，本变更对它执行 MODIFIED。

实施时同步根 `AGENTS.md` 中高熵业务头规则的选区例外，以及三份流程文档的头表、回调说明和对照结论。搜索范围包括根 `README.md` 和整个 `doc/`，同一规则的其他现行描述一并更新。规划阶段不改主规范、其他活动变更或项目规则，也不自动归档前置变更。

### 5. 验收聚焦实际传给请求方法的头

复用 `test_session_navigation_headers.py`、`test_request_header_consumers.py`、`test_openai_auth_registration_flow.py`、`test_registration_pipeline.py`、`test_account_export_twofa.py` 和 `test_account_liveness.py` 的相关用例。断言 `session.get/post` 接收的完整相关头集合，大小写不敏感地检查缺失字段，并检查同一会话前后请求的隔离；不以新增开关存在或源码文本匹配代替行为验证。

覆盖三条选区入口、注册与重认证的不同后续高熵策略、缺少无用高熵值、两类新号、相对与跨站重定向、全部五种重定向状态、直接 callback、workspace HTTP 200 中断、关闭发送的入口、已有账号续建与慢路径、session fetch 隔离、停止与超限。passwordless 发码同时验证 trace 缺失、关联 ID 保留、`auth_page` 空值及响应同步、请求间 invocation 更新和相邻常规 Auth 请求仍携带 trace。更新既有旧断言，新增用例仅覆盖这些边界。

## Risks / Trade-offs

- 单份选区样本不能证明所有入口的服务端要求 → 端点统一低熵明确作为本地规则，测试覆盖调用方，但线上接受情况仍需单独取证。
- `Sec-Fetch-User` 的发送不等于存在真实点击 → 文档和结果仅描述发送策略，不把它当作交互证据；规则限定为新号当前 HTTP 导航链。
- 修改通用 Auth 头容易误删关联 ID 或污染其他端点 → trace 默认开启，以同会话交错请求测试确认隔离。
- 两个活动变更修改同名 requirement，逆序同步会恢复相反规则 → 固定前置变更先同步、本变更后同步，并在同步时核对场景完整性。

## Migration Plan

无需数据迁移或新增依赖。实施时将相关 helper、所有调用方、测试和项目级说明作为同一次修改交付；修改完成后执行受影响测试及本变更的 OpenSpec 严格校验。若需要回滚，整体回退本变更的头策略、调用签名与对应规范，不回退前置共享登录变更。生产接受情况未实测前，不宣称三项调整已解决服务端兼容性问题。
