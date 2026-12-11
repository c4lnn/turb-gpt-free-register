# Tasks

各组同时落实实现、对应测试和文档；全部修改完成后统一执行第 4 组验证。本清单不包含真实站点注册、查活或重认证操作。

## 1. 导航 Accept 对齐

- [x] 1.1 修改 `core/openai/transport/session.py` 的 `_attach_navigation_headers()`，仅在现有列表的 `application/xml;q=0.9` 与 `image/avif` 之间加入 `image/jxl`，不增加开关、分支模板或网络调用。验收：Auth 与 ChatGPT 两类导航输出均精确符合 `openai-navigation-headers` 的完整值，其他媒体类型、顺序和权重不变。
- [x] 1.2 更新 `tests/test_session_navigation_headers.py`、`tests/test_request_header_consumers.py` 和直接受影响的 Auth 导航调用方断言。验收：实际请求覆盖 Auth 授权/发码导航、callback 与实际首页落地，导航使用完整列表；标准与既有登录头画像保持各自其他字段策略，session、Sentinel 和 Auth fetch 不继承导航列表，同一请求序列不新增页面访问。
- [x] 1.3 同步 `doc/registration-password-flow-summary.md` 与 `doc/registration-2fa-oss-comparison.md` 的导航头说明，检查根 `README.md` 的相关引用。验收：完整值和共享导航适用范围明确，附全新号 `18425/18900/19353`、续建 `7418/8251`、登录 `8952/9680`、选区登录 `4394/5582` 的对应证据；不将前置预热纳入主链审计，不声称画像或真实站点已全量对齐。

## 2. 注册回调 Referer 收口

- [x] 2.1 在 `core/openai/register/registration_flow.py` 的 `_finalize_registration_session()` 内固定向共享收尾传入 `https://auth.openai.com/`；移除该 helper 的 `callback_referer` 参数及全部调用实参，清理注册编排中仅供该参数使用的落页变量和赋值，调整共享登录的注册 finalize 适配器。验收：两类新号、已有账号、获准续建及个人选区后的注册收尾均进入同一根来源策略；共享登录的来源数据、共享回调默认值、查活及 2FA 慢路径来源均未改变，不保留兼容参数。
- [x] 2.2 更新 `tests/test_registration_pipeline.py` 中既有页面来源和 helper 调用的旧断言，并在 `tests/test_request_header_consumers.py`、`tests/test_account_export_twofa.py`、`tests/test_account_liveness.py` 的相关回归中核验入口隔离。验收：从实际出站请求证明 `new_password`、`new_passwordless`、已有账号密码/邮箱 OTP/TOTP、`post_signup`/`onboarding` 续建、明确个人选区及回调内 workspace HTTP 200 后的 callback/落地导航均为 Auth 根来源；覆盖直接 callback 与 Auth 中转，只有实际重定向要求时才访问首页；选区 POST 保持自身来源，session 保持 ChatGPT 根来源，查活和 2FA 慢路径保留各自输入来源，其他头策略及原有失败阻断行为不变。根据新契约调整过时测试名，不保留断言旧来源的测试。
- [x] 2.3 同步三份流程文档 `doc/registration-password-flow-summary.md`、`doc/registration-2fa-flow-summary.md`、`doc/registration-2fa-oss-comparison.md` 中的回调表格和来源说明，检查根 `README.md` 及其他现行文档的同义描述。验收：注册入口全部分支统一根来源，查活与慢路径的来源策略仍独立；保留 `19353/8251/9680/5582` 的 callback 与首页证据，将额外 Auth 中转、回调内选区等未被这些样本覆盖的情况明确为本地契约，不增加请求或改写已确认的其他规则。

## 3. session 四项头差异保留说明

- [x] 3.1 在上述三份文档的 session/辅助来源说明中同步列明：续建 NetLog `9475 GET /api/auth/session` 带 `Cache-Control: no-cache`、`Pragma: no-cache`，以及值均为 `/api/auth/session` 的 `x-openai-target-path`、`x-openai-target-route`；本地 `fetch_session()` / NextAuth 头未显式构造这四项，自动 target 规则不覆盖 `/api/auth/*`。验收：差异旁附 `core/openai/account/account_export.py:318–338`、`core/openai/transport/session.py:784–792, 930–952` 或实施后的准确行号，明确本次不改这四项头及 session 流程；`9475` 仅作辅助来源，首个对应鉴权消费者为 `9931 mfa_info`，不补入其他捕获的注册主链，不将源码构造或内容匹配当作本地实发与线上接受证明。

## 4. 集成验证

- [x] 4.1 最后一次源码、测试和文档修改后，运行 `PYTHONPATH=tests ./.venv/Scripts/python.exe -m unittest -q test_session_navigation_headers test_request_header_consumers test_openai_auth_registration_flow test_registration_pipeline test_account_export_twofa test_account_liveness test_registration_preflight test_chatgpt_auth_context`。验收：定向测试全部通过，覆盖两份增量规范的导航、分支、选区与来源隔离场景；保留原有回调只启动一次、错误阻断 session、停止处理和重定向上限回归，不运行整套测试或真实账号操作。
- [x] 4.2 运行 `openspec validate align-registration-navigation-headers --strict`，确认两份 delta 与 proposal 的能力路径对应，检查根 `README.md` 和 `doc/` 的相关现行描述已完成同步。验收：严格校验通过，实施任务均有实际交付和验证结果；报告列出执行的定向检查及真实结果，不将未运行的线上验证记为通过。

## Workflow follow-up

- 后续获准同步或归档时，按 `share-existing-account-login-flow` → `align-registration-header-exceptions` → 本变更的顺序同步规范，保留共享登录、个人选区、选区低熵、passwordless 发码 trace 排除和新号回调 `Sec-Fetch-User` 要求；本次不执行同步或归档。
