# Tasks

## 1. HTTP 诊断脱敏

- [x] 1.1 在 `http_diagnostics.py` 提供安全 URL 与异常摘要，接入 `wreq_session.py` 的重试日志、`BrowserSession` 的 Cookie 变化与熔断诊断，以及注册流水和任务错误输出。用 `test_wreq_session.py`、`test_session_navigation_headers.py`、`test_registration_pipeline.py` 中的定向用例核对 URL 主机与路径、状态及异常类型仍可观察，query、片段、用户信息及异常链内的敏感值均未输出。同步 `doc/transport-transient-retry.md` 和 `doc/registration-failure-outcome.md` 中的诊断契约。

## 2. 用户停止后的邮箱池结算

- [x] 2.1 统一 `registration_flow.py`、`registration_service.py` 与 `job_context.py` 的停止和失败终态裁决，保留 CLI 直接调用的失败结算。用 `test_registration_pipeline.py` 覆盖单轮内停止、轮间停止、停止先于最终失败结算，以及终态提交后才收到停止。
- [x] 2.2 在邮箱池锁内完成按任务归属的停止回池。用 `test_email_pool_status.py`、`test_registration_credential_persistence.py` 和对应的注册编排用例覆盖设密未提交、结果未知、成功未建档、已领取未运行、邮箱已释放或改归属、已有完整账号。确认计数保持原值且中间凭据可继续读取。同步 `doc/registration-failure-outcome.md` 的停止规则、竞争顺序及邮箱去向表。

## 3. 手动凭据写入保护

- [x] 3.1 在凭据存储和 `webui/app.py` 中实现独立凭据版本、原子补录/覆盖校验，以及 TOTP 自动任务占用。用 `test_account_password.py` 和 `test_account_totp_manual.py` 覆盖缺少前置条件、并发补录、过期确认、自动任务长时间排队或运行、自动任务完成后旧补录、版本相同的合法写入和原值保留。核对密码与 TOTP 各自的下游读取、`no-store` 和无凭据回显契约。
- [x] 3.2 更新 `AccountsPage.tsx` 的客户端类型和两个写入入口，使用首次补录或覆盖请求体，并处理 HTTP 409 刷新与重新确认。运行前端 `lint` 和 `build`，核对现有说明中的接口用法与新的前置条件一致。
- [x] 3.3 在测试环境 `5100` 的真实浏览器中使用桌面与窄屏视口验收。实际操作首次补录、覆盖确认和取消、排队禁用、冲突反馈和刷新，核对可见标签、焦点回归、确认操作层级、对话框换行与可达性，以及请求模式和版本。

## 4. dump 响应状态校验

- [x] 4.1 在 `fetch_client_auth_session_dump()` 中确保只有 HTTP 200 可消费 JSON，并保留 4xx、5xx 原有结构化错误。用 `test_openai_auth_registration_flow.py`、`test_registration_pipeline.py` 覆盖合法 200、带合法分类正文的 201 和 302、账户错误、带挑战头和不带挑战头的 403、5xx 及传输异常。断言非 200 不同步 `auth_page` 或推进设密，分类和重试符合现有规则。同步 `doc/registration-password-flow-summary.md` 与相关分类说明。
