# Tasks

## 1. 正式 signin 前绑定与身份连续性

- [x] 1.1 在迁移 `setup_2fa()`、`_trigger_reauth_with_retry()` 和 `_trigger_reauth()` 的全部相关调用后，接入默认关闭的 `bind_device_from_csrf` 策略及正式 CSRF 后的 `before_signin` 准备点；仅主动队列显式启用。完成判据：现有 AT 快路径不准备设备，首次 signin 的 query 和请求头在绑定后构造，注册、查活和 Codex 不启用该策略。
- [x] 1.2 复用 `get_server_device_id()`，实现首次绑定、跨步骤重试的局部固定值、停止检查及 `TwofaDeviceContextError`；设备错误在重试分类中明确不可重试。完成判据：无额外 warmup 或 CSRF，缺少唯一有效值时无 signin，已绑定后的身份变化不重新绑定或发送下一次 signin。
- [x] 1.3 在 `tests/test_account_export_twofa.py` 补充真实 Cookie Jar 的离线边界测试，覆盖初始 ID 不同、已有 Cookie 未重新下发、缺失、空白、过期、错误域、非根路径、重复候选、绑定前 CSRF 重试、绑定后 Cookie 保持或变化，以及响应后停止。完成判据：用请求字段和后续认证是否发生验证结果，并纳入第 4 节定向回归；不只断言内部赋值或钩子被调用。
- [x] 1.4 同步根 `README.md` 和 `doc/registration/07-two-factor-auth.md` 的设备初始化及重认证顺序。完成判据：文档明确正式 CSRF 后、signin 前绑定，现有 AT 快路径不变，缺失或冲突时停止，且不把额外设备 warmup 写成主动设置的新步骤。

## 2. 设备错误诊断与任务结算

- [x] 2.1 在 `twofa_service._failure_result()` 为专用设备异常提供 `reauth` / `device_context` / `reauth_device_context` 映射，只允许 `cookie_unavailable`、`identity_changed` 两个原因，`retryable=False`。完成判据：结果、任务日志与保存的错误文本具有相同安全字段，无失败 HTTP 响应时不填状态码，不继承初查 401，不伪造 SDK 分类。
- [x] 2.2 在 `tests/test_account_totp_manual.py` 的队列失败测试中覆盖两个设备原因、敏感字段过滤、凭据保留、失效任务占用和唯一清理；保留现有 SDK 布尔诊断断言。完成判据：设备准备失败无新 AT 或 secret 写回，停止独立传播，后续绑定失败仍不撤销已写回的新 AT，测试纳入最终回归。
- [x] 2.3 同步 `doc/registration/07-two-factor-auth.md` 的失败字段说明。完成判据：设备准备错误与真实 `SentinelSDKError` 可区分，原因枚举、持久化文本边界和不自动重试含义与实现一致，不出现原始设备 ID 或 Cookie。

## 3. 协议字段与共享入口回归

- [x] 3.1 在 `tests/test_request_header_consumers.py`、`tests/test_openai_auth_registration_flow.py` 的相关场景验证绑定后的 signin 与 Sentinel 上下文，并保留 `tests/test_sentinel_runner_alignment.py` 的匹配与不匹配校验。完成判据：signin 消费当前正式 CSRF token，`ext-oai-did`、Sentinel 请求体 ID、SDK 输入及正常 Cookie 投影一致；后续 Cookie 冲突仍被原 SDK 校验拒绝，不能通过改写 Cookie、预期值或重解继续。
- [x] 3.2 迁移受新参数影响的测试夹具和断言，并保留注册回退、查活及独立设置的行为覆盖。完成判据：`test_registration_pipeline.py` 的设备绑定顺序和失败停止场景、`test_account_liveness.py` 的共享握手场景，以及 AT 初查和登记回退准入、一次完整重认证、新 AT 先交付的现有断言保持通过；不放宽测试以掩盖入口扩散。
- [x] 3.3 同步 `doc/registration-2fa-flow-summary.md` 与 `doc/registration-2fa-oss-comparison.md` 中主动 2FA 的设备来源、重认证顺序及错误边界，并搜索其他当前说明中的同一行为。完成判据：不再把主动慢路径描述为始终使用本地初始设备 ID；注册的独立设备 warmup、真实浏览器证据范围及其他入口策略仍分别描述。

## 4. 最终集成验收

- [x] 4.1 完成上述全部代码、测试和文档修改后，在项目虚拟环境运行下列定向离线回归。完成判据：本次代码及共享调用方测试全部通过，所有新增设备边界场景实际执行，无真实注册、登录或 2FA 设置请求，不运行无关全套测试。

```bash
source .venv/Scripts/activate
for test_file in \
  test_account_export_twofa.py \
  test_account_totp_manual.py \
  test_request_header_consumers.py \
  test_openai_auth_registration_flow.py \
  test_sentinel_runner_alignment.py \
  test_registration_pipeline.py \
  test_account_liveness.py; do
  .venv/Scripts/python.exe -m unittest discover -s tests -p "$test_file" || exit "$?"
done
```

- [x] 4.2 运行 `openspec validate fix-standalone-2fa-device-identity --strict`，对照增量规范确认每个场景已有可执行验收，交付实际测试结果及真实服务端未实测的边界。完成判据：严格校验通过，未新增配置、依赖、数据库字段、Cookie 持久化或全局策略改动，不通过本任务自动同步、归档或启动真实失败任务。
