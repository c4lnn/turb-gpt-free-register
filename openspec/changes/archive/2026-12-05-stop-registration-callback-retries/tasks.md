## 1. 注册收尾

- [x] 1.1 在 `_finalize_registration_session()` 中只执行一次应用层回调导航，保留逐跳参数及 HTTP 错误检查。回调普通异常使用带原始异常链的阶段错误。通过连接重置、HTTP 403 和 HTTP 502 用例验证，回调失败后没有重放、退避、熔断重置或 session 读取，失败分类仍为 `unknown`。
- [x] 1.2 回调成功后保留一次 `post_auth` 等待和独立的 session 重试。通过临时失败、缺少 token、首读成功及 5 次尝试耗尽用例验证，回调只执行一次，session 原退避和请求头保持契约，耗尽时报告 session 阶段失败。
- [x] 1.3 更新 `tests/test_registration_pipeline.py` 的收尾行为断言。运行该文件中注册收尾和相关调用方用例，覆盖空继续地址、停止信号和重定向超限。运行 `tests/test_wreq_session.py` 中请求发出后连接中断的用例，确认连接重置的传输层行为沿用既有契约。

## 2. 现行文档

- [x] 2.1 同步 `doc/registration-password-flow-summary.md`、`doc/registration-2fa-oss-comparison.md` 和 `doc/registration-failure-outcome.md` 中的注册收尾说明。检查 `README.md`、`doc/` 和 `openspec/specs/` 的相关引用，核对现行文档区分回调导航一次、session 最多尝试 5 次与单跳传输层重试，验证涉及的源码链接仍指向对应行为。
