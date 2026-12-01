## 1. 数据层持久化实现

- [x] 1.1 在 `core/infra/db.py` 新增 `update_account_password(acc_id: int, password: str) -> bool`，在 `_LOCK` 内对密码执行去首尾空白与非空校验（空值抛 `ValueError`），仅针对存在的完整账号（`is_complete_account`）更新 `extra_json.registration_password`、清理顶层历史 `registration_password`、更新 `updated_at` 并通过 `_save_accounts` 同步 `copy_line` 与导出视图，保持 Outlook 顶层 `password` 与其它 `extra_json` 字段不变；通过单测验证 JSON 与 SQLite 后端行为符合预期
- [x] 1.2 核对并确认 `db.get_account_credentials`、`_extract_registration_password`、`account_liveness` 与 `twofa_service` 在调用 `update_account_password` 后能够读到最新密码，并通过单元测试验证凭据读取链路无回归

## 2. WebUI 后端接口

- [x] 2.1 在 `webui/app.py` 新增 `POST /api/accounts/<int:acc_id>/password` 路由，校验请求体 `password` 为有效非空字符串（先做 `.strip()`），账号不存在或未完成时返回 `404`，成功时通过 `_no_store_json` 返回 `{"ok": True, "updated": True, "id": acc_id}`（含 `Cache-Control: no-store`），确保响应与日志均不回显明文密码
- [x] 2.2 在 `tests/` 新增账号密码更新测试（覆盖空值/纯空白/非字符串类型 400、不存在与 `password_set` 中间态 404、Outlook 邮箱密码隔离、响应头 `no-store` 及响应/日志无明文、更新后 `/api/accounts/<id>/secret` 与 `/api/accounts` 返回最新密码），运行 `pytest` 验证新增用例及账号相关回归测试全部通过

## 3. WebUI 前端交互与构建

- [x] 3.1 在 `webui/frontend/src/pages/AccountsPage.tsx` 的账号表格「密码」列（未设置时提供清晰的 `添加密码` 操作按钮）及行末「操作」菜单（依据是否有密码显示 `添加密码` / `修改密码`）添加单账号入口；点击后打开默认留空的明文输入弹窗（使用 `<FieldLabel>` 绑定可见标签），在提交时执行去首尾空白与非空校验
- [x] 3.2 在 `webui/frontend/src/pages/AccountsPage.tsx` 实现覆盖修改保护：无密码账号校验通过后直接保存；已有密码账号输入未变化时提示「密码未变化」且不发请求；已有密码且输入新密码时弹出二次确认框提示即将覆盖本地密码，用户确认后提交 `POST /api/accounts/${id}/password` 并在成功后刷新列表与重置明文展开状态；运行 `npm run lint && npm run build` 确认类型检查、Lint 与构建全部通过

## 4. 集成检查与浏览器验收

- [x] 4.1 运行相关 Python 单测与前端构建脚本确认无错误，并按 `AGENTS.md` 在测试环境（`5100` 端口）使用真实浏览器分别检查桌面视口与窄屏视口下的「添加密码」弹窗、「修改密码」二次确认弹窗、可见标签关联、按钮层级、换行与列表掩码恢复效果，记录实际观察结果
