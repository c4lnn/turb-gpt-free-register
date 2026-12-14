# Tasks

## 1. 邮箱身份与历史归属

- [ ] 1.1 在 `core/infra/contracts/email_source.py` 定义只含 `email` 和 `email_source` 的不可变邮箱身份及来源与池的对应关系。用 `test_icloud_client.py`、`test_registered_icloud_import.py` 验证完整地址、大小写、别名和同域名不同来源，别名转换仅发生在原转发客户端内。
- [ ] 1.2 在邮箱模块和 `db.py` 实现已有来源校验与空白来源的条件补齐。补充离线用例验证唯一记录、无证据、多池、多值、非法来源、显式冲突、存储读取失败及并发写入；不得试读、覆盖已绑定来源或改变占用，重复执行结果一致。
- [ ] 1.3 更新 `README.md` 邮箱来源说明与 `config/email.py` 的过时注释。对照六个合法来源检查领取候选、账号单一来源和收件协议的区别，明确历史来源无法判定时的提示。

## 2. 私有授权、缓存与持久化

- [ ] 2.1 在 `core/infra/sqlite_store.py` 和 `db.py` 增加邮箱模块专用的按身份读写、条件替换和删除，覆盖 SQLite 与隔离的旧文件后端，排除私有文件入库和普通快照。用 `test_sqlite_store.py` 及文件后端用例验证跨来源隔离、写入失败、并发更新和损坏不降级。
- [ ] 2.2 让 Cloudflare 和 Remail 在交付前保存本次必要授权与归属，再发布缓存。更新 `test_cf_temp_mail_client.py`、`test_remail_client.py`，验证清缓存、重新打开存储、旧订单精确匹配、服务实例变化、授权拒绝及无原授权的历史邮箱；缺失时不申请新权限、不创建地址或订单。
- [ ] 2.3 分开缓存失效、未消耗资源清理和已关联授权保留。为删除、重新导入、授权替换、并发旧任务清理及中断恢复补充用例，断言旧缓存不能继续使用，新授权及完整账号的既有授权不会被迟到的清理删除。
- [ ] 2.4 更新 `tools/migrate_runtime_storage.py` 和 `README.md` 存储、备份与回滚说明。用隔离的旧文件迁移、数据库备份恢复和普通快照导出验证：原授权可恢复，普通快照、迁移报告和静态查看器不含新增私有内容。

## 3. 领取交接与原邮箱结算

- [ ] 3.1 让 `acquire_email()` 返回实际邮箱身份，迁移 `acquire_email_after_input()`、注册各轮、领取回调和调用方断言。用 `test_email_provider_cloudflare.py`、`test_email_provider_remail.py`、`test_email_transport_direct.py` 和 `test_registration_pipeline.py` 验证预检后领取、首选未分配时换源、分配结果未知或保存失败时停止、固定地址不领取及跨轮只领取一次。
- [ ] 3.2 在 `registration_service.py`、`registration_flow.py` 和 `db.py` 传递 `email_acquisition.source`、原池条目及不可复用标识。移除注册业务直接检查临时客户端缓存的分支。用回调写入失败、原预占、临时邮箱同名及删除重建复用数字 ID 的用例验证归属不丢失、不伪造。
- [ ] 3.3 按实际来源和占用限定账号保存、失败、停止、取消与启动迁移。更新 `test_email_pool_status.py`、`test_registration_credential_persistence.py` 和 `test_email_pool_manual_restore_delete_sync.py`，验证 `used`、`partial_success`、回池上限、已转交及跨池同名时只有符合条件的原记录变化，完整账号仍按地址去重。
- [ ] 3.4 统一 `get_registration_email_snapshot()`、`webui/app.py` 任务资格和提交、执行复核。用 `test_email_pool_status.py`、`test_registration_pipeline.py` 和 `test_webui_refresh_performance.py` 验证原池不在首位、旧证据歧义、并发占用、批量部分失效和独立补跑，列表不得退化为逐任务加载全池。
- [ ] 3.5 保留账号导入、整行复制和批次归档中匹配来源的原有素材。用 `test_registered_icloud_import.py`、`test_account_at_export.py` 及隔离归档样本逐项核对原格式、无跨池混入，新增授权不进入 `row`、`extra`、账号或任务接口。
- [ ] 3.6 同步 `doc/registration/01-initialization.md`、`09-failure-and-retry.md`、`doc/registration-failure-outcome.md` 与 `README.md`。按自动领取、固定地址、原邮箱重试、停止及重启用例核对归属和计数，移除按查池先后判定实际来源的说明。

## 4. 统一取码和错误语义

- [ ] 4.1 收敛 `email_provider.wait_for_otp()` 的自动分派，迁移所有依赖全局首选、缓存优先级或首个池记录的取码断言。参数化验证六个来源、同地址双来源、配置热改、直连作用域，以及人工模式和已提供验证码不读取自动收件凭据。
- [ ] 4.2 在各客户端保留可验证的结构化失败原因与真实 HTTP 状态，统一收件异常。用可控时钟和本地响应覆盖正常空箱、恢复后仍无邮件、始终不可读、先成功后故障、401、403、429、5xx、传输超时、无效响应和未知异常；只有最后仍正常可读且等待到期才报告 `otp_timeout`。
- [ ] 4.3 统一时间下界、收件人匹配和停止传播，清理客户端明文取码日志。用新旧邮件混排、相似地址、已拒绝候选、无时间字段、等待中停止的用例验证结果与中断行为；检查日志和异常摘要不含样本地址、凭据、链接、验证码或邮件内容。
- [ ] 4.4 在 `README.md` 的邮箱配置与故障说明中列出收件授权、等码超时、服务故障的区别及历史 Cloudflare 授权限制。对照实际错误枚举和脱敏输出，确认没有把缓存或永久授权作为使用前提。

## 5. 认证入口迁移

- [ ] 5.1 在注册、已有账号登录及注册后 2FA 回退传递本次实际身份与验证时间下界。更新 `test_registration_pipeline.py` 和 `doc/registration/03-new-account.md`、`04-existing-account.md`，验证收件失败不重发，提交后明确无效仍按原预算处理，登录方式和注册失败类别不扩展。
- [ ] 5.2 在 `account_export.py` 和 `twofa_service.py` 对接账号来源及收件错误，移除重发时向前回退取信时间的行为。更新 `test_account_export_twofa.py`、`test_account_totp_manual.py` 和 `doc/registration/07-two-factor-auth.md`，验证有效 AT 不读信、仅正常等码超时最多重发一次、缺失授权不重发、`reauth` 原因可辨、停止优先和已有凭据保留。
- [ ] 5.3 在 `live_check_service.py` 和 `account_liveness.py` 的两条查活路径隔离收件、提交及网络兜底。更新 `test_account_liveness.py` 和 `README.md`，验证邮箱服务拒绝不触发重新登录、重发、账号停用或邮箱结算，真正的认证拒绝仍按原契约处理。
- [ ] 5.4 在 `codex_retry_service.py` 和 `codex_oauth.py` 为默认取码绑定账号来源并保留自定义回调契约。补充独立授权离线用例并同步 `README.md`，验证含首次至多三轮正常等码，其他取码错误和停止均不重投、不重启授权、不泄露验证码。

## 6. 跨模块验收

- [ ] 6.1 在项目虚拟环境中使用隔离存储、合成邮件和离线服务响应，串联注册保存、清空缓存、重启及独立任务。验证同域名不同来源、同地址不同池、来源热改与无原凭据历史账号在所有入口行为一致，不连接真实邮箱或认证服务。
- [ ] 6.2 用同一组隔离数据对照升级前后的账号导出、重试列表、终态与备份恢复，确认私有授权仅在授权存储及其完整备份中出现；执行 `openspec validate unify-mailbox-identity-and-otp --strict`，确保实现覆盖两份增量且规范校验通过。
