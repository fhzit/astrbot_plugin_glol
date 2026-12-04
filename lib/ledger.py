"""反馈推送去重状态。

只记「这条反馈的哪个状态已经推送过」，用于避免同一记录每轮轮询都刷群。
状态落盘在 AstrBot 的 plugin_data 目录，重启后不会把整个队列重推一遍。

设计取舍：不记录推送正文、不记录用户信息，只存 ``{"<id>": {"status": ..., "at": ts}}``，
上限 2000 条按最近推送时间淘汰，避免文件无限长。
"""

from __future__ import annotations

import json
import os
import time
from typing import Any, Dict, Iterable, List, Optional


class PushLedger:
    """已推送反馈的键值记录，键形如 ``<feedback_id>:<status>``。"""

    def __init__(self, path: Optional[str] = None, limit: int = 2000):
        self.path = path
        self.limit = limit
        self._entries: Dict[str, float] = {}
        self._loaded = False

    # ------------------------------------------------------------------
    # 持久化
    # ------------------------------------------------------------------

    def load(self) -> None:
        """从磁盘载入；缺失或损坏时按空记录起步（不能用旧记录阻塞推送）。"""
        if self._loaded:
            return
        self._loaded = True
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError):
            return
        if not isinstance(payload, dict):
            return
        entries = payload.get("entries")
        if isinstance(entries, dict):
            for key, value in entries.items():
                if isinstance(key, str) and isinstance(value, (int, float)):
                    self._entries[key] = float(value)

    def save(self) -> None:
        """写回磁盘；失败只影响去重记忆，不影响推送本身。"""
        if not self.path:
            return
        directory = os.path.dirname(self.path)
        try:
            if directory:
                os.makedirs(directory, exist_ok=True)
            tmp = f"{self.path}.tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(
                    {"version": 1, "entries": self._entries},
                    handle,
                    ensure_ascii=False,
                )
            os.replace(tmp, self.path)
        except OSError:
            return

    # ------------------------------------------------------------------
    # 查询与写入
    # ------------------------------------------------------------------

    @staticmethod
    def key(feedback_id: str, status: str) -> str:
        """同一条反馈的不同状态各记一次（need_info → submitted 会再推一次）。"""
        return f"{feedback_id}:{status}"

    def seen(self, feedback_id: str, status: str) -> bool:
        """该反馈的该状态是否已经推送过。"""
        self.load()
        return self.key(feedback_id, status) in self._entries

    def mark(self, feedback_id: str, status: str, at: Optional[float] = None) -> None:
        """记录一次推送。"""
        self.load()
        self._entries[self.key(feedback_id, status)] = float(at if at is not None else time.time())

    def prune(self) -> None:
        """超出上限时按时间淘汰最旧的记录。"""
        if len(self._entries) <= self.limit:
            return
        ordered: List[tuple[str, float]] = sorted(self._entries.items(), key=lambda item: item[1])
        drop = len(self._entries) - self.limit
        for key, _ in ordered[:drop]:
            self._entries.pop(key, None)

    def seed(self, items: Iterable[tuple[str, str]]) -> None:
        """把一批 ``(id, status)`` 直接标记为已推送（首次运行时避免历史刷屏）。"""
        self.load()
        now = time.time()
        for feedback_id, status in items:
            self._entries[self.key(feedback_id, status)] = now
        self.prune()

    def __len__(self) -> int:
        self.load()
        return len(self._entries)

    def snapshot(self) -> Dict[str, Any]:
        """调试用：当前记录（只含键与时间戳，不含反馈正文）。"""
        self.load()
        return dict(self._entries)
