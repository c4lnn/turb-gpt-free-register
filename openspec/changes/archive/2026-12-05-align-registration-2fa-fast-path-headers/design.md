# Design

## Context

`doc/registration-2fa-flow-summary.md` 已根据 `captures/har/11.1-密码注册-快路径设置2fa.har` 与 `captures/saz/2fa.saz` 确定了快路径与共享 `mfa*` 接口的改动目标（动机与范围见 [proposal.md](proposal.md)，行为契约见 [openai-registration-2fa-headers spec](specs/openai-registration-2fa-headers/spec.md)）。

当前实现现状与约束：
- `BrowserSession.get_chatgpt_headers(self, referer="https://chatgpt.com/login")`（`core/openai/transport/session.py:805-810`）固定调用 `_attach_fetch_headers(..., content_type="application/json")`（`origin=None`），且未调用 `_attach_high_entropy_client_hints()`。
- 该方法同时被 `chatgpt_bootstrap.py`、`chatgpt_plan.py`、`openai_auth.get_mfa_enabled()` 与 `account_export._enroll_totp()` / `_activate_totp()` 复用；其中 `chatgpt_plan.py:169` 通过局部 `pop("content-type", None)` 移除 GET 的媒体类型头。
- `tests/test_openai_auth_registration_flow.py:87`（`_ProtocolSession.get_chatgpt_headers(self, referer="")`）、`tests/test_account_export_twofa.py:392,398,406,475`（针对 `setup_2fa()` / `setup_2fa_inline()` 默认路径的 4 参/不定长 `*args` 断言）和 `tests/test_registration_pipeline.py:1006,1107,1151,1167` 对现有函数签名存在直接耦合。

## Goals / Non-Goals

**Goals:**
- 通过向后兼容的可选参数统一在 `BrowserSession.get_chatgpt_headers()` 中支持高熵开关、可选 `content_type` 和可选 `origin`，保持字段插入顺序与既有 `get_nextauth_headers` / `get_auth_headers` 模式一致。
- 将 `GET mfa_info` 去 `Content-Type` 与 `POST enroll`/`activate` 补 `Origin: https://chatgpt.com` 精确收口在 `get_mfa_enabled()`、`_enroll_totp()`、`_activate_totp()`，使注册快路径与独立/慢路径共享同一组 `mfa*` 语义修正。
- 仅在 `registration_flow.py` 的快路径调用链（`get_mfa_enabled` → `_setup_registration_totp` → `setup_2fa_inline` → `_enroll_totp` / `_activate_totp` / `_verify_mfa_after_activation`）为注册流程透传高熵开关（本变更优先覆盖新号路径并随初始分支隔离，后续由 `align-registration-existing-high-entropy` 将 `existing` 分支与 `fast_2fa_high_entropy` 统一拉齐为 `True`），始终隔离独立 2FA 后台队列、慢路径回退与其他共享消费者。

**Non-Goals:**
- 不修改 `get_chatgpt_headers()` 无参调用的默认返回字典（不破坏 `chatgpt_bootstrap.py`、`chatgpt_plan.py` 与 `test_session_navigation_headers.py` 默认契约）。
- 不改造 `_setup_registration_totp()` 慢路径回退时 `BrowserSession(..., server_device_id=True)` 导致的空 `device_id` 限制，也不重做 `setup_2fa()` 重认证链路。
- 不修改观察态项（`oai-did`、`oai-client-*`、`oai-session-id`、`x-datadog-*`、`x-openai-target-*`、`chatgpt-account-id`、`"source": "settings"`）及不对齐项（`Codex Browser` 壳头、`mfa/factor_decision`）。

## Decisions

### 1. 扩展 `BrowserSession.get_chatgpt_headers()` 的参数而非在调用方外部手工拼装
- **方案**：在 `core/openai/transport/session.py:805` 将签名扩展为：
  ```python
  def get_chatgpt_headers(
      self,
      referer: str = "https://chatgpt.com/login",
      *,
      include_high_entropy: bool = False,
      content_type: str | None = "application/json",
      origin: str | None = None,
  ) -> dict:
  ```
  内部按 `_get_browser_profile_headers()` → `_attach_high_entropy_client_hints(headers, include_high_entropy)` → `_attach_fetch_headers(..., content_type=content_type, referer=referer, origin=origin)` → `_attach_frontend_api_headers(headers)` 顺序构建。
- **理由**：与 `get_nextauth_headers` / `get_nextauth_csrf_headers` / `get_auth_headers` 的高熵参数风格完全一致；`origin` 和省略 `content-type` 走 `_attach_fetch_headers()` 可保持既定头顺序，且无需在业务模块直接调用私有方法 `_attach_high_entropy_client_hints()`。
- **备选方案及放弃原因**：在 `get_mfa_enabled()` 和 `_enroll_totp()`/`_activate_totp()` 中调用旧 `get_chatgpt_headers()` 后手工 `pop` / 赋 `origin` / 调私有方法。该方案虽然不改 `session.py` 签名，但会耦合私有方法并打乱 `origin` 在构造字典中的既有位置。
- **防御性兜底**：为兼容测试替身自定义的简化 `get_chatgpt_headers()` 返回值，`get_mfa_enabled()` 仍保留 `headers.pop("content-type", None)` 与 `headers.pop("Content-Type", None)`，`_enroll_totp()` 与 `_activate_totp()` 仍使用 `headers.setdefault("origin", "https://chatgpt.com")` 兜底。

### 2. 透传链路的默认调用兼容性（避免破坏现有 `setup_2fa` / 独立路径测试契约）
- **调用链签名**：
  - `get_mfa_enabled(session, access_token, *, include_high_entropy: bool = False) -> bool`
  - `_enroll_totp(session, access_token, *, include_high_entropy: bool = False) -> tuple[str, str]`
  - `_activate_totp(session, access_token, secret, session_id, *, include_high_entropy: bool = False) -> bool`
  - `_verify_mfa_after_activation(session, access_token, *, include_high_entropy: bool = False) -> None`
  - `setup_2fa_inline(session, access_token, *, on_pending_secret=None, include_high_entropy: bool = False) -> str`
  - `_setup_registration_totp(session, email, access_token, registration_password, on_access_token=None, *, include_high_entropy: bool = False) -> str`
- **向下转发规则**：
  - `setup_2fa()` 保持无关键字调用 `_enroll_totp(session, token)`、`_activate_totp(session, token, secret, session_id)`、`_verify_mfa_after_activation(session, token)` 与 `get_mfa_enabled(session, token)`（利用默认 `False`），保证 `tests/test_account_export_twofa.py` 中诸如 `activate.assert_called_once_with(session, "token", "secret", "session")` 与 `lambda *args: ...` 桩契约继续成立。
  - `setup_2fa_inline()` 在 `include_high_entropy=False` 时同样按位置参数调用内部 helpers（不额外传 `include_high_entropy=False`），仅当 `include_high_entropy=True` 时显式向 `_enroll_totp`、`_activate_totp` 和 `_verify_mfa_after_activation` 传入 `include_high_entropy=True`。
  - `get_mfa_enabled()`、`_enroll_totp()`、`_activate_totp()` 调用 `session.get_chatgpt_headers(...)` 时传 `content_type=None`（仅 `get_mfa_enabled`）、`origin="https://chatgpt.com"`（仅两 POST）以及 `include_high_entropy=include_high_entropy`；同步将 `tests/test_openai_auth_registration_flow.py:87` 的 `_ProtocolSession.get_chatgpt_headers` 签名与同文件其他 stub 方法对齐，支持这些关键字参数。

### 3. 注册主链 `existing` 分支与快路径参数选择
- **决定（初始阶段及后续演进）**：本变更初始实现时因当时尚未获取 Chrome 158 完整 `existing` 线级抓包，曾按 `fast_2fa_high_entropy = (kind != "existing")` 与同文件 `:578`/`:614` 保持一致；随后 `align-registration-existing-high-entropy` 基于 `captures/login-password-2fa.json` 已将 `existing` 分支全段业务请求与 `fast_2fa_high_entropy = True` 统一拉齐为延续 6 项高熵 Client Hints，而 `setup_2fa()` 慢路径回退、独立 2FA 队列及其他共享消费者始终维持 `False`。

## Risks / Trade-offs

- **[Risk] 真实站点 wire 未直接实测** → 本次仅对齐源码请求头构造与本地单元测试，不向 `chatgpt.com` 发真实请求；已在 `proposal.md` 与 `doc/registration-2fa-flow-summary.md` 边界中明确标注，若实测发现观察态字段问题再按重查条件单独处理。
- **[Risk] 简化 Mock 桩遗漏新关键字参数导致单测报错** → 实施前已排查 `tests/` 全部引用点（`tests/test_openai_auth_registration_flow.py:87` 与 `tests/test_registration_pipeline.py:1006,1107,1151,1167`），将在 `tasks.md` 中列入同步更新与定向回归验证。
- **[Risk] 注册快路径失败后回退慢路径仍受限于空 `device_id`** → 本变更保持该已知限制不变，避免将慢路径重认证改造混入快路径头对齐；如需修复可另立单独变更。
