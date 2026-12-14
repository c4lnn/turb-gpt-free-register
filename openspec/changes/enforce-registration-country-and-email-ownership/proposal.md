# Proposal

## Why

自动注册在网络预检前就占用邮箱，出口不符合预期时也可能消耗邮箱资源。人工点击「重试」可能改领另一邮箱，实际执行的不是用户指定的原任务。

## What Changes

- **BREAKING** WebUI 代理池配置增加必选的「注册 IP 国家」，仅限美国、日本、巴西、越南。新装和缺少该字段的旧配置默认巴西（`BR`）。CLI 与后台注册统一按实际出口校验，注册语言和时区随目标国家，其他业务不受影响。
- 当前出口国家明确不匹配时，在允许的路由范围内换出口重试，单个任务首次加最多两次，共不超过三次国家校验；无法满足约束则停止，不能靠整轮重试刷新上限。
- 所有自动取邮入口在完整预检通过后才首次领取。一个任务最多领取一次，已领取的邮箱跨轮持有，结束时按原有归属和计数规则结算；尚未领取时不产生池操作。
- **BREAKING** 完整注册的人工重试仅适用于曾领取原池邮箱、最终失败类别为 `network` 或 `unknown` 的任务。点击时原子认领原邮箱，不可用即拒绝，不创建替代任务、不改领。`account`、无失败类别和未领取邮箱的任务不再提供注册重试。已有完整账号只保留符合条件的独立 Codex 补跑。
- 任务列表、单项和批量重试使用同一资格规则。保留重复提交去重、停止释放、完整账号保护及已有账号登录限制。

## Capabilities

### New Capabilities

- `registration-exit-country`: 注册国家配置、实际出口校验、语言和时区选择、有限尝试及其失败边界。

### Modified Capabilities

- `registration-failure-outcome`: 自动领取时点、持有与结算、整轮预算约束、人工重试只允许原邮箱以及重启收口后的资格。

## Impact

- 配置与界面：`config/proxy.py`、配置导出和环境覆盖、`webui/config_editor.py`、`ConfigPage.tsx`、`RegisterPage.tsx` 及 `webui/app.py` 的任务查询、单项与批量重试入口。
- 注册与存储：`core/openai/register/` 的预检、地域判定、编排、失败分类和任务服务，`core/infra/db.py` 的重试任务与邮箱归属，`core/mail/email_provider.py` 的领取和结算边界。无需新增外部定位服务。
- 验收涉及离线注册、配置、邮箱池、任务列表性能与浏览器交互；同步根 `README.md`、`doc/registration/` 及 `doc/registration-failure-outcome.md` 等受影响说明。
