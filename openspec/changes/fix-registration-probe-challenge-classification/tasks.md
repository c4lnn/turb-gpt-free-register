# Tasks

## 1. 探测 HTTP 异常

- [x] 1.1 在 `core/openai/auth/openai_auth.py` 的 `probe_registration_state()` 注册路径保留 4xx/5xx 原始响应。更新 `test_openai_auth_registration_flow.py` 的探测 HTTP 错误用例，验证 `HTTPError.response` 上可读取 403 和挑战头，并验证 302 仍在解析前终止探测。
- [x] 1.2 在 `test_account_export_twofa.py` 使用本地探测响应运行 `setup_2fa()`，验证严格探测收到 HTTP 403 后传播现有 `RuntimeError`，请求序列停在 `authorize/continue`。

## 2. 注册失败分类与结算

- [x] 2.1 在 `_classify_registration_entry()` 根据 HTTP 403 和 `cf-mitigated: challenge` 记录 `classification_probe_challenge` 及脱敏诊断。扩展 `test_registration_pipeline.py` 的兜底探测用例，在仍有重试预算时验证挑战 403、普通 403 和普通 502 均以 `unknown` 在 `classification_probe` 阶段结束，任务请求止于首轮探测。挑战 403 使用独立错误码，其余两种使用 `classification_probe_failed`。核对挑战失败后任务占用的未建档邮箱标为 `failed` 且保留回池次数，任务错误和日志中的敏感信息保持脱敏。运行已有的探测传输异常和 dump 失败用例。
- [x] 2.2 同步 `doc/registration-failure-outcome.md` 和 `doc/registration-password-flow-summary.md`，核对挑战 403 的错误码、错误阶段、终态和邮箱结算与增量规范一致。
