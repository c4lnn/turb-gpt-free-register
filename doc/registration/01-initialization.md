# 01 初始化与任务准备

[返回总览](README.md) · [下一阶段：认证入口](02-authentication-entry.md)

一次调用对应一个邮箱，允许多轮尝试。看到同一任务创建多个会话时，先区分**整轮重试**和认证完成后 [2FA 单独重认证](07-two-factor-auth.md)。只有前者会重新经过本页的单轮入口。

```text
CLI 输入 / 后台参数 --> 固定目标国家，保留指定地址或原邮箱预占
  +-- 本轮：恢复业务进度 --> 复核已有占用 --> 新会话 --> 出口国家校验
        +-- 国家不符且有替代路由、校验额度 --> 关闭会话，换路由，仍属本轮
        +-- 匹配 --> 设备预热 --> 首次需要时领取邮箱 --> 复核归属 --> 正式认证
        +-- 业务可重试且两项预算均有剩余 --> 关闭会话，保留邮箱，等待下一轮
        +-- 结束或停止 --> 关闭会话，仅结算真实占用
```

## 输入由谁准备

| 入口 | 邮箱 | 资料与结果 |
| --- | --- | --- |
| [CLI](../../main.py) 的 `prepare_registration_inputs()`、`run_one_batch_item()` | 先读 `REGISTER_EMAIL`；手动模式缺失时询问，自动模式允许留空 | 读取 `REGISTER_NAME`；缺失时自动模式生成、手动模式询问。生成生日，传递批次目录；准备异常转换为失败结果 |
| [后台](../../core/openai/register/registration_service.py) 的 `_run_one_job()` | 仅启动仍为 `pending` 的任务。绑定任务上下文并标为 `running`，准备参数后优先用任务已有邮箱，否则用配置邮箱 | `_prepare_registration_args()` 对空白或占位名称生成显示名，生成生日。手动模式未配置邮箱会在准备阶段报错。自动领取后用回调更新任务邮箱 |
| 直接调用 `run_registration()` | 有非空地址就使用；空地址且 `USE_EMAIL_SERVICE` 关闭时抛错 | 调用者传入姓名，可提供生日、代理、邮箱验证码、批次目录和领取回调。未提供生日时在单轮内生成 |

## 哪些状态属于任务

1. 入口创建 `progress`，初始 `account_kind=unknown`、`auth_step=initialize`。后台通过 [任务上下文](../../core/infra/job_context.py) 保存当前进度的引用；发生停止时也能读取当时的状态。
2. 启动时读取并校验 [`REGISTRATION_IP_COUNTRY`](../../config/proxy.py)，缺键默认 `BR`，显式非法值在取邮前失败。`registration_ip_country` 与 `country_check_attempts` 属于任务：最多三次初始出口观测，观测异常也计数，整轮重试不清零。注册采用目标国家默认语言和时区，通用手动画像不覆盖该选择。
3. 任务外层持有邮箱；空地址且启用邮箱服务时，首次完整预检成功后才调用 [`acquire_email()`](../../core/mail/email_provider.py)，登记领取事实，再通知 `on_email_acquired`。取邮或绑定失败直接结束并关闭会话，不换邮箱、不另起整轮。领取成功而回调失败仍按已取得的真实占用收尾；未领取不做池操作或临时邮箱清理。
4. 读取 [总轮次配置](../../config/openai_protocol.py)，首次算一轮，至少一轮。国家不符在预检内有限换路由，不额外消耗业务轮次；普通业务重试同时受整轮剩余和三次国家校验剩余限制。前两次不符、第三次匹配时仍可完成本轮，但本轮之后的失败不能再新建会话；三次不符则以 `registration_country_mismatch / unknown` 结束。轮间检查停止，不重领邮箱或继承旧失败类别。

## 每轮重新建立什么

| 阶段 | 本地动作 | 失败或跳过条件 |
| --- | --- | --- |
| 恢复进度 | 复用同一字典，清除前轮的分类、认证、密码提交、写入、保存和 2FA 进度；局部账号 ID 重新开始 | 不删除之前已持久化的候选密码或账号记录。见 [字段表](10-state-reference.md) |
| 识别占用 | `_prepare_persisted_email_registration()` 按 Outlook、通用 API、域名、iCloud 查池记录。`registering` 须属于当前任务；直接调用只接受无后台归属的占用。`used` 只允许随后明确识别为已有账号 | 找不到记录不强制入池；其他状态在初始化阶段失败。认证前再次复核，原占用失效立即停止，不改领 |
| 创建会话 | 创建 [`BrowserSession`](../../core/openai/transport/session.py)，按本轮代理参数选路；设备上下文、Cookie 和熔断状态不跨轮复用，重置认证导航上下文 | 构造失败进入单轮异常处理。代理相同不意味着会话相同 |
| 辅助预检 | [`registration_preflight()`](../../core/openai/register/registration_preflight.py) 通过 `GET /cdn-cgi/trace` 校验有效 IP、受支持国家与目标一致，再以有界 `GET /api/auth/csrf` 预热设备状态 | 未匹配不预热；固定路由、直连或无替代候选时不凑次数、不擅自改路。换路由后实测 IP 重复仍计一次。预检不带邮箱，不发验证码；设备预热重试不重复国家观测 |

预检通过后在**同一轮会话**进入 [正式 CSRF 与登录导航](02-authentication-entry.md)。辅助预热和正式 CSRF 可访问相同路径，作用不同：后者的返回值才传给 signin。

## 返回、重试与释放

`_run_registration_round()` 用 `finally` 关闭已构造的会话，无论成功、异常还是停止。普通失败由单轮返回资格，外层判断剩余预算；停止异常向调用方传播。等待、最终邮箱归属和后台收尾见 [09](09-failure-and-retry.md)。关闭会话不等于释放池中邮箱。

**核对依据**：[注册编排](../../core/openai/register/registration_flow.py) 的 `run_registration()` 和 `_run_registration_round()`；[管道测试](../../tests/test_registration_pipeline.py) 的 `test_unknown_then_success_keeps_one_claim_and_only_last_result` 检查同一邮箱、不同会话和最终进度，`test_unclassified_round_does_not_inherit_new_account_kind` 检查下一轮初始化失败时不会沿用新号分类。
