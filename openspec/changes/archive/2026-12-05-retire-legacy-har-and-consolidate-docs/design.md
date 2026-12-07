## Context

本变更的技术背景与清理范围见 [proposal.md](proposal.md)。核心约束如下：

- **捕获资产**。Chrome 158 NetLog 提供 HTTP/2 出站请求头与可解码的响应体。Fiddler SAZ 提供 HTTP/1.1 请求体、慢路径重认证与 403 现场。退役范围见 `proposal.md`，本地抓包受 `.gitignore` 忽略，删除后无法从 Git 恢复。
- **文档依赖网络**：
  - `doc/registration-2fa-har-comparison.md` 仅依赖已退役/不存在的 HAR A/B/C 与已重构模块路径，无现行文档将其作为唯一技术依据（仅 `doc/registration-2fa-oss-comparison.md`、`doc/registration-password-flow-summary.md` 存在交叉链接）。
  - `doc/registration-request-header-coverage.md` 正文主体是 `chatgpt.com.har` 的 Chrome 154 头统计，但其底部/职责表仍承载两项现行有效契约：本地模块造头分工边界、`Priority` 档位（`u=1, i` / `u=0, i`）及 Chrome 158 三线级样本高熵补充边界。
  - `doc/registration-2fa-oss-comparison.md` 被 `doc/transport-transient-retry.md`、`doc/registration-password-flow-summary.md`、`doc/registration-2fa-flow-summary.md` 引用，用于说明重试熔断、OSS 差异与慢路径限制，不能直接一并删掉而破坏现行互链。
  - `README.md` 第 96 行仍指向已不存在的 `docs/protocol-registration-flow-diff.md`。
- **代码零耦合**：`core/`、`webui/`、`config/`、`tests/`、`tools/` 均未硬编码引用任何历史 `.har` 或被删除 `doc/*.md` 文件名（`tools/analyze_har_protocol.py` 与 `tools/cdp_capture_har.py` 为通用离线解析/抓包工具，保留不动）。

## Goals / Non-Goals

**Goals:**
- 建立单一清晰的现行捕获基线体系：**3 份 Chrome 158 `.json` 主证 HTTP/2 线级请求头与分流/快路径 2FA，3 份 `.saz` 辅证请求体/响应体与慢路径/403 异常分支**，彻底淘汰全部 4 份历史 `.har` 文件。
- 消除无效考古与重复文档：移除 `doc/registration-2fa-har-comparison.md` 与 `doc/registration-request-header-coverage.md`，并将后者仍具决策价值的本地造头分工与 `Priority`/高熵 CH 契约无损并入 `doc/registration-password-flow-summary.md`。
- 修复全部现行文档与入口文档中的死链、已消失样本引用和与 Chrome 158 脱节的主链描述，并可机检验证活跃工作区无残留悬空引用。

**Non-Goals:**
- 不修改任何运行时代码、协议构造逻辑、配置项或测试断言，也不删改通用离线工具 `tools/analyze_har_protocol.py`、`tools/cdp_capture_har.py` 或 `.gitignore`。
- 不修改既已完成或已归档的 OpenSpec 历史目录（`openspec/changes/archive/*` 及此前 3 个已完成变更），保持历史变更审计线索不可变。
- 不删改仍完全聚焦保留 `.saz` 与故障边界的四份现行文档：`doc/registration-failure-outcome.md`、`doc/transport-transient-retry.md`、`doc/login-password-totp-403-analysis.md`、`doc/login-password-totp-403-request-details.md`。

## Decisions

### 决策 1：保留 3 份 `.saz` 与 3 份 Chrome 158 `.json` 并存，仅退役 4 份 `.har`

- **选定方案**：删除 `captures/har/` 下 4 份 `.har`；完整保留 `captures/*.json` 与 `captures/saz/*.saz`。
- **理由**。三份 NetLog 分别记录首次设密注册、已设密续建与快路径 TOTP、已有账号密码与 TOTP 登录。`2fa.saz` 保留慢路径重认证，`1.saz` 与 `login-password-totp-403.saz` 保留独立的 CF 和 MFA 403 现场。文档中的请求体继续以 SAZ 为参考。
- **备选与否决**：
  - *仅保留 `.json` 同时删除 `.saz`*：会导致 `2fa.saz` 慢路径重认证与 `login-password-totp-403.saz` 失去原生原始包验证源，使现行 403 分析文档与慢路径对照悬空，否决。
  - *仅清理文件不重写文档*：会立刻制造大量死链与过期 `chatgpt.com.har` 结论误导后续维护，否决。

### 决策 2：删除 `doc/registration-request-header-coverage.md`，将有效造头契约合并入 `doc/registration-password-flow-summary.md`

- **选定方案**：删除 `doc/registration-request-header-coverage.md`，将其“本地模块造头责任划分（`BrowserSession`、`openai_auth.py`、`registration_flow.py`）”与“Chrome 158 三样本 `Priority` / 高熵 CH 隔离边界”提炼合并到 `doc/registration-password-flow-summary.md` 第二章（“二、请求头构造”）。
- **理由**：`registration-request-header-coverage.md` 前 164 行完全统计不存在的 Chrome 154 `chatgpt.com.har`（如“27/33 header 并集”“37 cookies”），维护两份重叠的“密码注册请求头文档”只会继续漂移。合并后由 `doc/registration-password-flow-summary.md` 单点承载白板注册主链序列、头模板、动态头传递、Chrome 158 分流与未验证边界。
- **重写结构准则（`doc/registration-password-flow-summary.md`）**：
  - 第 1 章主链序列表保留「Chrome 158 `.json`（`register-password(全新号).json` / `register-password-2fa(auth侧设过密码).json`）｜保留 `.saz`（`1.saz` 补 body / CF 403 边界，不逐条对照不存在的 `chatgpt.com.har`）｜本地代码位置」列；
  - 清除第 4 章中对 `chatgpt.com.har`、`预热.har`、`11.1-...har`、`11.4-...har` 的历史溯源表格与考古小节，仅保留仍影响当前实现的决策说明（例如 `Origin` 全量携带依据可合并引用 `register-password(全新号).json` + `1.saz`，移除 `GET /create-account/password` 以 Chrome 158 + `1.saz` 为证）；
  - 第 5 章“已验证与未验证”将“已验证凭据”改写为基于 Chrome 158 三份 `.json` + `1.saz` 的实证条目及当前单测覆盖范围，明确标出无真实站点实测与 NetLog 无 body 的边界。

### 决策 3：将 `doc/registration-2fa-flow-summary.md` 分支 A 线级参考迁移到 `captures/register-password-2fa(auth侧设过密码).json`

- **快路径主参考**使用 `captures/register-password-2fa(auth侧设过密码).json`。`7402` 正式 CSRF → `7411` signin → `7418` authorize，随后 `8237` 建号、`8251` 回调。`9475` session 响应匹配 `9931/10024/10087/10094/10096` 的鉴权上下文，`10111` 落到安全页。
- **请求与响应证据**。NetLog 记录快路径的高熵 CH、`Priority`、POST `Origin`、GET 无 `Content-Type` 以及 `Codex Browser` 宿主头。`openai-auth-page` 出现在前段 Auth 请求，快路径 `mfa*` 不带。共享 `mfa*` JSON 请求体以 `2fa.saz` 补证。

### 决策 4：就地修正 `doc/registration-2fa-oss-comparison.md` 与 `README.md`，而非整体删除 OSS 对照文档

- **选定方案**：保留 `doc/registration-2fa-oss-comparison.md`，按三项最小精确范围翻新：（1）清理第 1 节/第 4.1 节指向 `registration-2fa-har-comparison.md`、`captures/har/`、`11.1-...har` 的失效链接与文本，改链向 `doc/registration-password-flow-summary.md` / `doc/registration-2fa-flow-summary.md` 与 Chrome 158 `.json` / `.saz`；（2）同步第 2.1、3.1、5、6、9 节中已过期的主链流程事实（移除主链自动发起 `GET /create-account/password` 描述，补齐 `client_auth_session_dump`、`/email-verification` 分类、`openai-auth-page` 与 `post_signup` 续建当前行为，核对现行源码行号范围）；（3）保留原第 4、5、7、8 节仍有效的 OSS 与本地机制对照及慢路径分析。同步修改 `README.md` 第 96 行的悬空路径 `docs/protocol-registration-flow-diff.md`。
- **备选与否决**：
  - *直接删除 `doc/registration-2fa-oss-comparison.md`*：会导致 `doc/transport-transient-retry.md` 第 5 行等互链断链，且丢失目前唯一成体系的 OSS vs 本地（重试熔断、慢路径、`Origin`、`oai-device-id`）技术对比，否决。

### 决策 5：OpenSpec 历史目录隔离策略

- **选定方案**：`openspec/changes/archive/*` 与三个已完成的 active changes（`align-registration-2fa-fast-path-headers`、`align-registration-existing-high-entropy`、`optimize-registration-session-classification`）按当时提交时的历史证据原封保留，不在本变更中批量改写；通过机械检索区分“活跃工作区（`doc/`、`README.md`、`AGENTS.md`、`core/`、`tests/`、`tools/`）”与 `openspec/` 历史目录来验收零死链。

## Risks / Trade-offs

- **[Risk] 物理删除 `.har` 后不可由 Git 找回**
  → *Mitigation*: 在删除前逐一复核 4 个 `.har` 路径列表与当前 3 份 `.json`、3 份 `.saz` 的完整存在性，并在用户确认应用变更（`/openspec-apply-change`）时才执行删除；若发现任何仍依赖 `.har` 的独有信息且未转入 `.saz`/`.json`，先记录后再删除。
- **[Risk] 重写 `doc/registration-password-flow-summary.md` 或 `doc/registration-2fa-flow-summary.md` 时引用错 NetLog `source.id` 或凭据未脱敏**
  → *Mitigation*: 文档编写前通过本地解析脚本精确核对 Chrome 158 NetLog 的 `source.id`、端点方法、路径和头部字段集合；严格遵守仓库 `AGENTS.md` 脱敏规范，绝不落盘原始 Cookie、token、`csrfToken`、`auth_page`、OTP、邮箱、密码、PKCE 或 `oai-*` 动态 ID；所有断言均保留“静态源码构造 + NetLog HTTP/2 线级证据 + 无真实站点 smoke”边界标注。
- **[Risk] 删除两份文档与 `.har` 后留下隐蔽的跨文档死链或失效节号引用**
  → *Mitigation*: 在文档全部编辑完成后，使用全局正则检索 `doc/`、`README.md`、`AGENTS.md`、`core/`、`tests/`、`tools/` 检查是否残留 `*.har`、`registration-2fa-har-comparison`、`registration-request-header-coverage`、`protocol-registration-flow-diff`、`chatgpt.com.har`、`预热.har` 或断裂的 Markdown 相对链接，同时运行本地单元测试确保零回归。

## Migration Plan

1. **前置核查**：确认 `captures/*.json`（3 份）与 `captures/saz/*.saz`（3 份）在磁盘完整存在，确认需要删除的 4 份 `.har` 与 2 份 `.md` 清单。
2. **文档先重基线与内容合并**：
   - 先更新 `doc/registration-password-flow-summary.md`（吸收 `registration-request-header-coverage.md` 的造头责任分工与 Chrome 158 线级合同，重基线至 `.json` + `1.saz`）；
   - 更新 `doc/registration-2fa-flow-summary.md`（切换分支 A 主参考至 `captures/register-password-2fa(auth侧设过密码).json`，保留 `2fa.saz` 慢路径与请求体印证）；
   - 更新 `doc/registration-2fa-oss-comparison.md` 与 `README.md:96`，消除死链与过期主链描述。
3. **执行清理**：删除 `doc/registration-2fa-har-comparison.md`、`doc/registration-request-header-coverage.md` 以及 `captures/har/` 下 4 个 `.har` 文件（如 `captures/har/` 已空且无保留意义，清理后核实目录状态；`.gitignore` 不改动）。
4. **验证验收**：运行活跃工作区引用/Markdown 链接扫描确认零悬空路径与零敏感明文泄漏，运行既有协议/请求头相关单测（`.venv` 下 `pytest`），并通过 `openspec validate retire-legacy-har-and-consolidate-docs`。
5. **回滚策略**：`doc/` 与 `README.md` 的修改及删除均可通过 `git restore` / `git checkout` 无损回滚；`captures/har/*.har` 因受 `.gitignore` 忽略不可通过 Git 回滚，因此必须先完成第 1–2 步内容迁移并核验无缺口后再删 `.har`。
