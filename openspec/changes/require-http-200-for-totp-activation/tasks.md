# Tasks

各组先完成对应实现、测试和文档修改，再统一运行第 3 组检查；下列用例与可见结果是各项完成标准，不要求在编辑期间提前运行测试。

## 1. 共享激活判定及流程说明

- [x] 1.1 收紧 `core/openai/account/account_export.py` 的 `_activate_totp()`：HTTP 200 保持返回 `True`，非 200 先保留原 HTTP 错误，再为通用状态检查未抛错的响应补抛带原 `response` 的 `HTTPError`；不以返回 `False` 代替异常，不读取响应 JSON，也不改签名、请求、传输策略或新增重试。完成标准：1.2 的状态与正文矩阵通过，4xx / 5xx 的异常和响应关联不丢失，新增异常消息不含正文或凭据。
- [x] 1.2 在 `tests/test_account_export_twofa.py` 补齐真实 HTTP 响应语义的激活边界用例：201、204、301、302、303、307、308 均失败，400、401、403、429、500、502 保留原 HTTP 错误；HTTP 200 的空正文、非法 JSON、非对象 JSON、空对象、`success: true`、`success: false` 均接受。完成标准：实际激活函数逐项消费这些输入，断言异常/原响应或成功结果，固定 TOTP 输入且不访问外网。
- [x] 1.3 更新 `doc/registration-2fa-flow-summary.md` §1、§3 的激活、诊断、失败处理和相关源码引用。完成标准：文档准确说明严格 HTTP 200、不校验 JSON `success`、诊断不推翻已接受结果以及所属入口决定回退；`10087` 仅作为该捕获成功样本的证据，不被写成所有响应的通用契约。

## 2. 消费入口与凭据边界回归

- [x] 2.1 在 `tests/test_account_export_twofa.py` 与 `tests/test_registration_pipeline.py` 覆盖实际激活函数的三个消费者：注册快路径的非 200 进入既有同代理新会话处理，独立旧 AT 尝试的非 200 进入既有重认证，重认证后的非 200 向任务调用方报错。完成标准：断言绑定结果、pending secret 恢复或保留、已交付新 AT 保留及未完成绑定时的注册部分成功；原会话不新增激活重放，恢复已启用的 pending secret 不重复 enroll，不能只用替换激活函数的抛错桩证明修复。
- [x] 2.2 复用或补齐 `tests/test_account_export_twofa.py` 的 HTTP 200 诊断边界，并保持 `tests/test_request_header_consumers.py` 的空 JSON、正文和请求头契约断言有效。完成标准：诊断未启用或普通异常不推翻密钥返回结果、不触发慢路径，停止信号上抛；高熵/低熵隔离、Origin、请求体以及正常成功路径的请求集合不因状态守卫改变。
- [x] 2.3 更新 `doc/registration-2fa-oss-comparison.md` §7 的本地激活成功、非 200 和复核说明及直接相关源码引用，保留 OSS 一侧现有行为描述。完成标准：两份 2FA 文档对严格状态码、JSON 不参与判定、pending 恢复与诊断边界表述一致；明确只有新识别出的失败可能进入已有回退，不能宣称所有失败路径请求数不变。根 `README.md` 与 `doc/registration-password-flow-summary.md` 未定义该判定，无需增加重复说明。

## 3. 联合验证与完成确认

- [x] 3.1 所有实现、测试与文档修改完成后，统一运行 `PYTHONPATH=tests ./.venv/Scripts/python.exe -m unittest -q test_account_export_twofa test_registration_pipeline test_request_header_consumers`。完成标准：三个模块全部通过，design 的全部状态码、正文、入口、诊断和停止边界均有实际执行结果，不运行全量测试或真实账号操作。
- [x] 3.2 运行 `openspec validate require-http-200-for-totp-activation --strict`，并按实际实施及验证结果更新任务清单。完成标准：严格校验通过，proposal、specs、design、tasks 均存在，所有实施项均已验证后才勾选完成；本变更不自动同步主规范或归档。
