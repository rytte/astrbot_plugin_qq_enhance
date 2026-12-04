from __future__ import annotations

from copy import copy, deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiocqhttp import Event
from PIL import Image as PillowImage

from astrbot.api.message_components import Plain
from astrbot.api.platform import PlatformMetadata
from astrbot.api.provider import ProviderRequest
from astrbot.builtin_stars.astrbot.main import Main
from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.pipeline.process_stage.stage import StarRequestSubStage
from astrbot.core.pipeline.waking_check import stage as waking
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_platform_adapter import (
    AiocqhttpAdapter,
)
from astrbot.core.star.star import StarMetadata
from astrbot.core.star.star_handler import StarHandlerRegistry, star_handlers_registry
from astrbot_plugin_qq_enhance.main import QQEnhancePlugin
from astrbot_plugin_qq_enhance.runtime import validate_config


@pytest.fixture
def adapter():
    adapter = object.__new__(AiocqhttpAdapter)
    adapter.metadata = PlatformMetadata(
        name="aiocqhttp", description="", id="platform-a"
    )
    adapter.bot = AsyncMock()
    return adapter


@pytest.fixture
def plugin():
    plugin = object.__new__(QQEnhancePlugin)
    plugin.config = validate_config(None)
    return plugin


@pytest.fixture
def core():
    config = {
        "provider_ltm_settings": {
            "group_icl_enable": True,
            "group_message_max_cnt": 10,
            "image_caption": False,
            "active_reply": {
                "enable": False,
                "method": "possibility_reply",
                "possibility_reply": 0.0,
            },
        },
        "provider_settings": {"image_caption_prompt": ""},
    }
    return Main(
        SimpleNamespace(
            astrbot_config_mgr=None,
            get_config=lambda **_kwargs: config,
            conversation_manager=SimpleNamespace(on_current_conversation_deleted=None),
        )
    )


async def make_event(adapter, components, *, group_id=30003, raw=None):
    payload = Event(
        {
            "post_type": "message",
            "message_type": "group" if group_id else "private",
            "message_id": 123,
            "self_id": 20002,
            "user_id": 10001,
            "sender": {"user_id": 10001, "nickname": "sender"},
            "message": components,
        }
    )
    if group_id:
        payload["group_id"] = group_id
    if raw is not None:
        payload["raw"] = raw
    return adapter.create_event(await adapter.convert_message(payload))


@pytest.mark.asyncio
@pytest.mark.parametrize("with_text", [False, True], ids=["pure", "mixed"])
@pytest.mark.parametrize(
    ("component_type", "data", "semantics"),
    [
        ("face", {"id": "14"}, "QQ表情：微笑"),
        ("face", {"id": "311"}, "QQ超级表情：打call"),
        (
            "face",
            {"id": "392", "chainCount": 3},
            "QQ超级表情：龙年快乐，连击×3",
        ),
        ("face", {"id": "5", "raw": {"faceType": 1}}, "QQ表情：流泪"),
        ("face", {"id": "114"}, "QQ篮球"),
        (
            "face",
            {"id": "114", "resultId": "0"},
            "QQ篮球：结果未知",
        ),
        ("face", {"id": "114", "resultId": "1"}, "QQ篮球：进球"),
        ("face", {"id": "114", "resultId": "2"}, "QQ篮球：进球"),
        ("face", {"id": "114", "resultId": "3"}, "QQ篮球：未进球（卡篮筐）"),
        ("face", {"id": "114", "resultId": "4"}, "QQ篮球：未进球"),
        ("face", {"id": "114", "resultId": "5"}, "QQ篮球：未进球"),
        ("dice", {"result": "4"}, "QQ骰子：结果 4"),
        ("rps", {"result": "2"}, "QQ猜拳：剪刀"),
        ("poke", {"type": "1", "id": "1"}, "QQ互动表情：戳一戳"),
        ("poke", {"type": "2", "id": "2"}, "QQ互动表情：比心"),
        ("poke", {"type": "3", "id": "3"}, "QQ互动表情：点赞"),
        ("poke", {"type": "4", "id": "4"}, "QQ互动表情：心碎"),
        ("poke", {"type": "5", "id": "5"}, "QQ互动表情：666"),
        ("poke", {"type": "6", "id": "6"}, "QQ互动表情：放大招"),
        ("mface", {"summary": "[开心]"}, "QQ商城表情：开心"),
        ("video", {"file": "https://example.com/video.mp4"}, "视频消息"),
        (
            "file",
            {"name": "report.pdf", "url": "https://example.com/report.pdf"},
            "文件：report.pdf",
        ),
        (
            "forward",
            {"id": "forward-id"},
            "QQ合并转发消息；res_id=forward-id；如需读取正文，调用 "
            'qq_forward_get(operation="get", params={"res_id":"forward-id"})',
        ),
        ("music", {"type": "qq", "id": "123"}, "音乐卡片：qq ID 123"),
        ("contact", {"type": "qq", "id": "10001"}, "QQ联系人名片：10001"),
        (
            "location",
            {"lat": "30", "lon": "120", "title": "meeting"},
            "QQ位置：meeting；纬度 30，经度 120",
        ),
        (
            "share",
            {"title": "article", "url": "https://example.com/article"},
            "QQ链接分享：article；https://example.com/article",
        ),
        ("json", {"data": '{"title":"card"}'}, "QQ JSON卡片：标题：card"),
        ("miniapp", {"data": '{"title":"card"}'}, "QQ小程序卡片：标题：card"),
        ("xml", {"data": '<msg brief="card"/>'}, "QQ XML卡片：card"),
        (
            "image",
            {"file": "https://example.com/image.png", "summary": "[开心]"},
            "QQ图片：开心",
        ),
    ],
)
async def test_component_semantics_reach_later_group_request(
    adapter, plugin, core, component_type, data, semantics, with_text
):
    components = [{"type": component_type, "data": data}]
    if with_text:
        components.append({"type": "text", "data": {"text": "earlier-text"}})
    earlier = await make_event(adapter, components)
    original_chain = list(earlier.get_messages())

    await plugin.enrich_inbound_qq_components(earlier)
    assert earlier.is_at_or_wake_command is False
    async for _ in core.on_message(earlier):
        pass

    current = await make_event(
        adapter, [{"type": "text", "data": {"text": "what happened?"}}]
    )
    current.is_at_or_wake_command = True
    await plugin.enrich_inbound_qq_components(current)
    async for _ in core.on_message(current):
        pass

    request = ProviderRequest(prompt=current.message_str)
    await core.decorate_llm_req(current, request)
    history = "\n".join(part.text for part in request.extra_user_content_parts)
    expected = f"[QQ component|{semantics}]"
    assert history.count(expected) == 1
    assert history.count("earlier-text") == int(with_text)
    assert "what happened?" not in history
    assert earlier.message_str.count(expected) == 1
    assert earlier.get_messages()[: len(original_chain)] == original_chain
    if semantics.startswith("QQ篮球"):
        assert earlier.get_extra("_qq_enhance_verified_component_types") == [
            "basketball"
        ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("data", "semantics"),
    [
        ({"sub_type": 0}, "QQ动图"),
        ({"sub_type": 1}, "QQ动态表情包"),
        (
            {"sub_type": 0, "emoji_id": "abc", "summary": "[开心]"},
            "QQ商城表情：开心；动态",
        ),
    ],
)
async def test_animation_semantics_reach_later_group_request_after_file_cleanup(
    adapter, plugin, core, tmp_path, data, semantics
):
    path = tmp_path / "moving.gif"
    PillowImage.new("RGB", (8, 8), "red").save(
        path,
        format="GIF",
        save_all=True,
        append_images=[PillowImage.new("RGB", (8, 8), "blue")],
        duration=100,
    )
    earlier = await make_event(
        adapter, [{"type": "image", "data": {"file": "opaque.gif", **data}}]
    )
    earlier.get_messages()[0].path = str(path)
    await plugin.enrich_inbound_qq_components(earlier)
    async for _ in core.on_message(earlier):
        pass
    path.unlink()

    current = await make_event(
        adapter, [{"type": "text", "data": {"text": "what happened?"}}]
    )
    current.is_at_or_wake_command = True
    await plugin.enrich_inbound_qq_components(current)
    async for _ in core.on_message(current):
        pass
    request = ProviderRequest(prompt=current.message_str)
    await core.decorate_llm_req(current, request)
    history = "\n".join(part.text for part in request.extra_user_content_parts)
    assert history.count(f"[QQ component|{semantics}]") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("components", "raw"),
    [
        ([{"type": "dice", "data": {"result": "4"}}], None),
        ([{"type": "json", "data": {"data": '{"title":"红包"}'}}], None),
        ([{"type": "xml", "data": {"data": '<msg brief="红包"/>'}}], None),
        ([], {"msgType": 10, "elements": [{"walletElement": {}}]}),
    ],
    ids=["dice", "json-red-packet", "xml-red-packet", "wallet-red-packet"],
)
async def test_component_wake_receives_preceding_group_context(
    adapter, plugin, core, components, raw
):
    earlier = await make_event(
        adapter, [{"type": "text", "data": {"text": "earlier-message"}}]
    )
    async for _ in core.on_message(earlier):
        pass

    current = await make_event(adapter, components, raw=raw)
    await plugin.enrich_inbound_qq_components(current)
    if components and components[0]["type"] == "dice":
        assert current.is_at_or_wake_command is False
        current.is_at_or_wake_command = True
    else:
        assert current.is_at_or_wake_command is True
    async for _ in core.on_message(current):
        pass

    request = ProviderRequest(prompt=current.message_str)
    await core.decorate_llm_req(current, request)
    assert "earlier-message" in "\n".join(
        part.text for part in request.extra_user_content_parts
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("component_type", "data", "semantics"),
    [
        ("face", {"id": "14"}, "QQ表情：微笑"),
        ("poke", {"type": "2", "id": "2"}, "QQ互动表情：比心"),
        ("poke", {"type": "5", "id": "5"}, "QQ互动表情：666"),
        ("face", {"id": "114", "resultId": "3"}, "QQ篮球：未进球（卡篮筐）"),
    ],
)
async def test_private_component_semantics_stay_in_current_prompt(
    adapter, plugin, component_type, data, semantics
):
    event = await make_event(
        adapter, [{"type": component_type, "data": data}], group_id=None
    )
    await plugin.enrich_inbound_qq_components(event)

    assert event.message_str == f"[QQ component|{semantics}]"
    assert not any(isinstance(part, Plain) for part in event.get_messages())
    if component_type == "poke":
        assert event.get_extra("_qq_enhance_verified_component_types") == ["poke"]
    elif semantics.startswith("QQ篮球"):
        assert event.get_extra("_qq_enhance_verified_component_types") == ["basketball"]


@pytest.mark.asyncio
async def test_disabled_semantics_do_not_add_component_history(adapter, plugin, core):
    plugin.config = validate_config(
        {
            "inbound": {
                "semanticize_components": False,
                "component_spoof_protection": {"enabled": False},
            }
        }
    )
    event = await make_event(adapter, [{"type": "face", "data": {"id": "14"}}])
    await plugin.enrich_inbound_qq_components(event)
    async for _ in core.on_message(event):
        pass

    assert not core.group_chat_context.raw_records.get(event.unified_msg_origin)


@pytest.mark.asyncio
@pytest.mark.parametrize("semanticize", [False, True])
async def test_message_ids_reach_group_context_and_current_input_separately(
    adapter, plugin, core, semanticize, monkeypatch
):
    registry = StarHandlerRegistry()
    for instance, name, plugin_name in (
        (plugin, "enrich_inbound_qq_components", "astrbot_plugin_qq_enhance"),
        (plugin, "add_group_history_message_id", "astrbot_plugin_qq_enhance"),
        (plugin, "clear_group_history_message_id", "astrbot_plugin_qq_enhance"),
        (core, "on_message", "astrbot"),
    ):
        module = type(instance).__module__
        monkeypatch.setitem(waking.star_map, module, StarMetadata(name=plugin_name))
        metadata = copy(
            next(
                handler
                for handler in star_handlers_registry._handlers
                if handler.handler_module_path == module
                and handler.handler_name == name
            )
        )
        metadata.handler = getattr(instance, name)
        registry.append(metadata)
    monkeypatch.setattr(waking, "star_handlers_registry", registry)
    monkeypatch.setattr("astrbot.core.sp.get_async", AsyncMock(return_value={}))
    config = deepcopy(DEFAULT_CONFIG)
    plugin.context = SimpleNamespace(get_config=core.context.get_config)
    context = SimpleNamespace(
        astrbot_config=config,
        plugin_manager=SimpleNamespace(
            context=SimpleNamespace(get_config=lambda **_: config)
        ),
        db_helper=None,
        astrbot_config_id="test",
    )
    wake = waking.WakingCheckStage()
    await wake.initialize(context)
    process = StarRequestSubStage()
    await process.initialize(context)
    plugin.config["inbound"]["semanticize_components"] = semanticize
    earlier = await make_event(
        adapter, [{"type": "text", "data": {"text": "earlier-text"}}]
    )
    earlier.message_obj.raw_message["message_id"] = 101
    await wake.process(earlier)
    async for _ in process.process(earlier):
        pass

    current = await make_event(
        adapter, [{"type": "text", "data": {"text": "what happened?"}}]
    )
    current.message_obj.raw_message["message_id"] = 102
    current.is_at_or_wake_command = True
    await wake.process(current)
    async for _ in process.process(current):
        pass

    request = ProviderRequest(prompt=current.message_str)
    await core.decorate_llm_req(current, request)
    await plugin.add_message_id_signal(current, request)
    background = "\n".join(part.text for part in request.extra_user_content_parts[:-1])
    assert "earlier-text" in background
    assert background.count('<qq_message_id value="101"/>') == 1
    assert '<qq_message_id value="102"/>' not in background
    assert request.extra_user_content_parts[-1].text == '<qq_message_id value="102"/>'
    assert request.prompt == "what happened?"
    assert earlier.get_messages() == [Plain("earlier-text")]
    assert current.get_messages() == [Plain("what happened?")]
