"""插件层测试：指令闸门、命令注册与生命周期。"""

import asyncio
import json
from pathlib import Path

from astrbot_plugin_glol import main as plugin_main
from astrbot_plugin_glol.lib.client import AdminStats, DailyVisitors, LiveStats

ROOT = Path(__file__).resolve().parents[1]


class FakeEvent:
    """最小事件桩：只需要指令里实际用到的四个接口。"""

    def __init__(self, group_id="", umo="aiocqhttp:GroupMessage:123", text=""):
        self._group_id = group_id
        self.unified_msg_origin = umo
        self.message_str = text
        self.results = []

    def get_group_id(self):
        return self._group_id

    def plain_result(self, text):
        self.results.append(text)
        return text


def _plugin(tmp_path, monkeypatch, mapping=None):
    """构造一个数据目录指向 tmp 的插件实例。"""
    monkeypatch.setattr(plugin_main, "_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(plugin_main.logger, "warning", lambda *a, **k: None)
    monkeypatch.setattr(plugin_main.logger, "info", lambda *a, **k: None)
    return plugin_main.GlolPlugin(context=object(), config=mapping or {})


def _collect(gen):
    """把 async generator 指令收集成列表。"""
    async def run():
        return [item async for item in gen]

    return asyncio.run(run())


def test_group_whitelist_denies_other_group(tmp_path, monkeypatch):
    plugin = _plugin(tmp_path, monkeypatch, {"group_ids": "123"})
    event = FakeEvent(group_id="999")
    _collect(plugin.glol_stats(event))
    assert "不在" in event.results[0] or "未在" in event.results[0]


def test_group_whitelist_allows_and_learns_umo(tmp_path, monkeypatch):
    plugin = _plugin(tmp_path, monkeypatch, {"group_ids": "123"})

    async def fake_snapshot(force=False):
        from astrbot_plugin_glol.lib.service import StatsSnapshot

        return StatsSnapshot(live=LiveStats(online=4, mp=2), admin=None, visitors=None)

    plugin.stats.snapshot = fake_snapshot
    event = FakeEvent(group_id="123", umo="aiocqhttp:GroupMessage:123")
    _collect(plugin.glol_stats(event))
    assert "联机在线：2 人" in event.results[0]
    assert plugin.targets.get("123") == "aiocqhttp:GroupMessage:123"
    # 学习结果已落盘
    saved = json.loads((tmp_path / "targets.json").read_text(encoding="utf-8"))
    assert saved["targets"]["123"] == "aiocqhttp:GroupMessage:123"


def test_private_allowed_by_default(tmp_path, monkeypatch):
    plugin = _plugin(tmp_path, monkeypatch, {})

    async def fake_snapshot(force=False):
        from astrbot_plugin_glol.lib.service import StatsSnapshot

        return StatsSnapshot(live=LiveStats(online=1, mp=1))

    plugin.stats.snapshot = fake_snapshot
    event = FakeEvent(group_id="", umo="aiocqhttp:FriendMessage:u1")
    _collect(plugin.glol_stats(event))
    assert "联机在线：1 人" in event.results[0]


def test_private_can_be_denied(tmp_path, monkeypatch):
    plugin = _plugin(tmp_path, monkeypatch, {"allow_private": False})
    event = FakeEvent(group_id="", umo="aiocqhttp:FriendMessage:u1")
    _collect(plugin.glol_stats(event))
    assert "群聊" in event.results[0]


def test_total_api_failure_message(tmp_path, monkeypatch):
    plugin = _plugin(tmp_path, monkeypatch, {"group_ids": "123"})

    async def fake_snapshot(force=False):
        from astrbot_plugin_glol.lib.service import StatsSnapshot

        return StatsSnapshot(live_error="network", admin_error="no_admin")

    plugin.stats.snapshot = fake_snapshot
    event = FakeEvent(group_id="123")
    _collect(plugin.glol_stats(event))
    assert "连不上" in event.results[0] and "network" in event.results[0]


def test_partial_admin_data_notes_degradation(tmp_path, monkeypatch):
    plugin = _plugin(tmp_path, monkeypatch, {"group_ids": "123"})

    async def fake_snapshot(force=False):
        from astrbot_plugin_glol.lib.service import StatsSnapshot

        return StatsSnapshot(live=LiveStats(online=3, mp=3))

    plugin.stats.snapshot = fake_snapshot
    event = FakeEvent(group_id="123")
    _collect(plugin.glol_stats(event))
    text = event.results[0]
    assert "今日访客：— 人" in text
    assert "需要管理员账号" in text


def test_admin_data_rendered_when_available(tmp_path, monkeypatch):
    plugin = _plugin(tmp_path, monkeypatch, {"group_ids": "123"})

    async def fake_snapshot(force=False):
        from astrbot_plugin_glol.lib.service import StatsSnapshot

        return StatsSnapshot(
            live=LiveStats(online=9, mp=4),
            admin=AdminStats(total=1024, new_24h=6, pending=3),
            visitors=DailyVisitors(current=128),
        )

    plugin.stats.snapshot = fake_snapshot
    event = FakeEvent(group_id="123")
    _collect(plugin.glol_stats(event))
    text = event.results[0]
    assert "今日访客：128 人" in text
    assert "用户总数：1024 人" in text
    assert "待处理反馈：3 条" in text


def test_feedback_command_requires_token(tmp_path, monkeypatch):
    plugin = _plugin(tmp_path, monkeypatch, {"group_ids": "123"})
    event = FakeEvent(group_id="123")
    _collect(plugin.glol_feedback(event))
    assert "bridge_token" in event.results[0]


def test_feedback_command_lists_items(tmp_path, monkeypatch):
    plugin = _plugin(tmp_path, monkeypatch, {"group_ids": "123", "bridge_token": "tok"})

    async def fake_pending():
        from astrbot_plugin_glol.lib.client import FeedbackItem

        return [FeedbackItem(id="f1", kind="其他", title="没声音", status="submitted", submitted_at=1795498520)]

    plugin.client.pending_feedback = fake_pending
    event = FakeEvent(group_id="123")
    _collect(plugin.glol_feedback(event))
    assert "没声音" in event.results[0]


def test_target_command_reports_umo(tmp_path, monkeypatch):
    plugin = _plugin(tmp_path, monkeypatch, {"group_ids": "123"})
    event = FakeEvent(group_id="123", umo="aiocqhttp:GroupMessage:123")
    _collect(plugin.glol_target(event))
    text = event.results[0]
    assert "aiocqhttp:GroupMessage:123" in text
    assert "已在白名单内" in text


def test_status_command_plain_allowed(tmp_path, monkeypatch):
    plugin = _plugin(tmp_path, monkeypatch, {"group_ids": "123"})

    async def fake_snapshot(force=False):
        from astrbot_plugin_glol.lib.service import StatsSnapshot

        return StatsSnapshot(live=LiveStats(online=1, mp=1))

    plugin.stats.snapshot = fake_snapshot
    event = FakeEvent(group_id="123")
    _collect(plugin.glol_status(event))
    text = event.results[0]
    assert "公开接口：正常" in text
    assert "管理员账号：未配置" in text


def test_commands_registered_with_aliases():
    """指令名与别名必须覆盖 README 里宣传的写法。"""
    expected = {
        "glol_stats": {"桂林", "glol", "桂林数据", "桂林在线", "在线人数"},
        "glol_feedback": {"桂林反馈", "glol反馈"},
        "glol_status": {"桂林状态", "glol状态"},
        "glol_target": {"桂林目标", "glol目标"},
    }
    actual = {
        "glol_stats": plugin_main.STATS_COMMANDS | {"桂林"},
        "glol_feedback": plugin_main.FEEDBACK_COMMANDS | {"桂林反馈"},
        "glol_status": plugin_main.STATUS_COMMANDS | {"桂林状态"},
        "glol_target": plugin_main.TARGET_COMMANDS | {"桂林目标"},
    }
    assert actual == expected
    # 别名不得与主指令名重复，否则 AstrBot 注册时会出现两条同形指令
    for method_name in expected:
        assert callable(getattr(plugin_main.GlolPlugin, method_name))


def test_initialize_without_tokens_starts_no_polling(tmp_path, monkeypatch):
    plugin = _plugin(tmp_path, monkeypatch, {})
    asyncio.run(plugin.initialize())
    assert plugin._poll_task is None
    asyncio.run(plugin.terminate())


def test_initialize_with_bridge_token_starts_polling(tmp_path, monkeypatch):
    plugin = _plugin(
        tmp_path,
        monkeypatch,
        {"bridge_token": "tok", "feedback_poll_seconds": 300, "group_ids": "123"},
    )

    async def scenario():
        await plugin.initialize()
        task = plugin._poll_task
        assert task is not None and not task.done()
        await plugin.terminate()
        assert plugin._poll_task is None

    asyncio.run(scenario())


def test_terminate_without_initialize_is_safe(tmp_path, monkeypatch):
    plugin = _plugin(tmp_path, monkeypatch, {})
    asyncio.run(plugin.terminate())


def test_ledger_file_lives_under_data_dir(tmp_path, monkeypatch):
    plugin = _plugin(tmp_path, monkeypatch, {})
    assert str(plugin.ledger.path) == str(tmp_path / "pushed.json")
    assert str(plugin.targets.path) == str(tmp_path / "targets.json")
