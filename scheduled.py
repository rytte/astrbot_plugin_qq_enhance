from __future__ import annotations

from copy import copy
from typing import Any

from astrbot.api.event import AstrMessageEvent
from astrbot.api.platform import Group, MessageMember, MessageType

from .errors import QQToolError


class ScheduledQQEvent(AstrMessageEvent):
    """Tool-facing QQ event for a host-triggered scheduled turn."""


def bind_scheduled_event(
    event: Any, context: Any, config: dict[str, Any], *, sender_id: str = ""
) -> Any:
    """Give cron tools a QQ context without changing the shared scheduler event.

    A delivery session selects its exact adapter. Background jobs use the
    configured adapter or the only QQ adapter, and retain their cron history.
    The scheduler's caller role is preserved; a destination never grants it.
    """
    configured_id = config["platform"]["platform_id"]
    platform_id = event.get_platform_id()
    unbound = (
        platform_id == "cron"
        and event.session.message_type == MessageType.OTHER_MESSAGE
    )
    if unbound:
        if not event.is_admin():
            raise QQToolError(
                "permission_denied", "未绑定 QQ 会话的定时任务仅允许 AstrBot 管理员执行"
            )
        if configured_id:
            platform_id = configured_id
        else:
            candidates = [
                platform
                for platform in context.platform_manager.get_insts()
                if platform.meta().name == "aiocqhttp"
            ]
            if len(candidates) != 1:
                raise QQToolError(
                    "unsupported_platform",
                    "定时任务未绑定 QQ 会话，且无法确定唯一的 QQ 实例；"
                    "请在未来任务中选择 QQ 会话，或配置 platform.platform_id",
                )
            platform_id = candidates[0].meta().id

    if configured_id and platform_id != configured_id:
        raise QQToolError("unsupported_platform", "当前 aiocqhttp 实例未被插件授权")
    platform = context.get_platform_inst(platform_id)
    if platform is None or platform.meta().name != "aiocqhttp":
        raise QQToolError(
            "unsupported_platform",
            "定时任务未绑定可用的 QQ 实例，请在未来任务中选择 QQ 会话",
        )

    session = event.session
    group_id = ""
    if session.message_type in {MessageType.GROUP_MESSAGE, MessageType.FRIEND_MESSAGE}:
        peer_id = (
            session.session_id.rsplit("_", 1)[-1]
            if session.message_type == MessageType.GROUP_MESSAGE
            else session.session_id
        )
        if not peer_id.isdecimal() or int(peer_id) <= 0:
            raise QQToolError("unsupported_platform", "定时任务绑定的 QQ 会话 ID 无效")
        if session.message_type == MessageType.GROUP_MESSAGE:
            group_id = peer_id

    if not sender_id:
        sender_id = f"cron:{session.session_id}"

    message = copy(event.message_obj)
    message.type = session.message_type
    message.group = Group(group_id=group_id) if group_id else None
    message.sender = MessageMember(user_id=sender_id, nickname="Scheduler")
    message.self_id = ""
    bound = ScheduledQQEvent(
        event.get_message_str(), message, platform.meta(), session.session_id
    )
    bound.session = session
    bound.role = event.role
    for key, value in event.get_extra().items():
        bound.set_extra(key, value)
    return bound


def is_scheduled_event(event):
    return (
        isinstance(event, ScheduledQQEvent)
        or getattr(event, "event_kind", None) == "agent_wakeup"
        and getattr(event, "source", None) == "cron"
    )
