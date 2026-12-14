# Proposal

## Why

WebUI 配置页会把已有值的文本框和数字框变成只有「当前值」的下拉框，用户无法修改；空字段也可能在输入第一个字符后发生切换。同一逻辑还可能把刚输入的密钥作为选项文字显示。

## What Changes

- 按字段定义确定控件。普通文本、整数、小数和多行内容在加载、连续输入、清空、保存及重新加载时保持可编辑，不因值非空而变成选择器。
- 密钥始终使用掩码输入，保留已配置提示、留空不覆盖和输入新值替换的行为。密钥草稿不得生成可见选项。
- 只给已定义的选择控件补充允许保留的历史值。保持注册 IP 国家四选一、SMSBower 动态选择、分段选择、开关和邮箱来源有序多选的现有交互。
- 增加隔离浏览器回归，覆盖已有值和首次输入两种触发方式，并核对保存后的实际值与界面回显。

## Capabilities

### New Capabilities

- `webui-config-field-controls`：配置页根据字段定义提供稳定的编辑控件，保护敏感输入，并区分自由输入与选项选择。

### Modified Capabilities

## Impact

- 影响 `webui/frontend/src/pages/ConfigPage.tsx` 和配置页浏览器测试。沿用 `tests/test_webui_proxy_pool.py` 的隔离配置和本地 WebUI 测试方式。
- 复用 `webui/config_editor.py` 已提供的字段元信息。不改变 `/api/config` 数据格式、配置校验、`.env` 存储或业务逻辑，无需迁移已有配置或引入依赖。
