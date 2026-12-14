# 10 状态与数据生命周期

[返回总览](README.md) · [任务结果](08-persistence.md) · [异常与重试](09-failure-and-retry.md)

排查时先确认正在看哪个对象。`state.step` 表示认证返回指向的下一步；`progress.auth_step` 表示编排正在处理什么；`error_stage` 是最终记录的失败位置。三者可以不同。

## 哪个对象保留什么

| 对象 | 产生及消费位置 | 生命周期 |
| --- | --- | --- |
| `session.registration_authorize_state` | `follow_authorize()` 写，入口分类读取最终响应元信息 | 当前会话；不把原始地址和页面当成任务状态 |
| `AuthContext.state` | 入口交接完整分类结果或由入口获取初态；共享循环消费下一步、候选、验证证据及继续地址 | 当前认证尝试独占；不以仅含地址的结果覆盖已有结构化状态，不跨会话继承已处理步骤 |
| `AuthResult` | 共享循环仅在本次回调成功且会话包含非空访问令牌时返回 | 保存会话信息和验证事实，不保存活动连接；失败或停止无可用结果，令牌从 `session_info` 派生 |
| `progress` | `run_registration()` 创建，单轮与已有账号登录更新，后台用 `record_progress()` 保存引用 | 同次调用复用字典。业务进度按轮重设；目标国家、已用国家校验数和已领邮箱事实按任务保留，重试前清除失败类别 |
| `result.registration` | 单轮返回时复制进度。后台把快照交给 `update_job()`，并按任务写入结果字段 | 最终保留实际结束任务的状态，不是把所有轮次叠加。停止时可从任务上下文取得进行中的进度 |
| 账号的 `extra.registration` | `save_account_data()` 接收持久化阶段的进度副本 | 只反映保存时点，不随其后 Flow 与任务完成自动前进。不能用它替代后台任务终态 |

## 任务级准入与领取

| 字段 | 值与证据 | 生命周期 |
| --- | --- | --- |
| `registration_ip_country` | 启动时校验的 `US/JP/BR/VN`，缺键默认 `BR` | 本任务固定，热改仅影响后续任务 |
| `country_check_attempts` | 已发起的初始出口观测数，包含观测异常，最多 3 | 跨轮累计；设备预热内重试不增加 |
| `email_acquired` | 编排已实际取得地址或复核到真实占用 | 跨轮保留；不是仅凭该布尔值授予原池重试 |
| `email_acquisition` | 后台任务保存的原邮箱、池类型和池条目标识；临时来源单独区分 | 必须与存储事实核对，不从地址、账号 ID 或中间密码反推；列表不返回邮箱秘密 |

## 入口与认证状态

| 字段 | 所在对象与值 | 写入、读取和保留范围 |
| --- | --- | --- |
| `classification_source` | 入口 `state`：`landing_url`、`client_auth_session_dump`、`unclassified_landing` | [02 分类器](02-authentication-entry.md) 写入，入口异常判定和登录选择读取。后续发码可产生如 `existing_otp_sent` 的临时来源。不是固定任务列，不跨轮 |
| `account_kind` | `progress`：初始 `unknown`，有效类型 `new_password`、`existing` | [02](02-authentication-entry.md) 将入口 `state.kind` 写入；分支、重试与结算读取。续建沿用 `existing`。进入进度快照 |
| `auth_step` | `progress`：初始 `initialize`，下表列出阶段 | 单轮及 [04 登录](04-existing-account.md) 更新；异常无明确阶段时作为 `error_stage` 后备。进入进度快照 |
| `post_signup_onboarding` | 本轮局部布尔值，初始为假 | [05 续建](05-account-onboarding.md) 观察服务端模式与本地记录，决定已有账号能否建档。不落库、不跨轮 |
| `authenticated` | `progress`：初始 `False` | [06](06-oauth-session.md) 完成且共享循环返回 `AuthResult` 后为 `True`。进入进度快照，不表示已保存、已绑定或任务已完成 |

### auth_step 的读法

| 值 | 已到达的边界 |
| --- | --- |
| `initialize`、`preflight` | [01](01-initialization.md) 准备或出口及设备预检；正式 CSRF、signin 期间可仍为 `initialize` |
| `email_acquisition`、`email_binding` | 完整预检通过后首次取邮或登记绑定失败；不触发整轮重试 |
| `authorize`、`classification_probe`、`classification` | 已开始导航、正在处理邮箱验证页摘要、已拿到入口分类结果。中间的摘要阶段可跳过 |
| `credential_lookup`、`password`、`credential_persistence` | 读取本地记录、设密或验密、写入确认密码。是否已生效另看密码字段 |
| `otp`、`totp`、`profile`、`workspace`、`callback` | 按当前状态进入的认证步骤。新号与获准续建可将工作区状态作为回调处理，并非每条路径都写入 `workspace` |
| `account_persistence`、`flow`、`complete` | 正在保存完整账号、记录后置结果、正常返回。`complete` 也可能为部分成功；2FA 进度另看 `twofa_status` |

## 凭据与保存

下表字段属于 `progress`，每轮恢复初值，能进入进度快照。**清除进度不会删除数据库里的密码或因子。**

| 字段 | 初值与取值 | 由谁改变、用于什么 |
| --- | --- | --- |
| `password_state` | `not_attempted`；新号 `submission_unknown`、`rejected`、`confirmed`；已有账号可为 `verified` | [03 设密](03-new-account.md) 调用前先标结果未知，明确未发送才可恢复初值；[04](04-existing-account.md) 验密成功后才标已验证。用于判定是否已越过整轮重试边界 |
| `password_effective` | `False` / `True` | 设密确认或验密成功后为真；已有账号可据此在完整保存时采用已验证候选。不是本地写入成功的证明 |
| `credential_persistence` | `not_attempted`、`unknown`、`failed`、`saved` | `_persist_registration_password()` 记录确认密码的写入与读回结果。[09](09-failure-and-retry.md) 检查是否进入过该阶段；不表示候选保存或完整账号保存 |
| `twofa_status` | `not_attempted`、`disabled_by_config`、`already_enabled`、`enabled`、`failed` | [07](07-two-factor-auth.md) 按配置、服务端状态和本地可用凭据更新。`twofa_satisfied` 是局部判断，不是单独的任务状态 |
| `account_saved` | `False` / `True` | [08](08-persistence.md) 在账号保存副本预置真，保存函数返回后更新当前进度。最终成功还要核对令牌、账号 ID 和 2FA 条件 |

候选密码、确认密码、待确认因子和正式因子属于账号凭据存储。新一轮按邮箱重新查询，不从 `progress` 恢复秘密值。`account_id` 也可能来自仅完成密码暂存的记录。

## 失败结果与后台终态

| 字段 | 写入及取值 | 谁会读取、是否保留 |
| --- | --- | --- |
| `failure_category` | `classify_failure()` 产生 `network`、`account`、`unknown`。单轮异常时置于进度和失败结果；准备阶段异常可只在结果中出现 | 供 [09](09-failure-and-retry.md) 判定资格和邮箱去向。决定整轮重试时先从进度移除；后台最终失败才单独写入任务类别 |
| `error_stage` | 失败结果顶层，来自异常 `stage` 或当时的 `auth_step`，例如 `auth_transition`、`session`。准备阶段可能为空 | 后台失败提交时写任务，定位具体异常阶段，不作为下一轮输入 |
| `error_code` | 失败结果顶层，来自结构化异常的具体原因，例如 `authorize_landing_unknown`、`existing_profile_unexpected`、`credential_write_failed`，也可为空 | 单轮判断专用例外，后台失败时记录。不是 `failure_category`，不会因前轮失败沿用旧值 |
| `retryable_round` | 单轮异常返回的布尔值 | 外层同时检查整轮上限、三次国家校验上限和停止状态；不是后台人工重试权限，不写入注册进度 |
| `success`、`partial`、`error` | 结果字典中的完成标记及原因 | [08](08-persistence.md) 映射到任务 `status`、`error_message`。停止异常另走停止分支，不要求有完成字典 |

例如，`authenticated=True`、`account_saved=True`、`twofa_status=failed`，且本次令牌和保存 ID 有效：正常收尾为 `partial_success`。另一种情况是 `password_state=confirmed`、`credential_persistence=saved`、`authenticated=False`：只能证明确认密码被保存，不能据此判断最终账号可用。

**核对依据**：[单轮进度](../../core/openai/register/registration_flow.py)、[任务上下文](../../core/infra/job_context.py)、[终态提交](../../core/openai/register/registration_service.py) 和 [存储](../../core/infra/db.py) 的 `update_job()`、`insert_account()`。参照 [凭据测试](../../tests/test_registration_credential_persistence.py) 的 `test_registration_facts_round_trip_and_merge` 及 [管道测试](../../tests/test_registration_pipeline.py) 的 `test_job_keeps_only_the_outcome_after_unknown_landing`。
