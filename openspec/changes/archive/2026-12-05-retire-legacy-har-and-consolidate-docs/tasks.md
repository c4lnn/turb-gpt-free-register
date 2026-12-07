## 1. 前置核查与资产提取

- [x] 1.1 核实 `captures/register-password(全新号).json`、`captures/register-password-2fa(auth侧设过密码).json`、`captures/login-password-2fa.json` 及 `captures/saz/{1,2fa,login-password-totp-403}.saz` 完整存在于磁盘，并通过 NetLog 解析脚本核对分支 A（注册后同会话 2FA）及注册主链关键请求的准确 `source.id` 与头集合
- [x] 1.2 从 `doc/registration-request-header-coverage.md` 提取仍具现行有效性的“本地模块造头职责分工”与“Chrome 158 `Priority`（`u=1, i` / `u=0, i`）及 6 项高熵 Client Hints 边界”内容清单，并在合并前确认无任何遗漏的非考古契约

## 2. 收口与重基线现行文档

- [x] 2.1 更新 `doc/registration-password-flow-summary.md`：将 1.2 提取的造头分工与 `Priority`/高熵 CH 边界合并至第二章；将第 1、4、5 章基线切换为 Chrome 158 三份 `.json` 与保留的 `captures/saz/1.saz`（仅作请求体与 CF 403 边界说明），清除 `chatgpt.com.har`、`预热.har`、`11.1-...har`、`11.4-...har` 及指向待删文档的链接，核实当前源码引用行号与脱敏合规
- [x] 2.2 更新 `doc/registration-2fa-flow-summary.md`：将分支 A（注册后同会话 TOTP 快路径）的线级参考由 `captures/har/11.1-密码注册-快路径设置2fa.har` 切换为 `captures/register-password-2fa(auth侧设过密码).json`，保留 `captures/saz/2fa.saz` 的 JSON 载荷及分支 B 慢路径实证与 `captures/login-password-2fa.json` 证据，清理 `落点明确-passwordless-at.har` 与 `11.1-...har` 残余引用并核查全表脱敏
- [x] 2.3 更新 `doc/registration-2fa-oss-comparison.md`：移除指向 `doc/registration-2fa-har-comparison.md` 与 `captures/har/` 样本的悬空引用，按当前源码与 Chrome 158 抓包同步第 2.1、3.1、5、6、9、10 节的 `client_auth_session_dump`、`openai-auth-page`、已移除 `GET /create-account/password` 及行号索引，保留既有 OSS 机制对照与重试/风控边界，检查全文无失效互链
- [x] 2.4 更新 `README.md` 第 96 行：将不存在的 `docs/protocol-registration-flow-diff.md` 替换为现行有效的 `doc/registration-password-flow-summary.md` 与 `doc/registration-2fa-flow-summary.md`，通过直接读取文件确认路径拼写正确

## 3. 退役清理历史文档与 `.har` 抓包

- [x] 3.1 确认第 2 组全部文档合并且验证无缺失后，删除 `doc/registration-2fa-har-comparison.md` 与 `doc/registration-request-header-coverage.md`，核实 `doc/` 目录仅保留目标现行文档
- [x] 3.2 删除 `captures/har/` 下全部 4 份历史 `.har` 文件（`passwordless2about-you.har`、`11.4-passwordless2about-you.har`、`落点明确-passwordless-at.har`、`11.1-密码注册-快路径设置2fa.har`）并确认 `captures/har/` 状态，随后列目录确认 3 份 `.json` 与 3 份 `.saz` 完整未损

## 4. 跨文档一致性与验收验证

- [x] 4.1 对 `doc/`、`README.md`、`AGENTS.md`、`core/`、`tests/`、`tools/` 执行关键词与相对路径机检，确认零残留 `*.har`、`chatgpt.com.har`、`预热.har`、`registration-2fa-har-comparison`、`registration-request-header-coverage`、`protocol-registration-flow-diff` 引用且 Markdown 本地文件链接全部可达（保持 `openspec/changes/archive/*` 与已完成历史变更目录不变）
- [x] 4.2 激活项目 `.venv` 运行完整 `pytest` 回归并执行 `openspec validate retire-legacy-har-and-consolidate-docs`，确认测试全量通过且 OpenSpec 校验无错误
