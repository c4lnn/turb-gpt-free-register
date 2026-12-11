# Tasks

## 1. 共享授权后的已有账号登录

- [x] 1.1 在 `core/openai/auth/` 抽取共享登录函数，迁移注册 `existing` 与 `setup_2fa()` 授权后的状态处理。按入口保留握手、验密、OTP 策略、请求头、失败证据和停止信号。将慢路径 OTP 验证的完整响应交给共享循环。覆盖注册候选密码验证、验密被拒后发码、邮箱 OTP 和已有 TOTP，以及慢路径密码、邮箱 OTP、TOTP 和未知状态的处理。
- [x] 1.2 保留注册对 `post_signup` / `onboarding` 的三个识别点和本地无 AT 的续建条件。共享函数将建档状态交回注册入口。覆盖获准续建、完整已有账号阻断建档、慢路径遇到建档状态和新号收尾。
- [x] 1.3 共用逐跳回调及 session 读取。验证每次登录只启动一次回调、回调失败阻断 session、注册最多读取 5 次、2FA 慢路径读取一次、取得非空 AT 即停止以及停止信号向上传递。覆盖 2FA 重认证取得 AT 后绑定失败时注册回退与独立 2FA 各自的 AT 写回。
- [x] 1.4 在注册 2FA 回退的新会话绑定服务端设备 ID，再发重认证 signin。验证设备 ID 贯穿 signin 和后续探测、无法绑定时停止，以及独立 2FA 的设备初始化。

## 2. 两个登录入口应用个人工作区规则

- [x] 2.1 根据完整 `workspace` 响应选择唯一的个人候选。覆盖两条入口直接提交个人 ID、个人候选位置无关、相同 ID 去重、没有有效个人 ID、多个不同个人 ID、响应地址冲突、选区失败及未返回有效下一跳。验证业务请求的 `auth_page`、文档导航 ID、Client Hints 与凭据，覆盖 2FA 严格探测、验密后的选区状态和 OTP 响应含候选但缺 `continue_url` 的情况。
- [x] 2.2 将个人候选校验应用于两个入口的 `/workspace` HTTP 200 回调。覆盖有类型候选和只有无类型 ID、缺继续地址和明确选区状态时显式结束，以及新号和获准续建的建档兜底与查活通用回调。

## 3. 文档与集成验证

- [x] 3.1 同步 `doc/registration-2fa-oss-comparison.md` 与 `doc/registration-2fa-flow-summary.md` 的本地流程、设备初始化和回调说明，核对 `doc/registration-password-flow-summary.md` 对受影响契约的引用。按 NetLog `5529`、`5564`、`5570` 和 `5582` 核对选区字段来源及回调地址传递，区分捕获证据与本地约定，脱敏动态标识和凭据。
- [x] 3.2 运行 `test_registration_pipeline.py`、`test_registration_credential_persistence.py`、`test_registration_failure.py`、`test_account_export_twofa.py`、`test_openai_auth_registration_flow.py`、`test_account_liveness.py` 和 `test_request_header_consumers.py` 中覆盖登录、选区、凭据及回调的用例。
