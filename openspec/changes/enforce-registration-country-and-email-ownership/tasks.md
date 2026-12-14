# Tasks

## 1. 注册国家配置和设置页

- [x] 1.1 在 `config/proxy.py`、环境加载和配置导出中接入 `REGISTRATION_IP_COUNTRY`。扩展 `test_config_defaults.py`，验证缺键、新环境、四个合法值与显式非法值，确保其他业务的地区和路由配置不变。
- [x] 1.2 在 `webui/config_editor.py` 的代理池分组接入国家单选和保存校验。通过 `test_webui_proxy_pool.py` 的隔离配置往返测试，验证中文标签对应 `US/JP/BR/VN`、缺键回显巴西、空值和多选拒绝且不部分写入。
- [x] 1.3 在 `ConfigPage.tsx` 复用现有表单单选与保存流程，标明通用画像的适用范围。验证配置加载、变更、保存、刷新后的显示名和提交值一致，前端类型检查通过。
- [x] 1.4 在测试端口 `5100` 用真实浏览器独立验收设置页桌面与窄屏视口。逐项切换四国并核对保存值与刷新回显，检查标签关联、键盘操作、换行、控件宽度、错误反馈与保存按钮可达性。
- [x] 1.5 更新根 `README.md` 的代理和地区配置说明，逐项核对名称、允许值、默认巴西、缺键升级和非注册业务边界与配置测试一致。

## 2. 注册预检与校验次数

- [x] 2.1 在注册入口固定本任务的国家选择，调整 `registration_geo.py` 与 `registration_preflight.py` 的注册专用判断；用 `test_registration_preflight.py` 覆盖四国映射、配置中途改变、手动画像冲突、合法但不匹配国家与无效观测的区别，确认共享消费者不变。
- [x] 2.2 在 `registration_flow.py` 协调出口校验与原整轮预算；以离线测试覆盖首次匹配、第三次匹配、三次不符、候选不足、实际出口重复、固定路由和直连。断言每任务最多三次，未匹配不进入预热，匹配后继续同一会话。
- [x] 2.3 区分国家不符终态与原网络、解析、停止错误。通过 `test_registration_failure.py` 及预检测试核对 `registration_country_mismatch`、`unknown`、阶段、尝试数、原因脱敏、停止优先和资源释放。
- [x] 2.4 在 `test_registration_pipeline.py` 覆盖国家不符与网络、未识别落点的混合序列，核对整轮限制更小或更大、设备预热重复、第三次匹配后业务失败均不刷新额度、不额外等待或覆盖末轮错误。
- [x] 2.5 更新 `doc/registration/01-initialization.md`、`09-failure-and-retry.md` 和 `doc/registration-failure-outcome.md` 的预检与预算说明。用第三次匹配和耗尽两条路线走读，确认不再把整轮次数和国家校验次数相乘。

## 3. 自动取邮和任务归属

- [x] 3.1 调整 `run_registration()` 与单轮间的邮箱状态交接，覆盖 CLI 和后台自动入口。以管道测试验证预检和设备预热成功后才领取，首次预检失败不申请临时邮箱，领取后才开始正式认证，手动地址与预占地址不另领。
- [x] 3.2 在 `registration_service.py`、任务记录和领取回调中保留可核实的原邮箱领取事实。用任务读写测试区分实际领取、纯输入地址、临时邮箱、旧记录缺证据与仅保存密码的中间账号，检查列表不暴露敏感信息。
- [x] 3.3 调整直接调用及后台的失败和停止收尾。在 `test_registration_pipeline.py`、`test_email_pool_status.py` 覆盖领取失败、回调异常、轮间停止及国家额度提前耗尽；断言无占用不结算、跨轮只领取一次、只由占用者最终结算一次且回池计数准确。
- [x] 3.4 同步 `doc/registration/README.md`、`01-initialization.md`、`08-persistence.md`、`09-failure-and-retry.md`、`10-state-reference.md` 及根说明中相关流程。逐条核对未领取、已占用与完整保存三种状态，确认流程图、字段和引用一致。

## 4. 人工重试严格绑定原邮箱

- [x] 4.1 在 `registration_service.py` 的资格判断与 `webui/app.py` 列表快照中区分注册重试和独立补跑。用 `test_webui_refresh_performance.py`、凭据测试及邮箱池测试验证仅有可核实原邮箱的 `network/unknown` 注册失败可重试，排除 `account`、无类别、未领取、已有登录限制及后续成功，保持批量查询。
- [x] 4.2 在 `db.py` 统一注册重试链去重、复核、认领和带邮箱子任务创建。更新 `test_email_pool_status.py` 中改领新邮箱的旧断言，验证 `available` 保留计数、`failed` 恢复清零、自动与人工竞争仅一个占用者、同链重复提交不重复调度。
- [x] 4.3 删除注册重试改领与配置地址兜底，联通单项、批量提交和执行前归属复核。测试占用、停用、删除、已用、已有完整账号、临时地址、写入失败、入队失败及执行前易主；拒绝原因可见，无空子任务或错误释放。
- [x] 4.4 更新启动收口和重试测试，验证 `stopped/cancelled` 无失败类别时不新建注册任务，保留既有池迁移、完整账号保护、排队取消释放和独立 Codex 补跑规则。
- [x] 4.5 调整 `RegisterPage.tsx` 的操作可见性、确认文案和冲突刷新。用接口响应样例核对原邮箱重试、不可重试与补跑三种状态，验证前端类型检查通过。
- [x] 4.6 在 `5100` 用隔离任务数据进行独立浏览器验收。检查桌面与窄屏下操作层级、确认文案、长错误换行和可达性；触发页面过期冲突、重复点击与批量部分失败，核对反馈与刷新结果，不发起真实注册。
- [x] 4.7 同步根 `README.md`、`doc/registration/09-failure-and-retry.md` 与 `doc/registration-failure-outcome.md`，检索全局说明中人工重试、原邮箱和重启收口的旧表述，以资格矩阵逐项核对不再描述改领新邮箱。

## 5. 跨入口集成验收

- [x] 5.1 在隔离配置与测试池中走通自动任务预检未过、领取后整轮重试、最终失败后人工原邮箱重试和并发失效四条离线路径；核对国家次数、任务链、池归属、计数和最终 UI 反馈一致，无真实网络注册或账号操作。
- [x] 5.2 运行 `openspec validate enforce-registration-country-and-email-ownership --strict`，核对两份增量与受影响文档相对链接，并确认前序未归档变更中的设密和未知落点保护仍有离线断言覆盖。
