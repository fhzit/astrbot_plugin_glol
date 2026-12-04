"""数据汇总与反馈推送编排。

把「怎么取数」和「怎么发」分开：

* :class:`StatsService` 负责在一次调用里并行取全三个数据源，并做短时缓存，
  避免群里连着问几次就把站点后台打满。
* :class:`FeedbackPusher` 负责对比待推送队列与去重记录，只把新记录交给投递层。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .client import AdminStats, DailyVisitors, FeedbackItem, GlolClient, GlolError, LiveStats
from .config import GlolConfig
from .format import format_feedback_push
from .ledger import PushLedger


@dataclass
class StatsSnapshot:
    """一次查询的完整结果。"""

    live: Optional[LiveStats] = None
    admin: Optional[AdminStats] = None
    visitors: Optional[DailyVisitors] = None
    live_error: Optional[str] = None
    admin_error: Optional[str] = None

    @property
    def live_ok(self) -> bool:
        return self.live is not None

    @property
    def admin_ok(self) -> bool:
        return self.admin is not None or self.visitors is not None


class StatsService:
    """三路数据并行获取 + 短时内存缓存。"""

    def __init__(self, client: GlolClient, config: GlolConfig, logger: Any = None):
        self.client = client
        self.config = config
        self.logger = logger
        self._cache: Optional[Tuple[float, StatsSnapshot]] = None
        self._inflight: Optional[asyncio.Task] = None

    def invalidate(self) -> None:
        self._cache = None

    async def snapshot(self, force: bool = False) -> StatsSnapshot:
        """取一份数据快照。

        Args:
            force: 忽略缓存（管理员手动刷新）。

        Returns:
            数据快照；单项失败只把该字段留空，不影响其他数据。
        """
        ttl = self.config.cache_seconds
        now = time.monotonic()
        if not force and self._cache and ttl > 0 and now - self._cache[0] < ttl:
            return self._cache[1]
        if self._inflight and not force and not self._inflight.done():
            return await self._inflight

        task = asyncio.ensure_future(self._fetch())
        self._inflight = task
        try:
            snapshot = await task
        finally:
            if self._inflight is task:
                self._inflight = None
        self._cache = (time.monotonic(), snapshot)
        return snapshot

    async def _fetch(self) -> StatsSnapshot:
        live_task = asyncio.ensure_future(self._safe_live())
        admin_task = asyncio.ensure_future(self._safe_admin())
        visitors_task = asyncio.ensure_future(self._safe_visitors())
        live, admin, visitors = await asyncio.gather(live_task, admin_task, visitors_task)
        return StatsSnapshot(
            live=live[0],
            admin=admin[0],
            visitors=visitors[0],
            live_error=live[1],
            admin_error=admin[1] or visitors[1],
        )

    async def _safe_live(self) -> Tuple[Optional[LiveStats], Optional[str]]:
        try:
            return await self.client.live(), None
        except GlolError as exc:
            if self.logger:
                self.logger.warning(f"[GLOL] 在线数据获取失败: {exc}")
            return None, exc.code

    async def _safe_admin(self) -> Tuple[Optional[AdminStats], Optional[str]]:
        try:
            return await self.client.admin_stats(), None
        except GlolError as exc:
            if self.logger:
                self.logger.warning(f"[GLOL] 后台统计获取失败: {exc}")
            return None, exc.code

    async def _safe_visitors(self) -> Tuple[Optional[DailyVisitors], Optional[str]]:
        try:
            return await self.client.visitors_today(), None
        except GlolError as exc:
            if self.logger:
                self.logger.warning(f"[GLOL] 今日访客获取失败: {exc}")
            return None, exc.code


@dataclass
class PushOutcome:
    """一次推送的结果。"""

    pushed: int = 0
    failed: int = 0
    skipped: int = 0
    busy: bool = False
    errors: List[str] = field(default_factory=list)


class FeedbackPusher:
    """把新反馈渲染成文本并交给投递函数。"""

    def __init__(
        self,
        config: GlolConfig,
        client: GlolClient,
        ledger: PushLedger,
        send: Any,
        logger: Any = None,
    ):
        self.config = config
        self.client = client
        self.ledger = ledger
        self.send = send
        self.logger = logger
        self._running = False

    async def _targets(self, resolve: Any) -> List[str]:
        """解析推送目标：显式配置 + 学习到的会话；解析函数由调用方注入。"""
        umos = list(self.config.push_umos)
        for umo in await resolve():
            if umo and umo not in umos:
                umos.append(umo)
        return umos

    async def run_once(self, resolve_targets: Any, seed_only: bool = False) -> PushOutcome:
        """执行一轮推送。

        Args:
            resolve_targets: 无参可等待函数，返回学习到的 UMO 列表。
            seed_only: 只把当前队列写入去重记录，不实际发送（首次启动防止刷屏）。

        Returns:
            本轮统计。
        """
        outcome = PushOutcome()
        if self._running:
            outcome.busy = True
            return outcome
        if not self.config.bridge_ready:
            return outcome

        self._running = True
        try:
            try:
                items = await self.client.pending_feedback()
            except GlolError as exc:
                outcome.errors.append(str(exc))
                if self.logger:
                    self.logger.warning(f"[GLOL] 拉取反馈队列失败: {exc}")
                return outcome

            wanted = set(self.config.feedback_push_statuses)
            fresh: List[FeedbackItem] = [
                item
                for item in items
                if item.id and item.status in wanted and not self.ledger.seen(item.id, item.status)
            ]

            if seed_only:
                self.ledger.seed((item.id, item.status) for item in fresh)
                self.ledger.save()
                outcome.skipped = len(fresh)
                return outcome

            fresh.sort(key=lambda item: item.submitted_at or 0)
            fresh = fresh[: self.config.feedback_push_limit]
            if not fresh:
                return outcome

            umos = await self._targets(resolve_targets)
            if not umos:
                outcome.errors.append("没有可用的推送会话：请先在有机器人的白名单群里发一次 /glol")
                outcome.skipped = len(fresh)
                return outcome

            for item in fresh:
                text = format_feedback_push(
                    item,
                    max_chars=self.config.feedback_max_chars,
                    prefix=self.config.message_prefix,
                )
                sent_any = False
                for umo in umos:
                    try:
                        ok = await self.send(umo, text)
                    except Exception as exc:  # noqa: BLE001 - 单个目标失败不得中断整批
                        outcome.errors.append(f"{umo}: {exc}")
                        if self.logger:
                            self.logger.warning(f"[GLOL] 反馈推送失败 {umo}: {exc}")
                        continue
                    if ok:
                        sent_any = True
                    else:
                        outcome.errors.append(f"{umo}: 未找到匹配的平台适配器")

                if sent_any:
                    self.ledger.mark(item.id, item.status)
                    outcome.pushed += 1
                else:
                    outcome.failed += 1

            self.ledger.prune()
            self.ledger.save()
            return outcome
        finally:
            self._running = False

    def seed_from_items(self, items: List[FeedbackItem]) -> int:
        """把一批记录直接标记为已推送，返回条数。"""
        wanted = set(self.config.feedback_push_statuses)
        seeds = [(item.id, item.status) for item in items if item.id and item.status in wanted]
        self.ledger.seed(seeds)
        self.ledger.save()
        return len(seeds)
