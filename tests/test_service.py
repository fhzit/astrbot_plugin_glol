"""服务层测试：缓存、去重与推送编排。"""

import asyncio
from typing import List

from astrbot_plugin_glol.lib.client import AdminStats, DailyVisitors, FeedbackItem, GlolError, LiveStats
from astrbot_plugin_glol.lib.config import GlolConfig
from astrbot_plugin_glol.lib.ledger import PushLedger
from astrbot_plugin_glol.lib.service import FeedbackPusher, StatsService


class FakeClient:
    """按需返回预设数据的假客户端。"""

    def __init__(self, live=None, admin=None, visitors=None, items=None, raise_live=None):
        self.live_value = live
        self.admin_value = admin
        self.visitors_value = visitors
        self.items = items or []
        self.raise_live = raise_live
        self.calls = {"live": 0, "admin": 0, "visitors": 0, "pending": 0}

    async def live(self):
        self.calls["live"] += 1
        if self.raise_live:
            raise GlolError(self.raise_live)
        return self.live_value

    async def admin_stats(self):
        self.calls["admin"] += 1
        return self.admin_value

    async def visitors_today(self):
        self.calls["visitors"] += 1
        return self.visitors_value

    async def pending_feedback(self):
        self.calls["pending"] += 1
        return list(self.items)


def test_snapshot_merges_three_sources():
    client = FakeClient(
        live=LiveStats(online=26, mp=8),
        admin=AdminStats(total=1024, pending=3),
        visitors=DailyVisitors(current=128),
    )
    service = StatsService(client, GlolConfig.from_mapping({}))
    snap = asyncio.run(service.snapshot())
    assert snap.live_ok and snap.admin_ok
    assert snap.live.mp == 8
    assert snap.admin.total == 1024
    assert snap.visitors.current == 128


def test_snapshot_cache_reused_within_ttl():
    client = FakeClient(live=LiveStats(online=1, mp=1), admin=None, visitors=None)
    service = StatsService(client, GlolConfig.from_mapping({"cache_seconds": 60}))
    asyncio.run(service.snapshot())
    asyncio.run(service.snapshot())
    assert client.calls["live"] == 1


def test_snapshot_force_bypasses_cache():
    client = FakeClient(live=LiveStats(online=1, mp=1))
    service = StatsService(client, GlolConfig.from_mapping({"cache_seconds": 60}))
    asyncio.run(service.snapshot())
    asyncio.run(service.snapshot(force=True))
    assert client.calls["live"] == 2


def test_snapshot_with_cache_disabled_always_fetches():
    client = FakeClient(live=LiveStats(online=1, mp=1))
    service = StatsService(client, GlolConfig.from_mapping({"cache_seconds": 0}))
    asyncio.run(service.snapshot())
    asyncio.run(service.snapshot())
    assert client.calls["live"] == 2


def test_live_failure_does_not_block_admin():
    client = FakeClient(admin=AdminStats(total=5), visitors=DailyVisitors(current=2), raise_live="network")
    service = StatsService(client, GlolConfig.from_mapping({}))
    snap = asyncio.run(service.snapshot())
    assert snap.live is None and snap.live_error == "network"
    assert snap.admin.total == 5


def _ledger(tmp_path):
    return PushLedger(str(tmp_path / "pushed.json"))


def _item(fid, status="submitted", title="t"):
    return FeedbackItem(id=fid, kind="其他", title=title, body="b", status=status, submitted_at=1795498520)


def test_pusher_sends_new_items_once(tmp_path):
    sent: List[str] = []

    async def send(umo, text):
        sent.append(umo)
        return True

    config = GlolConfig.from_mapping({"bridge_token": "tok", "group_ids": "123"})
    client = FakeClient(items=[_item("a"), _item("b")])
    ledger = _ledger(tmp_path)
    pusher = FeedbackPusher(config, client, ledger, send)

    async def resolve():
        return ["aiocqhttp:GroupMessage:123"]

    outcome = asyncio.run(pusher.run_once(resolve))
    assert outcome.pushed == 2
    assert len(sent) == 2

    # 第二轮同样队列不重推
    outcome2 = asyncio.run(pusher.run_once(resolve))
    assert outcome2.pushed == 0
    assert len(sent) == 2
    assert len(ledger) == 2


def test_pusher_pushes_each_status_once(tmp_path):
    sent: List[str] = []
    items = [_item("a", "submitted")]

    async def send(umo, text):
        sent.append(text)
        return True

    config = GlolConfig.from_mapping({"bridge_token": "tok"})
    client = FakeClient(items=items)
    pusher = FeedbackPusher(config, client, _ledger(tmp_path), send)

    async def resolve():
        return ["aiocqhttp:GroupMessage:123"]

    asyncio.run(pusher.run_once(resolve))
    # 状态推进到 need_info 时应当再推一次（需要用户补充信息，值得重新提醒）
    client.items = [_item("a", "need_info")]
    asyncio.run(pusher.run_once(resolve))
    assert len(sent) == 2


def test_pusher_ignores_unwanted_status(tmp_path):
    sent: List[str] = []

    async def send(umo, text):
        sent.append(text)
        return True

    config = GlolConfig.from_mapping({"bridge_token": "tok"})
    client = FakeClient(items=[_item("a", "modelling")])
    pusher = FeedbackPusher(config, client, _ledger(tmp_path), send)

    async def resolve():
        return ["aiocqhttp:GroupMessage:123"]

    outcome = asyncio.run(pusher.run_once(resolve))
    assert outcome.pushed == 0
    assert sent == []


def test_pusher_seed_mode_marks_without_sending(tmp_path):
    sent: List[str] = []

    async def send(umo, text):
        sent.append(text)
        return True

    config = GlolConfig.from_mapping({"bridge_token": "tok"})
    client = FakeClient(items=[_item("a"), _item("b")])
    ledger = _ledger(tmp_path)
    pusher = FeedbackPusher(config, client, ledger, send)

    async def resolve():
        return ["aiocqhttp:GroupMessage:123"]

    outcome = asyncio.run(pusher.run_once(resolve, seed_only=True))
    assert outcome.skipped == 2
    assert sent == []
    assert len(ledger) == 2

    # 播种之后真正的推送不会把历史再刷一遍
    outcome2 = asyncio.run(pusher.run_once(resolve))
    assert outcome2.pushed == 0


def test_pusher_respects_limit(tmp_path):
    sent: List[str] = []

    async def send(umo, text):
        sent.append(text)
        return True

    config = GlolConfig.from_mapping({"bridge_token": "tok", "feedback_push_limit": 2})
    client = FakeClient(items=[_item(f"f{i}") for i in range(5)])
    pusher = FeedbackPusher(config, client, _ledger(tmp_path), send)

    async def resolve():
        return ["aiocqhttp:GroupMessage:123"]

    outcome = asyncio.run(pusher.run_once(resolve))
    assert outcome.pushed == 2
    assert len(sent) == 2


def test_pusher_without_targets_reports_error(tmp_path):
    async def send(umo, text):
        return True

    config = GlolConfig.from_mapping({"bridge_token": "tok"})
    client = FakeClient(items=[_item("a")])
    pusher = FeedbackPusher(config, client, _ledger(tmp_path), send)

    async def resolve():
        return []

    outcome = asyncio.run(pusher.run_once(resolve))
    assert outcome.pushed == 0
    assert any("推送会话" in error for error in outcome.errors)


def test_pusher_requires_bridge_token(tmp_path):
    async def send(umo, text):
        return True

    config = GlolConfig.from_mapping({})  # 没有令牌
    client = FakeClient(items=[_item("a")])
    pusher = FeedbackPusher(config, client, _ledger(tmp_path), send)

    async def resolve():
        return ["aiocqhttp:GroupMessage:123"]

    outcome = asyncio.run(pusher.run_once(resolve))
    assert outcome.pushed == 0
    assert client.calls["pending"] == 0


def test_pusher_survives_send_exception(tmp_path):
    calls = {"n": 0}

    async def send(umo, text):
        calls["n"] += 1
        if umo.endswith("bad"):
            raise RuntimeError("adapter down")
        return True

    config = GlolConfig.from_mapping({"bridge_token": "tok"})
    client = FakeClient(items=[_item("a")])
    pusher = FeedbackPusher(config, client, _ledger(tmp_path), send)

    async def resolve():
        return ["aiocqhttp:GroupMessage:bad", "aiocqhttp:GroupMessage:123"]

    outcome = asyncio.run(pusher.run_once(resolve))
    assert outcome.pushed == 1
    assert calls["n"] == 2


def test_pusher_seed_mode_reports_error_without_marking(tmp_path):
    """队列读取失败时播种必须失败，不能把「没读到」当成「已推送」。"""

    async def send(umo, text):
        return True

    class FailingClient(FakeClient):
        async def pending_feedback(self):
            raise GlolError("network", "boom")

    config = GlolConfig.from_mapping({"bridge_token": "tok"})
    ledger = _ledger(tmp_path)
    pusher = FeedbackPusher(config, FailingClient(), ledger, send)

    async def resolve():
        return ["aiocqhttp:GroupMessage:123"]

    outcome = asyncio.run(pusher.run_once(resolve, seed_only=True))
    assert outcome.errors
    assert outcome.skipped == 0
    assert len(ledger) == 0


def test_pusher_concurrent_run_skips(tmp_path):
    async def send(umo, text):
        await asyncio.sleep(0.05)
        return True

    config = GlolConfig.from_mapping({"bridge_token": "tok"})
    client = FakeClient(items=[_item("a")])
    pusher = FeedbackPusher(config, client, _ledger(tmp_path), send)

    async def resolve():
        return ["aiocqhttp:GroupMessage:123"]

    async def scenario():
        first = asyncio.ensure_future(pusher.run_once(resolve))
        await asyncio.sleep(0.01)
        second = await pusher.run_once(resolve)
        await first
        return second

    second = asyncio.run(scenario())
    assert second.busy is True
    assert second.pushed == 0
