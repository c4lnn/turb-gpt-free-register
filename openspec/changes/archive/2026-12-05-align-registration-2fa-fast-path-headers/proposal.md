# Proposal

## Why

根据 [`doc/registration-2fa-flow-summary.md`](../../../doc/registration-2fa-flow-summary.md) 对 `captures/har/11.1-密码注册-快路径设置2fa.har` 与 `captures/saz/2fa.saz` 的双抓包交叉核对，当前注册后同会话 2FA 快路径及共享 `mfa*` 接口仍有三项已明确决定对齐、但代码尚未落地的请求头偏差：`GET /backend-api/accounts/mfa_info` 误带 `content-type: application/json`、`POST /backend-api/accounts/mfa/enroll` 与 `POST /backend-api/accounts/mfa/user/activate_enrollment` 缺少 `Origin: https://chatgpt.com`，以及注册主链快路径 2FA 在取得 `access_token` 后未延续六项高熵 Client Hints。本次变更先将这三项已定目标精确落地到源码与单元测试，保持其他共享消费者与观察项边界不变。

## What Changes

- **去掉 `GET /backend-api/accounts/mfa_info` 的 `Content-Type`**：`get_mfa_enabled()` 发出的 `GET` 请求不再携带 `content-type: application/json`（同时保持 `BrowserSession.get_chatgpt_headers()` 默认返回契约不被破坏）。
- **为 `POST mfa/enroll` 与 `POST mfa/user/activate_enrollment` 补齐 `Origin`**：`_enroll_totp()` 与 `_activate_totp()` 显式携带 `origin: https://chatgpt.com`；`GET mfa_info` 保持不携带 `Origin`。
- **仅在注册主链快路径 2FA 显式延续高熵 Client Hints**：为 `get_chatgpt_headers()`（可选 `include_high_entropy=False`）、`get_mfa_enabled()`、`_enroll_totp()`、`_activate_totp()`、`_verify_mfa_after_activation()`、`_setup_registration_totp()` 及 `setup_2fa_inline()` 增加默认关闭的 `include_high_entropy` 透传开关；`run_registration()` 按与 `_finalize_registration_session()` 一致的分支口径传入 `include_high_entropy=(kind != "existing")`，使新号（`new_password` / `new_passwordless`）在初始 `mfa_info`、TOTP 申请、TOTP 激活及激活后 `mfa_info` 复核全程延续六项高熵 Client Hints，而 `existing` 分支保持原标准画像。
- **隔离共享消费者与观察态/非对齐项边界**：
  - 独立 2FA 后台队列（`twofa_service.py` → `setup_2fa()`）、慢路径重认证、`chatgpt_bootstrap.py`、`chatgpt_plan.py` 以及直接调用 `get_chatgpt_headers()` 的场景保持 `include_high_entropy=False` 及既有默认行为。
  - 不修改 `doc/registration-2fa-flow-summary.md` 中列为「观察态」或「有意保留不同」的项目（不调整 `oai-did` / 冗余前端诊断头 / `chatgpt-account-id` / 请求体 `"source": "settings"`，不补 `Codex Browser` 宿主壳头或 `mfa/factor_decision`，也不在本变更内改造慢路径重认证流程或注册回退的 `server_device_id` 限制）。
- **同步文档状态与索引**：代码与单测完成后同步更新 `doc/registration-2fa-flow-summary.md` 的状态描述与行号引用。

## Capabilities

### New Capabilities

- `openai-registration-2fa-headers`: 规范 `GET /backend-api/accounts/mfa_info` 无 `Content-Type`、`POST mfa/enroll` 与 `POST mfa/user/activate_enrollment` 带 `Origin: https://chatgpt.com`，以及六项高熵 Client Hints 仅在注册主链新号快路径 2FA 延续、共享消费者维持默认低熵隔离的请求头契约。

### Modified Capabilities
<!-- 无现有 spec 需要修改 -->

## Impact

- `core/openai/transport/session.py`：`BrowserSession.get_chatgpt_headers()` 增加向后兼容的可选参数支持按场景附加高熵 Client Hints / `origin` / 省略 `content-type`（或等价内部选项，保持无参默认返回值完全不变）。
- `core/openai/auth/openai_auth.py`：`get_mfa_enabled()` 移除 `GET mfa_info` 的 `content-type`，并支持可选 `include_high_entropy: bool = False`。
- `core/openai/account/account_export.py`：`_enroll_totp()`、`_activate_totp()`、`_verify_mfa_after_activation()` 与 `setup_2fa_inline()` 支持可选 `include_high_entropy: bool = False`，其中两个 POST 显式附加 `origin: https://chatgpt.com`；`setup_2fa()` 对上述 helpers 维持 `include_high_entropy=False`。
- `core/openai/register/registration_flow.py`：`run_registration()` 与 `_setup_registration_totp()` 将 `include_high_entropy=(kind != "existing")` 传递给 `get_mfa_enabled()` 和 `setup_2fa_inline()`；慢路径回退仍保持原有边界不变。
- `doc/registration-2fa-flow-summary.md`：更新状态与源码行号索引（不引入新的需求或修改抓包事实）。
- `tests/`：更新并补充 `tests/test_session_navigation_headers.py`、`tests/test_request_header_consumers.py`、`tests/test_openai_auth_registration_flow.py`、`tests/test_account_export_twofa.py`、`tests/test_registration_pipeline.py` 的请求头断言与桩签名兼容验证。
