# Tasks

## 1. 保留传输调用的未发送证据

- [x] 1.1 在 `core/infra/wreq_session.py` 聚合当前调用各次尝试的发出状态，并随映射后的异常传递 `request_not_sent`。在 `tests/test_wreq_session.py` 用现有回环故障夹具和可控异常序列验证纯连接建立失败、代理连接失败、发送后中断及先超时再连接失败，断言信号、异常链和既有重试次数。
- [x] 1.2 同步 `doc/transport-transient-retry.md`，以测试结果核对各类异常会保留何种未发送证据，以及同会话重试与整轮重试的决策边界。

## 2. 接入整轮重试

- [x] 2.1 在 `core/openai/register/registration_flow.py` 的设密调用边界消费未发送证据，复用整轮重试与结算判定。更新 `tests/test_registration_pipeline.py`，验证两类新号都可在确认未发送时用同一邮箱开启新一轮，随后只有在设密成功并保存密码后才推进。覆盖通用连接错误、可能已提交、明确拒绝和确认设密后的失败，以及用完总轮数时只结算一次、轮间停止时回池计数保持原值。
- [x] 2.2 沿用 `BrowserSession` 的每轮路由选择，修正整轮重试日志和配置注释中隐含出口一定改变的措辞。使定向测试在多候选池中连续抽到同一代理后仍成功，并覆盖不同抽取结果、单候选、固定代理、显式直连和空池直连。
- [x] 2.3 同步 `doc/registration-failure-outcome.md`。在根 `README.md` 和 `doc/` 中搜索设密边界、整轮重试与换出口的描述，同步相关文档，并与两份增量规范核对。

## 3. 定向回归

- [x] 3.1 用项目虚拟环境运行 `tests/test_wreq_session.py` 中涉及传输失败和重试映射的用例，以及 `tests/test_registration_pipeline.py` 中涉及设密、整轮重试和邮箱结算的用例。使用本地夹具验证一次设密调用抛出的传输错误可正确决定下一轮，且服务端可能已收到请求的序列以 `submission_unknown` 结束。
