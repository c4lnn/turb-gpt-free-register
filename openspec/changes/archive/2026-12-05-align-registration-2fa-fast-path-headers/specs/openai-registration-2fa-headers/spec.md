# openai-registration-2fa-headers Specification

## Purpose

规范注册后 2FA（TOTP）同会话快路径及共享 `mfa*` 接口的请求头契约：对齐 `GET /backend-api/accounts/mfa_info` 媒体类型、`POST /backend-api/accounts/mfa/enroll` 与 `POST /backend-api/accounts/mfa/user/activate_enrollment` 同源 `Origin`，以及注册主链快路径 2FA 对六项高熵 Client Hints 的延续支持与共享/慢路径消费者隔离边界（其中 `existing` 分支整段及快路径高熵连续策略已由后续 `align-registration-existing-high-entropy` / `openai-registration-existing-high-entropy` 统一开启）。

## ADDED Requirements

### Requirement: GET mfa_info 不携带 Content-Type 且不新增 Origin
系统向 `GET https://chatgpt.com/backend-api/accounts/mfa_info` 发起请求时（包括注册快路径初查、激活后复核以及独立 2FA 流程查询），请求头 MUST NOT 携带 `Content-Type`（无论大小写形式），且 MUST NOT 新增 `Origin` 请求头，同时继续携带 `Authorization` Bearer token、设备上下文与既有前端请求头。共享 ChatGPT 前端请求头构造器在无额外参数调用时 MUST 保持其既有的默认 `Content-Type` 与无 `Origin` 返回契约，不影响非 2FA 调用方。

#### Scenario: 注册快路径初查与激活后复核 mfa_info 不带 Content-Type 与 Origin
- **WHEN** 注册主链在取得 `access_token` 后发起初始 `GET /backend-api/accounts/mfa_info` 查询，或在激活 TOTP 后发起复核 `GET /backend-api/accounts/mfa_info`
- **THEN** 发出的请求头包含 `Authorization: Bearer <token>` 与既有的设备/语言上下文头，且不包含 `Content-Type` 或 `Origin` 字段

#### Scenario: 独立或慢路径 2FA 流程查询 mfa_info 不带 Content-Type 与 Origin
- **WHEN** 独立 2FA 后台队列或重认证慢路径调用 `mfa_info` 状态查询
- **THEN** 请求头同样不包含 `Content-Type` 或 `Origin` 字段

#### Scenario: 共享前端请求头构造器默认调用契约保持不变
- **WHEN** Bootstrap 或其他非 2FA 调用方以默认参数调用共享 ChatGPT 前端请求头构造器
- **THEN** 返回的默认请求头仍包含既有的 `content-type: application/json`，且不包含 `origin` 与六项高熵 Client Hints

### Requirement: POST mfa/enroll 与 activate_enrollment 显式携带 Origin
系统向 `https://chatgpt.com/backend-api/accounts/mfa/enroll` 与 `https://chatgpt.com/backend-api/accounts/mfa/user/activate_enrollment` 发起 `POST` 请求时（无论来自注册同会话快路径还是独立/慢路径 2FA 流程），请求头 MUST 显式携带 `Origin: https://chatgpt.com` 与 `Content-Type: application/json`，并保持 `Authorization` Bearer token 与原有 JSON 请求体字段不变。

#### Scenario: 注册快路径发起 enroll 与 activate_enrollment 携带同源 Origin
- **WHEN** 注册快路径依次调用 `POST /backend-api/accounts/mfa/enroll` 与 `POST /backend-api/accounts/mfa/user/activate_enrollment`
- **THEN** 两次 `POST` 请求的请求头均包含 `origin: https://chatgpt.com` 与 `content-type: application/json`
- **AND** 请求体仍分别保持 `{"factor_type":"totp"}` 与 `{"code":...,"factor_type":"totp","session_id":...}`

#### Scenario: 独立或慢路径 2FA 流程发起 enroll 与 activate_enrollment 携带同源 Origin
- **WHEN** 独立 2FA 流程或重认证慢路径调用 `POST /backend-api/accounts/mfa/enroll` 与 `POST /backend-api/accounts/mfa/user/activate_enrollment`
- **THEN** 两次 `POST` 请求的请求头均包含 `origin: https://chatgpt.com`

### Requirement: 注册主链新号快路径 2FA 延续六项高熵 Client Hints 并隔离共享消费者
当注册流程进入 `ENABLE_2FA` 开启后的同会话快路径（包含初查 `mfa_info`、`POST mfa/enroll`、`POST mfa/user/activate_enrollment` 及激活后复核 `mfa_info`）时，系统 SHALL 为新账号分支（`new_password` 与 `new_passwordless`）连续传递高熵开关，使上述四步请求带齐当前会话画像的六项高熵 Client Hints（`sec-ch-ua-full-version`、`sec-ch-ua-full-version-list`、`sec-ch-ua-platform-version`、`sec-ch-ua-arch`、`sec-ch-ua-bitness`、`sec-ch-ua-model`）。当 `mfa_info` / `enroll` / `activate_enrollment` 由独立 2FA 后台队列、慢路径重认证（`setup_2fa()`）及非注册共享消费者直接调用时，系统 MUST NOT 主动附加六项高熵 Client Hints，继续沿用低熵默认策略；`existing` 分支快路径的高熵延续由 `openai-registration-existing-high-entropy` 单独规范并开启。若在开启高熵时遇到非 Chromium 画像或缺失任一高熵画像字段，请求头构造 MUST 按既有高熵校验契约显式抛出校验错误。

#### Scenario: 新账号注册快路径 2FA 四步全部带齐六项高熵 Client Hints
- **WHEN** 新账号（`new_password` 或 `new_passwordless`）在注册主链取得 `access_token` 且 `ENABLE_2FA=True`，在 Chromium 会话画像下依次执行初查 `mfa_info`、`enroll`、`activate_enrollment` 与激活后复核 `mfa_info`
- **THEN** 上述四次请求的请求头均包含当前会话画像的六项高熵 Client Hints，与注册主链前序业务请求及 `/api/auth/session` 保持同一浏览器画像

#### Scenario: 独立 2FA 队列及慢路径回退不附带高熵 Client Hints
- **WHEN** 由独立 2FA 后台任务或慢路径重认证（`setup_2fa()`）调用 `mfa_info`、`enroll`、`activate_enrollment`
- **THEN** 上述请求均不附带任何六项高熵 Client Hints 字段，继续维持默认低熵请求头行为

#### Scenario: 快路径开启高熵但会话画像不支持或字段缺失时显式失败
- **WHEN** 某会话为非 Chromium 画像（`send_client_hints=False`）或缺少任一高熵 Client Hints 字段，且以启用高熵方式构造 `mfa_info`、`enroll` 或 `activate_enrollment` 请求头
- **THEN** 系统显式抛出 `ValueError` 拒绝静默降级或伪造缺失字段

### Requirement: 保持观察态字段与非对齐请求边界不变
本次请求头对齐 MUST NOT 引入 `Codex Browser` 宿主壳头（`originator`、`x-openai-codex-*` 等），MUST NOT 补发 `POST /backend-api/accounts/mfa/factor_decision` 或安全页伴随接口，且 MUST NOT 改动处于观察态的字段（`oai-did` 请求头、既有前端诊断头、`chatgpt-account-id` 请求头及请求体 `"source": "settings"`）。

#### Scenario: 快路径 2FA 不引入宿主壳头、观察态字段或额外端点
- **WHEN** 注册主链执行完整同会话 2FA 快路径（未启用分支）
- **THEN** 仅发出 `mfa_info`（初查）、`mfa/enroll`、`mfa/user/activate_enrollment` 与 `mfa_info`（复核）四次后端请求，不发 `mfa/factor_decision`，且不附带 `originator`、`chatgpt-account-id`、`oai-did` 请求头或 `"source": "settings"`
