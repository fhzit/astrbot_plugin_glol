"""文案渲染测试。"""

from astrbot_plugin_glol.lib.client import AdminStats, DailyVisitors, FeedbackItem, LiveStats
from astrbot_plugin_glol.lib.format import (
    fmt_count,
    fmt_time,
    format_feedback_list,
    format_feedback_push,
    format_stats,
    format_status_report,
    status_label,
)


def test_fmt_count_unknown_dash():
    assert fmt_count(None) == "—"
    assert fmt_count(0) == "0"


def test_status_label_known_and_passthrough():
    assert status_label("submitted") == "已收到，正在确认细节"
    assert status_label("weird") == "weird"
    assert status_label("") == "未知"


def test_format_stats_is_markdown():
    live = LiveStats(online=26, mp=8)
    stats = AdminStats(total=1024, verified=998, new_24h=6, pending=3)
    visitors = DailyVisitors(current=128, previous=90)

    text = format_stats(live, stats, visitors, prefix="网上桂林")
    lines = text.splitlines()
    assert lines[0] == "网上桂林"
    assert lines[1] == "**网上桂林 · 实时数据**"
    assert "- **联机在线**：8 人" in text
    assert "- **全站在线**：26 人" in text
    # 括号解释已按需求移除，聊天里只留数字
    assert "联机服已进入" not in text
    assert "分钟内活跃" not in text
    assert "- **今日访客**：128 人" in text
    assert "- **用户总数**：1024 人" in text
    assert "24 小时新增 6 人" in text
    assert "待处理反馈 3 条" in text
    assert text.rstrip().splitlines()[-1].startswith("> 数据时间 ")


def test_format_stats_without_prefix_starts_with_heading():
    text = format_stats(LiveStats(online=1, mp=1), None, None, prefix="")
    assert text.startswith("**网上桂林 · 实时数据**")


def test_format_stats_without_admin_data():
    text = format_stats(LiveStats(online=1, mp=0), None, None)
    assert "- **联机在线**：0 人" in text
    assert "- **今日访客**：— 人" in text
    assert "- **用户总数**：— 人" in text
    # 后台不可用时不出现「待处理反馈」这类后台字段
    assert "待处理反馈" not in text


def test_format_feedback_push_truncates_body_and_shows_meta():
    item = FeedbackItem(
        id="2ca8d7dc-d24c",
        kind="其他",
        title="游戏没声音",
        body="很" * 400,
        status="submitted",
        submitted_at=1795498520,
        nickname="漓江访客",
    )
    text = format_feedback_push(item, max_chars=50, prefix="网上桂林")
    assert "**新的用户反馈 · 其他**" in text
    assert "- **标题**：游戏没声音" in text
    assert "- **内容**：" in text and text.count("很") <= 51
    assert "漓江访客" in text
    assert "已收到，正在确认细节" in text
    assert "- **编号**：`2ca8d7dc-d24c`" in text


def test_format_feedback_list_is_a_table():
    items = [
        FeedbackItem(
            id=f"id{i}",
            kind="其他",
            title=f"标题{i}",
            status="submitted",
            submitted_at=1795498520 + i,
            nickname=f"用户{i}",
        )
        for i in range(3)
    ]
    text = format_feedback_list(items, limit=2)
    lines = text.splitlines()
    assert "**待处理反馈**" in text
    assert "共 **3** 条" in text
    header = next(line for line in lines if line.startswith("| 标题"))
    assert "| 类型" in header and "| 状态" in header and "| 提交人" in header
    table_rows = [line for line in lines if line.startswith("|")]
    assert len(table_rows) == 4  # 表头 + 分隔行 + 2 个数据行
    assert table_rows[0].startswith("| 标题")
    assert set(table_rows[1].replace("|", "").strip()) <= {"-", " "}  # 分隔行
    assert table_rows[2].startswith("| 标题0")
    assert "标题0" in text and "标题1" in text
    assert "标题2" not in text
    assert "还有 1 条未显示" in text


def test_feedback_table_cells_escape_pipes_and_truncate():
    long_title = "很长" * 40
    item = FeedbackItem(
        id="x", kind="其他", title=f"含|竖线{long_title}", status="submitted",
        submitted_at=1795498520, nickname="人",
    )
    text = format_feedback_list([item], limit=5)
    body = [line for line in text.splitlines() if line.startswith("|")][2]
    assert body.count("|") == 6  # 5 列 = 6 个竖线，单元格内的竖线已被替换
    assert "／" in body  # 竖线被换成全角斜线
    assert "…" in body


def test_format_feedback_list_empty():
    assert "反馈队列是空的" in format_feedback_list([])


def test_format_status_report():
    text = format_status_report(
        live_ok=True, admin_ready=False, bridge_ready=True,
        push_targets=2, poll_seconds=120, pushed=4, prefix="网上桂林",
    )
    assert "- **公开接口**：正常" in text
    assert "- **管理员账号**：未配置" in text
    assert "- **反馈令牌**：已配置" in text
    assert "- **推送目标**：2 个会话" in text
    assert "- **已推送记录**：4 条" in text


def test_fmt_time_is_beijing():
    # 1795498520 = 2026-11-24 13:35:20 UTC+8
    assert fmt_time(1795498520) == "11-24 13:35"
    assert fmt_time(None) == ""
