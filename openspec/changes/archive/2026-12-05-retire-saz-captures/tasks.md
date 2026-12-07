## 1. 核对取证来源

- [x] 1.1 确认 `captures/saz/` 的三个待退役路径与提案一致，核实 Git 跟踪状态并记录三份保留 NetLog 的 SHA-256，作为最终完整性校验的基线。
- [x] 1.2 按 `design.md` 从对应 NetLog 还原注册、登录和同会话 2FA 的请求体，核对请求编号、方法和路径、字节长度、字段集合及与文档有关的非敏感值。逐项确认 `10024` 和 `10087` 的 `source=settings` 与同次 enroll 的 `session_id` 传递。验证输出限于请求定位、字段名、固定值与匹配结果。

## 2. 迁移现行文档

- [x] 2.1 更新 `doc/registration-password-flow-summary.md` 中的证据、验收说明和关联入口。核对保留的注册和登录载荷均引用本样本的 NetLog 请求，旧 Cloudflare 403 记录及两篇退役报告的链接已移除。
- [x] 2.2 更新 `doc/registration-2fa-flow-summary.md` 中的快路径证据和请求体字段，将慢路径章节改为本地源码说明。核对相关请求编号来自快路径 NetLog，旧浏览器慢路径独有的实证已移除，仍保留的回退条件、会话取得和再次绑定行为均有源码依据。
- [x] 2.3 更新 `doc/registration-2fa-oss-comparison.md` 的样本索引和 403 章节，核对 OSS 与本地回退及故障处理的源码引用。删除 `doc/login-password-totp-403-analysis.md` 与 `doc/login-password-totp-403-request-details.md`，全文搜索文件名确认现行入口已清理。
- [x] 2.4 更新根目录 `AGENTS.md` 的现行取证约定和 `.gitignore` 的原包注释。核对规则包含 NetLog 请求 ID、分支边界、原始字节和脱敏要求，并用 `git check-ignore` 确认 `captures/` 下的原包仍受忽略规则覆盖。

## 3. 验收与原包退役

- [x] 3.1 删除原包前，检查现行文档和入口中的 SAZ 依赖、被退役文档引用、Markdown 本地链接与敏感明文。确认保留的线级结论均可追溯到独立 NetLog，静态行为均可查到源码依据。已完成 OpenSpec 变更中的历史引用按历史记录处理。
- [x] 3.2 通过前一项检查后，仅删除 `captures/saz/1.saz`、`captures/saz/2fa.saz` 和 `captures/saz/login-password-totp-403.saz`。确认三条路径已不存在，三份保留 NetLog 的 SHA-256 与基线一致。
- [x] 3.3 执行 `openspec validate retire-saz-captures` 并检查实施进度，确认 OpenSpec 校验通过且任务全部完成。
