# Design

## Context

动机见 [proposal.md](proposal.md)。本地的 `run_registration()` 管理任务内的轮次，`_run_registration_round()` 管理单轮。已有账号登录、回调、2FA、凭据写入和后台任务结算跨越多个模块。函数调用结束和业务阶段结束并不总是同一件事：已有账号登录可以交回已建立的会话，也可以把待建档状态交回注册编排。

本地源码和对应测试是本套文档的依据。例如主规范 `registration-failure-outcome` 仍有入口兜底探测场景，而已实施的 `simplify-registration-authorize-classification` 和当前代码对正常导航后的未知落点结束本轮。本套文档解释当前分支，不把未同步的旧场景画成可执行路径，也不改动主规范或其他变更。

## Goals / Non-Goals

**Goals:**

- 读者只看主文档就能判断某条分支从哪里进入、何时结束、任务结果如何判定；沿链接可查到各阶段的输入、状态变更、失败出口和证据。
- 既能从任务入口顺读，也能按一个字段或异常反查所处阶段。相同逻辑在本套文档内只展开一次。

**Non-Goals:**

- 不把项目当前实现写成服务端通用保证，不做 NetLog 或 OSS 比较，不复述变更历史。不列出与本地业务判断无关的浏览器后台请求。
- 查活、导出、独立补跑和独立账号管理不在注册调用范围；只解释与注册结果的边界。后置 Flow 在本次调用中发生，仍须说明。

## Decisions

### 1. 以业务交接点分篇，不按模块逐个介绍

`doc/registration/README.md` 包含总图、术语、分支条件、索引、阅读路线和结果表。编号便于查找，不代表每次调用都会经过全部页面。按模块排列会拆散登录后续建、会话复用和失败结算等跨模块决策。以下各篇均在同一目录：

| 文件 | 本篇负责解释的判断 | 主要依据 |
| --- | --- | --- |
| `01-initialization.md` | 参数、邮箱来源及占用、配置、单轮会话与预检、资源释放 | `main.py`、`registration_service.py`、`run_registration()` |
| `02-authentication-entry.md` | 认证导航、明确路径与邮箱验证页分类、未知落点与分类异常的区别 | `_classify_registration_entry()`、`openai_auth.py` |
| `03-new-account.md` | 新号两个来源、候选与确认密码、按状态验证、条件建档或直接回调 | `_run_registration_round()`、`_persist_registration_password()` |
| `04-existing-account.md` | 已有凭据或无可用密码、验密失败、邮箱验证与已有 TOTP、个人工作区、返回会话或待建档状态 | `existing_login.py` 的 `continue_existing_login()` |
| `05-account-onboarding.md` | 续建资格、状态来源、不允许改写已有账号的情形、复用建档及回调的位置 | `_can_continue_post_signup_profile()`、`observe_login_state()` |
| `06-oauth-session.md` | 选区责任、回调与会话取得的边界、错误与局部重试范围 | `_finalize_registration_session()`、`complete_auth_session()` |
| `07-two-factor-auth.md` | 配置关闭、已启用、本地凭据缺失、状态未确认、会话内绑定和独立重认证、结果回传 | `config/twofa.py`、`_setup_registration_totp()`、`account_export.py` |
| `08-persistence.md` | 凭据暂存与完整保存、后置 Flow、返回值与后台任务终态 | `registration_flow.py`、`registration_service.py`、`core/infra/db.py` |
| `09-failure-and-retry.md` | 传输、会话局部重试与整轮预算、停止和邮箱归属、人工重试边界 | `registration_failure.py`、`config/openai_protocol.py`、`registration_service.py` |
| `10-state-reference.md` | 按来源区分分类结果、进度快照、单轮结果、任务及账号持久化字段 | `registration_flow.py`、`job_context.py`、`tests/test_registration_credential_persistence.py` |

### 2. 总图画条件，子文档写决策依据

主文档至少给出新号、已有账号、半成品续建、已有 TOTP、失败排查和部分成功六条可点击路线。图上标明以下交接点，避免把编号误读成固定步骤：

- 02 的有效账号类型为 `new_password` 和 `existing`。正常导航的未知落点进入 09，不是可继续的账号类型。已识别页面上的分类错误与这一分支分开。
- 03 不要求所有响应都经过资料创建。04 可能已完成 06 所述的会话建立，不得画成返回后再次回调。只有符合续建条件的已有账号才进入 05；05 复用 03 的资料创建说明，但保留自身的进入条件和保护判断。
- 04 解释登录时验证已有因子，07 解释取得会话后的 2FA 配置和处理。07 的重认证只引用 04 中适用的共享步骤，单列不同的返回和失败处理，不回到注册入口开始新任务。
- 08 的结果表将服务端建档、取得会话、本地完整保存、配置要求是否满足分列。分别说明函数返回的 `success`、`partial`、停止异常与后台 `success`、`partial_success`、`failed`、`stopped` 的对应关系。09 从每个可能失败的阶段可达，10 是查询表而非运行阶段。

### 3. 统一步骤表达，保留可核对的依据

01 至 09 采用“职责和前置条件、阶段图、步骤与状态传递、分支、持久化、异常退出、后续去向、源码和测试”的结构。协议步骤按实际出现条件写明请求用途、方法与路径、关键字段来自何处、响应判断和下游消费者；纯本地步骤说明读写对象。共用值只在首次产生处解释，其他章节链接到该处。10 改用字段表，列出取值、写入者、读取者、跨轮重置及持久化范围。

使用中文说明和原始标识符。以仓库内相对链接配合函数名或测试名定位，不依赖易漂移的行号。每篇返回主文档并链接实际后续或关联篇目。示例使用合成占位值，不复制邮箱、密码、密钥、验证码、Cookie、令牌、会话或设备标识及动态查询值。说明代码分支与测试覆盖时区分静态事实和运行观察。

### 4. 用场景走读验收，不以文件数量代替正确性

以 `tests/test_registration_pipeline.py` 的新号、已有账号、续建和失败场景为主线，用 `tests/test_openai_auth_registration_flow.py`、`tests/test_account_export_twofa.py`、`tests/test_registration_credential_persistence.py`、`tests/test_registration_failure.py` 和 `tests/test_email_pool_status.py` 核对阶段边界。沿目录和正文链接走读允许、跳过及拒绝路径，逐项核实最终状态与保留的数据。只做本地文档、源码和测试断言对照，不访问真实账号或引入文档构建依赖。

## Risks / Trade-offs

- [多篇重复解释同一规则] → 由一篇维护判断表，其余篇说明本分支差异并链接原表；保留现有专题作为可选延伸阅读。
- [主图把条件步骤画成必经] → 用直接回调、不获准续建、登录已完成会话、2FA 关闭和已保存但未满足 2FA 的反例逐条核对。
- [目录层级导致相对链接失效] → 从每个来源文件解析目标、大小写和锚点，检查主索引、回链、跨篇引用和证据链接。
- [诊断示例泄露账号数据] → 仅保留字段名、非敏感枚举和合成状态组合，不附原始请求、抓包或任务日志。
