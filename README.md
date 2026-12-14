# Turb GPT Free Register

ChatGPT / OpenAI 账号自动注册与 Codex OAuth 授权工具。注册使用 `wreq/chrome152` 与真实 Sentinel SDK 的纯协议链路；独立任务保留各自 HTTP 后端配置。

项目提供 **CLI** 和 **本地 WebUI** 两种使用方式。日常推荐使用 WebUI。

> 项目说明：本项目基于 [xiaoguzuiniu/gpt-free-register](https://github.com/xiaoguzuiniu/gpt-free-register) 进行改造与扩展。

- TG 交流群：[https://t.me/+gu_cvEKq_vcyZWRl](https://t.me/+gu_cvEKq_vcyZWRl)

> 开源版说明：仓库只保留源码、配置模板和文档；运行时账号、Token、邮箱池、Codex 凭证、日志等真实数据均已通过 `.gitignore` 排除。

---

## 功能概览

### 注册

- 批量注册 ChatGPT 账号。

### 邮箱来源

支持多种邮箱来源：

- Outlook 邮箱池：`email----password----clientId----refreshToken`
- Cloudflare 域名邮箱 + QQ 邮箱 IMAP 收信（`cloudflare_domain`）
- Cloudflare Worker 临时邮箱：自动创建 + JWT 取码（`cloudflare`，兼容 cloudflare_temp_email）
- 通用 API 邮箱：`email----取码地址`
- Remail 开放 API：按项目下单短效邮箱并自动收取验证码（`remail`）
- `EMAIL_SOURCE` 支持多个来源组合，例如：

```python
EMAIL_SOURCE = "outlook,generic_api"
```

### Codex OAuth

- 注册成功后可自动跑 Codex OAuth。
- 支持 CPA 管理接口生成授权 URL，并提交 OAuth callback。
- 支持接码平台：
  - GrizzlySMS
  - SMSBower V1 handler API
  - 本地 L 取号服务，见 `L_API.md`
- 手机验证支持自动取号、填号、收码、提交、失败换号重试。
- Codex 凭证落盘到 `codex_accounts/`。

### WebUI

- 批量启动注册任务。
- 实时查看任务日志。
- 动态调整注册线程数，提交后新任务立即使用最新值。
- 批量补跑 Codex，补跑线程数每次提交即时生效。
- 管理账号、邮箱池、Codex 凭证；账号页支持复制全部/选中整行，邮箱池列表展示导入时间、已用时间和状态。
- 配置页支持热加载，保存后无需重启。
- WebUI 使用 React/Vite 单页控制台；生产通过 Flask 同源提供构建资源，账号与邮箱凭证仍遵守现有按需读取边界。

前端构建与运行：

```bash
cd webui/frontend
npm ci
npm run build
cd ../..
python web.py --port 5000
```

测试实例使用 `python web.py --port 5100`。前端本地开发使用 `cd webui/frontend && npm run dev`；Vite 将 `/api`、`/login`、`/logout` 与 favicon 代理到测试 WebUI `5100`。发布部署前必须先构建，Flask 从 `webui/frontend/dist` 提供登录后的控制台和静态资源。
---

## 环境要求

- Python 3.11+（`wreq==0.13.0` 要求；本轮实测 Python 3.12.15）
- Node.js `20.19+` 或 `22.12+`（Vite 8 要求；同时需具备 `node:vm`、WebCrypto 和可用的 Intl/IANA 时区数据；本轮实测 v22.19.0）
- 可用代理、系统代理/VPN
- 如启用 Codex 自动授权：需要接码平台配置

安装依赖：

```bash
pip install -r requirements.txt
node --version
```

注册入口固定使用已声明的 `wreq==0.13.0` 与 `chrome152`，HTTP UA／Client Hints 和 SDK navigator／userAgentData 同步为 152，平台仍为既有 macOS。缺依赖或不支持该档位时在认证前失败，不自动安装或退回其它传输库。共享 `WREQ_EMULATION` 继续控制独立查活、Codex 和补设 2FA，不覆盖注册入口；注册同步 2FA 沿用成功注册会话及既有重认证流程。

### 注册地域与 SDK 运行要求

- CLI 与后台注册在任务开始固定 `REGISTRATION_IP_COUNTRY`，仅允许美国 `US`、日本 `JP`、巴西 `BR`、越南 `VN`；新环境与缺键旧配置均默认巴西。显式空值、未知值或多选在自动领取邮箱前报错。注册用选定路由的当前 Cloudflare trace 确认有效 IP 与受支持国家，只有实测与目标一致才继续设备预热和认证。
- 每任务国家校验最多三次，包含观测异常；设备预热重试不重复校验，整轮重试不重置额度。国家不符只在允许的代理池候选中换路由，固定代理、直连或无替代候选时立即结束；三次用完后保留末次实际错误，不再等待或新建会话。一次观测不保证后续出口固定，同一代理地址也不等于同一 IP。
- 注册使用目标国家的默认语言／IANA 时区：`US` 为 `en-US`／`America/New_York`，`JP` 为 `ja-JP`／`Asia/Tokyo`，`BR` 为 `pt-BR`／`America/Sao_Paulo`，`VN` 为 `vi-VN`／`Asia/Ho_Chi_Minh`。这些是国家默认时区，不代表出口城市。通用 `AUTO_BROWSER_LOCALE_FROM_IP`、`BROWSER_LOCALE_PROFILE` 和手动画像不能覆盖注册门禁；独立查活、Codex 与补设 2FA 仍沿用自身配置。
- 同国 IP 轮换、有效初始化后的额外预检不可达或另一已知国家仅诊断，保留任务内冻结画像；后续成功响应明确为未知国家仍停止。有效服务端 `oai-did` 是独立前提，CSRF 200 或 403 但没有有效设备 cookie 都不能继续认证。
- 设备 warmup 采用限定的 navigation 转 XHR 头形态（JSON、empty／cors／same-origin、priority u=0），不额外发送 Referer／Content-Type 或导航标志，不改变其它认证请求的头。失败尝试沿用有界重试、空 CookieJar 重建和池候选策略；成功会话直接继续注册，不新增独立探针或假邮箱 POST。设备仍须域／根路径适用、非空、未过期且无歧义；wreq 的 host-only cookie 来源从真实响应及重定向恢复，不放宽门禁。
- `registration_country_mismatch` 表示有效实测国家不符，最终归 `unknown`，摘要只保留目标、实测国家和校验次数。`proxy` 表示连接／代理失败，归 `network`；观测服务不可用、解析或完整性失败保留原有分类，不冒充已确认的国家不符。初次预检未通过时不领取或释放邮箱。
- Python 时区数据由依赖 `tzdata` 提供，Windows 同样需要安装。SDK Date/Intl 使用冻结的 IANA 时区并按实际日期计算夏令时，不用宿主时区或当天静态长名冒充其它日期。
- 保留 `core/openai/auth/sentinel/sdk.js` 与 `core/openai/auth/sentinel/sentinel-runner.js`。每个单 flow 使用一个短生命周期 Node 宿主完成同 VM 的 requirements/solve，HTTP challenge 仍由 Python 当前会话发起；可通过 `NODE_EXECUTABLE` 指定 Node 程序。OSS 的 QuickJS 文件名不表示本项目需要另装 QuickJS 引擎。
- SDK 消息通过内存中的 stdin/stdout 交互，原始输出、challenge、指纹和 token 不进入诊断日志或临时 JSON；失败不回退手工 requirements 或旧 runner。主 token 与当前上下文绑定，PoW/SO 要求读取本次 challenge。本地一致性失败记录字段存在性、类型及值的匹配结果，并比较输入快照及 Cookie 设备身份来源；主动设置 2FA 的诊断字段见[2FA 说明](doc/registration/07-two-factor-auth.md)。
- 主动补设 2FA 保留现有 AT 快路径；仅获准重认证时，在现有正式 CSRF 成功后、构造 signin 前，绑定当前 Jar 中唯一有效的 ChatGPT `oai-did`。不增加设备 warmup、辅助 CSRF、代理探测或旧 AT 预热；Cookie 不可用或绑定后变化即停止，不切换身份。注册和其他入口的设备策略不变。
- 测试 WebUI 使用 5100，生产保持 5000。注册主链、2FA 分支和验证范围见 [密码注册链路总结](doc/registration-password-flow-summary.md)和 [2FA 链路总结](doc/registration-2fa-flow-summary.md)。


### 密钥配置（.env）

重要 API Key 请放在项目根目录 `.env`，不要写进 `config/*.py`。

```bash
cp .env.example .env
```

当前支持从 `.env` 读取的密钥：

- `WEBUI_AUTH_CODE`（WebUI 登录授权码）
- `WEBUI_SESSION_SECRET`（可选，Session Cookie 签名密钥）
- `QQ_IMAP_PASSWORD`
- `CLOUDFLARE_API_KEY` / `CLOUDFLARE_CUSTOM_AUTH`（`EMAIL_SOURCE=cloudflare` 时）
- `REMAIL_API_KEY`（`EMAIL_SOURCE=remail` 时）
- `CPA_MANAGEMENT_KEY`
- `SMS_API_KEY`
- `L_ADMIN_AUTH_CODE`
- `H_ADMIN_AUTH_CODE`

WebUI 配置页保存这些字段时会写入 `.env`（不是 config 源码）。

---

## 快速开始

### WebUI 授权码

WebUI 启动后，除 `/login` 外所有页面和 `/api/*` 接口都会校验授权码。推荐在 `.env` 中配置：

```dotenv
WEBUI_AUTH_CODE=你的授权码
```

也可以启动时直接传入：

```bash
python web.py --auth-code 你的授权码
```

优先级：`--auth-code` > `.env`/环境变量。若都未设置，启动时会在日志中生成并打印本次临时授权码。接口调用可使用登录后的 Cookie，或传 `X-Auth-Code: <授权码>` / `Authorization: Bearer <授权码>`。

`WEBUI_SESSION_SECRET` 可选；未设置时会从固定授权码派生稳定的 Session 签名密钥，修改授权码后已有登录会自动失效。

### 1. 配置邮箱源

#### Outlook 邮箱池

复制示例文件：

```bash
cp 用于注册的邮箱.txt.example 用于注册的邮箱.txt
```

每行格式：

```text
email----password----clientId----refreshToken
```

也可以在 WebUI 的「邮箱池」页面导入。

#### 通用 API 邮箱

每行格式：

```text
email----code_url
```

在 `config/email.py` 设置：

```python
EMAIL_SOURCE = "generic_api"
```

或使用组合来源：

```python
EMAIL_SOURCE = "outlook,generic_api,remail"
```

#### Cloudflare Worker 临时邮箱（`cloudflare`）

兼容 `cloudflare_temp_email` 类 Worker：注册时自动创建域名邮箱，并用 JWT 轮询收件箱提取 OpenAI 六位验证码。  
（与下方 `cloudflare_domain` / QQ IMAP 方案不同，请勿混用标识。）

```dotenv
EMAIL_SOURCE=cloudflare
CLOUDFLARE_API_BASE=https://你的-worker-api-域名
CLOUDFLARE_API_KEY=你的_ADMIN_PASSWORD
CLOUDFLARE_AUTH_MODE=x-admin-auth
# admin 创建时常用：
# CLOUDFLARE_PATH_ACCOUNTS=/admin/new_address
CLOUDFLARE_DEFAULT_DOMAINS=你的收信域名.com

# 可选：创建 <local>@<随机小写字母>-<固定后缀>.<默认域名>
CLOUDFLARE_RANDOM_SUBDOMAIN_ENABLED=false
CLOUDFLARE_RANDOM_SUBDOMAIN_LENGTH=6
CLOUDFLARE_RANDOM_SUBDOMAIN_SUFFIX=mail
```

匿名模式可将 `CLOUDFLARE_AUTH_MODE=none` 且 Key 留空，创建路径默认 `/api/new_address`；若被 Turnstile 拦截请改用 admin 模式。更多字段见 WebUI「配置 → 邮箱 / OTP」或 `.env.example`。

`CLOUDFLARE_DEFAULT_DOMAINS` 是本项目创建邮箱时使用的基础域名列表。多个域名按顺序轮询选择；本项目不会通过 `CLOUDFLARE_PATH_DOMAINS`、`/open_api/settings` 或其他远端接口自动发现 Worker 支持的域名。

随机子域名默认关闭。开启后，程序为每次创建独立生成 `1-32` 位纯小写字母，并与固定后缀组成一个 DNS 标签。例如基础域名为 `example.com`、长度为 `6`、后缀为 `mail`，可能创建：

```text
xxxxxxxxxx@kqmfax-mail.example.com
```

开启前必须同时完成以下 Worker 和收信配置：

- `cloudflare_temp_email` Worker 必须开启 `ENABLE_CREATE_ADDRESS_SUBDOMAIN_MATCH`，允许创建接口将 `kqmfax-mail.example.com` 匹配到基础域名 `example.com`。
- 基础域名必须配置能够覆盖任意随机子域名的通配 MX 或等效 Email Routing。父域的 Email Routing 不会自动覆盖随机子域名。

缺少 Worker 开关时，创建接口会拒绝子域名；缺少通配 MX/路由时，地址可能创建成功但无法收到验证码邮件。客户端不会在失败后静默降级为基础域名邮箱。

#### Cloudflare 域名邮箱（`cloudflare_domain`）

在 `config/email.py` 设置：

```python
EMAIL_SOURCE = "cloudflare_domain"
EMAIL_DOMAIN = "你的域名"
QQ_EMAIL = "你的QQ邮箱"
QQ_IMAP_PASSWORD = "QQ邮箱IMAP授权码"
```

Cloudflare Email Routing 需要把域名邮件转发到 QQ 邮箱。此模式不调用 Worker 创建接口，仅本地生成地址并通过 QQ IMAP 取件。

#### Remail 开放 API

Remail API 文档：[https://remail.aishop6.com/docs](https://remail.aishop6.com/docs)。该服务使用 API Key
按项目创建短效接码订单，订单返回的邮箱和 service token 会自动用于后续取码。

在 WebUI「配置 → 邮箱 / OTP」填写：

- `REMAIL_API_KEY`：Remail 控制台生成的 `rk-` 开头 API Key；
- `REMAIL_PROJECT_ID`：Remail「项目」列表中用于 ChatGPT/OpenAI 验证码的 `projectId`；
- `REMAIL_EMAIL_SUFFIX`：下单后缀，微软邮箱通常填 `outlook.com`。

然后设置：

```dotenv
USE_EMAIL_SERVICE=True
EMAIL_SOURCE=remail
REMAIL_API_BASE=https://remail.aishop6.com
REMAIL_API_KEY=你的_Remail_API_Key
REMAIL_PROJECT_ID=项目ID
REMAIL_EMAIL_SUFFIX=outlook.com
REMAIL_SERVICE_MODE=purchase
REMAIL_SUPPLY_POLICY=public_only
```

`REMAIL_SERVICE_MODE` 默认为 `purchase`（长效购买，可重复收件），也可改为 `code`（短效接码）。
`REMAIL_SUPPLY_POLICY` 默认为 `public_only`，也可改为 `private_first`。每个注册任务会创建一个
对应模式的订单，验证码通过 `/v1/pickup` 获取；Remail 订单余额和对应项目库存需可用。

---

### 2. 配置代理

在 WebUI 的「配置 → 代理池」中编辑多行文本，每行一个代理 URL；保存时忽略空行，清空后保存表示不使用代理。WebUI 将配置写入 `.env`，覆盖 `config/proxy.py` 中的默认值。

同组「注册 IP 国家」为单选，中文显示美国、日本、巴西、越南，分别提交 `US/JP/BR/VN`。默认巴西（`REGISTRATION_IP_COUNTRY=BR`），缺少该键的旧 `.env` 无需保存即按巴西运行；升级前须确认出口或在此选择目标国家。非法值拒绝整个保存，不部分写入。热改只影响之后开始的注册任务，不修改进行中任务或套餐查询的路由与地区策略。

如需调整源码默认值，编辑 `config/proxy.py`：

```python
PROXY_POOL = [
    "http://user:pass@host:port",
]
```

---

### 3. 配置 Codex OAuth

如不需要 Codex，关闭：

```python
ENABLE_CODEX_AUTO = False
```

如需要自动授权：

```python
ENABLE_CODEX_AUTO = True
```

接码配置在 `config/codex.py`：

```python
SMS_PROVIDER = "l"        # 可选 grizzly / smsbower / l / h
SMS_API_KEY = "你的 GrizzlySMS key"  # 仅 GrizzlySMS 需要
SMS_SERVICE = "openai"
SMS_COUNTRY = "国家代码"
SMS_MAX_RETRIES = 10
SMS_CODE_WAIT = 120
SMS_POLL_INTERVAL = 5

# 若 SMS_PROVIDER="h"，H 固定复用：
#   SMS_SERVICE -> H projectId
#   SMS_COUNTRY -> H country
H_API_BASE = "http://localhost:8788"
H_ADMIN_AUTH_CODE = "你的H后台授权码"
```

SMSBower 使用独立配置，不复用 GrizzlySMS 的 API Key、服务代码、国家 ID 或价格：

```env
SMS_PROVIDER="smsbower"
SMSBOWER_API_BASE="https://smsbower.page/stubs/handler_api.php"
SMSBOWER_API_KEY="你的 SMSBower API Key"
SMSBOWER_SERVICE="通过 getServicesList 确认"
SMSBOWER_COUNTRY="通过 getCountries 确认"
SMSBOWER_MIN_PRICE=""
SMSBOWER_MAX_PRICE="0.15"
```

WebUI 的“SMSBower”配置页会通过非计费的 `getServicesList` / `getCountries` 接口加载服务代码和国家 ID 下拉选项；首次配置时填写 API Key 后点击“刷新选项”即可，无需先保存。元数据查询不会取号，失败时也不会覆盖当前值。

取号可能计费。系统会在取号前校验价格，且不会自动提高最高价格或移除价格限制。第一版仅使用 V1 `getNumber/getStatus/setStatus` 轮询流程，不包含 `getNumberV2`、Webhook 或价格库存预查询。供应商接口细节见 `docs/vendor/smsbower_client_api.md`。回滚时把 `SMS_PROVIDER` 改回原 provider 即可，SMSBower 配置不会被其他 provider 读取。

CPA 授权地址来源：

```python
CODEX_AUTH_URL_SOURCE = "cpa"
CPA_MANAGEMENT_URL = "你的CPA管理地址"
CPA_MANAGEMENT_KEY = "你的CPA管理密钥"
```

---

## 使用方式

## WebUI 推荐方式

推荐使用项目根目录单脚本后台管理：

```bash
./webui.sh start      # 启动
./webui.sh stop       # 关闭
./webui.sh restart    # 重启
./webui.sh status     # 状态
./webui.sh logs       # 查看实时日志
```

React 控制台由 Flask 同源提供；首次部署或前端源码更新后，需先构建 `webui/frontend/dist`：

```bash
cd webui/frontend
npm ci
npm run build
cd ../..
```

本地热更新开发时，先在项目根目录启动测试实例 `python web.py --port 5100`，再启动 Vite：

```bash
cd webui/frontend
npm run dev -- --host 127.0.0.1 --port 5173
```

Vite 将 `/api/*`、`/login`、`/logout` 与 `/favicon.svg` 转发至 `5100`；访问 `http://127.0.0.1:5173/login` 登录后可在 Vite 地址使用热更新控制台。

账号管理页可补录或覆盖本地 ChatGPT 登录密码和 2FA 密钥。直接调用 `POST /api/accounts/<id>/password` 或 `POST /api/accounts/<id>/totp-secret` 时，首次补录传 `mode: "add"`，覆盖传 `mode: "replace"` 和 `expected_version`。版本取自账号列表的 `password_version` 或 `totp_version`。前置条件缺失或无效返回 HTTP 400。凭据状态变化或自动 2FA 任务处于排队、运行状态时，相应写入返回 HTTP 409。遇到冲突先刷新账号状态，再重新确认操作。


脚本默认启动 `http://127.0.0.1:5000`，日志写入 `logs/webui.log`，PID 写入 `run/webui.pid`。

可通过环境变量调整：

```bash
PORT=8000 OPEN_BROWSER=1 ./webui.sh start
HOST=0.0.0.0 PORT=5000 ./webui.sh restart
AUTH_CODE=你的授权码 ./webui.sh start
```

也可以直接前台启动：

启动：

```bash
python web.py --open-browser
```

默认地址：

```text
http://127.0.0.1:5000
```

可指定端口：

```bash
python web.py --port 8000 --open-browser
```

允许局域网访问：

```bash
python web.py --host 0.0.0.0 --port 5000
```

WebUI 侧栏“工作空间”的导航文字使用 16px 字号，导航项高度为 40px，桌面和移动侧栏保持一致。账号与邮箱池的内容宽度下拉框按最长选项文案预留空间，切换选项时宽度不变；表单与分页下拉框保留既定布局宽度。页面说明：

| 页面 | 功能 |
|---|---|
| 注册 | 设置注册数量、线程数，启动批量注册，查看任务和日志 |
| 账号 | 查看保留账号，表头与数据单元格使用横竖分隔线标明列宽和单元格边界；密码按完整明文预留宽度，默认显示固定掩码，展开后完整显示、不加省略号，明文与掩码即时切换、不做过渡动画，切换时列宽与按钮位置不变，点击明文可复制密码；搜索、邮箱来源、Codex 授权与操作状态、查活、套餐和注册日期筛选以等高紧凑控件直接平铺，宽屏同行、窄屏顺序换行；批量操作与复制导出按内容宽度紧凑排列，AT 导出格式标签与选择框水平放置；复制 token、补跑 Codex、批量删除账号 |
| Codex 授权 | 查看、下载、删除 `codex_accounts/` 凭证及管理导出记录 |
| 邮箱池 | 导入邮箱、筛选来源、标记可用/失败、删除邮箱 |
| 配置 | 修改运行配置并热加载，含 Codex、邮箱、代理、人工节奏等 |

### 注册邮箱与人工重试

自动任务在首次出口校验与设备预热均通过后、正式认证前才领取邮箱；之后跨轮持有，不重复领取，最终失败或停止只结算仍归本任务且无完整账号的占用。指定地址和人工预占地址不另领，纯地址文本不是领取证明。

「重试原邮箱注册」仅适用于有可核实持久化池领取记录、最终为 `failed` 且类别为 `network/unknown` 的注册任务。排队时原子认领原邮箱：`available` 保留回池次数，`failed` 恢复并清零；原条目停用、删除、已用、被占用、有完整账号或缺领取证据时拒绝，不改领新邮箱。重复提交复用同链活动子任务；批量逐项返回成功和冲突，冲突后刷新列表。临时邮箱、`account` 失败和无失败类别的 `stopped/cancelled` 不提供注册重试。已有完整账号仅按独立规则提供「补跑 Codex」。详见[失败与重试](doc/registration/09-failure-and-retry.md)。

### 线程数说明

- 注册线程数在每次点击「开始注册」时读取。
- 如果线程数和上次不同，新提交任务会使用新线程池。
- 旧线程池里已经排队/运行的任务会继续跑完，不会被强制取消。
- Codex 批量补跑每次都会按本次提交的补跑线程数创建独立线程池。

---

## CLI 使用方式

注册 1 个：

```bash
python main.py
```

批量注册 10 个，3 线程：

```bash
python main.py -n 10 --workers 3 --continue-on-fail
```

详细日志：

```bash
python main.py -n 1 --verbose
```

参数：

| 参数 | 说明 | 默认 |
|---|---|---|
| `-n, --count` | 注册数量 | 1 |
| `--workers` | 并发线程数 | 1 |
| `--delay` | 每次注册结束后的间隔秒数 | 0 |
| `--continue-on-fail` | 单个失败后继续 | False |
| `--verbose` | DEBUG 日志 | False |

---

## Codex 补跑

WebUI 账号页可单个或批量补跑 Codex。

CLI 单独补跑：

```bash
python tools/test_codex_oauth.py --email <已注册邮箱> --verbose
```

补跑会消耗：

- 1 次邮箱 OTP
- 1 个接码号码

补跑日志在：

```text
注册日志/codex-retry-邮箱.log
```

---

## 注册密码说明

[本地协议注册完整流程](doc/registration/README.md) 按 `run_registration()` 的实际分支说明新号注册、已有账号登录、半成品续建、回调与 2FA。排查失败或部分成功时，可从总览的场景索引跳到状态字段和邮箱结算规则。

注册如果遇到新版流程：

```text
/create-account/password
```

会自动设置密码。

密码来源：

1. 优先使用 `config/register.py`：

```python
REGISTER_PASSWORD = "你的固定密码"
```

2. 如果为空，自动生成 14 位强密码，包含大写、小写、数字、符号。

保存位置：

- 首次提交设密前按邮箱保存候选密码。设密被拒或结果未知时保留该值，同一邮箱的后续注册尝试复用它。
- 服务端确认设密成功后，立即将密码保存到 `extra_json.registration_password`。若后续任务进入已有账号登录分支且没有已确认密码，可按该分支的验密规则尝试候选密码，验密成功并保存账号时将其保存为正式密码。仅有中间凭据的记录不计入完整账号。
- 批次归档 `accounts/YYYYMMDD-.../注册成功账号.json` 的 `extra.registration_password`

注册按 `authorize` 最终落点区分新号和已有账号；`/email-verification` 以服务端会话信息为准。正常导航后仍无法识别时，本轮不提交密码或验证码，按现有整轮预算重试。若最终失败，查看任务日志中的 `authorize_landing_unknown` 和脱敏落点。详见[注册失败处理](doc/registration-failure-outcome.md#未识别的-authorize-落点)。

已有账号登录与已设密半成品续建仅接受 `password/verify` 返回 HTTP 200；任何非 200 都停止本次认证，不根据错误正文、继续地址或待发码标记转邮箱 OTP，也不自动重跑整轮。失败保留原响应供结构化分类，不一概称为密码错误；正式密码、候选密码、邮箱池状态及回池次数保持不变，候选密码不会因失败提升为正式密码。现有传输层仅对指定网络异常有界重试，不新增 HTTP 状态码重试。无可用密码或入口不支持密码时直接 OTP、验密成功后的 OTP / TOTP / 续建 / 个人选区仍保留。2FA 重认证和查活使用相同验密边界，沿用各自的外层失败处理，已有登录态及 2FA 部分成功规则不变。

注册、2FA 重认证与查活共用一次认证的步骤推进，但各自保留握手、验证方式、权限和重试预算。查活优先使用本地 AT 预热后的邮箱重认证；缺少 AT 或已有 TOTP 时走完整登录，沿用本地密码快照和原请求头画像。查活不设密、建档、绑定新因子或参与注册邮箱结算；仅明确账号不可用才标记 `deactivated`，其他认证失败为 `failed`。查活回调与会话读取各最多 3 次，仅临时网络失败可重试，回调成功后不会因读取失败重放。取得新 AT 后，在原会话关闭前只查询一次套餐，套餐失败不改变 `live`；会话由当前持有方在消费结束后释放，不在结果中传递活动连接。

首次保存候选密码后，提交设置请求前会以明文将该值记入注册日志。不要公开或转发该日志。OTP、TOTP secret、Cookie、Bearer token 不应记录。

注意：账号表里的 `password` 字段仍用于 Outlook 邮箱素材密码，不会被 OpenAI 注册密码覆盖。

---

## 重要配置文件

| 文件 | 说明 |
|---|---|
| `config/codex.py` | Codex OAuth、CPA 管理接口、接码平台 |
| `config/email.py` | 邮箱来源、OTP 轮询、QQ IMAP、域名邮箱、Cloudflare Worker 临时邮箱 |
| `config/proxy.py` | 代理池 |
| `config/register.py` | 默认邮箱、密码、显示名 |
| `config/twofa.py` | 2FA 开关 |
| `config/humanize.py` | 随机停顿/人工节奏 |
| `config/flow_trigger.py` | 注册成功后触发 Flow |
| `config/browser.py` | 协议模式浏览器指纹 |
| `config/openai_protocol.py` | OpenAI OAuth/Sentinel 参数 |

WebUI 配置页保存后会调用热加载；Codex、邮箱、代理、人工节奏等常用项可立即生效。

---

## 数据与产物

| 路径 | 内容 |
|---|---|
| `runtime.db` | SQLite 运行时权威数据：账号、任务和邮箱池状态 |
| `runtime_backups/` | 经完整性校验的滚动 SQLite 备份 |
| `用于注册的邮箱.txt/json` | 从 SQLite 生成的 Outlook 邮箱池兼容快照 |
| `用于注册的API邮箱.txt/json` | 从 SQLite 生成的通用 API 邮箱池兼容快照 |
| `注册成功的邮箱.txt/json` | 从 SQLite 生成的注册账号兼容快照 |
| `注册成功的token.txt` | 从 SQLite 生成的 ChatGPT access token 导出 |
| `accounts/` | 每次运行的批次归档 |
| `codex_accounts/` | Codex OAuth 凭证 JSON |
| `注册任务.json` | 从 SQLite 生成的 WebUI 注册任务兼容快照 |
| `注册日志/` | 注册任务日志、Codex 补跑日志 |
| `accounts_viewer.html` | 本地账号查看页 |

不要直接编辑上述 JSON/TXT 快照；运行时状态以 `runtime.db` 为准。服务启动时会执行 schema 和 `PRAGMA integrity_check`，数据库损坏时将拒绝以空数据启动。

管理命令必须使用项目虚拟环境运行，并在恢复数据库前停止 WebUI：

```powershell
.\.venv\Scripts\python.exe tools\runtime_storage_admin.py check
.\.venv\Scripts\python.exe tools\runtime_storage_admin.py backup --keep 7
.\.venv\Scripts\python.exe tools\runtime_storage_admin.py export
.\.venv\Scripts\python.exe tools\runtime_storage_admin.py restore runtime_backups\runtime-YYYYMMDD-HHMMSS.db
```

首次从旧文件迁移时，先停止 WebUI，再执行：

```powershell
.\.venv\Scripts\python.exe tools\migrate_runtime_storage.py `
  --database runtime.db `
  --accounts 注册成功的邮箱.json `
  --jobs 注册任务.json `
  --outlook-emails 用于注册的邮箱.json `
  --icloud-emails 用于注册的iCloud邮箱.json `
  --domain-emails 用于注册的域名邮箱.json
```

批次目录示例：

```text
accounts/20260709-10个-3线程/
├── 注册成功的邮箱.txt
├── 注册成功的token.txt
├── 注册成功整行.txt
└── 注册成功账号.json
```

---

## 常见问题

### 配置保存后没生效？

WebUI 配置页保存后会热加载。Codex 补跑线程启动前也会重新热加载一次配置。

如果你直接手改 `config/*.py`，CLI 进程需要重启；WebUI 建议在配置页修改。

### 出口 IP 不是日本时点到 Google 登录？

注册邮箱入口已改为只按 DOM 技术属性定位，并排除三方登录按钮。不会再靠按钮文字匹配“Continue”。

### Codex 显示 `Check your phone` 被误判失败？

已兼容：`Check your phone / Enter the verification code...` 会识别为手机验证码页，进入等待短信验证码流程。

### 手机 OTP 提交后日志曾显示失败，但后面成功？

已修复：提交手机 OTP 后会等待页面离开手机号流程或 callback，不再 3 秒后用旧页面文案误判失败。

### Codex 失败但注册成功怎么办？

账号会保存，Codex 状态会标记失败。可以在 WebUI 账号页点击补跑，或使用：

```bash
python tools/test_codex_oauth.py --email <邮箱> --verbose
```

### Cloudflare Worker 邮箱怎么配？

将 `EMAIL_SOURCE` 设为 `cloudflare`，并配置 `CLOUDFLARE_API_BASE` 等（见上文「Cloudflare Worker 临时邮箱」）。  
注意与 `cloudflare_domain`（QQ IMAP 转发）不是同一来源。

### 没有接码平台能注册吗？

可以。关闭：

```python
ENABLE_CODEX_AUTO = False
```

注册主流程不依赖接码，Codex 自动授权才需要。

---

## 项目结构

```text
.
├── main.py                         # CLI 入口
├── web.py                          # WebUI 入口
├── config/                         # 配置
│   ├── codex.py                    # Codex OAuth / CPA / 接码
│   ├── email.py                    # 邮箱来源/OTP
│   ├── proxy.py                    # 代理池
│   ├── register.py                 # 默认注册信息
│   └── ...
├── core/                          # 注册与认证代码；Sentinel 资源位于 openai/auth/sentinel/
│   ├── registration_service.py     # WebUI 注册线程池
│   ├── codex_oauth.py              # Codex 协议授权
│   ├── email_provider.py           # 邮箱来源调度
│   ├── cf_temp_mail_client.py      # Cloudflare Worker 临时邮箱
│   ├── sms_provider.py             # 接码平台
│   ├── account_export.py           # 保存账号/批次归档
│   ├── sqlite_store.py             # SQLite 事务、迁移和备份基础设施
│   └── db.py                       # 运行时数据访问与兼容导出
├── webui/
│   ├── app.py                      # Flask API
│   ├── config_editor.py            # 配置读写/热加载
│   └── templates/index.html        # 单页控制台
├── tools/
│   └── test_codex_oauth.py         # Codex 单独补跑
└── L_API.md                        # 本地 L 接码接口说明
```

---

## 使用建议

- 日常批量使用 WebUI，不建议直接同时开多个 CLI 进程。
- 注册线程数建议不超过可用代理数。

---

## 🙏 致谢

- [LINUX DO](https://linux.do) — 社区交流与用户反馈
- [CLIProxyAPI](https://github.com/router-for-me/CLIProxyAPI) — Codex OAuth 凭证格式参考
- [wreq](https://github.com/0x676e67/wreq) — 底层 HTTP 库，提供 TLS 指纹与 HTTP/2 模拟能力

---

## License

MIT
