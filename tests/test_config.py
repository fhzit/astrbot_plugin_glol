"""配置解析与白名单规整的测试。"""

import json
from pathlib import Path

from astrbot_plugin_glol.lib.config import (
    DEFAULT_BASE_URL,
    GlolConfig,
    dropped_group_values,
    dropped_umo_values,
    normalize_group_ids,
    normalize_statuses,
    normalize_umos,
)

ROOT = Path(__file__).resolve().parents[1]


def test_schema_keys_match_config_fields():
    """_conf_schema.json 与 GlolConfig 的键必须一一对应，避免面板与代码漂移。"""
    schema = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
    fields = set(GlolConfig.__dataclass_fields__)
    # 这三个字段是解析时生成的诊断信息，不出现在配置面板里。
    ignore = {"dropped_groups", "dropped_umos"}
    assert set(schema) == fields - ignore


def test_defaults():
    config = GlolConfig.from_mapping(None)
    assert config.base_url == DEFAULT_BASE_URL
    assert config.group_ids == []
    assert config.feedback_push_statuses == ["submitted", "need_info"]
    assert config.format_style == "plain"
    assert config.admin_ready is False
    assert config.bridge_ready is False


def test_group_ids_accept_mixed_separators_and_drop_junk():
    raw = "123456789，987654321\n  55555 、aiocqhttp:GroupMessage:777 /bad-url"
    groups = normalize_group_ids(raw)
    assert groups == ["123456789", "987654321", "55555"]
    dropped = dropped_group_values(raw)
    assert "aiocqhttp:GroupMessage:777" in dropped
    assert "/bad-url" in dropped


def test_group_id_min_length():
    assert normalize_group_ids("12 ab abc abcd") == ["abc", "abcd"]


def test_openid_style_group_allowed():
    config = GlolConfig.from_mapping({"group_ids": "FAA5E6796C7C527E3390074836576CFE"})
    assert config.is_group_allowed("FAA5E6796C7C527E3390074836576CFE")
    assert not config.is_group_allowed("another")


def test_umos_validated():
    raw = "aiocqhttp:GroupMessage:123\nbad\nqq:GroupMessage:abc discord:FriendMessage:x"
    umos = normalize_umos(raw)
    assert umos == [
        "aiocqhttp:GroupMessage:123",
        "qq:GroupMessage:abc",
        "discord:FriendMessage:x",
    ]
    assert dropped_umo_values(raw) == ["bad"]


def test_statuses_normalised_and_limited():
    assert normalize_statuses("SUBMITTED, need_info ,unknown") == ["submitted", "need_info"]
    assert normalize_statuses("") == ["submitted", "need_info"]
    assert normalize_statuses("live,live") == ["live"]


def test_poll_interval_floor():
    assert GlolConfig.from_mapping({"feedback_poll_seconds": 5}).feedback_poll_seconds == 30
    assert GlolConfig.from_mapping({"feedback_poll_seconds": 0}).feedback_poll_seconds == 0
    assert GlolConfig.from_mapping({"feedback_poll_seconds": 900}).feedback_poll_seconds == 900


def test_polling_enabled_needs_both_switch_and_interval():
    off = GlolConfig.from_mapping({"feedback_push": "false", "feedback_poll_seconds": 120})
    assert off.polling_enabled is False
    zero = GlolConfig.from_mapping({"feedback_push": True, "feedback_poll_seconds": 0})
    assert zero.polling_enabled is False
    on = GlolConfig.from_mapping({"feedback_push": True, "feedback_poll_seconds": 120})
    assert on.polling_enabled is True


def test_base_url_normalised():
    assert GlolConfig.from_mapping({"base_url": "https://example.com/"}).base_url == "https://example.com"
    assert GlolConfig.from_mapping({"base_url": "file:///etc/passwd"}).base_url == DEFAULT_BASE_URL


def test_derived_umos():
    config = GlolConfig.from_mapping(
        {"group_ids": "111,222", "platform_id": "aiocqhttp", "push_umos": "lark:GroupMessage:x"}
    )
    assert config.derived_umos() == ["aiocqhttp:GroupMessage:111", "aiocqhttp:GroupMessage:222"]
    assert config.push_umos == ["lark:GroupMessage:x"]


def test_format_style_fallback():
    assert GlolConfig.from_mapping({"format_style": "MARKDOWN"}).format_style == "markdown"
    assert GlolConfig.from_mapping({"format_style": "html"}).format_style == "plain"


def test_message_prefix_explicit_blank_kept():
    assert GlolConfig.from_mapping({"message_prefix": ""}).message_prefix == ""
    assert GlolConfig.from_mapping({}).message_prefix == "网上桂林"
