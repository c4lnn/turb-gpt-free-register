# Design

## Context

`probe_registration_state()` 的注册调用路径通过 `HTTPError.response` 保留 4xx/5xx 响应，`setup_2fa()` 的严格探测仍使用 `RuntimeError`。注册编排在探测前记录 `classification_probe` 阶段，失败处理根据异常类别决定重试和邮箱池结算。

## Goals / Non-Goals

- 在注册入口读取原始 HTTP 响应，识别 Cloudflare 挑战并记录可供排查的任务错误码。
- 将行为变更限定在注册入口的失败处理。沿用 `client_auth_session_dump`、2FA 严格探测和注册成功路径各自的契约。

## Decisions

1. `probe_registration_state()` 在解析正文前处理 HTTP 状态。注册调用的 4xx/5xx 由 `response.raise_for_status()` 抛出携带响应的 `HTTPError`。探测接受 200/204，严格探测的 HTTP 错误继续使用 `RuntimeError`。
2. `_classify_registration_entry()` 包装 HTTP 错误时，从响应状态和 `cf-mitigated` 头识别挑战 403。挑战通过 `_RegistrationFailure` 记录 `classification_probe_challenge`，阶段为 `classification_probe`。普通 HTTP 错误使用 `classification_probe_failed`。
3. `_RegistrationFailure` 进入既有的 `unknown` 处理，任务在当前轮结束。任务仍占用未建档的池中邮箱时，将该条目标记为 `failed` 并保留回池计数。

## Risks / Trade-offs

- 失败响应可能包含敏感信息。任务错误和日志使用固定提示及脱敏诊断字段，测试以含敏感值的本地响应核对输出。
- 共享探测函数也用于慢路径重认证。使用真实探测函数和本地 HTTP 响应夹具验收探测失败时立即结束重认证。
