"""网上桂林站点接口客户端。

只用两类只读接口：

* 公开接口 ``GET /api/live``：全站 5 分钟活跃会话数与联机服已 join 玩家数。
* 后台接口 ``GET /api/admin/stats`` 与 ``GET /api/admin/overview``：用户总数与
  今日访客。后台接口需要管理员会话，因此这里做一次账号登录并把 ``glol_session``
  缓存起来，401 时再续期；登录失败会进入退避，避免把站点登录限流打满。
* 反馈队列 ``GET /api/bridge/pending``：机器人令牌（Bearer）只读拉取，供自动
  推送使用。该令牌能改反馈状态，插件本身只发 GET，绝不写。

所有方法在失败时抛 :class:`GlolError`，由调用方决定是报错还是降级显示。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import aiohttp

from .config import GlolConfig


class GlolError(Exception):
    """接口调用失败。

    Attributes:
        code: 机器可读的错误码（``http_401``、``timeout``、``bad_json`` 等）。
        detail: 面向日志的简短说明。
    """

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass
class LiveStats:
    """公开在线数据。"""

    online: Optional[int] = None
    mp: Optional[int] = None


@dataclass
class AdminStats:
    """后台统计：用户总数 / 待处理反馈。"""

    total: Optional[int] = None
    verified: Optional[int] = None
    new_24h: Optional[int] = None
    pending: Optional[int] = None
    banned: Optional[int] = None


@dataclass
class DailyVisitors:
    """今日访客。"""

    current: Optional[int] = None
    previous: Optional[int] = None


@dataclass
class FeedbackItem:
    """反馈队列中的一条记录（只保留推送需要展示的字段）。"""

    id: str = ""
    kind: str = ""
    title: str = ""
    body: str = ""
    status: str = ""
    submitted_at: Optional[int] = None
    nickname: str = ""

    @classmethod
    def from_payload(cls, payload: Dict[str, Any]) -> "FeedbackItem":
        def as_int(value: Any) -> Optional[int]:
            try:
                return int(value)
            except (TypeError, ValueError):
                return None

        return cls(
            id=str(payload.get("id") or ""),
            kind=str(payload.get("kind") or ""),
            title=str(payload.get("title") or ""),
            body=str(payload.get("body") or ""),
            status=str(payload.get("status") or ""),
            submitted_at=as_int(payload.get("submitted_at") or payload.get("created_at")),
            nickname=str(payload.get("submitter_nickname") or ""),
        )


LOGIN_BACKOFF_SECONDS = 300


@dataclass
class GlolClient:
    """站点接口客户端；同一实例内的会话与登录退避共享状态。"""

    config: GlolConfig
    logger: Any = None
    session: Optional[aiohttp.ClientSession] = None
    _cookie: str = ""
    _cookie_at: float = 0.0
    _login_blocked_until: float = 0.0
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _owns_session: bool = False

    # ------------------------------------------------------------------
    # 基础请求
    # ------------------------------------------------------------------

    @property
    def origin(self) -> str:
        return self.config.base_url.rstrip("/")

    def _timeout(self) -> aiohttp.ClientTimeout:
        seconds = self.config.request_timeout_seconds
        return aiohttp.ClientTimeout(total=seconds)

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession(timeout=self._timeout())
            self._owns_session = True
        return self.session

    async def close(self) -> None:
        """关闭自建的会话。"""
        if self._owns_session and self.session and not self.session.closed:
            await self.session.close()
        self.session = None
        self._owns_session = False

    async def _request(
        self,
        method: str,
        path: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        expect: Tuple[int, ...] = (200,),
    ) -> aiohttp.ClientResponse:
        session = await self._ensure_session()
        try:
            return await session.request(
                method,
                f"{self.origin}{path}",
                headers=headers,
                json=json_body,
            )
        except asyncio.TimeoutError as exc:
            raise GlolError("timeout", f"{method} {path} 超时") from exc
        except aiohttp.ClientError as exc:
            raise GlolError("network", f"{method} {path}: {exc}") from exc

    # ------------------------------------------------------------------
    # 公开接口
    # ------------------------------------------------------------------

    async def live(self) -> LiveStats:
        """读取全站在线人数与联机人数。"""
        response = await self._request("GET", "/api/live", headers={"Accept": "application/json"})
        try:
            if response.status != 200:
                raise GlolError(f"http_{response.status}", "/api/live")
            payload = await response.json(content_type=None)
        except ValueError as exc:
            raise GlolError("bad_json", "/api/live 返回不是 JSON") from exc
        finally:
            response.release()

        def as_count(value: Any) -> Optional[int]:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None
            return max(0, int(value))

        return LiveStats(online=as_count(payload.get("online")), mp=as_count(payload.get("mp")))

    # ------------------------------------------------------------------
    # 管理员会话
    # ------------------------------------------------------------------

    @property
    def logged_in(self) -> bool:
        return bool(self._cookie)

    async def _login(self) -> str:
        """用配置里的管理员账号换一个 glol_session。"""
        if not self.config.admin_ready:
            raise GlolError("no_admin", "未配置管理员邮箱或密码")

        now = time.monotonic()
        if now < self._login_blocked_until:
            raise GlolError("login_backoff", "登录失败退避中")

        headers = {
            "Origin": self.origin,
            "Referer": f"{self.origin}/",
            "Accept": "application/json",
        }
        response = await self._request(
            "POST",
            "/api/auth/login",
            headers=headers,
            json_body={"email": self.config.admin_email, "password": self.config.admin_password},
        )
        try:
            if response.status != 200:
                # 401=账号密码错，429=限流/锁定；两种都退避，宁可少查也不要打进封禁。
                self._login_blocked_until = now + LOGIN_BACKOFF_SECONDS
                self._cookie = ""
                raise GlolError(f"login_{response.status}", "管理员登录被拒绝")
            cookie = ""
            for raw in response.headers.getall("Set-Cookie", []):
                for part in raw.split(";"):
                    name, _, value = part.strip().partition("=")
                    if name == "glol_session" and value:
                        cookie = value
            if not cookie:
                self._login_blocked_until = now + LOGIN_BACKOFF_SECONDS
                raise GlolError("no_cookie", "登录响应没有会话 Cookie")
            self._cookie = cookie
            self._cookie_at = now
            return cookie
        finally:
            response.release()

    async def _cookie_header(self, force: bool = False) -> Dict[str, str]:
        async with self._lock:
            if force or not self._cookie:
                await self._login()
            return {"Cookie": f"glol_session={self._cookie}"}

    async def _admin_json(self, path: str) -> Any:
        """带会话访问后台接口，401 时续期一次。"""
        headers = await self._cookie_header()
        headers["Accept"] = "application/json"
        for attempt in (0, 1):
            response = await self._request("GET", path, headers=headers)
            try:
                if response.status == 401:
                    if attempt:
                        raise GlolError("admin_unauthorized", f"{path} 会话无效")
                    headers = await self._cookie_header(force=True)
                    headers["Accept"] = "application/json"
                    continue
                if response.status != 200:
                    raise GlolError(f"http_{response.status}", path)
                try:
                    return await response.json(content_type=None)
                except ValueError as exc:
                    raise GlolError("bad_json", f"{path} 返回不是 JSON") from exc
            finally:
                response.release()
        raise GlolError("admin_unauthorized", path)

    async def _admin_json_quiet(self, path: str) -> Any:
        """后台接口的降级版本：没配账号或登录被拒时返回 None，不抛异常。"""
        if not self.config.admin_ready:
            return None
        try:
            return await self._admin_json(path)
        except GlolError as exc:
            if self.logger:
                self.logger.debug(f"[GLOL] 后台接口 {path} 不可用: {exc}")
            return None

    async def admin_stats(self) -> Optional[AdminStats]:
        """用户总数与待处理反馈数；后台不可用时返回 None。"""
        payload = await self._admin_json_quiet("/api/admin/stats")
        if not isinstance(payload, dict):
            return None

        def as_int(value: Any) -> Optional[int]:
            try:
                return max(0, int(value))
            except (TypeError, ValueError):
                return None

        return AdminStats(
            total=as_int(payload.get("total")),
            verified=as_int(payload.get("verified")),
            new_24h=as_int(payload.get("new_24h")),
            pending=as_int(payload.get("pending")),
            banned=as_int(payload.get("banned")),
        )

    async def visitors_today(self, now_ts: Optional[float] = None) -> Optional[DailyVisitors]:
        """今日访客（北京时间当天 0 点起去重访客数）。"""
        start, end = today_range(now_ts)
        query = f"?from={quote(start)}&to={quote(end)}"
        payload = await self._admin_json_quiet(f"/api/admin/overview{query}")
        if not isinstance(payload, dict):
            return None
        entry = payload.get("visitors")
        if not isinstance(entry, dict):
            return None

        def as_int(value: Any) -> Optional[int]:
            try:
                return max(0, int(value))
            except (TypeError, ValueError):
                return None

        return DailyVisitors(current=as_int(entry.get("current")), previous=as_int(entry.get("previous")))

    # ------------------------------------------------------------------
    # 反馈队列
    # ------------------------------------------------------------------

    async def pending_feedback(self) -> List[FeedbackItem]:
        """拉取待处理反馈队列；未配置令牌时抛错（由调用方决定是否静默）。"""
        if not self.config.bridge_ready:
            raise GlolError("no_bridge_token", "未配置 bridge_token")
        headers = {
            "Authorization": f"Bearer {self.config.bridge_token}",
            "Accept": "application/json",
        }
        response = await self._request("GET", "/api/bridge/pending", headers=headers)
        try:
            if response.status == 401:
                raise GlolError("bridge_unauthorized", "bridge_token 无效或未启用")
            if response.status != 200:
                raise GlolError(f"http_{response.status}", "/api/bridge/pending")
            try:
                payload = await response.json(content_type=None)
            except ValueError as exc:
                raise GlolError("bad_json", "/api/bridge/pending 返回不是 JSON") from exc
        finally:
            response.release()
        if not isinstance(payload, list):
            raise GlolError("bad_payload", "反馈队列不是数组")
        return [FeedbackItem.from_payload(item) for item in payload if isinstance(item, dict)]


# ----------------------------------------------------------------------
# 时间工具
# ----------------------------------------------------------------------

BEIJING_OFFSET_SECONDS = 8 * 3600


def beijing_day_start(now_ts: Optional[float] = None) -> int:
    """返回北京时间当天 0 点的时间戳（秒）。"""
    now = time.time() if now_ts is None else now_ts
    shifted = int(now) + BEIJING_OFFSET_SECONDS
    return shifted - (shifted % 86400) - BEIJING_OFFSET_SECONDS


def today_range(now_ts: Optional[float] = None) -> Tuple[str, str]:
    """返回后台看板需要的 ISO 时间区间：今天 0 点到此刻。"""
    from datetime import datetime, timezone

    now = time.time() if now_ts is None else now_ts
    start = datetime.fromtimestamp(beijing_day_start(now), tz=timezone.utc)
    end = datetime.fromtimestamp(now, tz=timezone.utc)

    def iso(value: "datetime") -> str:
        return value.isoformat().replace("+00:00", "Z")

    return iso(start), iso(end)


def quote(value: str) -> str:
    """只做最小转义：ISO 时间戳里的 ':' 在查询串里安全，但 '+' 会变空格。"""
    return value.replace("+", "%2B")
