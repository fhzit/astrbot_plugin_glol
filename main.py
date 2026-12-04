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

# 指令别名：主指令就是群里最常说的那句；别名只保留英文短名。
STATS_COMMANDS = {"glol"}
FEEDBACK_COMMANDS = {"glol反馈"}
STATUS_COMMANDS = {"glol状态"}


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
    "v1.1.0",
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
            Pusher(self.context, logger, max_chars=self.plugin_config.max_message_chars),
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
                "把机器人拉进群后，在群里发一次 /在线人数，插件会自动记住该群会话。"
            )
        if not config.admin_ready:
            logger.info(
                "[GLOL] 未配置管理员账号：今日访客与用户总数不可用，其余数据照常查询。"
                "在插件设置页填写管理员邮箱与密码即可开启。"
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
        """所有可用的主动推送会话：显式配置 + 学习到的 + 真实适配器补全。

        优先级与去重都是按「群」来做，而不是按 UMO 字符串：

        1. ``push_umos``：显式指定，直接用；
        2. 学习到的 UMO：插件真实收到过消息的会话，平台实例 ID 一定正确；
        3. 白名单里还没说过话的群：用**已加载的平台实例 ID** 拼装。

        第 3 步必须读真实适配器，不能猜：QQ 官方适配器的实例 ID 是面板里起的名字
        （如 ``csg_official``），猜成 ``qq_official`` 会得到一个不存在的会话，
        ``send_message`` 每轮返回 False 并刷告警。
        """
        group_of = lambda umo: umo.split(":", 2)[2] if umo.count(":") >= 2 else ""

        umos: List[str] = []
        covered: set = set()  # 已有真实会话的群标识

        for umo in self.plugin_config.push_umos:
            if umo and umo not in umos:
                umos.append(umo)
                covered.add(group_of(umo))

        for umo in self.targets.all():
            if umo and umo not in umos:
                umos.append(umo)
                covered.add(group_of(umo))

        for group_id in self.plugin_config.group_ids:
            if group_id in covered:
                continue  # 已经有真实会话，别再拼一个可能不存在的
            for umo in self._derived_umos_for(group_id):
                if umo not in umos:
                    umos.append(umo)
                    covered.add(group_id)

        return umos

    def _derived_umos_for(self, group_id: str) -> List[str]:
        """用**已加载**的群聊平台实例 ID 把群标识拼成 UMO。

        只处理确实加载着的适配器：拼给不存在的平台，发送时必然失败。
        """
        platform_manager = getattr(self.context, "platform_manager", None)
        instances = getattr(platform_manager, "platform_insts", None) or []
        candidates: List[str] = []

        for inst in instances:
            meta = getattr(inst, "meta", None)
            try:
                info = meta() if callable(meta) else None
            except Exception:  # noqa: BLE001
                continue
            if info is None:
                continue
            platform_id = str(getattr(info, "id", "") or "")
            if not platform_id:
                continue
            umo = f"{platform_id}:GroupMessage:{group_id}"
            if umo not in candidates:
                candidates.append(umo)

        if candidates:
            return candidates
        # 没有可枚举的适配器（测试/旧版本）时退回配置里的 platform_id。
        platform_id = self.plugin_config.platform_id
        return [f"{platform_id}:GroupMessage:{group_id}"] if platform_id else []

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
                return "**本群未授权**\n\n本群不在「网上桂林」插件的群号白名单内，暂时不能查询。"
            # 白名单群的会话标识是主动推送最可靠的来源，顺手记下来。
            if self.targets.remember(group_id, event.unified_msg_origin):
                self.targets.save()
            return None
        if not self.plugin_config.allow_private:
            return "**请在群聊中使用**\n\n私聊查询已关闭，或让管理员在插件设置里开启「允许私聊查询」。"
        return None

    # ------------------------------------------------------------------
    # 指令
    # ------------------------------------------------------------------

    @filter.command("在线人数", alias=STATS_COMMANDS)
    async def glol_stats(self, event: AstrMessageEvent):
        """查询网上桂林实时数据：/在线人数"""
        denied = self._gate(event)
        if denied:
            yield event.plain_result(denied)
            return

        snapshot = await self.stats.snapshot()
        if not snapshot.live_ok and not snapshot.admin_ok:
            yield event.plain_result(
                "**暂时连不上数据接口**\n\n"
                + (f"错误：`{snapshot.live_error}`\n\n" if snapshot.live_error else "")
                + "请稍后再试。"
            )
            return

        if not snapshot.live_ok and snapshot.admin_ok:
            # 公开接口挂了但后台还能读：仍然给出后台数字，并说明在线数据缺失。
            text = format_stats(
                None,
                snapshot.admin,
                snapshot.visitors,
                prefix=self.plugin_config.message_prefix,
            )
            yield event.plain_result(text + "\n\n> 在线数据暂时取不到。")
            return

        text = format_stats(
            snapshot.live,
            snapshot.admin,
            snapshot.visitors,
            prefix=self.plugin_config.message_prefix,
        )
        if not snapshot.admin_ok:
            text += "\n\n> 今日访客与用户总数需要管理员账号，暂不可用。"
        yield event.plain_result(text)

    @filter.command("反馈列表", alias=FEEDBACK_COMMANDS)
    async def glol_feedback(self, event: AstrMessageEvent):
        """查看待处理反馈列表：/反馈列表"""
        denied = self._gate(event)
        if denied:
            yield event.plain_result(denied)
            return

        if not self.plugin_config.bridge_ready:
            yield event.plain_result(
                "**反馈队列未启用**\n\n管理员未填写反馈队列令牌，无法读取反馈队列。"
            )
            return

        try:
            items = await self.client.pending_feedback()
        except GlolError as exc:
            yield event.plain_result(
                f"**读取反馈队列失败**\n\n错误：`{exc.detail or exc.code}`"
            )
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
