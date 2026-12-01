## 1. 数据层解析校验与持久化

- [x] 1.1 在 `core/infra/db.py` 新增 `normalize_totp_secret(value: object) -> str` 工具函数，支持裸 Base32（去全部空白、转大写、去末尾 `=`）与 `otpauth://totp/...?secret=...` 链接提取，拒绝空值、`hotp` 等非 `totp` 链接、缺少 `secret`、非法 Base32、解码不足 10 字节（不足 16 位字符）及不可算码的输入，并通过单测验证各类合法与非法样本
- [x] 1.2 在 `core/infra/db.py` 新增 `set_account_totp_secret_manual(acc_id: int, totp_secret: str) -> dict`，在 `_LOCK` 内校验账号存在且完整（`is_complete_account`）、拦截未超时的 `queued`/`running` 状态、判定标准化新旧密钥是否一致（一致返回 `unchanged=True` 不改盘）、更新 `totp_secret` / `totp_setup_*` / `extra_json.twofa` / `updated_at` 并清除残留 `pending_tfa_secret`，再调用 `_save_accounts` 同步派生文件；通过 JSON 与 SQLite 后端单测验证，并确认 `api_account_totp_code`、`/api/accounts/<id>/secret` 与 `account_liveness` 读取最新密钥无回归

## 2. WebUI 后端接口

- [x] 2.1 在 `webui/app.py` 新增 `POST /api/accounts/<int:acc_id>/totp-secret` 路由，校验 JSON 对象与 `totp_secret` 字符串，检查 `twofa_service.is_running(acc_id)` 与持久化忙状态冲突（返回 `409`）、不存在/未完成账号（返回 `404`）与格式校验失败（返回 `400`），成功时通过 `_no_store_json` 返回 `{"ok": True, "updated": ..., "unchanged": ..., "id": acc_id}`，保持列表接口不泄露 `totp_secret` 且接口响应与日志不输出密钥明文
- [x] 2.2 在 `tests/` 新增手动 2FA 密钥单元测试（覆盖裸 Base32 与 `otpauth://totp` 解析、各类非法输入 400、运行中/排队中 409、不存在与 `password_set` 中间态 404、未认证 401、新旧一致 `unchanged`、覆盖清理旧错误与 `pending_tfa_secret`、响应头 `no-store` 及响应/日志无明文、更新后 `/totp-code` 与 `/secret` 读取新密钥），运行 `pytest` 验证全部通过

## 3. WebUI 前端交互与构建

- [x] 3.1 在 `webui/frontend/src/pages/AccountsPage.tsx` 为所有 `!a.totp_enabled && !setupBusy` 的账号行在「2FA」列添加「手动添加」按钮，并在行末「操作」菜单添加「添加 2FA 密钥」/「修改 2FA 密钥」入口（`setupBusy` 时禁用）；点击后打开使用 `<FieldLabel>` 绑定可见标签、默认留空且无 6 位码预览的明文输入弹窗，实现客户端基础格式校验（含 `otpauth://totp` 与 16 位 Base32）
- [x] 3.2 在 `webui/frontend/src/pages/AccountsPage.tsx` 实现覆盖修改二次确认（`a.totp_enabled` 为真时弹出 `覆盖本地 2FA 密钥？`、`取消` / `确认覆盖`）与 `unchanged` 提示（`2FA 密钥未变化` / `2FA 密钥已保存`），成功后刷新列表；运行 `npm run lint && npm run build` 确认 Lint、类型检查与构建全部通过

## 4. 集成检查与浏览器验收

- [x] 4.1 运行后端 Python 单测及前端构建确认无错误，并按 `AGENTS.md` 在测试环境（`5100` 端口）使用真实浏览器分别检查桌面视口与窄屏视口下的「2FA」列双按钮排布、「手动添加 / 修改 2FA 密钥」弹窗、覆盖二次确认弹窗、可见标签关联及状态刷新效果，记录实际观察结果
