# Tasks

## 1. 主文档与公共入口

- [x] 1.1 编写 `doc/registration/README.md`《本地协议注册完整流程》，包含术语、总流程图、10 篇相对链接索引、六条场景阅读路线和终态表。对照 `run_registration()`、`_run_registration_round()` 及后台任务收尾逻辑，确认只读主文档就能区分分流、条件步骤、汇合点、重试和四种终态。
- [x] 1.2 编写 `doc/registration/01-initialization.md`，描述 CLI 与后台调用、参数来源、邮箱领取及占用、配置读取、会话初始化、预检与释放。对照 `main.py`、`registration_service.py` 和 `test_unknown_then_success_keeps_one_claim_and_only_last_result`，核实任务级邮箱与轮次级会话的生命周期不同。
- [x] 1.3 编写 `doc/registration/02-authentication-entry.md`，说明正式 CSRF、signin、authorize 的状态传递和最终落点判定。对照 `get_registration_state()`、`_classify_registration_entry()` 及分类测试，分别覆盖明确落点、邮箱验证页两种有效分类、无效 dump、导航失败和正常导航后无法识别；确认没有把入口兜底探测写成当前步骤。

## 2. 新号、已有账号与续建

- [x] 2.1 编写 `doc/registration/03-new-account.md`，说明两种新号来源、候选密码与确认写入、按需邮箱验证、资料创建和直接回调。对照 `test_registration_pipeline.py` 与 `test_registration_credential_persistence.py` 中设密拒绝、提交结果未知、保存失败和跳过资料创建的用例，标明每种出口保留的数据。
- [x] 2.2 编写 `doc/registration/04-existing-account.md`，按 `continue_existing_login()` 说明密码与邮箱验证的选择条件、验密失败、已有 TOTP 验证、个人工作区和返回结果。核对验密失败不转邮箱验证、合法无密码登录、交回资料状态与已完成会话四类分支，链接 05、06 和 09。
- [x] 2.3 编写 `doc/registration/05-account-onboarding.md`，说明半成品续建的服务端标记、本地记录判断、观察时点、建档保护和后续去向。用 `test_e2e_auth_password_semi_finished_account_continues_post_signup_to_create_account` 和 `test_existing_profile_transition_is_rejected_without_modification` 核对允许与拒绝两条路径，不把续建列成第三种入口类型。

## 3. 共用阶段、异常与状态参考

- [x] 3.1 编写 `doc/registration/06-oauth-session.md`，说明选区、回调、会话取得与局部失败的边界。对照 `_finalize_registration_session()` 和 `test_finalize_registration_session_retries_only_fetch_session_without_replaying_callback` 等用例，核实已有账号与新号或获准续建的选区差异、已完成会话不重复回调、建档不等于认证完成。
- [x] 3.2 编写 `doc/registration/07-two-factor-auth.md`，区分登录验证和注册后的 2FA 处理。按 `config/twofa.py`、`_setup_registration_totp()`、`test_account_export_twofa.py` 和持久化测试核实配置关闭、已启用但本地凭据缺失、状态未确认、会话内绑定、独立重认证、待确认凭据的恢复与失败后的状态保留。
- [x] 3.3 编写 `doc/registration/08-persistence.md`，区分凭据暂存、账号完整保存、邮箱处理、后置 Flow 与独立补跑。对照 `test_partial_success_when_account_saved_but_2fa_not_completed` 和后台终态映射，验证账号未保存、完整成功、部分成功和后置 Flow 失败的不同结果。
- [x] 3.4 编写 `doc/registration/09-failure-and-retry.md`，区分传输重试、会话局部重试、整轮重试、人工重试与主动停止。按 `config/openai_protocol.py` 和注册、邮箱池测试核对默认轮次、等待、提交保护、未知落点与网络失败共用预算、直接调用与后台结算归属，验证其他 `unknown` 不会因类别相同而获得整轮资格。
- [x] 3.5 编写 `doc/registration/10-state-reference.md`，为 `account_kind`、`classification_source`、`auth_step`、`password_state`、`credential_persistence`、`authenticated`、`account_saved`、`twofa_status`、`failure_category`、`error_stage` 和 `error_code` 列明所在对象、含义、取值、读写时点、跨轮重置及持久化范围。对照分类结果、进度快照、返回值和任务记录，确认每个字段均可反查负责章节，临时字段未标为固定落库字段。

## 4. 项目入口与跨篇验收

- [x] 4.1 在根 `README.md` 现有注册说明附近添加 `doc/registration/README.md` 入口。确认原有密码、2FA 与失败处理等专题链接仍可用，现有专题文档不移动、不改写。
- [x] 4.2 从根入口依次走读新号、已有账号、半成品续建、已有 TOTP、失败排查、部分成功六条路线。检查主文档到全部 10 篇、每篇回主文档、跨篇引用、源码与测试链接的相对路径、大小写及锚点。核对每条路径的进入条件、可跳过步骤、状态变化、失败出口与终态一致，无重复回调或重复结算的错误描述。
- [x] 4.3 通读新增文档和根入口，确认业务判断不依赖外部对照或对话背景，源码行为与实测结论有区分，示例不含真实凭据、邮箱、Cookie、验证码、设备或会话标识、敏感查询值和原始日志。确认交付仅含主文档、10 份子文档和根入口，不改业务实现；执行 `openspec validate document-local-registration-protocol --strict` 并确认通过。
