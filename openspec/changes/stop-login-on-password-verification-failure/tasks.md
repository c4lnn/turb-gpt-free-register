# Tasks

## 1. 统一验密失败出口

- [x] 1.1 修改 `core/openai/auth/openai_auth.py`，仅接受 HTTP 200；非 200 保留响应及账号不可用识别，不自动跟随重定向。删除 `PasswordRejectedError`、专用错误码集合、识别函数及其全部导入。在 `test_openai_auth_registration_flow.py` 更新旧断言并覆盖 201/204、301/302/303/307/308、400/401/403/409/422/429、500/502/503/599、挑战头、账号不可用和 200 非法 JSON；验证非 200 无法交付后续认证状态，失败对象保留分类所需信息。
- [x] 1.2 修改 `core/openai/auth/existing_login.py`，移除注册入口对验密失败的 OTP 回退，只在成功返回后确认密码。同步更新 `test_registration_pipeline.py` 和 `test_registration_credential_persistence.py`：覆盖完整账号与已设密半成品、正式密码与候选密码，以及失败响应含继续地址、入口待发码标记和二者并存；验证任务失败、不再发码 / 验码 / 建档 / 选区 / 回调、不整轮重试、不改密码与邮箱状态、不提升候选密码，也不以旧登录态替代成功。
- [x] 1.3 清理 `core/openai/register/registration_failure.py` 和 `test_registration_failure.py` 中专用密码拒绝异常的过时说明及断言，保留账号不可用、挑战 HTTP 响应和普通 HTTP 响应的分类覆盖；同步根 `README.md`、`doc/registration-password-flow-summary.md` 和 `doc/registration-failure-outcome.md`，明确验密失败停止认证、传输重试与整轮重试的区别。验证对应分类分别为 `account` / `network` / `unknown`，文档不再把一般验密失败称为密码错误或描述失败后 OTP 回退。

## 2. 保留合法路径与消费者边界

- [x] 2.1 将 `test_registration_pipeline.py`、`test_request_header_consumers.py` 中依赖验密拒绝后发码的成功路径改为无可用密码或入口不支持密码的直接 OTP 路由；保留成功验密后的 OTP / TOTP / post_signup 续建 / 个人选区覆盖。验证 passwordless trace 排除、六项高熵 Client Hints、workspace 低熵例外、关联 ID 和 `auth_page` 状态传递仍有有效断言，不为保留旧用例恢复失败回退。
- [x] 2.2 更新 `test_account_export_twofa.py` 和 `test_account_liveness.py` 的直接消费者覆盖：验密失败后不继续认证或新 MFA 绑定，2FA 仍保留原有 AT / 凭据及部分成功结算，查活沿用原有失败结果。同步 `doc/registration-2fa-flow-summary.md` 和 `doc/registration-2fa-oss-comparison.md` 的本地行为描述；验证这些用例及对应文档与共享验密契约一致，不把本地变更写成 OSS 或 NetLog 的行为。
- [x] 2.3 在现有验密或注册用例中补齐传输边界组合：允许重试的异常后收到 200、异常后收到非 200、重试预算耗尽，以及非重试集合的连接中断；复用现有隔离夹具并屏蔽真实退避，不改 `WreqSession` 的重试实现和配置。验证成功可以继续，收到 HTTP 失败后不消耗剩余预算重放，耗尽或非重试错误结束认证，且均不扩大 `existing` 的整轮资格。

## 3. 定向集成验证

所有代码、断言和流程文档修改完成后，先激活项目本地 `.venv`，再运行本组验证；不访问真实账号、不运行全量测试或在修改期间反复执行检查。

- [x] 3.1 执行 `PYTHONPATH=tests python -m unittest -q test_openai_auth_registration_flow test_registration_pipeline test_registration_credential_persistence test_registration_failure`；验证共享验密、注册推进、凭据 / 邮箱结算和结构化分类全部通过，并包含第 1、2 组列出的状态码及错误路径。
- [x] 3.2 执行 `PYTHONPATH=tests python -m unittest -q test_account_export_twofa test_account_liveness test_request_header_consumers`；验证查活、2FA 及请求头消费者回归通过，合法 OTP 和已取得登录态后的部分成功行为未被取消。
- [x] 3.3 执行 `PYTHONPATH=tests python -m unittest -q test_wreq_session.TransientFailureClassifierTests test_wreq_session.WreqTransientRetryTests`，再执行 `openspec validate stop-login-on-password-verification-failure --strict`；验证现有传输重试定向用例和本变更严格校验通过，最后用 `openspec status --change stop-login-on-password-verification-failure` 确认全部 artifacts 就绪。
