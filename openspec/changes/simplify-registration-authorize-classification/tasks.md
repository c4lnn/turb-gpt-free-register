# Tasks

## 1. 收敛注册入口分类

- [x] 1.1 在 `core/openai/register/registration_flow.py` 删除注册入口的 `authorize/continue` 兜底、专用准备请求及猜测性分流。仅当本轮正常导航返回 `unclassified_landing` 且账号类型未知时，生成 `classification / authorize_landing_unknown`。在 `tests/test_registration_pipeline.py` 使用真实 URL 分类和隔离响应验证：即使有被动页面信息或已有密码，本轮请求也止于最终落点，不探测、不设密、不验密、不发码、不建档、不回调、不修改凭据。
- [x] 1.2 在 `core/openai/auth/openai_auth.py` 清理仅注册使用的宽松探测逻辑及无调用方参数，保留 2FA 严格探测。迁移 `tests/test_openai_auth_registration_flow.py`、`tests/test_account_export_twofa.py` 等受影响断言，验证已知路径、两种有效 dump 模式和无效 dump 仍按原规则处理，2FA 严格探测的正常状态、冲突、无效响应及 HTTP 失败处理不变。
- [x] 1.3 清理注册对 `new_passwordless` 的接受、设密、旧验证码处理、回调及整轮资格分支。将 `tests/test_registration_pipeline.py` 中依赖旧分类或旧探测的测试迁至可达路径，保留候选密码复用、确认设密才继续、已有账号合法 OTP、回调导航及 2FA 快路径覆盖。验证合法 `GET /authorize/continue` 回调和非注册入口未被误删。
- [x] 1.4 同步 `doc/registration-password-flow-summary.md`、`doc/registration-2fa-flow-summary.md`、`doc/registration-2fa-oss-comparison.md` 的本地流程图、分类、请求及回调说明。核对根 `README.md` 及相关模块文档，确保不再把注册入口探测或 `new_passwordless` 描述为当前本地路径，保留 OSS、NetLog 和 2FA 重认证各自的事实。

## 2. 分离整轮资格、诊断与结算

- [x] 2.1 在 `registration_flow.py` 的现有整轮判断中加入仅限注册未知落点的例外，保持 `failure_category=unknown` 和原有提交保护。用 `tests/test_registration_failure.py`、`tests/test_registration_pipeline.py` 验证导航 HTTP 错误、明确拒绝或挑战、无效 dump、`account_state_unknown`、邮箱冲突、已有账号失败均不获得新资格，原网络失败规则不变。
- [x] 2.2 复用原有整轮上限、等待和停止机制，清除跨轮遗留的分类与错误信息。用隔离会话和模拟等待覆盖未知后成功、网络失败后未知、未知后已有账号验密失败、总轮数为 1、默认 3 轮连续未知及等待期间停止。断言实际轮数、等待次数、同一邮箱占用及任务最终状态，不重复领取或提前结算。
- [x] 2.3 通过 `registration_service.py` 后台任务和直接调用两条路径验证最终结算。用本地存储夹具断言未知落点耗尽预算只结算一次，符合条件的邮箱为 `failed` 且回池次数不变；主动停止按停止规则释放；已建档或已不归本任务占用的条目受保护。后续成功或其他失败不保留旧落点错误。
- [x] 2.4 复用 `core/infra/http_diagnostics.py` 的 `safe_url()`，统一处理原导航日志和新的落点摘要。用不同最终落点的重定向夹具验证每轮 `WARNING` 均有轮次、上限、最终 HTTP 状态、主机与安全路径、未匹配原因和下一步决定；最后一轮任务错误保留最后落点。覆盖空地址、无效地址、缺失状态及 URL 用户信息、敏感路径段、查询、片段、控制字符和响应正文不泄漏，诊断不引入额外请求。
- [x] 2.5 同步 `doc/registration-failure-outcome.md` 的类别表、整轮条件、结算和日志示例，修正 `config/openai_protocol.py` 中只描述网络失败的整轮注释及关联文档链接。核对默认总轮数、等待、`unknown` 例外、最终错误与回池计数和测试一致，不改配置值。

## 3. 定向集成验证

- [x] 3.1 激活项目本地 `.venv`，执行 `PYTHONPATH=tests python -m unittest -q test_openai_auth_registration_flow test_registration_pipeline test_registration_failure test_registration_credential_persistence`，验证分类、重试、脱敏任务日志、凭据及邮箱结算的定向回归全部通过。只使用本地夹具，不访问真实账号。
- [x] 3.2 在同一虚拟环境执行 `PYTHONPATH=tests python -m unittest -q test_account_export_twofa test_account_liveness test_request_header_consumers test_session_navigation_headers`，验证共享消费者、严格重认证、合法回调及导航诊断未回归；执行 `openspec validate simplify-registration-authorize-classification --strict` 并确认通过。
