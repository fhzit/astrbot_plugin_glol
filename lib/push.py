"""outbound 消息投递：只做「把一段文本发给一个会话」。"""

from __future__ import annotations

import asyncio
from typing import Any


class Pusher:
    """包一层 AstrBot 的 ``context.send_message``，把异常与 False 统一成布尔值。"""

    def __init__(self, context: Any, logger: Any = None):
        self.context = context
        self.logger = logger

    async def __call__(self, umo: str, text: str) -> bool:
        """发送一条纯文本。"""
        from astrbot.api.event import MessageChain

        chain = MessageChain().message(text)
        try:
            return bool(await self.context.send_message(umo, chain))
        except asyncio.CancelledError:
            raise
        except ValueError as exc:
            # send_message 在 session 字符串非法时抛 ValueError
            if self.logger:
                self.logger.warning(f"[GLOL] 会话标识不合法 {umo}: {exc}")
            raise
        except Exception as exc:  # noqa: BLE001 - 交给上层统计失败
            if self.logger:
                self.logger.warning(f"[GLOL] 发送到 {umo} 异常: {exc}")
            raise
