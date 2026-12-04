"""网上桂林（桂林OL）数据查询与反馈推送插件。

插件有两个职责：

1. 白名单群里的成员可以查询站点公开数据（联机在线人数、全站在线、今日访客、
   用户总数、待处理反馈数）。全部是只读 HTTP，插件不缓存业务数据、不落库。
2. 定时拉取站点反馈队列，把新的用户反馈推送到白名单群，让运维和玩家都能第一
   时间看到有人提了什么。

配置缺失时逐项降级：没有管理员账号就只显示公开数据，没有 bridge_token 就不
开启自动推送，任何一项都不会阻止插件加载。
"""

from __future__ import annotations

import asyncio
import os
from typing import List, Optional

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register

from .lib.client import GlolClient, GlolError
from .lib.config import GlolConfig
from .lib.format import (
    format_feedback_list,
    format_stats,
    format_status_report,
)
from .lib.ledger import PushLedger
from .lib.push import Pusher
from .lib.service import FeedbackPusher, StatsService
from .lib.targets import TargetStore

PLUGIN_NAME = "astrbot_plugin_glol"

# 指令别名：中文为主，英文短名方便手机输入（别名里不重复主指令名）。
STATS_COMMANDS = {"glol", "桂林数据", "桂林在线", "在线人数"}
FEEDBACK_COMMANDS = {"glol反馈"}
STATUS_COMMANDS = {"glol状态"}
TARGET_COMMANDS = {"glol目标"}


def _group_id(event: AstrMessageEvent) -> str:
    """取当前会话的群号；私聊返回空字符串。"""
    getter = getattr(event, "get_group_id", None)
    value = getter() if callable(getter) else ""
    return str(value).strip() if value else ""


def _data_dir() -> str:
    """插件数据目录：优先用 AstrBot 的 plugin_data 路径。"""
    try:
        from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path

        base = get_astrbot_plugin_data_path()
    except Exception:  # noqa: BLE001 - 不同版本路径工具可能不同，回落到 home
        base = os.path.join(os.path.expanduser("~"), ".astrbot", "data", "plugin_data")
    return os.path.join(base, PLUGIN_NAME)


@register(
    PLUGIN_NAME,
    "fhzit",
    "查询网上桂林在线数据，并把用户反馈推送到白名单群",
    "v1.0.0",
)
class GlolPlugin(Star):
    """网上桂林数据助手。"""

    def __init__(self, context: Context, config=None):
        super().__init__(context)
        self.raw_config = config
        self.plugin_config = GlolConfig.from_mapping(config)

        data_dir = _data_dir()
        self.targets = TargetStore(os.path.join(data_dir, "targets.json"))
        self.ledger = PushLedger(os.path.join(data_dir, "pushed.json"))

        self.client = GlolClient(self.plugin_config, logger)
        self.stats = StatsService(self.client, self.plugin_config, logger)
        self.pusher = FeedbackPusher(
            self.plugin_config,
            self.client,
            self.ledger,
            Pusher(self.context, logger),
            logger,
        )
        self._poll_task: Optional[asyncio.Task] = None
        self._first_seed_pending = True

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------

    async def initialize(self):
        """记录配置状态，并在需要时启动反馈轮询。"""
        config = self.plugin_config

        if config.dropped_groups:
            logger.warning(
                "[GLOL] 以下群号形状不合法，已忽略：%s。"
                "正确写法是纯群号或 3-64 位字母数字（不要带 UMO 前缀）。",
                config.dropped_groups,
            )
        if config.dropped_umos:
            logger.warning(
                "[GLOL] 以下推送会话形状不合法，已忽略：%s。"
                "正确写法形如 aiocqhttp:GroupMessage:123456789。",
                config.dropped_umos,
            )
        if not config.group_ids:
            logger.warning(
                "[GLOL] 群号白名单为空：群内指令不会生效；"
                "把机器人拉进群后发送 /glol目标 可取得会话标识。"
            )
        if not config.admin_ready:
            logger.info(
                "[GLOL] 未配置 admin_email / admin_password："
                "今日访客与用户总数不可用，其余数据照常查询。"
            )
        if not config.bridge_ready:
            logger.info("[GLOL] 未配置 bridge_token：自动反馈推送已关闭。")
        elif config.polling_enabled:
            self._poll_task = asyncio.create_task(self._poll_loop())
            logger.info("[GLOL] 反馈轮询已启动，间隔 %s 秒。", config.poll_seconds)

    async def terminate(self):
        """停掉轮询并关闭 HTTP 会话。"""
        task, self._poll_task = self._poll_task, None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        await self.client.close()

    # ------------------------------------------------------------------
    # 轮询
    # ------------------------------------------------------------------

    async def _resolve_targets(self) -> List[str]:
        """所有可用的主动推送会话：显式配置 + 学习到的 + 群号拼装。"""
        umos: List[str] = []
        for umo in list(self.plugin_config.push_umos) + self.targets.all() + self.plugin_config.derived_umos():
            if umo and umo not in umos:
                umos.append(umo)
        return umos

    async def _poll_loop(self):
        """按配置间隔轮询反馈队列；单轮失败只记日志，不退出循环。"""
        config = self.plugin_config
        while True:
            try:
                seed_only = self._first_seed_pending and not config.push_existing_on_first_run
                outcome = await self.pusher.run_once(self._resolve_targets, seed_only=seed_only)
                if seed_only and not outcome.errors:
                    # 只有真正读到队列才算播种成功；网络失败时保留标记，
                    # 否则下一轮会把积压的历史反馈一次性刷进群。
                    self._first_seed_pending = False
                    if outcome.skipped:
                        logger.info(
                            "[GLOL] 首次启动已把 %s 条历史反馈记为已推送，"
                            "之后只推新记录（push_existing_on_first_run 可改）。",
                            outcome.skipped,
                        )
                elif outcome.busy:
                    logger.debug("[GLOL] 上一轮推送还没结束，本轮跳过。")
                elif outcome.pushed:
                    logger.info("[GLOL] 已推送 %s 条新反馈。", outcome.pushed)
                if outcome.errors:
                    logger.warning("[GLOL] 本轮推送问题：%s", "；".join(outcome.errors[:3]))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 轮询线程必须活下去
                logger.warning("[GLOL] 反馈轮询异常: %s", exc)
            await asyncio.sleep(config.poll_seconds or 300)

    # ------------------------------------------------------------------
    # 权限
    # ------------------------------------------------------------------

    def _gate(self, event: AstrMessageEvent) -> Optional[str]:
        """返回值非空表示应当拒绝，内容是给用户的说明。"""
        group_id = _group_id(event)
        if group_id:
            if not self.plugin_config.is_group_allowed(group_id):
                return "本群未在「网上桂林」插件的白名单内，暂时不能查询。"
            # 白名单群的会话标识是主动推送最可靠的来源，顺手记下来。
            if self.targets.remember(group_id, event.unified_msg_origin):
                self.targets.save()
            return None
        if not self.plugin_config.allow_private:
            return "请在已授权的群聊中使用，或让管理员开启私聊查询。"
        return None

    # ------------------------------------------------------------------
    # 指令
    # ------------------------------------------------------------------

    @filter.command("桂林", alias=STATS_COMMANDS)
    async def glol_stats(self, event: AstrMessageEvent):
        """查询网上桂林实时数据：/桂林"""
        denied = self._gate(event)
        if denied:
            yield event.plain_result(denied)
            return

        snapshot = await self.stats.snapshot()
        if not snapshot.live_ok and not snapshot.admin_ok:
            yield event.plain_result(
                "暂时连不上网上桂林的数据接口"
                + (f"（{snapshot.live_error}）" if snapshot.live_error else "")
                + "，请稍后再试。"
            )
            return

        if not snapshot.live_ok and snapshot.admin_ok:
            # 公开接口挂了但后台还能读：仍然给出后台数字，并说明在线数据缺失。
            text = format_stats(
                None,
                snapshot.admin,
                snapshot.visitors,
                prefix=self.plugin_config.message_prefix,
                style=self.plugin_config.format_style,
            )
            yield event.plain_result(text + "\n（在线数据暂时取不到）")
            return

        text = format_stats(
            snapshot.live,
            snapshot.admin,
            snapshot.visitors,
            prefix=self.plugin_config.message_prefix,
            style=self.plugin_config.format_style,
        )
        if not snapshot.admin_ok:
            text += "\n（今日访客与用户总数需要管理员账号，暂不可用）"
        yield event.plain_result(text)

    @filter.command("桂林反馈", alias=FEEDBACK_COMMANDS)
    async def glol_feedback(self, event: AstrMessageEvent):
        """查看待处理反馈列表：/桂林反馈"""
        denied = self._gate(event)
        if denied:
            yield event.plain_result(denied)
            return

        if not self.plugin_config.bridge_ready:
            yield event.plain_result("管理员未配置 bridge_token，无法读取反馈队列。")
            return

        try:
            items = await self.client.pending_feedback()
        except GlolError as exc:
            yield event.plain_result(f"读取反馈队列失败：{exc.detail or exc.code}")
            return

        yield event.plain_result(
            format_feedback_list(items, prefix=self.plugin_config.message_prefix)
        )

    @filter.command("桂林状态", alias=STATUS_COMMANDS)
    async def glol_status(self, event: AstrMessageEvent):
        """插件自检：/桂林状态"""
        denied = self._gate(event)
        if denied:
            yield event.plain_result(denied)
            return

        snapshot = await self.stats.snapshot()
        text = format_status_report(
            live_ok=snapshot.live_ok,
            admin_ready=self.plugin_config.admin_ready and snapshot.admin_ok,
            bridge_ready=self.plugin_config.bridge_ready,
            push_targets=len(await self._resolve_targets()),
            poll_seconds=self.plugin_config.poll_seconds,
            pushed=len(self.ledger),
            prefix=self.plugin_config.message_prefix,
        )
        yield event.plain_result(text)

    @filter.command("桂林目标", alias=TARGET_COMMANDS)
    async def glol_target(self, event: AstrMessageEvent):
        """返回当前会话标识，便于填写配置：/桂林目标"""
        denied = self._gate(event)
        if denied:
            yield event.plain_result(denied)
            return

        group_id = _group_id(event)
        lines = ["当前会话标识（复制到 push_umos 或群号白名单）：", event.unified_msg_origin]
        if group_id:
            lines.append(f"群号：{group_id}")
            if self.plugin_config.is_group_allowed(group_id):
                lines.append("本群已在白名单内。")
            else:
                lines.append("本群还不在白名单内，把上面的群号填进 group_ids 即可。")
        else:
            lines.append("这是私聊会话；主动推送建议使用群聊会话标识。")
        yield event.plain_result("\n".join(lines))
