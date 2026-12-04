"""插件配置读取与白名单规整。

AstrBot 的插件配置来自 WebUI 生成的 ``_conf_schema.json``；WebUI 对 ``text``
类型字段一律以字符串保存，多行内容里也常出现中文逗号、多余空格。这里统一做
归一化，保证畸形取值不会进入查询与推送链路，同时把「被丢弃的取值」暴露给
调用方，避免管理员以为配置已生效却查不到数据。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional

DEFAULT_BASE_URL = "https://glol.rcpd.cc"
DEFAULT_TIMEOUT = 10
DEFAULT_CACHE_SECONDS = 30
DEFAULT_POLL_SECONDS = 120
MIN_POLL_SECONDS = 30
DEFAULT_PUSH_LIMIT = 5
DEFAULT_FEEDBACK_CHARS = 300
DEFAULT_FORMAT_STYLE = "plain"
DEFAULT_PREFIX = "网上桂林"

# 群标识：OneBot 是纯数字群号，QQ 官方适配器是字母数字 openid。
# 统一允许 3-64 位 [A-Za-z0-9_-]；URL / UMO（含冒号）会被丢弃。
_GROUP_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{2,63}")
_SPLIT_RE = re.compile(r"[,\s、，；;\n]+")
_UMO_RE = re.compile(r"^[^:\s]{1,128}:(?:FriendMessage|GroupMessage|OtherMessage):\S{1,256}$")

# 反馈状态里值得推给群的白名单默认值：新提交与「需要补充信息」。
DEFAULT_PUSH_STATUSES = ("submitted", "need_info")
KNOWN_STATUSES = frozenset(
    {
        "draft",
        "submitted",
        "approved",
        "queued",
        "modelling",
        "reviewing",
        "live",
        "resolved",
        "need_info",
        "rejected",
        "duplicate",
        "unbanned",
        "upheld",
    }
)


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off"}:
            return False
    return default


def _as_int(value: Any, default: int, minimum: Optional[int] = None) -> int:
    try:
        if value is None or value == "":
            return default
        result = int(value)
    except (TypeError, ValueError):
        return default
    if minimum is not None and result < minimum:
        return minimum
    return result


def _as_list(value: Any) -> List[str]:
    """把 WebUI 的 text 字段解析为去空、去重列表。"""
    if isinstance(value, (list, tuple)):
        items = [str(item) for item in value]
    elif isinstance(value, str):
        items = _SPLIT_RE.split(value)
    else:
        return []

    result: List[str] = []
    for item in items:
        stripped = item.strip().strip("\"'")
        if stripped and stripped not in result:
            result.append(stripped)
    return result


def normalize_group_ids(value: Any) -> List[str]:
    """解析群号白名单，只保留形状合法的群标识。

    管理员常把会话串、带前缀的群号或说明文字一起粘进配置；这些取值进入白名单
    会让「本群未授权」变成难以排查的谜题，因此这里直接丢弃，并由
    :func:`dropped_group_values` 在启动日志里点名。
    """
    return [item for item in _as_list(value) if _GROUP_ID_RE.fullmatch(item)]


def dropped_group_values(value: Any) -> List[str]:
    """返回白名单里因形状不合法而被忽略的取值。"""
    return [item for item in _as_list(value) if not _GROUP_ID_RE.fullmatch(item)]


def normalize_umos(value: Any) -> List[str]:
    """解析显式推送会话列表，丢弃形状非法的 UMO。"""
    return [item for item in _as_list(value) if _UMO_RE.match(item)]


def dropped_umo_values(value: Any) -> List[str]:
    """返回会话列表里形状非法、会被丢弃的取值。"""
    return [item for item in _as_list(value) if not _UMO_RE.match(item)]


def normalize_statuses(value: Any) -> List[str]:
    """解析反馈状态白名单；空配置回落到默认两个状态。"""
    statuses = [item.lower() for item in _as_list(value) if item.lower() in KNOWN_STATUSES]
    if not statuses:
        return list(DEFAULT_PUSH_STATUSES)
    seen: List[str] = []
    for status in statuses:
        if status not in seen:
            seen.append(status)
    return seen


def _format_style(value: Any) -> str:
    style = str(value or "").strip().lower()
    return style if style in {"markdown", "plain"} else DEFAULT_FORMAT_STYLE


@dataclass
class GlolConfig:
    """插件运行期配置，字段名与 ``_conf_schema.json`` 一一对应。"""

    base_url: str = DEFAULT_BASE_URL
    admin_email: str = ""
    admin_password: str = ""
    bridge_token: str = ""
    group_ids: List[str] = field(default_factory=list)
    allow_private: bool = True
    platform_id: str = "aiocqhttp"
    push_umos: List[str] = field(default_factory=list)
    feedback_push: bool = True
    feedback_poll_seconds: int = DEFAULT_POLL_SECONDS
    feedback_push_statuses: List[str] = field(default_factory=lambda: list(DEFAULT_PUSH_STATUSES))
    feedback_push_limit: int = DEFAULT_PUSH_LIMIT
    feedback_max_chars: int = DEFAULT_FEEDBACK_CHARS
    push_existing_on_first_run: bool = False
    request_timeout_seconds: int = DEFAULT_TIMEOUT
    cache_seconds: int = DEFAULT_CACHE_SECONDS
    message_prefix: str = DEFAULT_PREFIX
    format_style: str = DEFAULT_FORMAT_STYLE
    dropped_groups: List[str] = field(default_factory=list)
    dropped_umos: List[str] = field(default_factory=list)

    @classmethod
    def from_mapping(cls, raw: Any) -> "GlolConfig":
        """从 AstrBot 注入的配置字典构造配置对象；非法取值回落默认值。"""
        mapping: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}

        base_url = str(mapping.get("base_url") or DEFAULT_BASE_URL).strip().rstrip("/")
        if not base_url.startswith(("http://", "https://")):
            base_url = DEFAULT_BASE_URL

        platform_id = str(mapping.get("platform_id") or "aiocqhttp").strip() or "aiocqhttp"
        raw_groups = mapping.get("group_ids")
        raw_umos = mapping.get("push_umos")
        prefix = mapping.get("message_prefix")
        poll = _as_int(mapping.get("feedback_poll_seconds"), DEFAULT_POLL_SECONDS, minimum=0)
        if 0 < poll < MIN_POLL_SECONDS:
            poll = MIN_POLL_SECONDS

        return cls(
            base_url=base_url,
            admin_email=str(mapping.get("admin_email") or "").strip(),
            admin_password=str(mapping.get("admin_password") or "").strip(),
            bridge_token=str(mapping.get("bridge_token") or "").strip(),
            group_ids=normalize_group_ids(raw_groups),
            allow_private=_as_bool(mapping.get("allow_private"), True),
            platform_id=platform_id,
            push_umos=normalize_umos(raw_umos),
            feedback_push=_as_bool(mapping.get("feedback_push"), True),
            feedback_poll_seconds=poll,
            feedback_push_statuses=normalize_statuses(mapping.get("feedback_push_statuses")),
            feedback_push_limit=_as_int(mapping.get("feedback_push_limit"), DEFAULT_PUSH_LIMIT, minimum=1),
            feedback_max_chars=_as_int(mapping.get("feedback_max_chars"), DEFAULT_FEEDBACK_CHARS, minimum=40),
            push_existing_on_first_run=_as_bool(mapping.get("push_existing_on_first_run"), False),
            request_timeout_seconds=_as_int(mapping.get("request_timeout_seconds"), DEFAULT_TIMEOUT, minimum=1),
            cache_seconds=_as_int(mapping.get("cache_seconds"), DEFAULT_CACHE_SECONDS, minimum=0),
            message_prefix=DEFAULT_PREFIX if prefix is None else str(prefix).strip(),
            format_style=_format_style(mapping.get("format_style")),
            dropped_groups=dropped_group_values(raw_groups),
            dropped_umos=dropped_umo_values(raw_umos),
        )

    # ------------------------------------------------------------------
    # 派生属性
    # ------------------------------------------------------------------

    @property
    def admin_ready(self) -> bool:
        """是否配置了管理员账号：今日访客与用户总数只能从后台接口取。"""
        return bool(self.admin_email and self.admin_password)

    @property
    def bridge_ready(self) -> bool:
        """是否配置了反馈桥令牌：没有令牌不能读 /api/bridge/pending。"""
        return bool(self.bridge_token)

    @property
    def polling_enabled(self) -> bool:
        """是否具备启动反馈轮询的条件。"""
        return bool(self.feedback_push and self.feedback_poll_seconds > 0)

    @property
    def poll_seconds(self) -> int:
        """轮询间隔（秒）。0 表示只手动触发。"""
        return self.feedback_poll_seconds

    def is_group_allowed(self, group_id: str) -> bool:
        """判断群号是否在白名单内。"""
        return str(group_id).strip() in self.group_ids

    def derived_umos(self) -> List[str]:
        """按 ``platform_id`` 把白名单群号拼成 UMO（显式 ``push_umos`` 之外）。"""
        if not self.platform_id or not self.group_ids:
            return []
        return [f"{self.platform_id}:GroupMessage:{group_id}" for group_id in self.group_ids]
