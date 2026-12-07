## Why

仓库当前同时并存三套捕获基线（3 份 Chrome 158 原生 HTTP/2 NetLog `.json`、4 份 Chrome 154 DevTools `.har`、3 份 Fiddler `.saz`）以及多份早期围绕 Chrome 154 HAR 撰写的对比文档。Chrome 154 DevTools `.har` 在高熵 Client Hints、HTTP/2 pseudo-header/priority 线序以及 `client_auth_session_dump` / `openai-auth-page` 等当前链路特征上存在系统性缺失与版本漂移，且文档中引用的 `chatgpt.com.har`、`预热.har` 与 `docs/protocol-registration-flow-diff.md` 已在工作区失效。需要统一淘汰旧 `.har` 样本与纯 HAR 考古文档，将现行协议文档收口到 Chrome 158 NetLog `.json`（辅以不可替代的 `.saz` 请求体与异常路径证据）。

## What Changes

- **退役清理历史 `.har` 抓包资产（保留 `.json` 与 `.saz`）**：
  - 删除 `captures/har/` 下 4 份历史 `.har` 文件（合计约 275.87 MB）：
    - `captures/har/passwordless2about-you.har`
    - `captures/har/11.4-passwordless2about-you.har`
    - `captures/har/落点明确-passwordless-at.har`
    - `captures/har/11.1-密码注册-快路径设置2fa.har`
  - 完整保留 3 份 Chrome 158 NetLog `.json`（`captures/register-password(全新号).json`、`captures/register-password-2fa(auth侧设过密码).json`、`captures/login-password-2fa.json`）作为现行主线/登录/快路径 2FA 线级请求头与分流基线；完整保留 3 份 Fiddler `.saz`（`captures/saz/1.saz`、`captures/saz/2fa.saz`、`captures/saz/login-password-totp-403.saz`）作为请求体/响应体、Cloudflare 403、慢路径重认证与 TOTP 403 边界的补充证据。
- **删除两份过时 HAR 专项文档并收口有用契约**：
  - 删除 `doc/registration-2fa-har-comparison.md`（围绕已失效 HAR A/B/C 与已重构旧目录编写，结论已过时）。
  - 删除 `doc/registration-request-header-coverage.md`（正文主体为 Chrome 154 `chatgpt.com.har` 头统计考古；其中仍在使用的本地请求头构造职责分工、Chrome 158 三线级样本高熵 CH 与 `Priority` 线级契约并入 `doc/registration-password-flow-summary.md`）。
- **重基线与清理现行 `doc/` 及 `README.md` 引用**：
  - 更新 `doc/registration-password-flow-summary.md`：将主链序列、头构造责任矩阵、Cookie/trace 与验证记录收口到 Chrome 158 三份 `.json` 抓包与保留的 `captures/saz/1.saz`（仅用于 body 与 CF 403/Turnstile 异常说明），清理不再存在的 `chatgpt.com.har`、`预热.har`、HAR 统计与废弃文档链接。
  - 更新 `doc/registration-2fa-flow-summary.md`：将分支 A（注册后同会话 TOTP 快路径）的线级头与顺序参考从 `11.1-密码注册-快路径设置2fa.har`（及 `落点明确-passwordless-at.har` 提及）迁移到涵盖完整注册→快路径 2FA 会话的 `captures/register-password-2fa(auth侧设过密码).json`，并与 `captures/login-password-2fa.json`、`captures/saz/2fa.saz`（保留慢路径及 JSON 请求体补充印证）协同引用。
  - 更新 `doc/registration-2fa-oss-comparison.md`：清除对已删除文档 `doc/registration-2fa-har-comparison.md` 与已退役 `captures/har/` 样本的引用，并同步修正与当前实现及 Chrome 158 抓包明显脱节的入口流程描述（如 `GET /create-account/password`、`client_auth_session_dump` 与 `openai-auth-page`），保留既有 OSS 机制对比与重试/风控边界说明。
  - 修正 `README.md` 第 96 行指向不存在的 `docs/protocol-registration-flow-diff.md` 的悬空引用，改为指向现行 `doc/registration-password-flow-summary.md` 与 `doc/registration-2fa-flow-summary.md`。
- **保持历史档案与运行时代码不变**：
  - 不修改 `core/`、`webui/`、`config/`、`tests/`、`tools/` 代码逻辑；不修改 `doc/registration-failure-outcome.md`、`doc/transport-transient-retry.md`、`doc/login-password-totp-403-analysis.md`、`doc/login-password-totp-403-request-details.md`；不回改 `openspec/changes/archive/*` 与既已完成的历史 OpenSpec 变更文档。

## Capabilities

### New Capabilities
<!-- 纯捕获资产清理与文档收口变更，不引入新的运行时系统能力。 -->

### Modified Capabilities
<!-- 本次变更为纯捕获样本退役与文档重基线整理，不修改 `openspec/specs/` 下任何系统行为规范；已在 `.openspec.yaml` 声明 `skip_specs: true`。 -->

## Impact

- `captures/`：移除 `captures/har/` 下 4 份历史 `.har` 文件（释放约 275.87 MB 本地磁盘占用；`captures/` 与 `*.har` 原已由 `.gitignore` 忽略，不影响 Git 跟踪历史），保留全部 3 份 `.json` 与 3 份 `.saz`。
- `doc/`：净减少 2 份文档（删除 `registration-2fa-har-comparison.md`、`registration-request-header-coverage.md`），刷新 3 份文档（`registration-password-flow-summary.md`、`registration-2fa-flow-summary.md`、`registration-2fa-oss-comparison.md`），消除跨文档死链与版本考古描述。
- `README.md`：修复 1 处不存在的文档引用。
- 运行时代码、测试套件、依赖包与外部接口：无代码行为改动；实施后执行自动化链接/残留引用检查与既有单测回归确认零误伤。
