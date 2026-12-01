# Proposal

## Why

历史无密码 OTP 注册账号以及通过邮箱池“导入为已注册账号”导入的账号在本地缺少 ChatGPT 登录密码（`extra_json.registration_password`），在账号管理页仅显示“未设置”，导致无法通过账号列表复制登录凭据，也会让查活重登与 2FA 慢路径重认证无法使用密码验证。同时，若账号在远端已手工修改密码，本地也需要一种安全、可受控覆盖的补录/更新入口。

## What Changes

- **支持单账号手动补录与修改本地登录密码**：在 WebUI 账号管理页为单个完整账号提供「添加密码」/「修改密码」入口，弹窗采用默认留空的明文输入框，提交时对输入执行去首尾空白与非空校验，并将密码写入账号记录的 `extra_json.registration_password`（不触碰 Outlook 邮箱密码 `row["password"]`）。
- **覆盖已有密码二次确认**：当目标账号当前无已保存密码时可直接保存；当目标账号已有本地保存密码且输入的新密码与之不同时，必须经过明确二次确认后再提交覆盖。
- **新增后端单账号密码更新接口与数据层原子方法**：新增 `POST /api/accounts/<int:acc_id>/password` 接口及 `db.update_account_password(acc_id, password)` 持久化方法，更新后同步刷新账号派生视图与导出行（`copy_line`、`accounts_viewer.html`），并确保请求日志与响应不回显明文密码。
- **范围边界（Explicit Non-Goals）**：不触发远端 OpenAI 设密或重置密码协议请求；不提供批量设置/批量导入密码；不支持提交空密码来清空已有密码。

## Capabilities

### New Capabilities
- `account-password-management`: 单账号本地 ChatGPT 登录密码的手动补录、覆盖修改二次确认、去空白非空校验与持久化契约。

### Modified Capabilities
<!-- 无现有 spec 需要修改 -->

## Impact

- `core/infra/db.py`：新增 `update_account_password(acc_id, password)`（仅更新完整账号的 `extra_json.registration_password` 及 `updated_at` 并通过 `_save_accounts` 同步派生文件）。
- `webui/app.py`：新增 `POST /api/accounts/<int:acc_id>/password` 路由，负责参数解析、去首尾空白与非空校验、完整性与存在性校验及无明文返回。
- `webui/frontend/src/pages/AccountsPage.tsx`：在账号表格密码列及行末操作菜单增加「添加密码」/「修改密码」入口、带可见标签的明文输入弹窗与覆盖二次确认弹窗。
- 现有下游消费方自然生效：`core/openai/account/account_liveness.py`（查活密码登录）、`core/openai/account/twofa_service.py` / `core/openai/account/account_export.py`（2FA 慢路径重认证）、`/api/accounts/<id>/secret?field=password|login_credentials`。
- 测试与验收：`tests/` 新增后端数据层与 WebUI 接口单元测试；前端需完成构建并在桌面及窄屏视口真实浏览器核验关键交互与布局。
