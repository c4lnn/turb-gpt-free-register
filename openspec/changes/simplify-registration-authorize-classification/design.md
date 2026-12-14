# Design

## Context

动机见 [proposal.md](proposal.md)。`core/openai/auth/openai_auth.py` 的 `follow_authorize()` 已保存最终 URL 和状态码；`get_registration_state()` 对未匹配的 URL 返回 `kind=unknown` 和 `classification_source=unclassified_landing`，不发请求。注册编排 `core/openai/register/registration_flow.py` 在 `_classify_registration_entry()` 中另行探测，非严格探测有解析失败转新号、未知页面转已有账号的默认分支。`core/openai/account/account_export.py` 的慢路径则使用同一助手的严格模式。

`run_registration()` 管理总轮次、等待和停止。单轮根据 `retryable_round` 决定是否保留邮箱；直接调用在单轮内结算，后台任务由 `registration_service.py` 在提交终态时结算。失败类别还影响人工重试的邮箱选择，不能用修改类别来代替轮次决策。

## Goals / Non-Goals

**Goals:**

- 使用本轮导航已经取得的证据，区分未识别的最终落点与已知页面上的分类错误。
- 从任一轮的警告能判断落点、未匹配原因和是否还会重试；从最终任务错误能定位最后一次失败。
- 删除仅服务于注册兜底的分支，同时保留其他入口的实际行为。

**Non-Goals:**

- 不扩大已知 URL 匹配范围，不重新解释 dump 的 `passwordless_signup` 或 `passwordless_login`，不改变验密失败、设密提交边界、合法 OTP 或 2FA 结果。
- 不增加 HTTP 状态码重试、传输重试、导航重放或另一套预算，不改变已有错误和停止信号的优先级。

## Decisions

### 1. 在注册编排识别落点来源

保留同步分类器，仍先对实际落到 `/email-verification` 的注册执行 dump，其他明确路径按原规则分流。只有正常导航返回且当前结果为 `unclassified_landing` 与 `unknown` 时，才产生新的失败。取本轮结果更新 `account_kind`，不能沿用前一轮的新号分类。页面正文、缓存凭据或历史分类都不能替代落点。未命中时在凭据查询、保存候选密码及业务提交之前结束该轮。

删除注册入口的探测调用、专用凭据请求和探测结果默认分流。`classification_probe` 仍用于 dump；`account_state_unknown` 还覆盖其他分类错误，不能作为自动重试开关。导航已报告的错误、明确拒绝和挑战响应不进入新增路径。

### 2. 按调用范围清理，不按字符串删除

注册无第二个新号来源。把有效类型、设密、旧验证码处理、回调和整轮资格中只为 `new_passwordless` 设置的分支一并清理，保留 `new_password` 的候选密码、确认设密、持久化与现行验证码处理。服务端模式 `passwordless_signup` 仍是 dump 的合法输入，不能随内部类型一起删除。

保留 `setup_2fa()` 的严格探测、错误传播和完整认证状态，移除无生产调用方的注册专用宽松解析及参数。严格探测仍按重认证步骤判断，不接入注册的未知落点重试。注册入口的 `POST /api/accounts/authorize/continue`、认证完成后可能出现的 `GET /authorize/continue`、其他业务使用的同名流程标识是不同用途。只移除第一项及其专用准备工作，保留正常回调和其他消费者。

### 3. 重试资格与失败类别独立

沿用 `_RegistrationFailure` 携带 `stage=classification` 和错误码 `authorize_landing_unknown`。现有异常的 `category` 属性提供任务 `error_code`，不是 `classify_failure()` 返回的 `failure_category`。后者仍为 `unknown`。在单轮已有的未提交设密、未进入确认密码持久化的保护条件下，允许以下两种原因申请下一轮：

- 原有符合条件的 `network` 失败，账号类型为未知或 `new_password`；
- 本轮注册入口的上述专有分类错误，账号类型为 `unknown`。按结构化来源、阶段和错误码判定，不匹配文案，不放开其他 `unknown`。

`run_registration()` 继续使用 `OPENAI_REGISTRATION_ROUND_MAX_ATTEMPTS`（默认含首次共 3 轮）和 `OPENAI_REGISTRATION_ROUND_RETRY_DELAY`（默认 5 秒乘当前轮号）。轮间等待可被停止。只在仍有预算时开始下一轮，重置本轮进度和诊断，不重新领邮箱。若后续识别成功或出现不同失败，只提交实际结果。最后仍未识别时按 `unknown` 结算一次，不走网络回池或网络类人工重试规则。两种结算入口不互相补做结算。

### 4. 一次关联落点、轮次与决定

从本轮 `registration_authorize_state` 获取最终响应状态，使用这次导航返回的最终地址，不记录初始请求、整条重定向链或原始响应。复用 `core/infra/http_diagnostics.py` 的 `safe_url()` 去除用户信息、查询和片段。它会保留路径，因此路径中的邮箱、凭据或动态敏感段也要遮蔽，不能输出控制字符。已有 `follow_authorize()` 的 `netloc + path` 日志必须使用同一安全表示，防止早于警告泄漏。空地址或解析失败使用 `<unknown-url>`，缺失状态用 `unknown`，不额外请求。

单轮提供脱敏的失败摘要；由掌握当前轮号和总预算的外层记录本轮 `WARNING`，避免正常重试前出现“任务终止”的误导日志。沿用同一摘要形成任务错误，把原因、状态和安全落点放在任务错误长度限制内。只记录必要的诊断字段，不把原始 URL 存入任务进度。

```text
[注册] 1/3 authorize 落点未匹配已知路径 status=200 landing=auth.example.test/unexpected，将整轮重试
[注册] 3/3 authorize 落点未匹配已知路径 status=200 landing=auth.example.test/last，轮次已耗尽，任务失败
```

## Risks / Trade-offs

- 新的合法页面可能持续无法识别。有限预算耗尽后结束任务，保留可定位的最终落点，不在无证据时尝试设密或登录。
- 多轮使用同一进度对象，旧分类或落点可能污染下一轮。以不同落点、先网络失败再未知、未知后已知及轮间停止的组合验证最终状态和邮箱所有权。
- 现有测试同时覆盖注册探测与重认证。将仍有意义的认证、脱敏及回调断言迁至可达路径，不能通过删除整个测试组或保留虚构的注册类型通过验证。

## Migration Plan

无数据、配置或依赖迁移。历史 `classification_probe_*` 错误和账号记录原样保留。实现、测试、流程文档一并交付；回退时整体恢复同一组文件，避免分类来源与轮次判断不匹配。

规范同步时，本变更在相关已实施增量之后合并：

- `require-password-success-for-signup`、`retry-registration-on-connect-failure` 的设密与整轮边界继续有效。保留 `fix-registration-and-credential-consistency` 的 dump 和停止约束。
- `fix-registration-probe-challenge-classification` 和 `stop-login-on-password-verification-failure` 均含旧注册探测场景。以后者的验密分类为基线，通过 `REMOVED` 和 `ADDED` 将旧分类要求替换为「注册失败按结构化信号分类并区分未识别落点」。仅撤销四个注册探测场景和通用 HTTP 分类中的探测例外，不恢复验密失败转 OTP。
- 回调增量基于 `align-registration-navigation-headers` 新增的「注册入口回调导航统一使用 Auth 根 Referer」以及 `align-registration-header-exceptions` 更新的「OAuth 回调统一采用逐跳手动重定向」。先合入这些要求，再收敛新号类型；保留 `share-existing-account-login-flow` 的登录、选区及重认证约束。

本变更不改写其他变更的产物，规划和实施阶段均不自动同步主规范或归档。
