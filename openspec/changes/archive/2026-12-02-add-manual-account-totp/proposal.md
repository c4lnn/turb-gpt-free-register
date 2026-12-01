# Proposal

## Why

当前账号管理页在账号出现“远端已存在”（`already_enabled`）、缺少 `access_token`（`无 Token`）或手工在浏览器绑定了 2FA 的情况下，无法将用户手里已有的 TOTP Secret 手动录入或修改到本地记录，导致无法生成验证码、导出 `邮箱----AT----2FA` / 登录凭据，也导致查活登录遇到 MFA challenge 时缺少本地 `totp_secret` 而失败。

## What Changes

- **支持单账号手动补录与覆盖本地 2FA 密钥**：在 WebUI 账号管理页为尚未保存本地密钥且不在队列/开启中的行在「2FA」列提供直接的「手动添加」按钮，并在行末「操作」菜单为全部非运行中账号提供「添加 2FA 密钥」/「修改 2FA 密钥」入口。
- **输入格式兼容与严格密钥校验**：弹窗使用带可见标签的默认留空明文输入框（不预览 6 位码），兼容裸 Base32 密钥（自动去全部空白、转大写、去末尾 `=`）以及 `otpauth://totp/...?secret=...` 链接，拒绝 `hotp`/无 `secret` 链接，并验证标准化密钥为合法 Base32、至少 16 位字符（10 字节）且可用于 `pyotp` 生成验证码。
- **覆盖修改二次确认与未变化提示**：因账号列表接口保持安全边界不下发旧密钥，已有本地密钥时前端先弹二次确认框；提交后若后端比对标准化新旧密钥一致则返回未变化提示而不重复写盘，不一致则覆盖更新并清理残留失败状态与 `pending_tfa_secret`。
- **后端接口与并发保护**：新增 `POST /api/accounts/<int:acc_id>/totp-secret` 与 `db.set_account_totp_secret_manual(acc_id, totp_secret)`（或同类数据层方法），与 `twofa_service` 后台队列冲突时返回 `409`，不回显或记录明文密钥，响应携带 `no-store` 头。
- **范围边界（Explicit Non-Goals）**：不向 OpenAI 远端发起 2FA 绑定、校验或解绑请求；不提供批量设置/批量导入 2FA 密钥；不支持提交空值清空已有 2FA 密钥。

## Capabilities

### New Capabilities
- `account-totp-management`: 单账号本地 TOTP 密钥的手动补录、格式解析与严格校验、覆盖修改二次确认、与后台 2FA 队列并发互斥及持久化契约。

### Modified Capabilities
<!-- 无现有 spec 需要修改 -->

## Impact

- `core/infra/db.py`：新增单账号手动设置 TOTP Secret 的原子方法，负责 Base32 / `otpauth://` 解析校验、与运行中任务互斥、未变化判定、更新 `totp_secret` / `totp_setup_*` / `extra_json.twofa` / `extra_json.pending_tfa_secret` 与 `updated_at`，并调用 `_save_accounts` 同步派生文件。
- `webui/app.py`：新增 `POST /api/accounts/<int:acc_id>/totp-secret` 路由，负责参数校验、运行中任务互斥检查（`409`）、完整账号检查（`404`）及无明文 `_no_store_json` 响应；保持 `/api/accounts` 仍不下发 `totp_secret`。
- `webui/frontend/src/pages/AccountsPage.tsx`：在「2FA」列为所有未存本地 Secret 且非 `queued`/`running` 的账号增加「手动添加」按钮，在行末操作菜单增加「添加 2FA 密钥」/「修改 2FA 密钥」，新增默认留空明文弹窗与覆盖二次确认弹窗。
- 现有下游消费方自然生效：`/api/accounts/<id>/totp-code`（生成验证码）、`/api/accounts/<id>/secret`（复制 `email_access_token_totp` 与 `login_credentials`）、`core/openai/account/account_liveness.py`（MFA challenge 自动取码）。
- 测试与验收：`tests/` 新增后端数据层与 WebUI 接口单元测试；前端完成 lint/build 并在 5100 测试端口真实浏览器核验桌面与窄屏视口。
