# Design

## Context

参见 `proposal.md` 的背景说明。当前代码库对账号密码的支持已具备读取和消费链路，但缺少 WebUI 端的手动写入闭环：

1. **存储模型**：`core/infra/db.py` 通过 `_extract_registration_password(row)` 从 `extra_json.registration_password`（兜底顶层 `registration_password`）读取 ChatGPT 登录密码，而顶层 `row["password"]` 专用于保存 Outlook 邮箱密码。
2. **已有写方法不适用**：`db.save_registration_password(email, password, ...)` 服务于注册中间态 `registration_state="password_set"`，内部调用 `_save_accounts_backend_only()`，不会刷新 `copy_line`、`accounts_viewer.html` 等衍生输出，也不能阻止在异常传入时创建半成品记录。
3. **前端与列表同步**：`webui/app.py` 的 `_compact_account_for_list` 已在 `password` 非空时向前端下发该字段；`AccountsPage.tsx` 已实现密码列掩码展示、显隐切换和点击复制，但无密码时只渲染静态文本 `未设置`。同时 `AccountsPage.tsx` 依赖 `loadAccounts()` 与每 5 秒轮询 `/api/accounts/plan-check-status`（对比包含 `updated_at` 的 `revision`）感知变更。
4. **前端界面规范约束**：项目 `AGENTS.md` 要求表单控件必须具备用户可见标签（仅有 `aria-label` 不够）、操作动作文案明确且不在窄屏下错位溢出，并在完成后进行真实浏览器桌面/窄屏视口验收。

## Goals / Non-Goals

**Goals:**
- 在 `core/infra/db.py` 提供严格隔离于 Outlook 邮箱密码的单账号本地密码更新函数 `update_account_password(acc_id, password)`，原子更新完整账号的 `extra_json.registration_password` 与 `updated_at`，并同步派生文件。
- 在 `webui/app.py` 提供 `POST /api/accounts/<int:acc_id>/password` 接口，执行去首尾空白、非空校验、完整性校验与无明文返回。
- 在 `webui/frontend/src/pages/AccountsPage.tsx` 提供单账号「添加密码」/「修改密码」入口、默认留空的明文输入弹窗（带可见 `<FieldLabel>`）以及覆盖已有密码的二次确认流程。

**Non-Goals:**
- 不在后端或前端发起 OpenAI 远端设密/重置密码请求。
- 不做批量设置密码、批量导入密码或邮箱池导入格式扩展。
- 不支持提交空字符串清空已有密码。

## Decisions

### 1. 数据层：新增专用 `db.update_account_password(acc_id, password)` 而非复用 `save_registration_password`

- **选择**：在 `core/infra/db.py` 参照 `update_account_note(acc_id, note)` 新增 `update_account_password(acc_id: int, password: str) -> bool`。
- **关键行为**：
  - 在 `db._LOCK` 内先对 `password` 做 `str(password or "").strip()`，为空时直接抛出 `ValueError("密码不能为空")`（防止调用方绕过校验写入空串）。
  - 按 `acc_id` 查找账号；若不存在或 `not is_complete_account(row)`，返回 `False`（不操作 `password_set` 中间态，也不创建新账号）。
  - 使用 `_parse_extra_json(row.get("extra_json"))` 解析现有 `extra_json`，仅设置 `extra["registration_password"] = normalized_password`，保留 `pending_tfa_secret`、`twofa`、`user` 等其它扩展字段；同时若历史记录顶层存在 `registration_password`，同步移除以免出现新旧字段双份滞留，**绝对不触碰顶层 `row["password"]`**。
  - 更新 `row["updated_at"] = _now()`，调用 `_save_accounts(rows)` 原子持久化并同步刷新 `copy_line`、`注册成功的邮箱.txt`、`注册成功的token.txt` 与 `accounts_viewer.html`。
- **备选方案与取舍**：
  - 方案 B（复用 `save_registration_password`）：会写入中间态逻辑并跳过 `_save_accounts` 衍生刷新，且按 `email` 匹配而非 `acc_id`，不符合 WebUI 账号行操作模型，故不采用。

### 2. WebUI API：`POST /api/accounts/<int:acc_id>/password`

- **路由与参数**：对齐 `POST /api/accounts/<int:acc_id>/note`，接收 JSON body `{"password": "..."}`。
- **校验与响应**：
  - 先对 `data.get("password")` 执行 `str(...).strip()`（非字符串如 `dict`/`list` 或 `None` 统一视为无效/空值处理，若传非标类型或空串返回 `400` JSON `{"ok": False, "error": "密码不能为空"}`）。
  - 调用 `db.update_account_password(acc_id, password)`；返回 `False` 时返回 `404` `{"ok": False, "error": "账号不存在"}`。
  - 成功时通过 `_no_store_json({"ok": True, "updated": True, "id": acc_id}, 200)` 返回，响应头携带 `Cache-Control: no-store, max-age=0` 与 `Pragma: no-cache`。
- **安全与隐私**：请求处理过程、异常信息与响应体均不打印或回传明文密码。
- **关于二次确认归属**：二次确认属于防误操作的前端交互保护；后端维持幂等更新（不强制前端附加额外确认字段，避免 API 调用复杂化），依赖非空校验保护不被空值误清空。

### 3. WebUI 前端交互：入口位置、明文输入弹窗与两段式二次确认

- **触发入口（双入口一致体验）**：
  - **密码列内**：当 `!a.password` 时，在 `未设置` 文案旁提供明确的 `添加密码` 按钮（或直接展示带语义的触发按钮）；当已有密码时保留现有的掩码/明文切换与复制交互，避免行内塞入过多图标导致窄屏拥挤。
  - **行末「操作」菜单**：在 `设置备注` 同级增加菜单项，依据 `Boolean(a.password)` 动态展示 `添加密码` 或 `修改密码`。
- **输入弹窗设计（遵循 `AGENTS.md`）**：
  - 复用 `Dialog` 组件，维护独立的 `passwordTarget` 状态（`{ id: number; email: string; hasPassword: boolean; currentPassword?: string }`）和 `passwordInput`（打开时始终重置为 `""`）。
  - 弹窗正文明确展示目标邮箱，并用 `<Field><FieldLabel htmlFor="account-password-input">ChatGPT 登录密码</FieldLabel><Input id="account-password-input" type="text" ... /></Field>` 提供用户可见标签与默认明文输入。
  - 点击「保存密码」时执行前端校验：`trimmed = passwordInput.trim()`；若为空则给出明确错误提示（`notify(..., 'error')` 或表单内联错误）并保持弹窗打开；若 `passwordTarget.hasPassword && trimmed === passwordTarget.currentPassword`，提示 `密码未变化` 并关闭或停留在弹窗而不发送请求。
- **覆盖已有密码的二次确认**：
  - 当 `!passwordTarget.hasPassword` 时，校验通过后直接调用 `POST /api/accounts/${id}/password`。
  - 当 `passwordTarget.hasPassword` 且 `trimmed !== passwordTarget.currentPassword` 时，暂存待确认目标（例如 `passwordConfirm` 状态）并弹出二次确认对话框（标题如 `覆盖 ${email} 的本地密码？`，说明“该账号本地已有密码，确认后将替换为新输入的密码，不会修改远端 OpenAI 密码。”，提供「返回修改」/「取消」与「确认覆盖」）。
  - 仅在用户点击「确认覆盖」并请求成功后，关闭输入与确认弹窗、清空暂存输入、调用 `loadAccounts()` 刷新列表（`loadAccounts()` 会自动重置 `visiblePasswords`，使表格恢复掩码状态）。

## Risks / Trade-offs

- **[Risk] 账号列表状态与数据库瞬时不一致（例如刚在另一标签页修改或删除）** → Mitigation：前端操作完成后立即 `await loadAccounts()` 刷新并借助 `revision` 轮询同步；后端以数据库真实存在性和 `is_complete_account` 为准，不存在时返回 `404` 提示用户。
- **[Risk] 浏览器自动填充/输入法误填前导或尾随空格** → Mitigation：前后端双端执行 `.strip()`，确保保存值一致。
- **[Risk] 弹窗中默认明文输入在屏幕共享时暴露密码** → Mitigation：这是用户明确要求的默认明文交互；编辑弹窗打开时默认留空而不回填旧密码，且保存后列表行恢复掩码展示，降低旧密码意外露出的风险。
- **[Risk] 与并发后台任务（查活 / 2FA / 套餐查询）互相覆盖 `extra_json`** → Mitigation：`db.update_account_password` 在 `db._LOCK` 保护下读改写，只修改 `extra_json.registration_password`；查活与 2FA 任务在写回结果时同样在 `db._LOCK` 下从最新存储加载账号并合并字段，互不丢失。
