"""outbound 消息投递。

只做「把一段 Markdown 文本发给一个会话」，但要把 QQ 官方适配器的两个坑填掉：

1. **主动推送的会话场景缓存**：``qq_official`` 的 ``send_by_session`` 只有在
   ``_session_scene[session_id] == "group"`` 且 ``_allow_group_proactive_send`` 为真时
   才允许群聊主动推送；这份缓存只在该群来消息时写入，**进程重启后是空的**。于是重启
   后的第一次推送会被静默丢弃（日志只有一行 ``No cached msg_id ... skip``），而
   ``context.send_message`` 仍然返回 True。这里在发送前把场景补上。
2. **单条消息长度**：QQ 官方对单条内容有长度上限，超长会整条失败。这里按行切分成
   多段依次发送，而不是截断丢掉后面的内容。
"""

from __future__ import annotations

import asyncio
from typing import Any, List, Optional, Tuple

# QQ 官方单条消息的保守上限：留出余量给转义与末尾换行。
QQ_MAX_CHARS = 1500
# 会走 ``_send_by_session_common`` 场景校验的适配器。
QQOFFICIAL_PLATFORM_TYPES = {"qq_official", "qq_official_webhook"}


def split_markdown(text: str, limit: int = QQ_MAX_CHARS) -> List[str]:
    """按行把长文本切成多段，每段不超过 ``limit``。

    Args:
        text: 完整文本。
        limit: 单段最大字符数。

    Returns:
        分段列表；单行本身超长时硬切，保证不会有段超限。
    """
    if limit <= 0 or len(text) <= limit:
        return [text] if text else []

    chunks: List[str] = []
    current: List[str] = []
    size = 0

    for line in text.splitlines(keepends=True):
        while len(line) > limit:
            # 单行就超限：先冲掉手里的段，再把这一行硬切开。
            if current:
                chunks.append("".join(current))
                current, size = [], 0
            chunks.append(line[:limit])
            line = line[limit:]
        if size + len(line) > limit and current:
            chunks.append("".join(current))
            current, size = [], 0
        current.append(line)
        size += len(line)

    if current:
        chunks.append("".join(current))
    return [chunk for chunk in chunks if chunk.strip()]


def split_umo(umo: str) -> Optional[Tuple[str, str, str]]:
    """把 UMO 拆成 ``(平台实例 ID, 消息类型, 会话 ID)``。"""
    parts = str(umo or "").split(":", 2)
    if len(parts) != 3 or not all(parts):
        return None
    return parts[0], parts[1], parts[2]


class Pusher:
    """投递层：负责 QQ 官方场景预热与长消息分段。"""

    def __init__(self, context: Any, logger: Any = None, max_chars: int = QQ_MAX_CHARS):
        self.context = context
        self.logger = logger
        self.max_chars = max_chars

    # ------------------------------------------------------------------
    # QQ 官方适配器兼容
    # ------------------------------------------------------------------

    def _platform_inst(self, platform_id: str) -> Any:
        """按平台实例 ID 取适配器；取不到返回 None（不影响其他平台）。"""
        getter = getattr(self.context, "get_platform_inst", None)
        if not callable(getter):
            return None
        try:
            return getter(platform_id)
        except Exception:  # noqa: BLE001 - 取不到适配器不该阻断发送
            return None

    def _platform_type(self, inst: Any) -> str:
        meta = getattr(inst, "meta", None)
        if not callable(meta):
            return ""
        try:
            return str(getattr(meta(), "name", "") or "")
        except Exception:  # noqa: BLE001
            return ""

    def _prime_qqofficial(self, umo: str) -> bool:
        """给 QQ 官方适配器补上群聊场景缓存，返回是否确认可推送。

        只对 ``qq_official`` / ``qq_official_webhook`` 的群聊会话动手；它们收消息时
        自己也在调用 ``remember_session_scene``，属于公开约定而非私有实现。
        """
        parsed = split_umo(umo)
        if not parsed:
            return False
        platform_id, message_type, session_id = parsed
        if message_type != "GroupMessage":
            return False

        inst = self._platform_inst(platform_id)
        if inst is None or self._platform_type(inst) not in QQOFFICIAL_PLATFORM_TYPES:
            return False

        scene_cache = getattr(inst, "_session_scene", None)
        if not isinstance(scene_cache, dict):
            return False
        if scene_cache.get(session_id) == "group":
            return True  # 已经预热过

        remember = getattr(inst, "remember_session_scene", None)
        if not callable(remember):
            return False
        try:
            remember(session_id, "group")
            # 群号可能是 ``<group_openid>_<xxx>`` 形式，send_by_session 会取最后一段，
            # 两种键都补上，免得推送被判定为「没有场景」而丢弃。
            tail = session_id.rsplit("_", 1)[-1]
            if tail and tail != session_id:
                remember(tail, "group")
        except Exception as exc:  # noqa: BLE001
            if self.logger:
                self.logger.debug(f"[GLOL] 预热 QQ 官方场景失败 {umo}: {exc}")
            return False
        return True

    # ------------------------------------------------------------------
    # 发送
    # ------------------------------------------------------------------

    async def _send_one(self, umo: str, text: str) -> bool:
        from astrbot.api.event import MessageChain

        chain = MessageChain().message(text)
        try:
            return bool(await self.context.send_message(umo, chain))
        except ValueError as exc:
            # send_message 在 session 字符串非法时抛 ValueError
            if self.logger:
                self.logger.warning(f"[GLOL] 会话标识不合法 {umo}: {exc}")
            raise
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 交给上层统计失败
            if self.logger:
                self.logger.warning(f"[GLOL] 发送到 {umo} 异常: {exc}")
            raise

    async def __call__(self, umo: str, text: str) -> bool:
        """发送一段 Markdown；超长时按行切分成多条依次发送。"""
        self._prime_qqofficial(umo)
        parts = split_markdown(text, self.max_chars)
        if not parts:
            return False
        sent = True
        for part in parts:
            ok = await self._send_one(umo, part)
            sent = sent and ok
        return sent
