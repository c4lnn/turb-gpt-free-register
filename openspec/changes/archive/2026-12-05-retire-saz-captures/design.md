## Context

现行文档把 POST 请求体、浏览器重认证慢路径和两类 403 观察关联到本地 SAZ。三份 Chrome 158 NetLog 已包含成功路径所需的线级头、响应及原始发送字节。此前 HAR 退役变更记录当时的取证范围，本变更的范围见 `proposal.md`。

## Goals / Non-Goals

**Goals:**

- 让现行密码注册、登录与 2FA 快路径的每项浏览器实证都能在对应 NetLog 中定位。
- 明确 2FA 回退和错误处理的源码依据，完成文档与本地抓包的有序切换。

**Non-Goals:**

- 新采集浏览器慢路径或 403 样本、开展线上请求验证、改变运行时代码或主规范。

## Decisions

### 从各自 NetLog 还原 POST 请求体

`HTTP2_SESSION_SEND_DATA` 提供流 ID、帧长度和结束标志。以 `SSL_SOCKET_BYTES_SENT` 的原始发送字节解析 HTTP/2 DATA 帧，结合连接、流 ID、长度和发送顺序关联请求与载荷。对复用连接且捕获中缺少初始化事件的请求，核对同次捕获内唯一匹配的发送帧，并用 `Content-Length`、结束标志与载荷解析结果交叉验证。文档沿用该 NetLog 的 URL 请求 `source.id`，记录字段、固定非敏感值和跨请求匹配结果。

| 独立样本 | 保留的实证 |
|---|---|
| `captures/register-password(全新号).json` | 正式 CSRF 至回调会话，以及 signin 表单、设密、邮箱 OTP 校验、建号的请求体 |
| `captures/register-password-2fa(auth侧设过密码).json` | 已设密续建、回调会话和同会话 TOTP 绑定。快路径 `10024` enroll 和 `10087` activate 的请求体均记录 `source=settings` |
| `captures/login-password-2fa.json` | 已有账号成功登录，含 signin 表单、验密、MFA challenge 和 TOTP verify 的请求体 |

在 `AGENTS.md` 中将 NetLog 定为现行对照基线，写明需要字节证据时使用 **Include raw bytes**，并把序号约定更新为捕获文件内的请求 ID。继续按分支独立取证、限定正式 CSRF 起的范围、区分线级观测和静态构造。`captures/` 继续作为本地原包目录。

### 2FA 回退与错误处理引用源码

2FA 总结保留快路径的浏览器实证，将旧慢路径章节收口为本地回退的入口条件、显式 `reauth=password&max_age=0`、会话取得和再次绑定的源码说明。OSS 对照引用 `registrar.py` 和 `two_factor.py` 说明快路径未取得 secret 后，用可用密码新建 `AuthFlow` 走普通登录并重试绑定。现有成功登录和 MFA 绑定样本分别支持各自的共有步骤。

删除对旧 SAZ 独有的 `pwd_auth_time`、安全页触发重认证、回调 HTML 会话来源、Cloudflare 403 恢复和 TOTP 403 现场报文的结论与引用。现行错误处理按相关调用分支及源码或规范描述。已完成的 OpenSpec 变更继续作为各自的历史记录。

## Risks / Trade-offs

- [证据关联] HTTP/2 流号按连接分配。→ 绑定连接和发送事件再核对方法、路径、载荷长度与请求编号。重定向各跳按路径区分。
- [凭据泄露] 原始字节包含登录和 2FA 凭据。→ 仅在本地解析，验证输出和文档只列脱敏字段、固定值和匹配结果。
- [不可逆删除] 三份 SAZ 位于 Git 忽略目录。→ 先通过文档证据、引用和脱敏检查，再按提案列出的三个路径删除。

## Migration Plan

1. 确认原包清单并校验三份 NetLog 可解析，逐项核对现行文档将保留的证据。
2. 更新三篇对照文档和根目录取证约定，删除两篇 403 专项文档及其入链。
3. 检查本地链接、现行 SAZ 引用和敏感明文。通过后删除三份原包，并核对保留的 NetLog 内容一致。

文档变更可从 Git 恢复。原始捕获的退役以删除前的验收为准。
