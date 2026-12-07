# Tasks

## 1. 统一新号设密门槛

- [x] 1.1 在 `core/openai/auth/openai_auth.py` 校验设密端点的直接响应，保留明确拒绝与普通 HTTP 错误的分类依据。用 `tests/test_openai_auth_registration_flow.py` 覆盖正常 200、含后续地址的 201 和 302、200 非法 JSON、200 非对象和 200 业务失败，确认只有有效的 200 成功响应可继续。
- [x] 1.2 在 `core/openai/register/registration_flow.py` 统一两类新号的失败出口，移除 `PasswordRegistrationRejectedError.result` 的 OTP 回退用途及过时调用。用 `tests/test_registration_pipeline.py` 覆盖收到含 OTP 路由的明确拒绝时任务仍失败、候选密码供后续同邮箱任务复用、OTP 和建档均未调用，池中邮箱按 `unknown` 规则标记且计数不变。同步 `doc/registration-2fa-oss-comparison.md` 和 `doc/registration-password-flow-summary.md`。

## 2. 验证设密阶段的集成行为

- [x] 2.1 在项目虚拟环境中运行设密、注册编排、失败分类和凭据持久化的定向测试，覆盖 `tests/test_openai_auth_registration_flow.py`、`tests/test_registration_pipeline.py`、`tests/test_registration_failure.py` 和 `tests/test_registration_credential_persistence.py`。验证断连与超时保留 `submission_unknown` 且不整轮重试，确认密码后先保存再发码，保存失败时停止，后续 OTP 或建档失败保留密码，以及成功设密后的新验证流程不会消费旧验证码。
