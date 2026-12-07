## Why

现行注册、登录和 2FA 快路径对照可以直接使用三份 Chrome NetLog 的请求头、可还原的 POST 请求体及响应。退役三份 SAZ 后，现行文档以这三份独立捕获为浏览器证据，并以源码说明 2FA 回退及错误处理。

## What Changes

- 以 `captures/register-password(全新号).json`、`captures/register-password-2fa(auth侧设过密码).json` 和 `captures/login-password-2fa.json` 作为现行抓包基线。将密码注册、2FA 总结及 OSS 对照中仍有效的抓包结论迁到对应 NetLog。
- 移除原生浏览器慢路径的 SAZ 对照，包括旧会话的 `pwd_auth_time`、安全设置页触发重认证、回调落地 HTML 下发会话等样本观察。本地和 OSS 的回退入口、重认证方式及绑定重试以各自源码为依据。
- 移除两类旧 403 抓包观察，退役 `doc/login-password-totp-403-analysis.md` 和 `doc/login-password-totp-403-request-details.md`，更新现行文档中的链接。故障行为按现行源码和规范记述。
- 将仓库的现行抓包对照约定改为 NetLog。核对证据、脱敏和引用后，删除 `captures/saz/` 下的 `1.saz`、`2fa.saz` 和 `login-password-totp-403.saz`。

## Capabilities

### New Capabilities

### Modified Capabilities

## Impact

- 文档涉及 `doc/registration-password-flow-summary.md`、`doc/registration-2fa-flow-summary.md`、`doc/registration-2fa-oss-comparison.md`、两份待退役的 TOTP 403 报告、根目录 `AGENTS.md` 的取证约定及 `.gitignore` 的抓包注释。
- 三份待删除的原包位于本地 Git 忽略目录，删除后无法从 Git 恢复。验收以现有 NetLog 与源码为输入。
- 变更范围为捕获资产和文档，OpenSpec 使用 `skip_specs: true`。
