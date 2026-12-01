# Design

## Context

参见 `proposal.md` 的背景说明。当前代码库对 2FA/TOTP 已有完整消费链路，但缺乏手动补录与覆盖写入能力：

1. **存储与状态字段**：`core/infra/db.py` 将正式密钥保存在 `row["totp_secret"]`（由 `get_account_credentials`、`_account_line`、`codex_oauth._account_totp_secret` 等读取），同时存在自动开启链路写入的状态字段：`totp_setup_status`、`totp_setup_ok`、`totp_setup_error`、`totp_setup_message`、`totp_setup_completed_at`，以及 `extra_json.twofa`（含 `status` 如 `enabled`/`failed`/`already_enabled` 与 `error`）和 `extra_json.pending_tfa_secret`。
2. **列表脱敏边界**：`webui/app.py` 的 `_compact_account_for_list` 仅返回 `totp_enabled: bool(row.get("totp_secret"))` 与脱敏后的 `twofa_status`，不返回 `totp_secret` 明文；验证码由 `/api/accounts/<id>/totp-code` 按需计算，导出由 `/api/accounts/<id>/secret` 读取。
3. **后台并发队列**：`core/openai/account/twofa_service.py` 通过 `claim_account_totp_setup` 占用 `totp_setup_status` 为 `queued`/`running`，并通过内存集合 `_RUNNING` 追踪运行中账号。
4. **前端现状**：`AccountsPage.tsx` 已针对本地密码落地了「默认留空明文弹窗 + 覆盖二次确认 + `<FieldLabel>` 可见标签」交互模式；而「2FA」列在 `twofa_status === "already_enabled"` 时仅展示不可交互的静态文案 `远端已存在`，在 `!a.has_access_token` 时展示禁用的 `无 Token` 按钮，存在无法补录的断路。

## Goals / Non-Goals

**Goals:**
- 在 `core/infra/db.py` 提供统一的输入标准化与严格校验函数以及单账号手动更新方法 `set_account_totp_secret_manual(acc_id, totp_secret)`，支持裸 Base32 与 `otpauth://totp/...?secret=...`，保证与自动 2FA 队列互斥、处理新旧一致、清理残留失败态并同步派生输出。
- 在 `webui/app.py` 新增 `POST /api/accounts/<int:acc_id>/totp-secret`，保持 `/api/accounts` 不泄露 `totp_secret`，接口使用 `_no_store_json` 且无明文输出/日志。
- 在 `webui/frontend/src/pages/AccountsPage.tsx` 为所有未保存本地 Secret 且非排队/开启中的行在「2FA」列提供「手动添加」按钮，在行末操作菜单提供「添加 2FA 密钥」/「修改 2FA 密钥」，并实现无预览的默认留空明文弹窗与已有密钥二次确认流程。

**Non-Goals:**
- 不在手动保存链路中向 OpenAI 发起任何 2FA 绑定、校验或解绑请求。
- 不做批量设置 2FA 或邮箱池批量导入扩展。
- 不支持清空已有 2FA 密钥，也不在弹窗中实时预览 6 位动态码。

## Decisions

### 1. 密钥解析与严格校验规则（`normalize_totp_secret`）

- **位置**：在 `core/infra/db.py` 定义公共纯函数 `normalize_totp_secret(value: object) -> str`（同时供 `db.set_account_totp_secret_manual` 与接口层复用）。
- **解析与校验步骤**：
  1. 要求入参为 `str` 且 `.strip()` 非空，否则抛 `ValueError("2FA 密钥不能为空")`。
  2. 若文本以 `otpauth://` 开头（不区分大小写）：使用 `urllib.parse.urlparse` 解析；必须满足 `scheme.lower() == "otpauth"` 且 `netloc.lower() == "totp"`（拒绝 `hotp` 等类型），从 `parse_qs(parsed.query)` 提取首个 `secret` 参数且必须非空，否则抛 `ValueError("otpauth 链接格式无效或缺少 secret")`。
  3. 对提取出的密钥或裸输入执行与 `webui/app.py` 一致的标准化：`normalized = "".join(candidate.split()).upper().rstrip("=")`。
  4. 按 Base32 规范补齐填充后执行 `base64.b32decode(normalized + "=" * (-len(normalized) % 8), casefold=False)`，捕获 `binascii.Error`/`ValueError` 并转为明确错误；同时校验解码字节长度 `len(decoded) >= 10`（等价于标准化后不少于 16 位 Base32 字符，避免误把 `"AA"`、6 位数字或短文本写入）；最后调用 `pyotp.TOTP(normalized).now()` 确认可正常算码。
- **前端前置轻校验**：在 `AccountsPage.tsx` 打开二次确认前先在客户端做一致的轻量预校验（提取 `otpauth://totp` 的 `secret`、去空白转大写去末尾 `=`、检查匹配 `/^[A-Z2-7]{16,}$/` 且长度模 8 不为 `1/3/6`），确保输入不合法时直接展示表单 `<FieldError>` 而不先弹出无意义的“覆盖确认”。

### 2. 数据层更新与状态收口（`db.set_account_totp_secret_manual`）

- **返回值结构**：返回结构化结果 dict，便于接口区分未找到、队列忙碌、未变化与已更新：
  - `{"ok": False, "reason": "not_found"}`（不存在或 `not is_complete_account(row)`）
  - `{"ok": False, "reason": "busy"}`（`row.get("totp_setup_status") in {"queued", "running"}` 且未超过既有超时窗口）
  - `{"ok": True, "updated": False, "unchanged": True}`（标准化后的新密钥与当前 `row.get("totp_secret")` 标准化结果一致，跳过写盘）
  - `{"ok": True, "updated": True, "unchanged": False}`（写入新密钥并持久化）
- **写入字段与状态清理**：
  - `row["totp_secret"] = normalized`
  - `row["totp_setup_status"] = "success"`、`row["totp_setup_ok"] = True`、`row["totp_setup_error"] = None`、`row["totp_setup_message"] = "手动设置 2FA 密钥"`、`row["totp_setup_completed_at"] = now`
  - 解析 `extra_json`：移除残留 `pending_tfa_secret`，并将 `extra["twofa"]` 置为 `{"status": "enabled", "source": "manual"}`（清除历史 `error` 对象与 `already_enabled` 状态）。
  - 更新 `row["updated_at"] = now`，调用 `_save_accounts(rows)` 刷新 `copy_line`、`注册成功的邮箱.txt`、`注册成功的token.txt` 与 `accounts_viewer.html`。
- **关于不回改 `outlook_rows` 的说明**：`update_account_totp_secret`（自动 2FA 服务）亦只更新 `accounts` 权威记录，`_decorate_outlook` 读取关联账号的 `totp_secret`，保持单一数据源不分裂。

### 3. WebUI API：`POST /api/accounts/<int:acc_id>/totp-secret`

- **互斥检查**：在路由中检查 `twofa_service.is_running(acc_id)`（安全加载 `twofa_service`），若为真直接返回 `_no_store_json({"ok": False, "error": "该账号正在设置 2FA，请等待完成后重试"}, 409)`；随后再调用 `db.set_account_totp_secret_manual(acc_id, raw_secret)`，其内部在 `db._LOCK` 下再次检查持久化的 `totp_setup_status` 防止竞态。
- **参数与状态码映射**：
  - 解析 JSON 对象与 `data.get("totp_secret")`；非对象/非字符串/格式校验 `ValueError` -> `400` `_no_store_json`。
  - `not_found` -> `404`。
  - `busy` -> `409`。
  - 成功 -> `200` `_no_store_json({"ok": True, "updated": result["updated"], "unchanged": result["unchanged"], "id": acc_id})`。
- **隐私边界**：`/api/accounts`（`_compact_account_for_list`）继续只返回 `totp_enabled: bool`；本接口响应与日志均不输出任何密钥内容。

### 4. WebUI 前端交互（`AccountsPage.tsx`）

- **「2FA」列入口**：
  - `a.totp_enabled` -> `[生成验证码]`
  - `setupBusy` -> `<StatusBadge>`（`排队中` / `开启中`）
  - 其余全部 `!a.totp_enabled && !setupBusy` 行：保留原有状态主体（`远端已存在` 文案，或 `开启 2FA` / `无 Token` 按钮），在其下方/同容器内统一渲染 `<Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => openTotpDialog(a)}>手动添加</Button>`（若存在失败徽标 `设置失败` 一并保留在列内）。
- **操作菜单入口**：在行末 `DropdownMenu` 中 `设置备注` 旁新增菜单项：`{a.totp_enabled ? '修改 2FA 密钥' : '添加 2FA 密钥'}`，设置 `disabled={busy || setupBusy}`。
- **弹窗与二次确认**：
  - 独立状态 `totpTarget`、`totpInput`、`totpError`、`totpConfirm`，采用与密码弹窗一致的 `Dialog` + `<form>` 结构，包含可见 `<FieldLabel>`（`2FA 密钥（TOTP Secret）`）、默认留空明文 `<Input type="text">`（placeholder 如 `输入 Base32 密钥或 otpauth://totp/... 链接`）以及 `<FieldError>`；不计算或预览 6 位码。
  - `!totpTarget.hasTotp` 直接发送 `POST /api/accounts/${id}/totp-secret`；`totpTarget.hasTotp` 先关闭/隐藏输入弹窗并切入二次确认弹窗（`覆盖本地 2FA 密钥？`，提供 `取消` 与 `确认覆盖`）。
  - 保存接口返回 `unchanged === true` 时提示 `2FA 密钥未变化`（`info` toast），否则提示 `2FA 密钥已保存`（`success` toast），关闭弹窗并调用 `await loadAccounts()`。

## Risks / Trade-offs

- **[Risk] 自动 2FA 线程刚从队列出队尚未调用 `mark_account_totp_setup_running` 时与手动提交产生窗口竞争** → Mitigation：`claim_account_totp_setup` 在入队前即把持久化状态置为 `queued`，而 `set_account_totp_secret_manual` 在 `db._LOCK` 内检查 `queued`/`running`（同时路由层检查 `twofa_service.is_running`），双层封堵竞态窗口。
- **[Risk] 既有测试用极短占位的假密钥（如 3 字符）调用手动接口会触发长度校验报错** → Mitigation：16 位 Base32（10 字节）是真实 TOTP 与 RFC 4226 的标准底线，能有效拦截误贴 6 位验证码或乱码；单测中对合法场景使用标准 >=16 位 Base32 密钥（如 `JBSWY3DPEHPK3PXP`），并为短串/非法串编写专门的拒绝测试。
- **[Risk] 「2FA」列出现双按钮后在表格窄宽度下造成换行或拥挤** → Mitigation：2FA 列原本已是 `flex flex-col items-start gap-1` 纵向堆叠布局，新增 `size="sm"` 的 `手动添加` 按钮与现有 `开启 2FA` / `生成验证码` 宽度一致；需在 5100 端口真实浏览器桌面与窄屏视口核验列高、横向滚动与弹窗布局。
