# Tasks

各组同时落实实现、对应测试和文档；全部修改完成后统一执行第 4 组验证。本清单不包含真实站点注册或重认证操作。

## 1. 选区端点低熵例外

- [x] 1.1 在根 `AGENTS.md` 的业务高熵规则中明确选区端点例外；将 `select_workspace_continue_url()` 固定为低熵构造，删除其 `include_high_entropy` 参数并迁移共享登录、回调、建档兜底及全部相关调用。验收：三个选区路径传给 POST 的头均无六项高熵，其他认证上下文和候选选择行为不变，不保留被忽略的参数或修改全局画像。
- [x] 1.2 更新 `test_openai_auth_registration_flow.py`、`test_registration_pipeline.py`、`test_request_header_consumers.py` 及受影响回调调用方的旧断言。覆盖明确个人选区、回调选区、建档兜底、相同会话后续注册回调/session 仍带高熵、慢路径仍不带高熵，以及选区不依赖缺失的高熵值。验收：断言实际请求的低熵字段、六项高熵缺失和认证上下文保留；后续要求高熵的请求仍执行完整性校验。
- [x] 1.3 同步 `doc/registration-2fa-flow-summary.md`、`doc/registration-password-flow-summary.md` 和 `doc/registration-2fa-oss-comparison.md` 中选区及注册高熵连续性的描述。验收：现行说明明确选区端点例外，保留 `5570` 的捕获来源，并将其他选区路径的规则标为本地约定，不声称均有捕获或线上接受证明。

## 2. passwordless 发码的 trace 排除

- [x] 2.1 在 `session.py` 的 Auth 头构造及 `openai_auth.py` 的两层头适配中接入默认开启的 `include_trace`，仅 `send_passwordless_otp()` 显式关闭。验收：该端点不生成或发送 Datadog / W3C trace、不改写会话 trace 字段，仍生成 invocation ID 并读取当前文档 ID；默认请求行为不变，相关精简桩支持新契约。
- [x] 2.2 更新 `test_session_navigation_headers.py` 与 `test_openai_auth_registration_flow.py`，补齐发码入口和验密拒绝回退的头断言。覆盖全部 `x-datadog-*`、`traceparent`、`tracestate` 缺失，关联 ID 保留、`auth_page` 空值及响应更新、同文档多次 invocation 不同、前后常规 Auth 请求仍有 trace，保持无 `Content-Type` 和原有凭据。验收：上述请求级断言通过，避免仅检查开关或源码文字。
- [x] 2.3 更新密码注册和 OSS 对照文档的 Auth 头模板与 passwordless 发码说明。验收：`7761`、`9252` 对应的 trace 差异描述替换为实施后的当前行为，invocation / document ID 不被误列为已移除字段，其他端点的诊断头规则未变化。

## 3. 新号回调的 Sec-Fetch-User 发送策略

- [x] 3.1 在注册收尾、共享 session 收尾和逐跳回调间传递默认关闭的 `preserve_fetch_user_on_redirects`，仅两类新号显式开启首跳发送与沿 HTTP 重定向保留。验收：新号 callback 到首页发送 `?1`，无需点击检测；workspace HTTP 200 后经选区取得的新导航链不继承该字段，`existing`（含获准续建）、查活和 2FA 慢路径保持默认策略。
- [x] 3.2 更新 `test_request_header_consumers.py`、`test_account_export_twofa.py`、`test_registration_pipeline.py` 和 `test_account_liveness.py` 中受影响的回调断言。覆盖两类新号、直接 callback、Auth 中转、相对/跨站目标、301/302/303/307/308 各状态、workspace 中断、首跳关闭、已有账号续建及慢路径；同时保留停止、错误阻断 session、30 次重定向上限和单次回调启动的回归。验收：逐跳核对 `Sec-Fetch-User`、`Sec-Fetch-Site`、Priority 和入口高熵头，session fetch 不携带 `Sec-Fetch-User` 或 `Content-Type`，其他导航入口不受影响。
- [x] 3.3 同步三份注册/2FA 流程文档中的回调图、请求头表和说明。验收：新号发送规则不要求真实点击，并明确 `19353` 的 callback / 首页证据与本地整链策略的区别；其他入口仍按原规则，workspace POST 返回地址与 HTTP 重定向不混同。

## 4. 集成验证

- [x] 4.1 最后一次代码和测试修改后，运行 `PYTHONPATH=tests ./.venv/Scripts/python.exe -m unittest -q test_session_navigation_headers test_request_header_consumers test_openai_auth_registration_flow test_registration_pipeline test_account_export_twofa test_account_liveness`，再运行 `openspec validate align-registration-header-exceptions --strict`。检查根 `README.md`、`doc/` 和项目级约束中三项规则的现行引用。验收：上述测试与规范校验全部通过，旧断言及相反的现行文档已同步，报告仅包含实际完成的本地验证，不将未执行的线上实测记为通过。

## Workflow follow-up

- 后续获准同步或归档时，先同步 `share-existing-account-login-flow`，再同步本变更；保留其个人选区和共享登录场景，不让旧高熵选区规则覆盖本次例外。
