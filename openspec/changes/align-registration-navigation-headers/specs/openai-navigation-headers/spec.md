# Spec Delta

## Purpose

规范 Auth 与 ChatGPT 文档导航的完整媒体类型协商，明确共享导航头的适用范围及与 fetch 的隔离边界，使请求字段能够通过出站请求核验，同时不引入额外请求或改变现有业务流程。

## ADDED Requirements

### Requirement: 文档导航发送完整的 Accept 媒体类型列表

系统向 Auth 或 ChatGPT 发起文档导航时，`Accept` MUST 为 `text/html,application/xhtml+xml,application/xml;q=0.9,image/jxl,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7`。使用同一导航模板的其他业务入口 SHALL 继承此值，不按注册分支复制媒体类型列表。该字段调整 MUST NOT 增加导航请求或改变现有目标地址。

#### Scenario: Auth 授权与发码导航使用完整列表

- **WHEN** 注册流程发起 OAuth authorize 导航或设置密码后的发码导航，并跟随服务端实际返回的 Auth 重定向
- **THEN** 每次文档导航的 `Accept` 均为上述完整值，`image/jxl` 位于 `application/xml;q=0.9` 与 `image/avif` 之间
- **AND** 其他媒体类型的顺序和权重不变，不增加原流程之外的请求

#### Scenario: callback 与实际首页落地使用完整列表

- **WHEN** OAuth 回调进入 ChatGPT callback，且服务端通过重定向将导航引向首页
- **THEN** callback 与实际首页 GET 的 `Accept` 均为上述完整值
- **AND** 系统只跟随已返回的跳转，不为对齐字段额外请求首页

#### Scenario: 共享导航消费者继承相同媒体类型

- **WHEN** 预热、查活、2FA 重认证或 Codex OAuth 通过相同导航模板发起文档请求
- **THEN** 该文档请求使用上述完整 `Accept`，不为这些入口另设媒体类型列表
- **AND** 各入口原有来源、Client Hints、Priority 和用户激活头策略不因 `Accept` 调整而变化

### Requirement: 导航 Accept 不传播到 fetch 请求

系统的 JSON/XHR、NextAuth 与 Sentinel fetch 请求 MUST 保持各端点原有的 `Accept`，MUST NOT 因导航媒体类型调整而继承文档导航列表。

#### Scenario: session 与 Sentinel fetch 保持原有内容协商

- **WHEN** 同一会话在文档导航前后发起 `GET /api/auth/session` 或 Sentinel `/req`
- **THEN** 两者的 `Accept` 仍为 `*/*`，不附加 `image/jxl` 或 HTML 导航列表

#### Scenario: Auth JSON 保持端点的 Accept 契约

- **WHEN** 同一会话发起密码提交、OTP 验证、账号创建或其他 Auth JSON 请求
- **THEN** 各请求保持原有端点约定的 `Accept`，不使用文档导航的媒体类型列表
