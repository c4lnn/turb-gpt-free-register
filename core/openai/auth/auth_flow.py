"""单次认证推进。借用业务会话，不拥有账号存储、业务结算或会话释放。"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable

from core.infra.job_context import check_stop_requested
from core.openai.auth import openai_auth as auth


class AuthPurpose(Enum):
    REGISTRATION = "registration"
    TWOFA_REAUTH = "twofa_reauth"
    LIVENESS = "liveness"


class AuthEntry(Enum):
    REGISTRATION = "registration"
    TWOFA_REAUTH = "twofa_reauth"
    LIVENESS_REAUTH = "liveness_reauth"
    LIVENESS_LOGIN = "liveness_login"


class AuthFlowError(RuntimeError):
    def __init__(self, message: str, stage: str = "auth_transition", category: str = "auth_step_unknown"):
        super().__init__(message)
        self.stage = stage
        self.category = category


@dataclass
class AuthContext:
    session: object = field(repr=False)
    email: str = field(repr=False)
    purpose: AuthPurpose
    entry: AuthEntry
    state: dict | None = field(default=None, repr=False)
    callback_referer: str = field(default="https://auth.openai.com/", repr=False)
    password: str = field(default="", repr=False)
    processed_steps: set[str] = field(default_factory=set)
    verified_steps: set[str] = field(default_factory=set)
    stage: str = "initialize"
    _started: bool = field(default=False, init=False, repr=False)


Step = Callable[[AuthContext], dict]


@dataclass(repr=False)
class AuthActions:
    initialize: Step | None = None
    password: Step | None = None
    otp: Step | None = None
    totp: Step | None = None
    workspace: Callable[[AuthContext], dict | None] | None = None
    set_password: Step | None = None
    profile: Step | None = None
    observe: Callable[[AuthContext], None] | None = None
    finalize: Step | None = None


@dataclass(frozen=True)
class AuthResult:
    session_info: dict = field(repr=False)
    verified_steps: frozenset[str] = frozenset()

    @property
    def access_token(self) -> str:
        return str(self.session_info["accessToken"]).strip()


_ENTRY_PURPOSE = {
    AuthEntry.REGISTRATION: AuthPurpose.REGISTRATION,
    AuthEntry.TWOFA_REAUTH: AuthPurpose.TWOFA_REAUTH,
    AuthEntry.LIVENESS_REAUTH: AuthPurpose.LIVENESS,
    AuthEntry.LIVENESS_LOGIN: AuthPurpose.LIVENESS,
}
_ALLOWED_STEPS = {
    AuthEntry.REGISTRATION: frozenset(("set_password", "password", "otp", "totp", "profile", "workspace", "callback")),
    AuthEntry.TWOFA_REAUTH: frozenset(("password", "otp", "workspace", "callback")),
    AuthEntry.LIVENESS_REAUTH: frozenset(("otp", "workspace", "callback")),
    AuthEntry.LIVENESS_LOGIN: frozenset(("password", "otp", "totp", "workspace", "callback")),
}


def _prioritize_password(state: dict, password: str) -> bool:
    if not password:
        return False
    if auth.get_auth_step(state) == "password":
        return True
    source = state.get("classification_source")
    if source == "landing_url":
        return "/log-in" in str(state.get("continue_url") or "").lower()
    if source != "client_auth_session_dump":
        return False
    methods = state.get("login_methods")
    if isinstance(methods, list) and methods:
        return any(
            str(item.get("type") if isinstance(item, dict) else item).strip().lower() == "password"
            for item in methods
        )
    return "password" in (state.get("login_method_types") or [])


def _next_step(ctx: AuthContext) -> str:
    state = ctx.state
    step = auth.get_auth_step(state)
    if ctx.entry is not AuthEntry.REGISTRATION:
        return step
    if ctx.processed_steps:
        return "set_password" if step == "password" and "set_password" in ctx.processed_steps else step
    # 注册分类是入口证据：passwordless_signup 也必须先设密，不能直接消费 OTP。
    if state.get("kind") == "new_password" and state.get("step") == "password":
        if step == "unknown" and auth.get_auth_step({"page": state.get("page")}) != "unknown":
            return "unknown"
        return "set_password"
    if state.get("kind") != "existing":
        return step
    if step == "unknown" and state.get("classification_source") == "landing_url":
        page_step = auth.get_auth_step({"page": state.get("page")})
        if page_step == "unknown" and state.get("step") in ("password", "otp"):
            step = state["step"]
    if step in ("password", "otp") and _prioritize_password(state, ctx.password):
        return "password"
    return "otp" if step == "password" and not ctx.password else step


def run_auth_flow(ctx: AuthContext, actions: AuthActions) -> AuthResult:
    """已有本轮状态与初态获取互斥；失败及停止原样传播，不产生半成功结果。"""
    if _ENTRY_PURPOSE.get(ctx.entry) is not ctx.purpose:
        raise AuthFlowError("认证入口与业务目的不匹配", "initialize")
    if ctx._started or (ctx.state is None) == (actions.initialize is None):
        raise AuthFlowError("单次认证必须且只能提供一种初态来源", "initialize")
    ctx._started = True
    check_stop_requested()
    if actions.initialize is not None:
        ctx.state = actions.initialize(ctx)
    if not isinstance(ctx.state, dict):
        raise AuthFlowError("认证初态结构无效", "initialize")
    if actions.observe is not None:
        actions.observe(ctx)

    while True:
        check_stop_requested()
        step = _next_step(ctx)
        ctx.stage = step
        if step not in _ALLOWED_STEPS[ctx.entry] or step in ctx.processed_steps:
            stage = step if step != "unknown" and step not in _ALLOWED_STEPS[ctx.entry] else "auth_transition"
            raise AuthFlowError("服务端后续认证步骤未知、冲突、重复或不受入口支持", stage)
        ctx.processed_steps.add(step)
        action = getattr(actions, step, None)
        if step == "workspace":
            state = action(ctx) if action is not None else None
            if state is not None:
                ctx.state = state
                continue
            # 通用选区属于回调导航；不重新判定同一 workspace 状态。
            step = "callback"
            if step in ctx.processed_steps:
                raise AuthFlowError("OAuth 回调已启动", "callback")
            ctx.processed_steps.add(step)
        if step == "callback":
            ctx.stage = "callback"
            check_stop_requested()
            if not auth.get_auth_continue_url(ctx.state):
                raise AuthFlowError("缺少 continue_url，无法完成 OAuth 回调", "callback")
            if actions.finalize is None:
                raise AuthFlowError("认证缺少会话收尾操作", "callback")
            info = actions.finalize(ctx)
            ctx.stage = "session"
            if not isinstance(info, dict) or not str(info.get("accessToken") or "").strip():
                raise AuthFlowError("本次认证未取得非空 accessToken", "session")
            return AuthResult(info, frozenset(ctx.verified_steps))
        if action is None:
            raise AuthFlowError("认证步骤缺少入口操作", step)
        ctx.state = action(ctx)
        if step in ("password", "otp", "totp"):
            ctx.verified_steps.add(step)
        if actions.observe is not None and step in ("password", "otp"):
            actions.observe(ctx)
