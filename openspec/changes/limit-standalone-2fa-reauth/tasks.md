# Tasks

## 1. 独立任务的首次 MFA 状态查询

- [x] 1.1 在 `core/openai/account/account_export.py` 分离现有 AT 的首次查询、已启用密钥恢复与未启用绑定。在 `tests/test_account_export_twofa.py` 验证布尔真只恢复、缺少密钥或恢复异常时停止，布尔假直接绑定成功；上述分支均不预热或重认证。
- [x] 1.2 限制查询失败回退：仅真实 HTTP 401 进入重认证并跳过旧 AT 预热。在同一测试模块覆盖 401、403、429、5xx、无效 JSON、字段缺失或类型错误、异常文案含 401 和传输失败，断言其他失败无业务重试、预热、认证或绑定；另验证停止原样传播。
- [x] 1.3 更新 `doc/registration/07-two-factor-auth.md` 的主动设置查询分支，对照上述测试确认初查、重认证后复查和激活后诊断三种用途没有混用，注册预检与查活规则未变化。

## 2. 登记与激活的回退边界

- [x] 2.1 在 `core/openai/account/totp_enrollment.py` 保留登记、交付、激活各自的失败阶段及原异常关联，由独立入口判断登记拒绝。用离线测试验证“明确拒绝、要求近期认证、确认所有尝试未写入”缺一不可；列明证据来源，不能仅凭状态码、文案、密钥缺失或最后一次传输响应放行，缺少可信契约时按未知停止。
- [x] 2.2 仅允许满足全部证据的首次登记拒绝与首次查询 401 汇入同一条重认证路径。验证两个分支均不拿旧 AT 预热，完整认证最多一次；重认证失败、复查再遇 401、再次被要求近期认证、已登记后交付失败均不重复绑定或循环认证。
- [x] 2.3 替换 `tests/test_account_export_twofa.py` 中要求独立激活失败后重认证的旧断言。覆盖激活 204、重定向、401、5xx、超时和断连，确认失败不返回候选密钥、不补查改判、不在业务层重放；保留 HTTP 200 后普通复核失败仅诊断及停止上抛的用例。
- [x] 2.4 在 `tests/test_registration_pipeline.py` 对照注册同会话的非 200 激活回退、pending 保留与部分成功，验证共享动作未改变注册行为。同步 `doc/registration-2fa-flow-summary.md` 和 `doc/registration/07-two-factor-auth.md`，并检查根 `README.md` 与 `doc/registration-2fa-oss-comparison.md`，仅修订与独立任务边界冲突的本地行为说明。

## 3. 凭据交付、任务结算与脱敏诊断

- [x] 3.1 在 `tests/test_registration_credential_persistence.py` 将依赖普通异常触发重认证的夹具改为带响应的首次查询 401。使用隔离存储验证新 AT 在复查和绑定之前写回，写回失败不继续，复查或绑定失败不回滚；认证前失败不清除旧凭据、不改变账号可用性。
- [x] 3.2 在 `core/openai/account/twofa_service.py` 将失败阶段及安全分类映射到任务结果、既有错误摘要和日志，移除相关回退告警中直接输出异常正文的路径。以带敏感哨兵的 HTTP、SDK、传输和结果未知异常验证业务与 SDK 阶段分列、无响应时无虚假状态码、无秘密或响应泄漏、重试提示不调度任务。
- [x] 3.3 在 `tests/test_account_totp_manual.py` 及独立任务测试中覆盖停止、占用失效和清理异常，验证无失效任务覆盖、会话只释放一次、首个错误或已确认成功不被覆盖。更新 `doc/registration/07-two-factor-auth.md`，验证错误示例可区分认证拒绝、服务故障与写入结果未知且不含敏感数据。

## 4. 跨入口回归

- [x] 4.1 在已激活的项目虚拟环境中离线运行 `test_account_export_twofa`、`test_account_totp_manual`、`test_registration_credential_persistence`、`test_registration_pipeline`、`test_request_header_consumers` 和 `test_account_liveness`，确认全部通过，独立重认证次数与传输层重试分开计数，其他入口不受影响。
- [x] 4.2 运行 `openspec validate limit-standalone-2fa-reauth --strict`，确认增量有效；按设计核对与 `require-http-200-for-totp-activation` 的同名条款仅改变独立任务的激活失败去向，保留注册及密钥保护场景。
