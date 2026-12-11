# Design

## Context

动机与对外行为见 `proposal.md` 和 `specs/openai-totp-enrollment/spec.md`。实现集中在共享激活函数，但其异常会影响三条绑定路径及 pending secret 的处理，因此需要明确错误交接与凭据边界。

现有维护点：

- `core/openai/account/account_export.py:756–784`：`_activate_totp()` 生成 TOTP 并提交激活；非 200 分支调用 `raise_for_status()` 后仍可能执行 `return True`，没有读取响应 JSON。
- 同文件 `817–834`、`880–902`、`982–989`：注册同会话绑定、独立任务的现有 AT 尝试、重认证后的绑定均调用该函数，且均不检查其布尔返回值；成功继续诊断并返回 secret，异常才进入各自的失败处理。
- 同文件 `787–808`：激活后复核对普通异常只记录脱敏诊断，对未启用结果只告警；`StopRequested` 单独上抛。
- `core/openai/register/registration_flow.py:298–336`：注册快路径普通失败后，存在已保存密码时使用同代理的新会话，先绑定服务端设备再重认证；pending secret 可在远端已启用的恢复流程中提升。持久化失败不转慢路径。
- `tests/test_account_export_twofa.py` 已覆盖早落盘、旧 AT 优先、重认证、脱敏诊断与停止；`tests/test_registration_pipeline.py` 已覆盖快慢路径、pending 恢复、AT 保留和部分成功；`tests/test_request_header_consumers.py` 已覆盖共用请求头、请求体以及空 JSON 激活响应的既有接受行为。
- `doc/registration-2fa-flow-summary.md` §1、§3 与 `doc/registration-2fa-oss-comparison.md` §7 描述本地绑定判定。`10087` 是该捕获中的成功响应证据，其 `success=true` 不能扩展为其他状态或所有响应的契约。

主规范中，`account-totp-management` 只管理本地手工密钥，`openai-registration-2fa-headers` 只管理请求头，`registration-failure-outcome` 管理注册任务结算。因此用 `openai-totp-enrollment` 承载共享远端绑定判定，不扩张这些既有能力的职责，也不改变尚未归档变更已实施的请求头及登录规则。

## Goals / Non-Goals

**Goals:**

- 在唯一共享维护点明确拒绝所有非 200，保留既有 HTTP 错误的原始响应，并使原本不触发通用 HTTP 错误的状态也能被上层发现。
- 不改变已确认的 HTTP 200 接受规则、pending secret 生命周期和三条入口的失败编排。
- 使用真实 HTTP 响应语义和调用方可见结果验证边界，避免仅把激活函数替换为一个会抛错的桩来宣称漏判已修复。

**Non-Goals:**

- 不校验响应 JSON `success`，不以 JSON 解析成功、字段存在或字段为真作为门槛。
- 不改变 enroll 或 `mfa_info` 的状态判定，不重构 2FA 编排、公开签名、返回类型或配置。
- 不新增激活重试、同会话失败后补查、端点或正常成功路径请求；传输层重试、自动重定向、头字段及请求体保持原契约。

## Decisions

### 1. 在共享激活函数中补齐异常，而不是返回 False

`_activate_totp()` 继续在 HTTP 200 返回 `True`。非 200 分支先沿用 `raise_for_status()`，使 4xx / 5xx 的原异常及其 `response` 不被替换；该检查正常返回时，再显式抛出 `requests.exceptions.HTTPError` 并附上原 `response`，覆盖 201、204 及实际返回的 3xx。

`HTTPError` 来自项目已有的 `requests` 依赖，补到当前异常导入即可，不建立新的异常层级或共用包装器。新增异常消息只包含激活阶段和状态码，不拼接响应正文、请求头或凭据。

选择异常而非 `False`，是因为现有调用方忽略布尔返回值；仅返回 `False` 仍会继续复核、返回 secret，无法修复错误的绑定成功结果。上层现有异常处理已经提供所需交接，不需要改写调用方编排。

### 2. 仅判定传输层实际交付的响应

状态码守卫作用于 `session.post()` 返回的响应，不介入传输层的自动重定向或重试。测试中的最终 301、302、303、307、308 必须被拒绝；若传输层已经按既有策略跟随中间重定向，则仍以交付给激活函数的响应为准。

由此避免把“拒绝收到的非 200”误实现为禁止所有中间重定向，或通过新增 `allow_redirects` 参数改变现有请求语义。

### 3. HTTP 200 继续不解析正文

不调用响应 JSON 来决定激活是否通过。空正文、非 JSON、非对象 JSON、缺少 `success`、`success: true` 与 `success: false` 均沿用 HTTP 200 的本地接受结果。

这是保留已确认的接受规则，而非将单次捕获的 `success=true` 设为服务端永久契约。它也意味着明确的 `success: false` 不会被当前规则识别为业务失败；文档必须直接说明这一边界，不能把 HTTP 200 描述成远端 TOTP 状态的充分证明。

### 4. 由入口维持现有回退和 pending secret 恢复

- 注册同会话绑定失败：异常交给 `_setup_registration_totp()`，由其判断已保存密码等条件并沿原规则创建同代理的新会话，初始化服务端设备、重认证、确认是否已启用以及恢复 pending secret。
- 独立任务的现有 AT 尝试失败：交给 `setup_2fa()` 当前的异常分支，清理该阶段的本地熔断并进入既有重认证。
- 重认证后绑定失败：继续向任务调用方上抛，不返回候选 secret 作为已完成的绑定，也不因新守卫清空已保存的 pending secret 或已交付的新 AT。

激活函数自身不增加业务重试或状态查询。注册账号已保存但要求的绑定最终未完成时，维持原部分成功结算；不能把新的非 200 失败扩展为账号注册失败、邮箱回池或凭据删除。

### 5. 成功后复核仍是诊断

`_verify_mfa_after_activation()` 不改为第二道成功门槛：报告未启用、普通 HTTP 错误或普通网络错误都只作诊断，不推翻已接受的 HTTP 200。停止信号继续上抛，不增加 catch-all 或自动重认证。

正常成功路径仍是既有的激活调用及诊断调用；新识别出的非 200 可能触发现有慢路径，这属于本次预期变化，不承诺所有失败路径的总请求数不变。

### 6. 用定向测试覆盖状态矩阵及三个消费者

所有新增用例使用固定输入和内存响应，不访问真实站点、邮箱或代理，不等待真实 TOTP 时间窗口。TOTP 码使用当前测试的确定性替换方式；状态判断使用 `requests.Response` 或具备相同 HTTP 错误语义的现有测试辅助对象。

| 范围 | 必须运行的输入或路径 | 可见结果 |
| --- | --- | --- |
| 激活非错误状态漏判 | 201、204、301、302、303、307、308 | 均抛出带原响应和状态码的激活异常，不能返回成功 |
| 既有 HTTP 错误 | 400、401、403、429、500、502 | 原 HTTP 错误及响应关联保留，不被通用错误覆盖 |
| HTTP 200 正文 | 空正文、非法 JSON、非对象 JSON、空对象、`success: true`、`success: false` | 仍接受激活；调用方可以按现有规则返回 secret，不因正文进入失败回退 |
| 注册快路径 | 实际激活函数收到代表性的非 200 | 进入既有慢路径；恢复远端已启用的 pending secret 时不重复 enroll；无法完成时保持部分成功 |
| 独立旧 AT 尝试 | 实际激活函数收到代表性的非 200 | 不返回该尝试的绑定成功结果，进入既有重认证 |
| 重认证后绑定 | 实际激活函数收到代表性的非 200 | 异常交给调用方，pending secret 和已交付新 AT 不被错误清除或当作正式绑定 |
| HTTP 200 后诊断 | 未启用、普通异常、停止 | 前两项不推翻接受结果；停止上抛，不返回普通成功 |

状态矩阵在共享函数处完整覆盖；三条入口各用代表性漏判状态覆盖实际消费链，不展开状态码与入口的笛卡尔积。复用既有场景和断言，新增测试必须断言异常、返回密钥、持久化状态或任务终态，不能只断言内部方法被调用。

所有实现、测试和文档完成后，统一运行一次：

```bash
PYTHONPATH=tests ./.venv/Scripts/python.exe -m unittest -q test_account_export_twofa test_registration_pipeline test_request_header_consumers
openspec validate require-http-200-for-totp-activation --strict
```

### 7. 同步当前行为描述及证据边界

更新 `doc/registration-2fa-flow-summary.md` §1、§3 与 `doc/registration-2fa-oss-comparison.md` §7 的成功/失败说明和直接相关源码引用，分别写清严格 HTTP 200、不校验 JSON `success`、普通诊断失败不改判，以及失败由所属入口处理；不把所有入口都描述为一定进行注册慢路径。

抓包 `10087` 的响应字段继续作为该样本的证据，不据此断言其他状态已被浏览器或本地实测。根 `README.md` 和 `doc/registration-password-flow-summary.md` 已检查，当前仅概述/链接 2FA 流程而未定义激活状态或 `success` 判定，无需为此次守卫增加重复说明。

## Risks / Trade-offs

- **非 200 实际已触发远端激活** → 本地拒绝该响应不代表远端未生效；保持 pending secret，不自动重放原激活，交由现有重认证与已启用恢复路径处理。
- **HTTP 200 正文包含业务失败仍被接受** → 这是明确保留的边界；文档标明不检查 `success`，不得把本次状态码收紧描述为完整业务成功验证。
- **新 HTTP 错误丢失结构化信号或泄漏凭据** → 4xx / 5xx 保留原异常；补建的异常携带原响应，消息仅写阶段和状态码，不输出正文或敏感头。
- **测试用桩代替真实激活掩盖漏判** → 状态矩阵与入口代表性用例必须让实际激活函数消费对应响应，并断言任务/密钥结果。
- **回退路径增加请求** → 只维持原入口回退，不在激活函数新增请求；文档仅承诺正常成功路径不增加请求。

## Migration Plan

无配置、依赖或数据库迁移。实现、直接受影响的测试和两份现行文档作为同一变更发布；不改动主规范中既有请求头、登录或任务结算规则。回滚时一并回滚状态码守卫、对应测试和文档，不清空 formal/pending secret、AT 或邮箱池状态。
