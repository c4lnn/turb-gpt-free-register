# Tasks

## 1. 建立单次认证的共同契约

- [x] 1.1 在 `tests/test_registration_pipeline.py`、`tests/test_account_export_twofa.py`、`tests/test_account_liveness.py` 用现有离线夹具固定各入口的行为基线。验证相同落点下的注册分类、2FA 严格探测和查活各走本入口规则，不重复握手、不借用其他入口权限。
- [x] 1.2 在 `core/openai/auth/` 定义单次认证目的、上下文、成功结果和失败传播约定。以隔离测试验证两次尝试不共享状态、失败不产生可用结果、原异常阶段和停止信号得以保留，诊断中没有凭据。
- [x] 1.3 在 `auth_flow.py` 建立唯一的步骤推进循环，分开初始状态获取和已有状态接入。测试覆盖结构化状态交接、冲突、未知、重复、目的不支持的步骤及取消；断言非法状态不产生下一次业务写入，步骤内重试不重入整个流程。
- [x] 1.4 把回调与会话读取作为独立阶段接入，保留各入口既有预算。验证回调最终失败后不读取旧会话，成功后读取失败不重放回调，空令牌不成功；同步 `doc/registration/06-oauth-session.md` 的收尾与所有权说明。

## 2. 合并注册中的新号、续建和已有账号登录

- [x] 2.1 让 `registration_flow.py` 把本轮分类结果交给共享编排。保留注册专属设密、凭据早期保存及失败进度；以注册和凭据持久化测试验证白板号未确认设密或写入失败时不推进，确认后再失败仍保留已保存密码。
- [x] 2.2 将已有账号的状态观察和资料创建授权留在注册业务。验证在入口、成功验密、成功邮箱验证三处取得的有效续建证据均可供本轮使用；完整账号、仅有密码或缺少资格时不建档。验密失败不得转发码、提升候选密码或覆盖账号。
- [x] 2.3 将新号和续建的后续状态并入共享循环，删除注册外层重复推进逻辑。以 `test_registration_pipeline` 覆盖直接回调、已验证因子、普通登录个人选区、建档后通用选区，断言同轮建档与回调各至多启动一次，未知落点不探测。
- [x] 2.4 同步 `doc/registration/` 的入口、白板号、已有账号、续建及保存说明和 `doc/registration-password-flow-summary.md`。逐项核对本地分支、失败结算与上述场景对应，不将本地策略表述为浏览器实测。

## 3. 分离重认证与 TOTP 绑定

- [x] 3.1 将 `account_export.py` 中重复的单次绑定逻辑归入 `account/totp_enrollment.py`。以 `test_account_export_twofa` 验证已确认绑定时不重复登记、注册待确认写入失败时不激活、激活仅接受 HTTP 200、普通复核失败不撤销已确认结果。
- [x] 3.2 将主动设置和注册回退所需的认证接入同一 2FA 重认证目的。验证已知落点仍严格探测，探测失败、验密失败、资料页或已有 TOTP 挑战均不开始新绑定；保留独立重认证的选区和单次会话读取规则。
- [x] 3.3 接入 `twofa_service.py` 的主动设置任务。测试现有登录态可用时不强制重认证、刷新后先写回再复核、后续绑定失败仍保留令牌；验证任务占用失效时不覆盖最终设置结果，任务会话恰好关闭一次。
- [x] 3.4 接入注册的同会话设置及独立回退。验证配置关闭时不绑定、可回退失败才启动子会话、缺少必需凭据或持久化失败时不进入回退，子会话与注册会话分别释放。覆盖已刷新但绑定失败时的 `partial_success` 和账号未保存时的 `failed`。
- [x] 3.5 同步 `doc/registration/07-two-factor-auth.md`、`doc/registration-2fa-flow-summary.md` 和 `doc/registration-2fa-oss-comparison.md` 的本地职责及引用；核对主动设置与注册回退的令牌写回、待确认凭据和绑定结果三者没有混用。

## 4. 接入查活并完成调用方迁移

- [x] 4.1 将 `account_liveness.py` 的重认证和完整登录接入查活目的，保留现有选择、替换尝试和错误分类条件。用 `test_account_liveness` 验证两条路径均不建档、不绑定、不触发注册结算，明确不可用与普通失败分别得到 `deactivated` 和 `failed`。
- [x] 4.2 明确 `account_liveness.py` 与 `live_check_service.py` 间的会话责任。验证交付前失败、替换、成功、停止和清理异常时每份会话仅释放一次；套餐查询使用仍开放的原会话且只执行一次，查询失败不改变 `live`。
- [x] 4.3 迁走 `existing_login.py`、`account_export.py` 及查活旧编排的剩余调用，删除失去调用方的分支和导入。核对调用关系中只有一个认证推进循环和一个单次绑定实现；同步涉及查活和共享认证的根 `README.md`、模块说明及 `doc/` 交叉引用，确认无失效入口。

## 5. 跨入口验收

- [x] 5.1 在已激活的项目虚拟环境中，以 `tests` 为模块搜索路径运行 `python -m unittest -q test_registration_pipeline test_registration_credential_persistence test_openai_auth_registration_flow test_account_export_twofa test_account_liveness test_request_header_consumers test_session_navigation_headers`。全部使用隔离数据与离线响应，确认各入口授权、请求约定、写回顺序和资源释放回归通过。
- [x] 5.2 逐条核对两份增量与前序变更的同名隔离条款，确认只解除查活独立编排限制，不恢复已取消的注册探测或验密失败回退。运行 `openspec validate unify-auth-orchestration --strict` 并确认通过。
