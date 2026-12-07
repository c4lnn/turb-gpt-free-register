## 1. 传输会话与共享 MFA 接口请求头对齐

- [x] 1.1 在 `core/openai/transport/session.py` 扩展 `BrowserSession.get_chatgpt_headers()`，增加默认保持原行为的可选参数 `include_high_entropy: bool = False`、`content_type: str | None = "application/json"` 与 `origin: str | None = None`，并在内部复用 `_attach_high_entropy_client_hints()` 与 `_attach_fetch_headers()`；在 `tests/test_session_navigation_headers.py` 补充默认无参契约不变及显式开启 `include_high_entropy` / `origin` / `content_type=None`（含非 Chromium 或缺字段抛 `ValueError`）的单元测试并通过验证。
- [x] 1.2 在 `core/openai/auth/openai_auth.py` 更新 `get_mfa_enabled()`：增加 `include_high_entropy: bool = False` 参数，构造 `GET /backend-api/accounts/mfa_info` 请求头时传 `content_type=None` 并防御性移除大小写 `Content-Type`；同步更新 `tests/test_openai_auth_registration_flow.py` 中 `_ProtocolSession.get_chatgpt_headers` 桩签名，并补充验证 `GET mfa_info` 不带 `Content-Type`/`Origin` 及高熵开关透传行为。
- [x] 1.3 在 `core/openai/account/account_export.py` 更新 `_enroll_totp()`、`_activate_totp()`、`_verify_mfa_after_activation()` 与 `setup_2fa_inline()`：增加 `include_high_entropy: bool = False` 参数；`_enroll_totp()` 与 `_activate_totp()` 显式附加 `origin="https://chatgpt.com"`（并保留 `setdefault("origin", "https://chatgpt.com")` 兜底）；`setup_2fa()` 保持默认调用不变，`setup_2fa_inline()` 仅在 `include_high_entropy=True` 时向下透传该参数；在 `tests/test_request_header_consumers.py` 与 `tests/test_account_export_twofa.py` 中验证 `Origin` 补齐、独立调用无高熵及 `setup_2fa_inline(..., include_high_entropy=True)` 四步全链路均正确传参。

## 2. 注册主链快路径透传与隔离验证

- [x] 2.1 在 `core/openai/register/registration_flow.py` 更新 `_setup_registration_totp()` 与 `run_registration()`：按 `fast_2fa_high_entropy = (kind != "existing")` 将 `include_high_entropy=fast_2fa_high_entropy` 传给 `get_mfa_enabled()` 与 `_setup_registration_totp()` → `setup_2fa_inline()`（不传给慢路径 `setup_2fa()`）。
- [x] 2.2 更新 `tests/test_registration_pipeline.py` 中受影响桩函数签名，并新增或扩展测试验证：新号分支（`new_password` / `new_passwordless`）在 `ENABLE_2FA=True` 时初查 `mfa_info` 与快路径 `setup_2fa_inline` 均收到 `include_high_entropy=True`，`existing` 分支收到 `include_high_entropy=False`，且不补发 `mfa/factor_decision` 或改变观察态字段。

## 3. 文档同步与全量回归验证

- [x] 3.1 更新 `doc/registration-2fa-flow-summary.md` 的状态说明与源码行号索引，反映快路径及共享 `mfa*` 三项已对齐落地状态及测试验证范围（不改动既有抓包事实与观察态决策边界）。
- [x] 3.2 运行 `.venv/Scripts/python.exe -m pytest -q tests/test_session_navigation_headers.py tests/test_request_header_consumers.py tests/test_openai_auth_registration_flow.py tests/test_account_export_twofa.py tests/test_registration_pipeline.py` 及 `openspec validate align-registration-2fa-fast-path-headers`，确认全部用例与规范校验通过无报错。
