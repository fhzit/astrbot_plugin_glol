"""消息文案：把站点数据渲染成群聊里读得懂的一段 Markdown。

所有函数都是纯函数，返回字符串、不碰 AstrBot 对象。AstrBot 会并发派发事件，
把文案挂在实例属性上会被另一个会话读到，所以一律由调用方接收返回值。

输出统一为 Markdown（`**加粗**`、`—` 表示未知）。Discord / 飞书 / Telegram 原生渲染；
QQ 会把星号当普通字符显示，这是可接受的取舍——需求就是全站统一 Markdown。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import List, Optional

from .client import AdminStats, DailyVisitors, FeedbackItem, LiveStats

BEIJING = timezone(timedelta(hours=8))
DASH = "—"

# 反馈状态的中文说明与站点 lib/feedback-contract.ts 的 labels 保持一致。
STATUS_LABELS = {
    "draft": "草稿",
    "submitted": "已收到，正在确认细节",
    "approved": "已开始 AI 制作",
    "queued": "已进入建模队列",
    "modelling": "AI 建模中",
    "reviewing": "审核中",
    "live": "已上线",
    "resolved": "已处理",
    "need_info": "需要补充信息",
    "rejected": "未采纳",
    "duplicate": "与已有反馈重复",
    "unbanned": "已核实并解除限制",
    "upheld": "已核实，维持原判",
}


def fmt_count(value: Optional[int]) -> str:
    """计数展示：未知显示 ``—``。"""
    return DASH if value is None else str(value)


def status_label(status: str) -> str:
    """反馈状态转中文；未收录的状态原样返回。"""
    return STATUS_LABELS.get(status, status or "未知")


def fmt_time(timestamp: Optional[int]) -> str:
    """时间戳转北京时间 ``MM-DD HH:MM``。"""
    if not timestamp:
        return ""
    try:
        return datetime.fromtimestamp(int(timestamp), tz=BEIJING).strftime("%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return ""


def _now_text() -> str:
    """当前北京时间，精确到分钟。"""
    return "数据时间 " + datetime.now(tz=BEIJING).strftime("%m-%d %H:%M")


def _header(prefix: str, title: str) -> List[str]:
    """统一标题块：可选前缀 + 加粗标题。"""
    lines: List[str] = []
    if prefix:
        lines.append(prefix)
    lines.append(f"**{title}**")
    return lines


def format_stats(
    live: Optional[LiveStats],
    stats: Optional[AdminStats],
    visitors: Optional[DailyVisitors],
    prefix: str = "",
) -> str:
    """渲染一份数据总览（Markdown）。

    Args:
        live: ``/api/live`` 的结果；取不到时传 None，对应行显示 ``—``。
        stats: 后台统计；未配置管理员账号时为 None。
        visitors: 今日访客；未配置管理员账号时为 None。
        prefix: 首行前缀，留空则直接以标题开头。

    Returns:
        多行 Markdown 文本。
    """
    lines = _header(prefix, "网上桂林 · 实时数据")

    # 联机在线人数是首页「联机模式」卡的真值；全站在线是 5 分钟活跃会话。
    # 两个口径的区别写进 README 与配置说明即可，聊天里只留数字，读者不需要括号解释。
    mp = live.mp if live else None
    online = live.online if live else None
    lines.append(f"- **联机在线**：{fmt_count(mp)} 人")
    lines.append(f"- **全站在线**：{fmt_count(online)} 人")
    lines.append(f"- **今日访客**：{fmt_count(visitors.current if visitors else None)} 人")
    lines.append(f"- **用户总数**：{fmt_count(stats.total if stats else None)} 人")

    extras: List[str] = []
    if stats and stats.new_24h is not None:
        extras.append(f"24 小时新增 {fmt_count(stats.new_24h)} 人")
    if stats and stats.pending is not None:
        extras.append(f"待处理反馈 {fmt_count(stats.pending)} 条")
    if extras:
        lines.append("")
        lines.append(" · ".join(extras))

    lines.append("")
    lines.append(f"> {_now_text()}")
    return "\n".join(lines)


def format_feedback_push(item: FeedbackItem, max_chars: int = 300, prefix: str = "") -> str:
    """渲染一条反馈推送（Markdown）。

    Args:
        item: 反馈记录。
        max_chars: 正文最多展示多少字符，超出截断并加省略号。
        prefix: 首行前缀。

    Returns:
        多行 Markdown 文本。
    """
    body = " ".join((item.body or "").split())
    if max_chars > 0 and len(body) > max_chars:
        body = body[:max_chars].rstrip() + "…"

    lines = _header(prefix, f"新的用户反馈 · {item.kind or '未分类'}")
    lines.append(f"- **标题**：{item.title or '（无标题）'}")
    if body:
        lines.append(f"- **内容**：{body}")

    meta: List[str] = []
    if item.nickname:
        meta.append(f"提交人 {item.nickname}")
    stamp = fmt_time(item.submitted_at)
    if stamp:
        meta.append(f"时间 {stamp}")
    meta.append(f"状态 {status_label(item.status)}")
    lines.append(f"- **记录**：{' · '.join(meta)}")
    lines.append(f"- **编号**：`{item.id}`")
    return "\n".join(lines)


def format_feedback_list(items: List[FeedbackItem], limit: int = 10, prefix: str = "") -> str:
    """渲染反馈队列摘要（``/反馈列表`` 指令用），表格形式。

    表格比逐条两行的列表更容易横向扫读状态；列宽按内容裁剪，避免标题过长把表格撑歪。
    QQ 官方机器人对表格的支持弱于标题/列表，若某端不渲染会退化成竖线文本——这仍然
    比一长串两行记录好读。

    Args:
        items: 待处理反馈。
        limit: 最多展示几行。
        prefix: 首行前缀。

    Returns:
        多行 Markdown 文本。
    """
    lines = _header(prefix, "待处理反馈")
    if not items:
        lines.append("反馈队列是空的，暂时没有待处理记录。")
        return "\n".join(lines)

    shown = items[:limit]
    lines.append(f"共 **{len(items)}** 条，按最近更新排序。")
    lines.append("")
    lines.append("| 标题 | 类型 | 状态 | 提交人 | 时间 |")
    lines.append("| --- | --- | --- | --- | --- |")
    for item in shown:
        lines.append(
            "| {title} | {kind} | {status} | {nick} | {time} |".format(
                title=_cell(item.title or "（无标题）", 24),
                kind=_cell(item.kind or DASH, 8),
                status=_cell(status_label(item.status), 10),
                nick=_cell(item.nickname or DASH, 10),
                time=_cell(fmt_time(item.submitted_at) or DASH, 11),
            )
        )

    if len(items) > limit:
        lines.append("")
        lines.append(f"> 还有 {len(items) - limit} 条未显示。")
    return "\n".join(lines)


def _cell(text: str, limit: int) -> str:
    """把单元格内容压成一行并截断，避免竖线破坏表格结构。"""
    flat = " ".join(str(text or "").split()).replace("|", "／")
    if len(flat) > limit:
        flat = flat[: limit - 1].rstrip() + "…"
    return flat or DASH


def format_status_report(
    *,
    live_ok: bool,
    admin_ready: bool,
    bridge_ready: bool,
    push_targets: int,
    poll_seconds: int,
    pushed: int,
    prefix: str = "",
) -> str:
    """``/桂林状态`` 的自检文案（Markdown）。"""
    lines = _header(prefix, "网上桂林插件状态")
    lines.append(f"- **公开接口**：{'正常' if live_ok else '异常'}")
    lines.append(
        "- **管理员账号**："
        + ("已配置" if admin_ready else f"未配置（今日访客/用户总数不可用）")
    )
    lines.append(
        "- **反馈令牌**："
        + ("已配置" if bridge_ready else "未配置（自动反馈推送关闭）")
    )
    lines.append(f"- **推送目标**：{push_targets} 个会话")
    lines.append(
        "- **轮询间隔**："
        + (f"{poll_seconds} 秒" if poll_seconds else "关闭（仅手动 /反馈列表）")
    )
    lines.append(f"- **已推送记录**：{pushed} 条")
    return "\n".join(lines)
