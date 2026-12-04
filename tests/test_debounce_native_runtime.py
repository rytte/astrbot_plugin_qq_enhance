from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_debounce import Event, Harness, wait
from test_debounce_runtime import source_message

from astrbot.api.event import MessageChain
from astrbot.core.agent.hooks import BaseAgentRunHooks
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
from astrbot.core.agent.runtime import AgentInput, AgentPermissions
from astrbot.core.astr_agent_runtime.history import ConversationHistoryObserver
from astrbot.core.astr_agent_runtime.main_agent.builder import MainAgentBuildResult
from astrbot.core.astr_agent_runtime.session import NativeAgentSession
from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor
from astrbot.core.conversation_mgr import ConversationManager
from astrbot.core.db.sqlite import SQLiteDatabase
from astrbot.core.pipeline.process_stage.stage import ProcessStage
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.provider.provider import Provider
from astrbot_plugin_qq_enhance.debounce import (
    ARRIVAL_KEY,
    Arrival,
    ContextInput,
    MessageDebouncer,
)
from astrbot_plugin_qq_enhance.debounce_runtime import AstrBotDebounceRuntime
from astrbot_plugin_qq_enhance.main import QQEnhancePlugin
from astrbot_plugin_qq_enhance.notice_context import NoticeContext
from astrbot_plugin_qq_enhance.qq_debounce import ArrivalFilter
from astrbot_plugin_qq_enhance.runtime import validate_config


@pytest.mark.asyncio
async def test_direct_plugin_send_preserves_previous_pending_reply(monkeypatch):
    monkeypatch.setattr("astrbot.core.utils.metrics.Metric.upload", AsyncMock())
    harness = Harness()
    first = Event("first unanswered question", 1, group="10")
    first_task = harness.start(first)
    try:
        await wait(first.prepared)
        second = source_message("10")
        second.session_id = "10"
        second.message_obj.message_id = "124"
        second.message_str = second.message_obj.message_str = "plugin command"
        assert first.unified_msg_origin == second.unified_msg_origin
        second.set_extra("activated_handlers", [object()])
        ArrivalFilter().filter(second, {})
        generated = []

        async def star_process(event):
            await event.send(MessageChain().message("command reply"))
            yield
            await harness.plugin.debounce_inbound_message(event)

        async def agent_process(event):
            generated.append(event)
            if False:
                yield

        stage = ProcessStage()
        stage.ctx = SimpleNamespace(
            astrbot_config={"provider_settings": {"enable": True}}
        )
        stage.star_request_sub_stage = SimpleNamespace(process=star_process)
        stage.agent_sub_stage = SimpleNamespace(process=agent_process)
        async for _ in stage.process(second):
            pass

        second.bot.send_group_msg.assert_awaited_once()
        assert generated == []
        assert not first_task.done()
        first.allow_reply.set()
        await first_task
        assert harness.manager.history(first)[-1]["role"] == "assistant"
    finally:
        await harness.finish()


@pytest.mark.asyncio
@pytest.mark.parametrize("existing_same_input", [False, True])
@pytest.mark.parametrize("with_context", [False, True])
async def test_native_cancellation_keeps_each_input_once(
    tmp_path, monkeypatch, existing_same_input, with_context
):
    monkeypatch.setattr("astrbot.core.utils.metrics.Metric.upload", AsyncMock())
    database = SQLiteDatabase(str(tmp_path / "native_debounce.db"))
    await database.initialize()
    session = None
    try:
        source = source_message("10")
        manager = ConversationManager(database)
        conversation = await database.create_conversation(
            source.unified_msg_origin, "qq"
        )
        cid = conversation.conversation_id
        expected = (
            [{"role": "user", "content": "same question"}]
            if existing_same_input
            else []
        )
        if expected:
            await manager.update_conversation(
                source.unified_msg_origin, cid, history=expected
            )
        context = SimpleNamespace(
            conversation_manager=manager,
            get_config=lambda **_: {},
        )
        plugin = object.__new__(QQEnhancePlugin)
        plugin.context = context
        plugin.config = validate_config(None)
        runtime = AstrBotDebounceRuntime(context, plugin.config["debounce"])
        plugin.debouncer = MessageDebouncer(runtime)
        plugin.notice_context = NoticeContext(plugin)
        provider = MagicMock(spec=Provider)
        provider.provider_config = {"id": "test", "max_context_tokens": 0}
        provider.get_model.return_value = "test"
        model_started = asyncio.Event()

        async def model(**_kwargs):
            model_started.set()
            await asyncio.Event().wait()

        provider.text_chat = model

        class PreparedSession(NativeAgentSession):
            async def _prepare_turn(self, turn, build_config):
                event = turn.input.event
                current = await manager.get_conversation(self.umo, self.id)
                request = ProviderRequest(
                    prompt=event.message_str,
                    contexts=json.loads(current.history),
                    conversation=current,
                )
                plugin.debouncer.bind_request(event, request)
                writer = await manager.create_event_writer(
                    self.id, unified_msg_origin=self.umo, link_display=False
                )
                observer = ConversationHistoryObserver(writer, request)

                class Hooks(BaseAgentRunHooks):
                    async def on_agent_begin(self, run_context):
                        await plugin.snapshot_debounce_input(event, run_context)
                        observer("test.on_agent_begin")

                runner = ToolLoopAgentRunner()
                await runner.reset(
                    provider=provider,
                    request=request,
                    run_context=ContextWrapper(
                        context=SimpleNamespace(event=event, _output_turn=None)
                    ),
                    tool_executor=FunctionToolExecutor(),
                    agent_hooks=Hooks(),
                    conversation_event_sink=writer.consume,
                )
                observer.runtime_context = runner.run_context
                return MainAgentBuildResult(runner, request, provider, writer)

        session = PreparedSession(
            SimpleNamespace(context=context, _active_main={}),
            cid,
            source.unified_msg_origin,
        )
        for index in range(2):
            model_started.clear()
            event = source_message("10")
            event.message_obj.message_id = str(123 + index)
            event.message_str = event.message_obj.message_str = "same question"
            arrival = Arrival(event, None)
            arrival.batch = [arrival]
            event.set_extra(ARRIVAL_KEY, arrival)
            if with_context:
                arrival.context_inputs.append(
                    ContextInput(
                        ("fact", index),
                        asyncio.get_running_loop().create_future(),
                        content="same platform fact",
                        conversation_id=cid,
                    )
                )
            turn = await session.run_turn(
                AgentInput(event=event, permissions=AgentPermissions.from_event(event))
            )
            await asyncio.wait_for(model_started.wait(), 5)
            before = json.loads(
                (await manager.get_conversation(event.unified_msg_origin, cid)).history
            )
            assert before == [*expected, {"role": "user", "content": "same question"}]
            event.stop_event()
            await turn.cancel()
            await plugin.debouncer._persist(arrival)
            snapshot = await database.conversation_store.read(cid)
            questions = [
                entry
                for entry in snapshot.entries
                if entry["message"] == {"role": "user", "content": "same question"}
            ]
            facts = [
                entry
                for entry in snapshot.entries
                if entry["message"] == {"role": "user", "content": "same platform fact"}
            ]
            assert len(questions) == int(existing_same_input) + index + 1
            assert len({entry["id"] for entry in questions}) == len(questions)
            assert len(facts) == (index + 1 if with_context else 0)
            expected = snapshot.messages
    finally:
        if session is not None:
            await session.close()
        await database.engine.dispose()
