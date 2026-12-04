"""接口客户端测试：用本地 aiohttp 服务模拟站点接口。"""

import asyncio
import json

from aiohttp import web

from astrbot_plugin_glol.lib.client import GlolClient, GlolError, beijing_day_start, today_range
from astrbot_plugin_glol.lib.config import GlolConfig


async def _start(app):
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = runner.addresses[0][1]
    return runner, f"http://127.0.0.1:{port}"


async def _stop(runner):
    await runner.cleanup()


def test_live_parses_counts():
    async def scenario():
        app = web.Application()

        async def live(request):
            return web.json_response({"online": 26, "mp": 8})

        app.router.add_get("/api/live", live)
        runner, base = await _start(app)
        client = GlolClient(GlolConfig.from_mapping({"base_url": base}))
        try:
            stats = await client.live()
            assert stats.online == 26
            assert stats.mp == 8
        finally:
            await client.close()
            await _stop(runner)

    asyncio.run(scenario())


def test_live_tolerates_missing_mp():
    async def scenario():
        app = web.Application()
        app.router.add_get("/api/live", lambda request: web.json_response({"online": 3}))
        runner, base = await _start(app)
        client = GlolClient(GlolConfig.from_mapping({"base_url": base}))
        try:
            stats = await client.live()
            assert stats.online == 3
            assert stats.mp is None
        finally:
            await client.close()
            await _stop(runner)

    asyncio.run(scenario())


def test_login_then_admin_stats_with_cookie():
    async def scenario():
        seen = {"cookie": "", "origin": ""}
        app = web.Application()

        async def login(request):
            body = await request.json()
            seen["origin"] = request.headers.get("Origin", "")
            if body.get("email") != "admin@example.com" or body.get("password") != "secret-pass":
                return web.json_response({"error": {"code": "credentials"}}, status=401)
            response = web.json_response({"id": "u1", "role": "admin"})
            response.headers.add("Set-Cookie", "glol_session=abc123; Path=/; HttpOnly; Secure")
            return response

        async def stats(request):
            if "glol_session=abc123" not in request.headers.get("Cookie", ""):
                return web.json_response({"error": {"code": "unauthorized"}}, status=401)
            seen["cookie"] = request.headers.get("Cookie", "")
            return web.json_response(
                {"total": 1024, "verified": 998, "new_24h": 6, "pending": 3, "banned": 2}
            )

        app.router.add_post("/api/auth/login", login)
        app.router.add_get("/api/admin/stats", stats)
        runner, base = await _start(app)

        config = GlolConfig.from_mapping(
            {"base_url": base, "admin_email": "admin@example.com", "admin_password": "secret-pass"}
        )
        client = GlolClient(config)
        try:
            result = await client.admin_stats()
            assert result is not None
            assert (result.total, result.verified, result.new_24h, result.pending) == (1024, 998, 6, 3)
            assert seen["cookie"] == "glol_session=abc123"
            # 登录请求必须带 Origin，站点会用它对写请求做 CSRF 校验。
            assert seen["origin"] == base
        finally:
            await client.close()
            await _stop(runner)

    asyncio.run(scenario())


def test_admin_reauth_on_401():
    async def scenario():
        calls = {"login": 0, "stats": 0}
        app = web.Application()

        async def login(request):
            calls["login"] += 1
            response = web.json_response({"role": "admin"})
            response.headers.add("Set-Cookie", f"glol_session=token{calls['login']}; Path=/")
            return response

        async def stats(request):
            calls["stats"] += 1
            # 第一次用旧 cookie 返回 401，续期后放行。
            if "token2" not in request.headers.get("Cookie", ""):
                return web.json_response({"error": {"code": "unauthorized"}}, status=401)
            return web.json_response({"total": 7})

        app.router.add_post("/api/auth/login", login)
        app.router.add_get("/api/admin/stats", stats)
        runner, base = await _start(app)

        config = GlolConfig.from_mapping(
            {"base_url": base, "admin_email": "a@b.c", "admin_password": "pw-123456"}
        )
        client = GlolClient(config)
        try:
            result = await client.admin_stats()
            assert result is not None and result.total == 7
            assert calls["login"] == 2  # 首次登录 + 401 后续期
        finally:
            await client.close()
            await _stop(runner)

    asyncio.run(scenario())


def test_login_failure_backs_off_without_raising():
    async def scenario():
        calls = {"login": 0}
        app = web.Application()

        async def login(request):
            calls["login"] += 1
            return web.json_response({"error": {"code": "credentials"}}, status=401)

        app.router.add_post("/api/auth/login", login)
        runner, base = await _start(app)
        config = GlolConfig.from_mapping(
            {"base_url": base, "admin_email": "a@b.c", "admin_password": "wrong-pass"}
        )
        client = GlolClient(config)
        try:
            # 后台接口在账号不可用时返回 None（降级），不把异常抛给指令层。
            assert await client.admin_stats() is None
            assert await client.admin_stats() is None
            # 退避期内不再打登录接口。
            assert calls["login"] == 1
        finally:
            await client.close()
            await _stop(runner)

    asyncio.run(scenario())


def test_visitors_today_query_format():
    async def scenario():
        captured = {}
        app = web.Application()

        async def login(request):
            response = web.json_response({"role": "admin"})
            response.headers.add("Set-Cookie", "glol_session=ok; Path=/")
            return response

        async def overview(request):
            captured.update(dict(request.query))
            return web.json_response(
                {"visitors": {"current": 128, "previous": 90}, "sessions": {"current": 300}}
            )

        app.router.add_post("/api/auth/login", login)
        app.router.add_get("/api/admin/overview", overview)
        runner, base = await _start(app)
        config = GlolConfig.from_mapping(
            {"base_url": base, "admin_email": "a@b.c", "admin_password": "pw-123456"}
        )
        client = GlolClient(config)
        try:
            visitors = await client.visitors_today()
            assert visitors is not None
            assert visitors.current == 128
            assert visitors.previous == 90
            assert captured["from"].endswith("Z")
            assert captured["from"].endswith("16:00:00Z")  # 北京 0 点 = UTC 前一日 16 点
        finally:
            await client.close()
            await _stop(runner)

    asyncio.run(scenario())


def test_pending_feedback_requires_token():
    async def scenario():
        client = GlolClient(GlolConfig.from_mapping({}))
        try:
            try:
                await client.pending_feedback()
            except GlolError as exc:
                assert exc.code == "no_bridge_token"
            else:  # pragma: no cover - 明确失败
                raise AssertionError("缺少令牌时必须报错")
        finally:
            await client.close()

    asyncio.run(scenario())


def test_pending_feedback_parses_items():
    async def scenario():
        app = web.Application()

        async def pending(request):
            if request.headers.get("Authorization") != "Bearer tok":
                return web.json_response({"error": {"code": "unauthorized"}}, status=401)
            return web.json_response(
                [
                    {
                        "id": "f1",
                        "kind": "其他",
                        "title": "游戏没声音",
                        "body": "感觉很单调",
                        "status": "submitted",
                        "submitted_at": "1795498520",
                        "submitter_email": "leak@example.com",
                        "submitter_nickname": "漓江访客",
                    }
                ]
            )

        app.router.add_get("/api/bridge/pending", pending)
        runner, base = await _start(app)
        config = GlolConfig.from_mapping({"base_url": base, "bridge_token": "tok"})
        client = GlolClient(config)
        try:
            items = await client.pending_feedback()
            assert len(items) == 1
            item = items[0]
            assert item.id == "f1" and item.status == "submitted"
            assert item.submitted_at == 1795498520
            assert item.nickname == "漓江访客"
            # 客户端模型不保留邮箱字段，避免推送链路把它带进群。
            assert not hasattr(item, "submitter_email")
        finally:
            await client.close()
            await _stop(runner)

    asyncio.run(scenario())


def test_today_range_uses_beijing_midnight():
    # 2026-12-01 15:30 北京时间：北京 0 点 = UTC 前一日 16:00
    now = 1796110200
    start, end = today_range(now)
    assert start == "2026-11-30T16:00:00Z"
    assert end == "2026-12-01T07:30:00Z"
    day_start = beijing_day_start(now)
    assert (day_start + 8 * 3600) % 86400 == 0
    assert now - day_start < 86400


def test_live_network_error_raises_glol_error():
    async def scenario():
        client = GlolClient(GlolConfig.from_mapping({"base_url": "http://127.0.0.1:9", "request_timeout_seconds": 1}))
        try:
            try:
                await client.live()
            except GlolError as exc:
                assert exc.code in {"network", "timeout"}
            else:  # pragma: no cover
                raise AssertionError("连不上时必须抛 GlolError")
        finally:
            await client.close()

    asyncio.run(scenario())


def test_bad_json_reported():
    async def scenario():
        app = web.Application()

        async def live(request):
            return web.Response(text="<html>oops</html>", content_type="text/html")

        app.router.add_get("/api/live", live)
        runner, base = await _start(app)
        client = GlolClient(GlolConfig.from_mapping({"base_url": base}))
        try:
            try:
                await client.live()
            except GlolError as exc:
                assert exc.code == "http_200" or exc.code == "bad_json"
        finally:
            await client.close()
            await _stop(runner)

    asyncio.run(scenario())
