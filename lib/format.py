"""消息文案：把站点数据渲染成群聊里读得懂的一段文本。

所有函数都是纯函数，返回字符串、不碰 AstrBot 对象。AstrBot 会并发派发事件，
把文案挂在实例属性上会被另一个会话读到，所以一律由调用方接收返回值。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import List, Optional

from .client import AdminStats, DailyVisitors, FeedbackItem, LiveStats

BEIJING = timezone(timedelta(hours=8))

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
    return "—" if value is None else str(value)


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


def format_stats(
    live: Optional[LiveStats],
    stats: Optional[AdminStats],
    visitors: Optional[DailyVisitors],
    prefix: str = "",
    style: str = "plain",
) -> str:
    """渲染一份数据总览。

    Args:
        live: ``/api/live`` 的结果；取不到时传 None，对应行显示 ``—``。
        stats: 后台统计；未配置管理员账号时为 None。
        visitors: 今日访客；未配置管理员账号时为 None。
        prefix: 首行前缀，留空则直接以标题开头。
        style: ``markdown`` 会加粗标题与字段名，``plain`` 只用普通文本。

    Returns:
        多行文本。
    """
    def bold(text: str) -> str:
        return f"**{text}**" if style == "markdown" else text

    heading = "网上桂林 · 实时数据"
    lines: List[str] = []
    if prefix:
        lines.append(prefix)
    lines.append(bold(heading))

    # 联机在线人数是首页「联机模式」卡的真值；全站在线是 5 分钟活跃会话，
    # 两者含义不同，分开写清楚，避免读者把浏览网页的人当成在服务器里的人。
    mp = live.mp if live else None
    online = live.online if live else None
    lines.append(f"联机在线：{bold(fmt_count(mp))} 人（联机服已进入）")
    lines.append(f"全站在线：{fmt_count(online)} 人（5 分钟内活跃）")

    lines.append(f"今日访客：{bold(fmt_count(visitors.current if visitors else None))} 人")
    total = stats.total if stats else None
    lines.append(f"用户总数：{bold(fmt_count(total))} 人")
    if stats and stats.new_24h is not None:
        lines.append(f"24 小时新增：{fmt_count(stats.new_24h)} 人")
    if stats and stats.pending is not None:
        lines.append(f"待处理反馈：{fmt_count(stats.pending)} 条")

    lines.append("")
    lines.append(_now_text())
    return "\n".join(lines)


def _now_text() -> str:
    """当前北京时间，精确到分钟。"""
    return "数据时间 " + datetime.now(tz=BEIJING).strftime("%m-%d %H:%M")


def format_degraded(prefix: str = "") -> str:
    """后台数据不可用时给群里的说明。"""
    lines: List[str] = []
    if prefix:
        lines.append(prefix)
    lines.append("网上桂林 · 实时数据")
    lines.append("今日访客与用户总数需要管理员账号，当前未配置或登录失败。")
    lines.append("其余数据仍可查询；管理员可在插件配置里填写 admin_email / admin_password。")
    return "\n".join(lines)


def format_feedback_push(item: FeedbackItem, max_chars: int = 300, prefix: str = "") -> str:
    """渲染一条反馈推送。

    Args:
        item: 反馈记录。
        max_chars: 正文最多展示多少字符，超出截断并加省略号。
        prefix: 首行前缀。

    Returns:
        多行文本。
    """
    body = " ".join((item.body or "").split())
    if max_chars > 0 and len(body) > max_chars:
        body = body[:max_chars].rstrip() + "…"

    lines: List[str] = []
    if prefix:
        lines.append(prefix)
    lines.append(f"新的用户反馈 · {item.kind or '未分类'}")
    lines.append(f"标题：{item.title or '（无标题）'}")
    if body:
        lines.append(f"内容：{body}")
    meta: List[str] = []
    if item.nickname:
        meta.append(f"提交人：{item.nickname}")
    stamp = fmt_time(item.submitted_at)
    if stamp:
        meta.append(f"时间：{stamp}")
    meta.append(f"状态：{status_label(item.status)}")
    if meta:
        lines.append(" · ".join(meta))
    lines.append(f"编号：{item.id}")
    return "\n".join(lines)


def format_feedback_list(items: List[FeedbackItem], limit: int = 10, prefix: str = "") -> str:
    """渲染反馈队列摘要（``/桂林反馈`` 指令用）。"""
    lines: List[str] = []
    if prefix:
        lines.append(prefix)
    if not items:
        lines.append("反馈队列是空的，暂时没有待处理记录。")
        return "\n".join(lines)

    lines.append(f"待处理反馈：{len(items)} 条")
    for item in items[:limit]:
        stamp = fmt_time(item.submitted_at)
        head = f"· [{status_label(item.status)}] {item.title or '（无标题）'}"
        if item.kind:
            head += f"（{item.kind}）"
        lines.append(head)
        detail: List[str] = []
        if item.nickname:
            detail.append(item.nickname)
        if stamp:
            detail.append(stamp)
        detail.append(item.id[:8])
        lines.append("  " + " · ".join(detail))
    if len(items) > limit:
        lines.append(f"……还有 {len(items) - limit} 条未显示。")
    return "\n".join(lines)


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
    """``/桂林状态`` 的自检文案。"""
    lines: List[str] = []
    if prefix:
        lines.append(prefix)
    lines.append("网上桂林插件状态")
    lines.append(f"公开接口：{'正常' if live_ok else '异常'}")
    lines.append(f"管理员账号：{'已配置' if admin_ready else '未配置（今日访客/用户总数不可用）'}")
    lines.append(f"反馈令牌：{'已配置' if bridge_ready else '未配置（自动反馈推送关闭）'}")
    lines.append(f"推送目标：{push_targets} 个会话")
    lines.append(f"轮询间隔：{poll_seconds} 秒" if poll_seconds else "轮询间隔：关闭（仅手动 /glol反馈）")
    lines.append(f"本次已推送：{pushed} 条")
    return "\n".join(lines)
