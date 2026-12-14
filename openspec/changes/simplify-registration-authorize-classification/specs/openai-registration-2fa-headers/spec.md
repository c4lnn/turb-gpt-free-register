# Spec Delta

## MODIFIED Requirements

### Requirement: 注册主链新号快路径 2FA 延续六项高熵 Client Hints 并隔离共享消费者
当注册流程进入 `ENABLE_2FA` 开启后的同会话快路径（包含初查 `mfa_info`、`POST mfa/enroll`、`POST mfa/user/activate_enrollment` 及激活后复核 `mfa_info`）时，系统 SHALL 为新账号分支（`new_password`）连续传递高熵开关，使上述四步请求带齐当前会话画像的六项高熵 Client Hints（`sec-ch-ua-full-version`、`sec-ch-ua-full-version-list`、`sec-ch-ua-platform-version`、`sec-ch-ua-arch`、`sec-ch-ua-bitness`、`sec-ch-ua-model`）。当 `mfa_info` / `enroll` / `activate_enrollment` 由独立 2FA 后台队列、慢路径重认证（`setup_2fa()`）及非注册共享消费者直接调用时，系统 MUST NOT 主动附加六项高熵 Client Hints，继续沿用低熵默认策略；`existing` 分支快路径的高熵延续由 `openai-registration-existing-high-entropy` 单独规范并开启。若在开启高熵时遇到非 Chromium 画像或缺失任一高熵画像字段，请求头构造 MUST 按既有高熵校验契约显式抛出校验错误。

#### Scenario: 新账号注册快路径 2FA 四步全部带齐六项高熵 Client Hints
- **WHEN** 新账号（`new_password`）在注册主链取得 `access_token` 且 `ENABLE_2FA=True`，在 Chromium 会话画像下依次执行初查 `mfa_info`、`enroll`、`activate_enrollment` 与激活后复核 `mfa_info`
- **THEN** 上述四次请求的请求头均包含当前会话画像的六项高熵 Client Hints，与注册主链前序业务请求及 `/api/auth/session` 保持同一浏览器画像

#### Scenario: 独立 2FA 队列及慢路径回退不附带高熵 Client Hints
- **WHEN** 由独立 2FA 后台任务或慢路径重认证（`setup_2fa()`）调用 `mfa_info`、`enroll`、`activate_enrollment`
- **THEN** 上述请求均不附带任何六项高熵 Client Hints 字段，继续维持默认低熵请求头行为

#### Scenario: 快路径开启高熵但会话画像不支持或字段缺失时显式失败
- **WHEN** 某会话为非 Chromium 画像（`send_client_hints=False`）或缺少任一高熵 Client Hints 字段，且以启用高熵方式构造 `mfa_info`、`enroll` 或 `activate_enrollment` 请求头
- **THEN** 系统显式抛出 `ValueError` 拒绝静默降级或伪造缺失字段
