# 02 认证入口与账号分类

[返回总览](README.md) · [前置：本轮会话已通过预检](01-initialization.md)

本阶段决定能否进入新号或已有账号分支。**邮箱验证页只是落点，不是账号类型。** 只有完成分类并通过邮箱状态校验，编排才读取本地账号凭据。

```text
正式 CSRF --> signin --> authorize 最终响应
                               |
              +----------------+------------------+
              |                |                  |
            明确路径       邮箱验证页         未识别或导航失败
              |                |                  |
              |            会话摘要分类            +--> 09
              +----------------+
                       |
                  邮箱状态校验 --> 03 新号 / 04 已有账号
```

## 从入口到最终响应

| 本轮动作 | 来源与交接 | 何时停止 |
| --- | --- | --- |
| `GET /api/auth/csrf` | `build_login_referer()` 用本轮登录上下文生成来源页。这里的 **正式 CSRF** 指响应中的 `csrfToken` 被下一次 signin 消费，与预热次数无关 | HTTP 403 有本步骤的有界重试；失败不能沿用上轮的值 |
| `POST /api/auth/signin/openai` | 与正式 CSRF 共用来源页；本轮邮箱提供登录提示，表单使用上一步的 `csrfToken` 和回调目标。响应 `url` 经授权上下文检查后作为导航起点 | HTTP 失败或无授权 URL 时停止。此时进度可能仍为 `initialize` |
| `GET /oauth/authorize` 及重定向 | `follow_authorize()` 使用 signin 返回的地址；进入前记录邮箱验证码的时间下界，`auth_step=authorize`。最终地址、状态和可读页面信息保留在当前会话中 | 导航异常、未成功的最终状态、挑战或明确拒绝走导航失败，不转成未知落点 |

分类使用**最终 URL 的路径**，不是起始地址、中间跳、查询串或片段里的下一页。导航中的结构化错误可阻止继续；被动页面信息不能替代落点判定。以下是本地路径判断规则，不是域名信任校验。

## 先看落点，再决定是否读取摘要

| 最终路径包含 | 同步分类器的含义 | 注册编排的去向 |
| --- | --- | --- |
| `/create-account` 或 `/about-you` | 新号，先设密 | [03 新号](03-new-account.md)，不直接提交资料 |
| `/log-in/password` | 已有账号，密码步骤 | [04 登录](04-existing-account.md) 根据是否有可用密码继续 |
| 其他 `/log-in` | 已有账号，初始步骤为邮箱验证且标记需要发码 | 仍先判断能否用密码，不能据此断定已发码 |
| `/email-verification` | 注册意图下的本地初判只用于定位页面 | 必须读取本轮摘要，以其结果覆盖初判 |
| 其余 | `kind=unknown`，来源 `unclassified_landing` | 本轮停止；是否重跑见 [09](09-failure-and-retry.md) |

`get_registration_state()` 不发网络请求。只有上述邮箱验证页需要 `GET /api/accounts/client_auth_session_dump`，此时 `auth_step=classification_probe`。读取要求 HTTP 200 和 JSON 对象；有 `client_auth_session` 时取该对象，否则读顶层。以 `email_verification_mode` 为准：

- `passwordless_signup`：进入 `new_password`。名称中的 `passwordless` 并不省略本地设密步骤；若登录方式同时包含 `password`，判定证据冲突。
- `passwordless_login`：进入 `existing`。保留 `login_methods` 及归一化方式列表、待发码标记交给 04。`signup_mode` 是辅助信息，不单独决定分流。
- 缺失、未知模式、字段结构错误或冲突：分类异常通常为 `classification_probe / account_state_unknown`。HTTP、传输、账号不可用和停止异常保留各自处理规则。不能把解析失败换成新号或落点未知。

## 写入进度与错误优先级

分类返回后，编排把 `kind` 写入 `progress.account_kind`，并进入 `classification`。若池状态是 `used`，只有 `existing` 可继续，其他结果先报 `email_state_conflict`。其后才判断正常导航产生的 `unknown + unclassified_landing`，返回 `authorize_landing_unknown`；其他无效类型报 `account_state_unknown`。

未知落点不读取凭据、不发起注册入口的兜底探测。已识别的完整分类结果连同当前会话交给 `run_auth_flow()`，不重新握手，也不以只有地址的新状态替换候选、发码标记或续建证据。轮次警告只应使用安全落点摘要。认证成功后进入的 [回调导航](06-oauth-session.md) 与 [2FA 独立重认证](07-two-factor-auth.md) 不属于这一分类步骤。分类来源存于临时状态，不是独立的后台固定字段，见 [10](10-state-reference.md)。

**核对依据**：[ChatGPT 认证](../../core/openai/auth/chatgpt_auth.py)、[Auth 分类器](../../core/openai/auth/openai_auth.py) 和 [`_classify_registration_entry()`](../../core/openai/register/registration_flow.py)。[同步分类测试](../../tests/test_openai_auth_registration_flow.py) 检查初判；[管道测试](../../tests/test_registration_pipeline.py) 中 `test_e2e_client_auth_session_dump_failure_stops_or_retries_without_blind_register` 与 `test_unclassified_redirect_chain_ends_without_probe_or_credentials` 检查编排后的实际去向。
