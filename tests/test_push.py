"""投递层测试：QQ 官方场景预热与长消息分段。"""

import asyncio

from astrbot_plugin_glol.lib.push import QQ_MAX_CHARS, Pusher, split_markdown, split_umo


def test_split_umo():
    assert split_umo("qq_official:GroupMessage:ABC") == ("qq_official", "GroupMessage", "ABC")
    assert split_umo("bad") is None
    assert split_umo("a:b:c:d") == ("a", "b", "c:d")


def test_split_markdown_short_text_single_chunk():
    assert split_markdown("hello", 100) == ["hello"]
    assert split_markdown("", 100) == []


def test_split_markdown_splits_on_lines_without_losing_content():
    text = "\n".join(f"line-{i}-" + "x" * 20 for i in range(30))
    chunks = split_markdown(text, 120)
    assert len(chunks) > 1
    assert all(len(chunk) <= 120 for chunk in chunks)
    # 拼回去必须与原文等价（分段只切行尾，不丢内容）
    assert "".join(chunks) == text


def test_split_markdown_hard_cuts_single_long_line():
    line = "y" * 350
    chunks = split_markdown(line, 100)
    assert all(len(chunk) <= 100 for chunk in chunks)
    assert "".join(chunks) == line


def test_split_markdown_keeps_list_lines_together_when_they_fit():
    text = "**标题**\n- a：1\n- b：2\n> 注"
    assert split_markdown(text, 200) == [text]


class FakeMeta:
    def __init__(self, name):
        self.name = name


class FakeAdapter:
    """模拟 qq_official 适配器的场景缓存接口。"""

    def __init__(self, name="qq_official"):
        self._name = name
        self._session_scene = {}
        self.remembered = []

    def meta(self):
        return FakeMeta(self._name)

    def remember_session_scene(self, session_id, scene):
        self.remembered.append((session_id, scene))
        self._session_scene[session_id] = scene


class FakeContext:
    def __init__(self, adapters=None):
        self.adapters = adapters or {}
        self.sent = []

    def get_platform_inst(self, platform_id):
        return self.adapters.get(platform_id)

    async def send_message(self, umo, chain):
        self.sent.append((umo, str(chain)))
        return True


def test_prime_qqofficial_fills_scene_cache():
    adapter = FakeAdapter()
    ctx = FakeContext({"csg_official": adapter})
    pusher = Pusher(ctx)

    ok = pusher._prime_qqofficial("csg_official:GroupMessage:GROUP_OPENID")
    assert ok is True
    assert adapter._session_scene["GROUP_OPENID"] == "group"


def test_prime_qqofficial_also_keys_the_truncated_session():
    """send_by_session 会把 ``X_Y`` 截成 ``Y`` 再查场景，两个键都要在。"""
    adapter = FakeAdapter()
    ctx = FakeContext({"csg_official": adapter})
    pusher = Pusher(ctx)

    pusher._prime_qqofficial("csg_official:GroupMessage:GROUP_openid")
    assert adapter._session_scene["GROUP_openid"] == "group"


def test_prime_qqofficial_skips_other_platforms():
    adapter = FakeAdapter(name="aiocqhttp")
    ctx = FakeContext({"csg": adapter})
    pusher = Pusher(ctx)
    assert pusher._prime_qqofficial("csg:GroupMessage:123456789") is False
    assert adapter.remembered == []


def test_prime_qqofficial_skips_private_sessions():
    adapter = FakeAdapter()
    ctx = FakeContext({"csg_official": adapter})
    pusher = Pusher(ctx)
    assert pusher._prime_qqofficial("csg_official:FriendMessage:USER") is False
    assert adapter.remembered == []


def test_prime_qqofficial_no_adapter_is_safe():
    ctx = FakeContext({})
    pusher = Pusher(ctx)
    assert pusher._prime_qqofficial("csg_official:GroupMessage:ABC") is False


def test_send_primes_then_sends():
    adapter = FakeAdapter()
    ctx = FakeContext({"csg_official": adapter})
    pusher = Pusher(ctx)
    ok = asyncio.run(pusher("csg_official:GroupMessage:GO", "**hi**"))
    assert ok is True
    assert adapter._session_scene["GO"] == "group"
    assert ctx.sent == [("csg_official:GroupMessage:GO", "**hi**")]


def test_send_splits_long_message_into_multiple_sends():
    ctx = FakeContext({})
    pusher = Pusher(ctx, max_chars=80)
    text = "\n".join(f"- 第 {i} 行，内容稍微长一点点" for i in range(20))
    ok = asyncio.run(pusher("aiocqhttp:GroupMessage:123", text))
    assert ok is True
    assert len(ctx.sent) > 1
    assert all(len(body) <= 80 for _, body in ctx.sent)
    assert "".join(body for _, body in ctx.sent) == text


def test_send_reports_false_when_adapter_missing():
    class FailingContext(FakeContext):
        async def send_message(self, umo, chain):
            return False

    pusher = Pusher(FailingContext({}))
    assert asyncio.run(pusher("aiocqhttp:GroupMessage:1", "x")) is False


def test_default_limit_is_conservative():
    assert QQ_MAX_CHARS <= 2000
    assert QQ_MAX_CHARS >= 1000
