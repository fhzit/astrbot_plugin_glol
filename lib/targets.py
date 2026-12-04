"""推送目标记忆。

白名单给的是「群号」，主动推送需要的是 AstrBot 的 ``unified_msg_origin``
（``平台实例 ID:GroupMessage:会话 ID``）。两者不一定相同（QQ 官方适配器的会话
ID 是 openid，平台实例 ID 也不是适配器名），硬拼容易拼错。

因此这里做两件事：

1. 显式配置的 ``push_umos`` 永远优先；
2. 任何一个白名单群发来指令时，把该会话的真实 UMO 记下来，后续主动推送就用它。

学习到的目标落盘在 plugin_data 目录，避免重启后第一轮推送找不到会话。
"""

from __future__ import annotations

import json
import os
from typing import Dict, List, Optional


class TargetStore:
    """群号 → UMO 的学习记录。"""

    def __init__(self, path: Optional[str] = None):
        self.path = path
        self._targets: Dict[str, str] = {}
        self._loaded = False

    def load(self) -> None:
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
        targets = payload.get("targets")
        if isinstance(targets, dict):
            for group_id, umo in targets.items():
                if isinstance(group_id, str) and isinstance(umo, str) and umo:
                    self._targets[group_id] = umo

    def save(self) -> None:
        if not self.path:
            return
        directory = os.path.dirname(self.path)
        try:
            if directory:
                os.makedirs(directory, exist_ok=True)
            tmp = f"{self.path}.tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump({"version": 1, "targets": self._targets}, handle, ensure_ascii=False)
            os.replace(tmp, self.path)
        except OSError:
            return

    def remember(self, group_id: str, umo: str) -> bool:
        """记录一个会话；返回是否发生了变化（用于决定要不要落盘）。"""
        self.load()
        group_id = str(group_id or "").strip()
        umo = str(umo or "").strip()
        if not group_id or not umo or ":" not in umo:
            return False
        if self._targets.get(group_id) == umo:
            return False
        self._targets[group_id] = umo
        return True

    def get(self, group_id: str) -> Optional[str]:
        self.load()
        return self._targets.get(str(group_id))

    def all(self) -> List[str]:
        self.load()
        return list(self._targets.values())

    def __len__(self) -> int:
        self.load()
        return len(self._targets)
