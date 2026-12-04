from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import ipaddress
import json
import re
import secrets
import socket
import stat
import time
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import aiohttp

from astrbot.api import logger
from astrbot.api.message_components import File
from astrbot.api.platform import MessageType
from astrbot.api.star import StarTools
from astrbot.core.utils.astrbot_path import (
    get_astrbot_temp_path,
)

from .capabilities import operation_availability
from .config_migration import migrate_legacy_settings
from .catalog import (
    OPERATION_MAP,
    OPERATION_PARAMETERS,
    OPERATIONS,
    TOOL_OPERATIONS,
    OperationSpec,
)
from .errors import QQToolError
from .face_names import QQ_FACE_CATEGORIES, QQ_FACE_SOURCE, lookup_qq_faces
from .notice_context import (
    DEFAULT_NOTICE_POLICIES,
    DEFAULT_TOOL_RESTRICTED_EVENTS,
    PLATFORM_EVENT_TYPES,
)
from .providers import resolve_provider
from .providers.base import OneBotProvider, ProviderBinding, VersionInfo
from .random_components import parse_random_component
from .request_notification import (
    PlatformNotificationEvent,
    notification_tools_restricted,
    tool_session_user_id,
)
from .storage import Storage
from .scheduled import ScheduledQQEvent, bind_scheduled_event, is_scheduled_event
from .verification import component_spoof_protection_enabled

DEFAULT_QQ_TOOL_DIALOGUE_PROMPT = """【表情包解读规则】
1. **语境优先**：
   - 若前文是**你我互动** → 默认图中**主动方=用户**，**被动方=我**。
   - 若前文是**吐槽他人/吃瓜** → 我是**旁观者**，仅配合情绪（如“哈哈好惨”），勿强行代入。
   - 若**无上下文** → 视为**通用情绪表达**或**试探**，用幽默/反问回应（如“这是在影射谁呀？”）。
2. **禁止事项**：
   - 严禁像AI看图说话一样描述画面。
   - 严禁在明显非针对我的场景下强行加戏（如别人被骂时喊疼）。
【工具调用与交互规范】
1. **发言灵活性**：
   - 工具调用前后**无需强制发言**。可根据人设自然衔接，或无话时直接静默调用。
   - 严禁输出内部推演、行动计划、措辞安排或动作播报（如“正在查询...”）。
2. **轻量互动静音**：
   - 戳一戳、点赞等操作成功后，**默认不复述**“操作成功”等报告，保持对话流畅。
3. **结果与异常处理**：
   - 仅在查询结果、用户追问、必要澄清或调用失败时，才进行正常交代。
   - 严禁提前或虚假宣称成功。
4. **自然结束**：
   - 聊天无新内容时直接结束，不必强行补发回复。"""

SENT_RANDOM_RESULT_TIMEOUT = 10.0
SENT_RANDOM_HISTORY_DELAYS = (0.0, 0.5, 1.0, 2.0, 4.0)

DEFAULT_CONFIG = {
    "platform": {"platform_id": ""},
    "toolsets": {
        "enabled_packs": [],
        "disabled_operations": [],
    },
    "dialogue": {
        "enabled": True,
        "prompt": DEFAULT_QQ_TOOL_DIALOGUE_PROMPT,
    },
    "permissions": {
        "allow_group_admin": True,
        "allow_group_owner": True,
        "allow_cross_group": True,
        "allow_cross_private": True,
        "allow_cross_private_to_admin": True,
    },
    "confirmation": {
        "ttl_seconds": 120,
        "operations": [
            "qq_friend_manage.delete",
            "qq_group_files.rmdir",
            "qq_group_manage.avatar",
            "qq_group_manage.leave",
            "qq_group_manage.name",
            "qq_group_manage.whole_ban",
            "qq_group_member_manage.admin",
            "qq_group_member_manage.kick",
        ],
    },
    "limits": {
        "page_size": 20,
        "max_page_size": 100,
        "max_output_chars": 12000,
        "max_forward_nodes": 30,
        "max_forward_depth": 3,
        "max_components": 30,
    },
    "files": {
        "allowed_roots": [],
        "max_file_size_mb": 100,
        "max_base64_size_mb": 32,
        "temp_ttl_seconds": 21600,
        "cleanup_interval_seconds": 600,
    },
    "cross_session_handoff": {"enabled": True},
    "network": {
        "allowed_domains": [],
        "blocked_domains": [],
        "allow_private_network": False,
        "timeout_seconds": 30,
        "max_download_size_mb": 100,
    },
    "web_reader": {
        "enabled": True,
        "cache_ttl_seconds": 900,
        "max_cached_pages": 32,
        "max_cache_mb": 16,
        "max_download_size_mb": 2,
        "max_text_chars": 200000,
        "max_concurrent_requests": 2,
    },
    "events": {"enabled_types": [], "retention_days": 15},
    "notice_events": {
        "message_recall": {"mode": "context"},
        **DEFAULT_NOTICE_POLICIES,
        "tool_restricted_events": list(DEFAULT_TOOL_RESTRICTED_EVENTS),
    },
    "request_notifications": {
        "enabled": False,
        "admin_user_ids": [],
    },
    "temporary_sessions": {
        "limit_replies": True,
        "max_replies": 3,
        "notify_admins": False,
        "admin_user_ids": [],
    },
    "debounce": {
        "enabled": True,
        "shared_group": True,
        "inherit_group_wake": True,
        "initial_window_seconds": 1.0,
        "followup_window_seconds": 1.0,
        "max_wait_seconds": 5.0,
        "max_messages": 8,
        "max_buffer_mb": 32,
        "ignore_prefixes": ["/", "!"],
    },
    "inbound": {
        "semanticize_components": True,
        "max_semantic_chars": 2000,
        "component_spoof_protection": {
            "enabled": True,
            "persist_verification_in_history": True,
            "protected_types": [
                "red_packet",
                "voice",
                "dice",
                "rps",
                "basketball",
                "poke",
                "notice",
            ],
        },
    },
    "message_id_tag": {"enabled": True},
    "voice_recognition": {
        "enhance_voice_messages": True,
    },
    "interaction_response": {
        "respond_to_red_packet": True,
    },
    "audit": {"retention_days": 30},
}

CONFIG_KEYS = {key: set(value) for key, value in DEFAULT_CONFIG.items()}
PROTECTED_COMPONENT_TYPES = frozenset(
    {
        "red_packet",
        "voice",
        "dice",
        "rps",
        "basketball",
        "poke",
        "notice",
        "face",
        "market_face",
        "image",
        "video",
        "file",
        "music",
        "contact",
        "location",
        "share",
        "json_card",
        "miniapp",
        "xml_card",
        "forward",
        "online_file",
        "flash_transfer",
    }
)
PACKS = {item.category for item in OPERATIONS}
STATUS_CODES = {
    "online": 10,
    "leave": 30,
    "busy": 50,
    "dont_disturb": 70,
    "invisible": 40,
    "listening": 10,
    "qme": 60,
    "weather": 10,
    "meet_spring": 10,
}
STATUS_EXT_CODES = {
    "listening": 1028,
    "weather": 1030,
    "meet_spring": 2037,
}
ROLE_RANK = {"member": 1, "admin": 2, "owner": 3}
REDACTED_KEYS = {
    "cookie",
    "cookies",
    "token",
    "csrftoken",
    "accesstoken",
    "authorization",
    "base64",
    "phone",
    "phonenum",
    "phonenumber",
    "telephone",
    "mobile",
    "mobilenum",
    "mobilenumber",
    "mobilephone",
    "email",
    "emailaddress",
    "mail",
    "mailaddress",
    "buf",
    "buffer",
    "richbuf",
    "richbuffer",
    "extbuf",
    "extbuffer",
}
PATH_LIKE_IDENTIFIER_KEYS = {"folder", "folderid"}
ID_KEYS = {"group_id", "user_id", "request_id"}
INTEGER_KEYS = {
    "message_id",
    "message_seq",
    "count",
    "times",
    "duration",
    "ext_status",
    "battery_status",
    "busid",
    "page_size",
    "depth",
}
BOOLEAN_KEYS = {
    "no_cache",
    "approve",
    "enable",
    "reject_add_request",
    "is_dismiss",
    "cache",
}
MEDIA_SOURCE_KEYS = ("path", "url", "base64", "media_ref")
WINDOWS_ABSOLUTE_PATH = re.compile(r"^[A-Za-z]:[\\/]")
REQUEST_DECISION_OPERATIONS = frozenset(
    {
        "qq_friend_request.approve",
        "qq_friend_request.reject",
        "qq_group_request.approve",
        "qq_group_request.reject",
    }
)
GROUP_REQUEST_DECISION_OPERATIONS = frozenset(
    {"qq_group_request.approve", "qq_group_request.reject"}
)


class _ValidatedResolver(aiohttp.abc.AbstractResolver):
    """Resolve connection addresses while rejecting non-global results.

    Args:
        allow_private_network: Whether non-global addresses are explicitly allowed.
    """

    def __init__(self, allow_private_network: bool) -> None:
        self.allow_private_network = allow_private_network

    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_UNSPEC
    ) -> list[dict[str, Any]]:
        """Resolve and validate every address returned to aiohttp.

        Args:
            host: Requested hostname.
            port: Requested TCP port.
            family: Requested socket address family.

        Returns:
            aiohttp resolver records containing only accepted addresses.

        Raises:
            OSError: If the hostname has no safe connection address.
        """

        addresses = await asyncio.get_running_loop().getaddrinfo(
            host, port, family=family, type=socket.SOCK_STREAM
        )
        result = []
        for address_family, _, protocol, _, address in addresses:
            ip_text = address[0].split("%", 1)[0]
            ip = ipaddress.ip_address(ip_text)
            if not self.allow_private_network and not ip.is_global:
                raise OSError("resolved address is not globally routable")
            result.append(
                {
                    "hostname": host,
                    "host": ip_text,
                    "port": port,
                    "family": address_family,
                    "proto": protocol,
                    "flags": socket.AI_NUMERICHOST,
                }
            )
        if not result:
            raise OSError("hostname has no usable address")
        return result

    async def close(self) -> None:
        """Close the stateless resolver."""


@dataclass(frozen=True, slots=True)
class DownloadedResource:
    """Describe a bounded download and its final response metadata."""

    path: Path
    url: str
    content_type: str
    charset: str | None


def validate_config(config: dict[str, Any] | None) -> dict[str, Any]:
    """Validate the plugin's only supported configuration format.

    Args:
        config: Configuration normalized against the current schema by AstrBot.

    Returns:
        A validated copy with documented defaults filled for missing fields.

    Raises:
        ValueError: If any field has an unknown name, type, enum, or range.
    """

    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise ValueError("插件配置必须是对象")
    config = migrate_legacy_settings(config, DEFAULT_QQ_TOOL_DIALOGUE_PROMPT)
    unknown_top = set(config) - set(DEFAULT_CONFIG)
    if unknown_top:
        raise ValueError(f"未知配置分组: {', '.join(sorted(unknown_top))}")

    result = deepcopy(DEFAULT_CONFIG)
    for group, raw_group in config.items():
        if not isinstance(raw_group, dict):
            raise ValueError(f"配置 {group} 必须是对象")
        unknown = set(raw_group) - CONFIG_KEYS[group]
        if unknown:
            raise ValueError(f"未知配置字段 {group}: {', '.join(sorted(unknown))}")
        copied_group = deepcopy(raw_group)
        if group == "notice_events":
            if "tool_restricted_events" in copied_group:
                result[group]["tool_restricted_events"] = copied_group.pop(
                    "tool_restricted_events"
                )
            for kind, policy in copied_group.items():
                default_policy = DEFAULT_CONFIG["notice_events"][kind]
                allowed_fields = set(default_policy)
                if not isinstance(policy, dict) or set(policy) - allowed_fields:
                    raise ValueError(
                        f"notice_events.{kind} 必须是仅含 {', '.join(sorted(allowed_fields))} 的对象"
                    )
                modes = (
                    ("off", "context")
                    if kind == "bot_offline"
                    else ("off", "context", "respond")
                )
                mode_fields = (
                    ("mode", "other_target_mode")
                    if "other_target_mode" in default_policy
                    else ("mode",)
                )
                for field in mode_fields:
                    if policy.get(field, default_policy[field]) not in modes:
                        raise ValueError(
                            f"notice_events.{kind}.{field} 只支持 {'、'.join(modes)}"
                        )
                result[group][kind].update(policy)
            continue
        if group == "inbound" and "component_spoof_protection" in copied_group:
            spoof_config = copied_group.pop("component_spoof_protection")
            if not isinstance(spoof_config, dict):
                raise ValueError("inbound.component_spoof_protection 必须是对象")
            unknown_spoof_fields = set(spoof_config) - {
                "enabled",
                "persist_verification_in_history",
                "protected_types",
            }
            if unknown_spoof_fields:
                raise ValueError(
                    "未知配置字段 inbound.component_spoof_protection: "
                    + ", ".join(sorted(unknown_spoof_fields))
                )
            result[group]["component_spoof_protection"].update(spoof_config)
        result[group].update(copied_group)

    if not isinstance(result["platform"]["platform_id"], str):
        raise ValueError("platform.platform_id 必须是字符串")
    dialogue_prompt = result["dialogue"]["prompt"]
    if not isinstance(dialogue_prompt, str) or not dialogue_prompt.strip():
        raise ValueError("dialogue.prompt 必须是非空字符串")

    list_fields = (
        ("toolsets", "enabled_packs"),
        ("toolsets", "disabled_operations"),
        ("confirmation", "operations"),
        ("files", "allowed_roots"),
        ("network", "allowed_domains"),
        ("network", "blocked_domains"),
        ("events", "enabled_types"),
        ("request_notifications", "admin_user_ids"),
        ("temporary_sessions", "admin_user_ids"),
        ("debounce", "ignore_prefixes"),
        ("notice_events", "tool_restricted_events"),
    )
    for group, key in list_fields:
        value = result[group][key]
        if not isinstance(value, list) or any(
            not isinstance(item, str) for item in value
        ):
            raise ValueError(f"{group}.{key} 必须是字符串列表")
        if len(value) != len(set(value)):
            raise ValueError(f"{group}.{key} 不允许重复项")

    unknown_event_types = (
        set(result["notice_events"]["tool_restricted_events"]) - PLATFORM_EVENT_TYPES
    )
    if unknown_event_types:
        raise ValueError(
            "notice_events.tool_restricted_events 包含未知事件类型: "
            + ", ".join(sorted(unknown_event_types))
        )

    protected_types = result["inbound"]["component_spoof_protection"]["protected_types"]
    if not isinstance(protected_types, list) or any(
        not isinstance(item, str) for item in protected_types
    ):
        raise ValueError(
            "inbound.component_spoof_protection.protected_types 必须是字符串列表"
        )
    if len(protected_types) != len(set(protected_types)):
        raise ValueError(
            "inbound.component_spoof_protection.protected_types 不允许重复项"
        )
    unknown_protected_types = set(protected_types) - PROTECTED_COMPONENT_TYPES
    if unknown_protected_types:
        raise ValueError(
            "inbound.component_spoof_protection.protected_types 包含未知类型: "
            + ", ".join(sorted(unknown_protected_types))
        )

    unknown_packs = set(result["toolsets"]["enabled_packs"]) - PACKS
    if unknown_packs:
        raise ValueError(f"未知能力包: {', '.join(sorted(unknown_packs))}")
    operation_renames = {
        "qq_user_info.group_member": "qq_group_members.detail",
        "qq_user_info.stranger": "qq_user_info.detail",
    }
    removed_operations = {"qq_message_manage.mark_read", "qq_status.clients"}
    for group, key in (
        ("toolsets", "disabled_operations"),
        ("confirmation", "operations"),
    ):
        # Preserve renamed restrictions and discard rules for removed operations.
        result[group][key] = list(
            dict.fromkeys(
                operation_renames.get(name, name)
                for name in result[group][key]
                if name not in removed_operations
            )
        )
        allowed = set(OPERATION_MAP)
        entry_kind = "操作"
        if group == "toolsets":
            allowed.update(TOOL_OPERATIONS)
            entry_kind = "工具或操作"
        unknown = set(result[group][key]) - allowed
        if unknown:
            raise ValueError(
                f"{group}.{key} 包含未知{entry_kind}: {', '.join(sorted(unknown))}"
            )

    if any(
        OPERATION_MAP[name].category == "web"
        for name in result["confirmation"]["operations"]
    ):
        raise ValueError(
            "网页只读工具不支持二次确认；请通过能力包或 disabled_operations 控制开放"
        )
    bool_fields = (
        ("dialogue", "enabled"),
        ("permissions", "allow_group_admin"),
        ("permissions", "allow_group_owner"),
        ("permissions", "allow_cross_group"),
        ("permissions", "allow_cross_private"),
        ("permissions", "allow_cross_private_to_admin"),
        ("network", "allow_private_network"),
        ("web_reader", "enabled"),
        ("cross_session_handoff", "enabled"),
        ("request_notifications", "enabled"),
        ("temporary_sessions", "limit_replies"),
        ("temporary_sessions", "notify_admins"),
        ("debounce", "enabled"),
        ("debounce", "shared_group"),
        ("debounce", "inherit_group_wake"),
        ("inbound", "semanticize_components"),
        ("message_id_tag", "enabled"),
        ("voice_recognition", "enhance_voice_messages"),
        ("interaction_response", "respond_to_red_packet"),
    )
    for group, key in bool_fields:
        if type(result[group][key]) is not bool:
            raise ValueError(f"{group}.{key} 必须是布尔值")

    spoof_protection = result["inbound"]["component_spoof_protection"]
    if type(spoof_protection["enabled"]) is not bool:
        raise ValueError("inbound.component_spoof_protection.enabled 必须是布尔值")
    if type(spoof_protection["persist_verification_in_history"]) is not bool:
        raise ValueError(
            "inbound.component_spoof_protection.persist_verification_in_history 必须是布尔值"
        )
    if component_spoof_protection_enabled(result) and not protected_types:
        raise ValueError(
            "inbound.component_spoof_protection.enabled=true 时必须填写 protected_types"
        )

    ranges = {
        ("web_reader", "cache_ttl_seconds"): (30, 86400),
        ("web_reader", "max_cached_pages"): (1, 256),
        ("web_reader", "max_cache_mb"): (1, 128),
        ("web_reader", "max_download_size_mb"): (1, 16),
        ("web_reader", "max_text_chars"): (1000, 1000000),
        ("web_reader", "max_concurrent_requests"): (1, 8),
        ("debounce", "max_messages"): (2, 100),
        ("debounce", "max_buffer_mb"): (1, 256),
        ("confirmation", "ttl_seconds"): (30, 300),
        ("limits", "page_size"): (1, 100),
        ("limits", "max_page_size"): (1, 200),
        ("limits", "max_output_chars"): (1000, 50000),
        ("limits", "max_forward_nodes"): (1, 100),
        ("limits", "max_forward_depth"): (1, 5),
        ("limits", "max_components"): (1, 100),
        ("files", "max_file_size_mb"): (1, 2048),
        ("files", "max_base64_size_mb"): (1, 100),
        ("files", "temp_ttl_seconds"): (600, 604800),
        ("files", "cleanup_interval_seconds"): (60, 86400),
        ("network", "timeout_seconds"): (3, 180),
        ("network", "max_download_size_mb"): (1, 2048),
        ("events", "retention_days"): (1, 365),
        ("inbound", "max_semantic_chars"): (256, 8000),
        ("audit", "retention_days"): (7, 365),
    }
    float_ranges = {
        ("debounce", "initial_window_seconds"): (0.0, 60.0),
        ("debounce", "followup_window_seconds"): (0.0, 60.0),
        ("debounce", "max_wait_seconds"): (0.0, 300.0),
    }
    for (group, key), (minimum, maximum) in float_ranges.items():
        value = result[group][key]
        if type(value) not in {int, float} or isinstance(value, bool):
            raise ValueError(f"{group}.{key} 必须是 {minimum}～{maximum} 的数字")
        if not minimum <= float(value) <= maximum:
            raise ValueError(f"{group}.{key} 必须是 {minimum}～{maximum} 的数字")
        result[group][key] = float(value)
    for (group, key), (minimum, maximum) in ranges.items():
        value = result[group][key]
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"{group}.{key} 必须是 {minimum}～{maximum} 的整数")
    if result["limits"]["page_size"] > result["limits"]["max_page_size"]:
        raise ValueError("limits.page_size 不能大于 limits.max_page_size")

    admin_user_ids = result["request_notifications"]["admin_user_ids"]
    if any(not user_id.isdecimal() or int(user_id) <= 0 for user_id in admin_user_ids):
        raise ValueError(
            "request_notifications.admin_user_ids 只能包含正整数 QQ 号字符串"
        )
    if result["request_notifications"]["enabled"] and not admin_user_ids:
        raise ValueError("request_notifications.enabled=true 时必须填写 admin_user_ids")
    max_replies = result["temporary_sessions"]["max_replies"]
    if type(max_replies) is not int or max_replies < 0:
        raise ValueError("temporary_sessions.max_replies 必须是大于等于 0 的整数")
    temporary_admin_ids = result["temporary_sessions"]["admin_user_ids"]
    if any(
        not user_id.isdecimal() or int(user_id) <= 0 for user_id in temporary_admin_ids
    ):
        raise ValueError("temporary_sessions.admin_user_ids 只能包含正整数 QQ 号字符串")
    if result["temporary_sessions"]["notify_admins"] and not temporary_admin_ids:
        raise ValueError(
            "temporary_sessions.notify_admins=true 时必须填写 "
            "temporary_sessions.admin_user_ids"
        )

    offline = result["notice_events"]["bot_offline"]
    offline_admins = offline["admin_user_ids"]
    if (
        not isinstance(offline_admins, list)
        or any(
            not isinstance(user_id, str)
            or re.fullmatch(r"[1-9][0-9]{0,18}", user_id) is None
            for user_id in offline_admins
        )
        or len(offline_admins) != len(set(offline_admins))
    ):
        raise ValueError(
            "notice_events.bot_offline.admin_user_ids 必须是不重复的正整数 QQ 号字符串列表"
        )
    if offline["mode"] == "context" and not offline_admins:
        raise ValueError(
            "notice_events.bot_offline.mode=context 时必须填写 admin_user_ids"
        )

    resolved_roots = []
    for raw_path in result["files"]["allowed_roots"]:
        path = Path(raw_path)
        if not path.is_absolute():
            raise ValueError("files.allowed_roots 只接受绝对目录")
        try:
            resolved = path.resolve(strict=True)
        except OSError as exc:
            raise ValueError(f"files.allowed_roots 目录不存在: {raw_path}") from exc
        if not resolved.is_dir():
            raise ValueError(f"files.allowed_roots 不是目录: {raw_path}")
        resolved_roots.append(str(resolved))
    result["files"]["allowed_roots"] = resolved_roots

    for key in ("allowed_domains", "blocked_domains"):
        normalized = []
        for domain in result["network"][key]:
            domain = domain.strip().lower().rstrip(".")
            if not domain or ":" in domain or "/" in domain:
                raise ValueError(f"network.{key} 包含无效域名")
            normalized.append(domain)
        result["network"][key] = normalized
    return result


class QQRuntime:
    """Enforce the protocol, permission, confirmation, and file boundaries.

    Args:
        context: AstrBot plugin context.
        config: Validated plugin configuration.
        storage: Plugin persistence service.
    """

    def __init__(self, context: Any, config: dict[str, Any], storage: Storage) -> None:
        self.context = context
        self.config = config
        self.storage = storage
        self.temp_dir = Path(get_astrbot_temp_path()) / "qq_enhance"
        self.data_dir = (
            Path(StarTools.get_data_dir("astrbot_plugin_qq_enhance"))
        )
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._verified_platforms: dict[str, ProviderBinding] = {}

    def operation_enabled(self, operation_id: str) -> bool:
        """Check configuration-only capability availability.

        Args:
            operation_id: Global operation identifier.

        Returns:
            Whether the operation is enabled by the current configuration.
        """

        return operation_availability(
            self.config, OPERATION_MAP[operation_id]
        ).configured

    def cached_provider(self, platform_id: str) -> OneBotProvider | None:
        """Return only an already verified provider for the exact platform."""
        binding = self._verified_platforms.get(platform_id)
        return binding.provider if binding else None

    def resolve_tool_event(self, event: Any) -> Any:
        """Resolve a scheduler's actual QQ adapter without mutating its event."""
        if is_scheduled_event(event) and not isinstance(event, ScheduledQQEvent):
            return bind_scheduled_event(event, self.context, self.config)
        return event

    async def prepare_tool_event(self, event: Any) -> Any:
        """Resolve and verify the QQ account used by scheduled tool calls."""
        if (
            is_scheduled_event(event)
            and not isinstance(event, ScheduledQQEvent)
        ):
            source_id = getattr(event, "source_id", None)
            job = await self.context.get_db().get_cron_job(source_id) if source_id else None
            payload = job.payload if job and isinstance(job.payload, dict) else {}
            sender = str(payload.get("sender_id") or "")
            if payload.get("session") != event.unified_msg_origin or not (
                sender.isdecimal() and int(sender) > 0
            ):
                if not event.is_admin():
                    raise QQToolError("permission_denied", "无法识别定时任务创建者的 QQ 号")
                sender = ""
                if (
                    payload.get("origin") == "api"
                    and payload.get("session") == event.unified_msg_origin
                    and event.is_private_chat()
                    and event.session.session_id.isdecimal()
                ):
                    sender = event.session.session_id
            event = bind_scheduled_event(
                event, self.context, self.config, sender_id=sender
            )
        else:
            event = self.resolve_tool_event(event)
        if isinstance(event, ScheduledQQEvent) and not event.get_self_id():
            await self.verify_platform(event)
            login = await self.call_action(
                event, "get_login_info", {}, skip_contract=True
            )
            self_id = str(login.get("user_id") or "") if isinstance(login, dict) else ""
            if not self_id.isdecimal() or int(self_id) <= 0:
                raise QQToolError(
                    "response_invalid", "无法识别定时任务所用机器人的 QQ 号"
                )
            event.message_obj.self_id = self_id
        return event

    def enabled_tools(self, provider: OneBotProvider | None = None) -> set[str]:
        """Return tools with at least one enabled operation.

        Returns:
            Enabled model-visible tool names.
        """

        return {
            tool
            for tool, operations in TOOL_OPERATIONS.items()
            if any(
                operation_availability(
                    self.config, OPERATION_MAP[f"{tool}.{operation}"], provider
                ).enabled
                for operation in operations
            )
        }

    async def execute(
        self, event: Any, tool: str, operation: str, params: dict[str, Any] | None
    ) -> str:
        """Validate and execute one model-selected resource operation.

        Args:
            event: Current AstrBot message event.
            tool: Model-visible tool name.
            operation: Whitelisted operation enum value.
            params: Operation-specific parameter object.

        Returns:
            Stable JSON text or a scoped multimodal image result.
        """

        started = time.monotonic()
        operation_id = f"{tool}.{operation}"
        caller_id = str(event.get_sender_id() or "")
        target_kind = "none"
        target_id = ""
        warnings: list[str] = []
        spec = OPERATION_MAP.get(operation_id)
        try:
            if notification_tools_restricted(event, self.config):
                raise QQToolError("permission_denied", "本轮平台事件已限制工具调用")
            if spec is None or operation not in TOOL_OPERATIONS.get(tool, ()):
                raise QQToolError(
                    "invalid_parameters", f"不支持的 operation：{operation}"
                )
            if not self.operation_enabled(operation_id):
                raise QQToolError("capability_unavailable", "该 QQ 操作已被配置禁用")
            event = await self.prepare_tool_event(event)
            caller_id = str(event.get_sender_id() or "")
            provider = await self.verify_platform(event)
            capability = provider.capability(spec)
            capability.require()
            warnings.extend(capability.limitations)
            normalized = self.validate_parameters(operation_id, params)
            provider.validate_parameters(spec, normalized)
            if (
                operation_id in REQUEST_DECISION_OPERATIONS
                and "request_id" in normalized
            ):
                stored_request = await self.storage.get_pending_request(
                    normalized["request_id"], event.get_platform_id()
                )
                if stored_request is None:
                    raise QQToolError(
                        "target_not_found", "申请编号不存在、已处理或不属于当前平台"
                    )
                expected_type = (
                    "group"
                    if operation_id in GROUP_REQUEST_DECISION_OPERATIONS
                    else "friend"
                )
                if stored_request["request_type"] != expected_type:
                    raise QQToolError(
                        "invalid_parameters", "申请编号与当前操作类型不匹配"
                    )
                flag = str(stored_request["flag"] or "")
                if not flag:
                    raise QQToolError("response_invalid", "保存的申请缺少有效 flag")
                normalized["flag"] = flag
                if expected_type == "group":
                    group_id = str(stored_request["group_id"] or "")
                    sub_type = str(stored_request["sub_type"] or "")
                    if not group_id.isdecimal() or int(group_id) <= 0:
                        raise QQToolError(
                            "response_invalid", "保存的群申请缺少有效群号"
                        )
                    if sub_type not in {"add", "invite"}:
                        raise QQToolError("response_invalid", "保存的群申请类型无效")
                    normalized["group_id"] = int(group_id)
                    normalized["sub_type"] = sub_type
            target_kind, target_id, _ = await self.authorize(event, spec, normalized)
            action, action_params, local_result = await self.prepare_action(
                event, spec, normalized
            )
            confirmation_required = (
                spec.operation_id in self.config["confirmation"]["operations"]
            )
            params_hash = self.hash_params(action_params)
            if confirmation_required:
                pending_id = secrets.token_hex(4)
                now = int(time.time())
                summary = self.pending_summary(
                    spec, target_kind, target_id, action_params
                )
                await self.storage.create_pending(
                    {
                        "pending_id": pending_id,
                        "caller_id": caller_id,
                        "session_id": str(event.unified_msg_origin),
                        "platform_id": event.get_platform_id(),
                        "operation_id": operation_id,
                        "action": action,
                        "params": {
                            "provider_id": provider.id,
                            "authorization_params": normalized,
                            "action_params": action_params,
                            "handoff_source": event.get_extra(
                                "_qq_enhance_handoff_source"
                            ),
                        },
                        "target_kind": target_kind,
                        "target_id": target_id,
                        "summary": summary,
                        "created_at": now,
                        "expires_at": now + self.config["confirmation"]["ttl_seconds"],
                    }
                )
                await self.audit(
                    event,
                    spec,
                    target_kind,
                    target_id,
                    "confirmation_required",
                    "confirmation_required",
                    params_hash,
                    pending_id,
                    int((time.monotonic() - started) * 1000),
                )
                return self.dumps_result(
                    {
                        "ok": False,
                        "operation": operation_id,
                        "error": {
                            "code": "confirmation_required",
                            "message": summary,
                        },
                        "pending_id": pending_id,
                        "confirm_command": f"/qq confirm {pending_id}",
                        "expires_in": self.config["confirmation"]["ttl_seconds"],
                    }
                )

            if spec.risk != "read":
                await self.audit(
                    event,
                    spec,
                    target_kind,
                    target_id,
                    "allowed",
                    "started",
                    params_hash,
                    "",
                    0,
                )
            data = local_result
            if action is not None:
                data = await self.call_action(event, action, action_params)
                expected_random = (
                    Counter(
                        component["type"]
                        for component in normalized.get("components", [])
                        if isinstance(component, dict)
                        and component.get("type") in {"dice", "rps"}
                    )
                    if operation_id == "qq_send_message.send"
                    else Counter()
                )
                if expected_random:
                    data = await self.resolve_sent_random_results(
                        event,
                        provider,
                        action,
                        action_params,
                        data,
                        expected_random,
                        warnings,
                    )
                if operation_id in {
                    "qq_group_request.list",
                    "qq_group_request.ignored",
                } and normalized.get("group_id"):
                    data = self.filter_group_data(data, int(normalized["group_id"]))
                elif operation_id == "qq_forward_get.get":
                    depth = min(
                        int(
                            normalized.get(
                                "depth", self.config["limits"]["max_forward_depth"]
                            )
                        ),
                        self.config["limits"]["max_forward_depth"],
                    )
                    data = await self.expand_forward(event, data, depth)
                elif operation_id == "qq_notice.detail":
                    data = self.select_notice(data, str(normalized["notice_id"]))
                elif operation_id in {
                    "qq_group_history.list",
                    "qq_friend_history.list",
                }:
                    data = self.compact_history_result(data)
                elif (
                    operation_id == "qq_message_get.get"
                    and isinstance(data, dict)
                    and isinstance(data.get("message"), list)
                ):
                    data = {
                        key: value
                        for key, value in data.items()
                        if key != "raw_message"
                    }
                if operation_id in REQUEST_DECISION_OPERATIONS:
                    await self.storage.update_request(
                        str(normalized["flag"]),
                        "approved" if operation == "approve" else "rejected",
                    )
            if operation_id in {
                "qq_send_message.send",
                "qq_send_forward.send",
            }:
                observer = getattr(self, "handoff_send_observer", None)
                if callable(observer):
                    try:
                        observer(
                            event,
                            operation_id,
                            normalized,
                            target_kind,
                            target_id,
                            data,
                            None,
                        )
                    except Exception:
                        logger.exception("Failed to schedule cross-session handoff")
                        warnings.append("消息已发送，但跨会话历史衔接失败")
            data = await self.normalize_media_result(event, spec, data, normalized)
            result = self.success_result(
                operation_id, data, normalized, provider_name=provider.display_name
            )
            if warnings:
                result["warnings"] = warnings
            await self.audit(
                event,
                spec,
                target_kind,
                target_id,
                "allowed",
                "ok",
                params_hash,
                "",
                int((time.monotonic() - started) * 1000),
            )
            return self.dumps_result(result)
        except QQToolError as exc:
            if spec is not None:
                try:
                    await self.audit(
                        event,
                        spec,
                        target_kind,
                        target_id,
                        "denied" if exc.code == "permission_denied" else "failed",
                        exc.code,
                        self.hash_params(params or {}),
                        "",
                        int((time.monotonic() - started) * 1000),
                    )
                except Exception:
                    logger.exception("Failed to persist QQ tool failure audit")
            return self.dumps_result(
                {
                    "ok": False,
                    "operation": operation_id,
                    "error": {"code": exc.code, "message": exc.message},
                }
            )
        except Exception as exc:
            logger.exception("Unexpected QQ tool failure")
            return self.dumps_result(
                {
                    "ok": False,
                    "operation": operation_id,
                    "error": {
                        "code": "internal_error",
                        "message": f"QQ 工具内部错误：{type(exc).__name__}",
                    },
                }
            )

    async def resolve_sent_random_results(
        self,
        event: Any,
        provider: OneBotProvider,
        send_action: str,
        send_params: dict[str, Any],
        data: Any,
        expected: Counter[str],
        warnings: list[str],
    ) -> Any:
        """Read the sent result within one deadline, allowing history to catch up."""
        message_id = data.get("message_id") if isinstance(data, dict) else None
        if (
            not isinstance(message_id, (str, int))
            or isinstance(message_id, bool)
            or not re.fullmatch(r"-?[0-9]+", str(message_id))
            or int(message_id) == 0
        ):
            warnings.append("消息已发送，但响应中没有可用于回查的 message_id")
            return data
        message_id = int(message_id)
        errors: list[str] = []
        results: list[dict[str, str]] = []
        started = time.monotonic()
        attempts = 0
        returned_ids: list[Any] = []
        matched = False
        try:
            async with asyncio.timeout(SENT_RANDOM_RESULT_TIMEOUT):
                try:
                    sent_message = await self.call_action(
                        event, "get_msg", {"message_id": message_id}
                    )
                except QQToolError as exc:
                    errors.append(f"随机结果自动回查失败：{exc.message}")
                else:
                    results = self.sent_random_results(sent_message, expected)

                history_action = (
                    provider.sent_random_history_action(
                        send_action, send_params, message_id
                    )
                    if len(results) < expected.total()
                    else None
                )
                if history_action is not None:
                    action, params = history_action
                    for delay in SENT_RANDOM_HISTORY_DELAYS:
                        if delay:
                            await asyncio.sleep(delay)
                        attempts += 1
                        try:
                            history = await self.call_action(event, action, params)
                        except QQToolError as exc:
                            errors.append(f"随机结果历史补查失败：{exc.message}")
                            break
                        messages = (
                            history.get("messages")
                            if isinstance(history, dict)
                            else None
                        )
                        if not isinstance(messages, list):
                            break
                        returned_ids = [
                            item.get("message_id")
                            for item in messages
                            if isinstance(item, dict)
                        ]
                        matched = False
                        for message in messages:
                            if not self.matches_sent_history(
                                message, event, send_action, send_params, message_id
                            ):
                                continue
                            matched = True
                            candidate = self.sent_random_results(message, expected)
                            # Keep one snapshot; repeated reads must not count
                            # the same random component more than once.
                            if len(candidate) >= len(results):
                                results = candidate
                            break
                        if len(results) == expected.total():
                            break
        except TimeoutError:
            errors.append(f"随机结果回查等待超时（{SENT_RANDOM_RESULT_TIMEOUT:g} 秒）")
        elapsed_ms = int((time.monotonic() - started) * 1000)
        if attempts:
            detail = (
                f"message_id={message_id}, attempts={attempts}, "
                f"elapsed_ms={elapsed_ms}, resolved={len(results)}/{expected.total()}"
            )
            if len(results) == expected.total():
                logger.info(f"QQ 随机结果历史补查成功：{detail}")
            else:
                logger.warning(
                    f"QQ 随机结果历史补查未完成：{detail}, matched={matched}, "
                    f"self_id={event.get_self_id()}, returned_message_ids={returned_ids}"
                )
        if results:
            data = {**data, "random_results": results}
        if len(results) < expected.total():
            warnings.extend(errors)
            warnings.append(
                "消息已发送，但部分随机组件的最终结果未能读取"
                if results
                else "消息已发送，但未能读取随机组件的最终结果"
            )
        return data

    @staticmethod
    def sent_random_results(
        message: Any, expected: Counter[str]
    ) -> list[dict[str, str]]:
        components = message.get("message") if isinstance(message, dict) else None
        results: list[dict[str, str]] = []
        resolved: Counter[str] = Counter()
        if isinstance(components, list):
            for component in components:
                parsed = parse_random_component(component)
                if (
                    parsed is None
                    or parsed.result is None
                    or resolved[parsed.kind] >= expected[parsed.kind]
                ):
                    continue
                resolved[parsed.kind] += 1
                results.append({"type": parsed.kind, "result": parsed.result})
        return results

    @staticmethod
    def matches_sent_history(
        message: Any,
        event: Any,
        send_action: str,
        send_params: dict[str, Any],
        message_id: int,
    ) -> bool:
        if not isinstance(message, dict):
            return False
        self_id = str(event.get_self_id() or "")
        if (
            not self_id.isdecimal()
            or int(self_id) <= 0
            or str(message.get("message_id")) != str(message_id)
            or str(message.get("user_id")) != self_id
        ):
            return False
        if send_action == "send_group_msg":
            return message.get("message_type") == "group" and str(
                message.get("group_id")
            ) == str(send_params["group_id"])
        return message.get("message_type") == "private" and str(
            message.get("target_id")
        ) == str(send_params["user_id"])

    async def confirm(self, event: Any, pending_id: str) -> dict:
        """Execute an exact pending operation after a real user command.

        Args:
            event: Current real-user message event.
            pending_id: Bound pending operation identifier.

        Returns:
            Trusted outcome facts for notification, without stored action parameters.
        """

        result = {"status": "not_executed", "message": ""}
        if isinstance(event, PlatformNotificationEvent) or getattr(
            event, "notification_only", False
        ):
            result["message"] = "平台事件通知不具备操作确认授权。"
            return result
        if not re.fullmatch(r"[0-9a-f]{8}", pending_id):
            result["message"] = "确认编号格式无效。"
            return result
        record = await self.storage.claim_pending(
            pending_id,
            str(event.get_sender_id() or ""),
            str(event.unified_msg_origin),
            event.get_platform_id(),
        )
        if record is None:
            result["message"] = (
                "待确认操作不存在、已过期、已使用，或不属于当前用户与会话；本次未执行操作。"
            )
            return result
        result["operation"] = record["operation_id"]
        result["target"] = {"type": record["target_kind"], "id": record["target_id"]}
        spec = OPERATION_MAP.get(record["operation_id"])
        if spec is None:
            await self.storage.finish_pending(pending_id)
            result["message"] = "待确认操作已失效：插件不再支持该操作。"
            return result
        started = time.monotonic()
        try:
            if not self.operation_enabled(spec.operation_id):
                raise QQToolError("capability_unavailable", "该操作已被配置禁用")
            provider = await self.verify_platform(event, refresh=True)
            provider.capability(spec).require()
            stored_params = record["params"]
            if stored_params.get("provider_id") != provider.id:
                raise QQToolError(
                    "response_invalid",
                    "待确认记录的协议实现不匹配或缺少实现标识，请重新发起操作",
                )
            authorization_params = stored_params.get("authorization_params")
            action_params = stored_params.get("action_params")
            if not isinstance(authorization_params, dict) or not isinstance(
                action_params, dict
            ):
                raise QQToolError("response_invalid", "待确认参数格式无效")
            provider.validate_parameters(spec, authorization_params)
            _, target_id, _ = await self.authorize(event, spec, authorization_params)
            await self.audit(
                event,
                spec,
                record["target_kind"],
                target_id or record["target_id"],
                "confirmed",
                "started",
                record["params_hash"],
                pending_id,
                0,
            )
            if not record["action"]:
                raise QQToolError("response_invalid", "待确认操作缺少协议 action")
            result["status"] = "unknown"
            data = await self.call_action(event, record["action"], action_params)
            result["status"] = "executed"
            result["message"] = "QQ 接口已报告执行成功，本次确认已处理，不要再次执行。"
            if spec.operation_id in {
                "qq_send_message.send",
                "qq_send_forward.send",
            }:
                observer = getattr(self, "handoff_send_observer", None)
                if callable(observer):
                    try:
                        observer(
                            event,
                            spec.operation_id,
                            authorization_params,
                            record["target_kind"],
                            record["target_id"],
                            data,
                            stored_params.get("handoff_source"),
                        )
                    except Exception:
                        logger.exception(
                            "Failed to schedule confirmed cross-session handoff"
                        )
            await self.audit(
                event,
                spec,
                record["target_kind"],
                record["target_id"],
                "confirmed",
                "ok",
                record["params_hash"],
                pending_id,
                int((time.monotonic() - started) * 1000),
            )
            return result
        except QQToolError as exc:
            try:
                await self.audit(
                    event,
                    spec,
                    record["target_kind"],
                    record["target_id"],
                    "confirmed",
                    exc.code,
                    record["params_hash"],
                    pending_id,
                    int((time.monotonic() - started) * 1000),
                )
            except Exception:
                logger.exception("Failed to audit confirmation failure")
            if result["status"] == "executed":
                result["message"] += f"后续处理失败：{exc.message}"
            elif result["status"] == "unknown":
                result["message"] = (
                    f"调用 QQ 接口时发生错误：{exc.message}。执行状态不确定，请先核对 QQ 实际状态，不要重复操作。"
                )
            else:
                result["message"] = f"确认未执行：{exc.message}"
            return result
        except Exception:
            logger.exception("Confirmed QQ operation failed unexpectedly")
            if result["status"] == "executed":
                result["message"] += "后续处理发生内部错误，但不要重复操作。"
            elif result["status"] == "unknown":
                result["message"] = (
                    "确认执行发生内部错误，执行状态不确定；请先核对 QQ 实际状态，不要重复操作。"
                )
            else:
                result["message"] = "确认处理发生内部错误，本次未发起 QQ 操作。"
            return result
        finally:
            try:
                await self.storage.finish_pending(pending_id)
            except Exception:
                logger.exception("Failed to finish confirmation record")
                result["message"] += "确认记录收尾失败，请勿重复操作。"

    async def verify_platform(
        self, event: Any, *, refresh: bool = False
    ) -> OneBotProvider:
        """Validate adapter authorization and resolve its protocol provider.

        Args:
            event: Current AstrBot event.
            refresh: Recheck identity and version instead of using the cached binding.

        Raises:
            QQToolError: If the platform or upstream version is unsupported.
        """

        event = self.resolve_tool_event(event)
        if event.get_platform_name() != "aiocqhttp":
            raise QQToolError("unsupported_platform", "QQ 能力增强仅支持 aiocqhttp")
        configured_id = self.config["platform"]["platform_id"]
        if configured_id and event.get_platform_id() != configured_id:
            raise QQToolError("unsupported_platform", "当前 aiocqhttp 实例未被插件授权")
        platform_id = event.get_platform_id()
        if not refresh and platform_id in self._verified_platforms:
            return self._verified_platforms[platform_id].provider
        self._verified_platforms.pop(platform_id, None)
        result = await self.call_action(
            event, "get_version_info", {}, skip_contract=True
        )
        binding = resolve_provider(VersionInfo.from_response(result))
        self._verified_platforms[platform_id] = binding
        return binding.provider

    def validate_parameters(
        self, operation_id: str, params: dict[str, Any] | None
    ) -> dict[str, Any]:
        """Reject missing, unknown, or ill-typed operation parameters.

        Args:
            operation_id: Global operation identifier.
            params: Untrusted model arguments.

        Returns:
            Normalized parameter dictionary.

        Raises:
            QQToolError: If the object does not match the operation contract.
        """

        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise QQToolError("invalid_parameters", "params 必须是对象")
        rule = OPERATION_PARAMETERS[operation_id]
        unknown = set(params) - rule.allowed
        if unknown:
            raise QQToolError(
                "invalid_parameters",
                "当前 operation 不接受参数：" + "、".join(sorted(unknown)),
            )
        missing = [
            key
            for key in rule.required
            if key not in params or params[key] is None or params[key] == ""
        ]
        if missing:
            raise QQToolError(
                "invalid_parameters", "缺少必填参数：" + "、".join(missing)
            )
        normalized = deepcopy(params)
        for key, value in list(normalized.items()):
            if key in ID_KEYS:
                if (
                    isinstance(value, bool)
                    or not str(value).isdigit()
                    or int(value) <= 0
                ):
                    raise QQToolError("invalid_parameters", f"{key} 必须是正整数")
                normalized[key] = int(value)
            elif key in INTEGER_KEYS:
                if (
                    operation_id in {"qq_group_history.list", "qq_friend_history.list"}
                    and key == "message_id"
                    and not re.fullmatch(r"-?\d+", str(value))
                ):
                    raise QQToolError(
                        "invalid_parameters", "历史锚点 message_id 必须是整数"
                    )
                if isinstance(value, bool):
                    raise QQToolError("invalid_parameters", f"{key} 必须是整数")
                try:
                    normalized[key] = int(value)
                except (TypeError, ValueError, OverflowError) as exc:
                    raise QQToolError(
                        "invalid_parameters", f"{key} 必须是整数"
                    ) from exc
            elif key in BOOLEAN_KEYS and type(value) is not bool:
                raise QQToolError("invalid_parameters", f"{key} 必须是布尔值")
        if (
            "page_size" in normalized
            and not 1
            <= normalized["page_size"]
            <= self.config["limits"]["max_page_size"]
        ):
            raise QQToolError("invalid_parameters", "page_size 超出配置上限")
        if "count" in normalized and not 1 <= normalized["count"] <= 100:
            raise QQToolError("invalid_parameters", "count 必须在 1～100 之间")
        if (
            operation_id in {"qq_group_history.list", "qq_friend_history.list"}
            and {"message_seq", "message_id"} <= normalized.keys()
        ):
            raise QQToolError(
                "invalid_parameters",
                "历史锚点 message_seq 与 message_id 必须二选一，不能混用",
            )
        if "times" in normalized and not 1 <= normalized["times"] <= 10:
            raise QQToolError("invalid_parameters", "times 必须在 1～10 之间")
        if "duration" in normalized and not 0 <= normalized["duration"] <= 2592000:
            raise QQToolError("invalid_parameters", "duration 必须在 0～2592000 秒之间")
        if operation_id.endswith("set_online_status"):
            status = normalized["status"]
            if isinstance(status, str):
                if status not in STATUS_CODES:
                    raise QQToolError(
                        "invalid_parameters",
                        "status 必须是 " + "、".join(STATUS_CODES),
                    )
                normalized["status"] = STATUS_CODES[status]
                normalized.setdefault("ext_status", STATUS_EXT_CODES.get(status, 0))
            elif type(status) is not int or status not in STATUS_CODES.values():
                raise QQToolError("invalid_parameters", "status 状态码无效")
            normalized.setdefault("ext_status", 0)
            normalized.setdefault("battery_status", 0)
        if (
            "status" in normalized
            and operation_id
            in {
                "qq_friend_request.list",
                "qq_group_request.list",
            }
            and normalized["status"] not in {"pending", "approved", "rejected"}
        ):
            raise QQToolError(
                "invalid_parameters", "status 必须是 pending、approved 或 rejected"
            )
        if "sub_type" in normalized and normalized["sub_type"] not in {
            "add",
            "invite",
        }:
            raise QQToolError("invalid_parameters", "sub_type 必须是 add 或 invite")
        if operation_id in REQUEST_DECISION_OPERATIONS:
            has_request_id = "request_id" in normalized
            direct_fields = (
                ("group_id", "flag", "sub_type")
                if operation_id in GROUP_REQUEST_DECISION_OPERATIONS
                else ("flag",)
            )
            supplied_direct_fields = [
                key for key in direct_fields if normalized.get(key) not in (None, "")
            ]
            if has_request_id and supplied_direct_fields:
                raise QQToolError(
                    "invalid_parameters", "request_id 不能与底层申请参数混用"
                )
            if not has_request_id:
                missing_direct_fields = [
                    key for key in direct_fields if normalized.get(key) in (None, "")
                ]
                if missing_direct_fields:
                    raise QQToolError(
                        "invalid_parameters",
                        "必须提供 request_id，或完整提供：" + "、".join(direct_fields),
                    )
        if "honor_type" in normalized and normalized["honor_type"] not in {
            "talkative",
            "performer",
            "legend",
            "strong_newbie",
            "emotion",
            "all",
        }:
            raise QQToolError("invalid_parameters", "honor_type 枚举值无效")
        if "out_format" in normalized and normalized["out_format"] not in {
            "mp3",
            "amr",
            "wma",
            "m4a",
            "spx",
            "ogg",
            "wav",
            "flac",
        }:
            raise QQToolError("invalid_parameters", "out_format 枚举值无效")
        if operation_id in {"qq_media.get_record", "qq_media.convert_record"}:
            file_ref = normalized["file"]
            if not isinstance(file_ref, str) or not file_ref.strip():
                raise QQToolError("invalid_parameters", "file 必须是非空字符串")
            file_ref = file_ref.strip()
            normalized["file"] = file_ref
            if Path(file_ref).is_absolute() or WINDOWS_ABSOLUTE_PATH.match(file_ref):
                raise QQToolError(
                    "invalid_parameters",
                    "file 必须是 OneBot 原始媒体标识，不能使用 AstrBot 本地临时路径",
                )
        source_keys = (
            (*MEDIA_SOURCE_KEYS, "file_id")
            if operation_id == "qq_media.ocr"
            else MEDIA_SOURCE_KEYS
        )
        if any(key in rule.allowed for key in source_keys):
            supplied = [
                key for key in source_keys if normalized.get(key) not in (None, "")
            ]
            if len(supplied) != 1:
                raise QQToolError(
                    "invalid_parameters",
                    "必须且只能提供 " + "、".join(source_keys) + " 中的一项",
                )
        if operation_id == "qq_send_message.send":
            if not isinstance(normalized["target"], dict) or not isinstance(
                normalized["components"], list
            ):
                raise QQToolError(
                    "invalid_parameters", "target 必须是对象且 components 必须是数组"
                )
        if operation_id == "qq_send_message.lookup_face":
            query = normalized.get("query", "")
            if not isinstance(query, str) or len(query) > 128:
                raise QQToolError(
                    "invalid_parameters", "query 必须是不超过 128 字符的字符串"
                )
            normalized["query"] = query.strip()
            if normalized.get("category", "all") not in QQ_FACE_CATEGORIES:
                raise QQToolError(
                    "invalid_parameters",
                    "category 必须是 all、normal、super、random 或 chain",
                )
            if "cursor" in normalized and (
                not isinstance(normalized["cursor"], str)
                or not re.fullmatch(r"[0-9]+", normalized["cursor"])
            ):
                raise QQToolError("invalid_parameters", "cursor 必须是返回的数字字符串")
        if operation_id == "qq_send_forward.send":
            if not isinstance(normalized["target"], dict) or not isinstance(
                normalized["nodes"], list
            ):
                raise QQToolError(
                    "invalid_parameters", "target 必须是对象且 nodes 必须是数组"
                )
        if operation_id == "qq_forward_get.get":
            references = [
                key
                for key in ("message_id", "res_id")
                if normalized.get(key) not in (None, "")
            ]
            if len(references) != 1:
                raise QQToolError(
                    "invalid_parameters",
                    "必须且只能提供 message_id、res_id 中的一项",
                )
            if "res_id" in normalized and not isinstance(normalized["res_id"], str):
                raise QQToolError("invalid_parameters", "res_id 必须是字符串")
        return normalized

    async def authorize(
        self, event: Any, spec: OperationSpec, params: dict[str, Any]
    ) -> tuple[str, str, bool]:
        """Apply caller, target scope, QQ role, and bot role authorization.

        Args:
            event: Current AstrBot event.
            spec: Whitelisted operation declaration.
            params: Normalized operation parameters.

        Returns:
            Target kind, target ID, and cross-session flag.

        Raises:
            QQToolError: If any authorization boundary cannot be proven.
        """

        caller_id = tool_session_user_id(event)
        if not caller_id:
            raise QQToolError("permission_denied", "无法识别调用者 ID")
        is_admin = event.is_admin()
        current_group = str(event.get_group_id() or "")
        is_private = event.is_private_chat()
        target_kind = spec.target_kind
        target_id = ""
        if (
            isinstance(event, ScheduledQQEvent)
            and event.session.message_type == MessageType.OTHER_MESSAGE
        ):
            target = params.get("target", {})
            if (
                spec.operation_id in {"qq_send_message.send", "qq_send_forward.send"}
                and target.get("type") == "current"
            ) or (
                target_kind in {"group", "private"}
                and not params.get("group_id" if target_kind == "group" else "user_id")
                and spec.operation_id != "qq_group_request.list"
            ):
                raise QQToolError(
                    "invalid_parameters",
                    "定时任务未绑定 QQ 会话，请显式指定目标，或在未来任务中选择 QQ 会话",
                )
        if spec.operation_id in {"qq_send_message.send", "qq_send_forward.send"}:
            target = params.get("target", {})
            target_type = target.get("type")
            if target_type == "current":
                target_kind = "group" if current_group else "private"
                target_id = current_group or caller_id
            elif target_type in {"group", "private", "temporary"}:
                target_kind = "group" if target_type == "group" else "private"
                target_id = str(target.get("id") or "")
                if not target_id.isdigit() or int(target_id) <= 0:
                    raise QQToolError("invalid_parameters", "target.id 必须是正整数 ID")
            else:
                raise QQToolError(
                    "invalid_parameters",
                    "target.type 必须是 current、group、private 或 temporary",
                )
        elif target_kind == "group":
            target_id = str(params.get("group_id") or current_group)
        elif target_kind == "private":
            target_id = str(params.get("user_id") or (caller_id if is_private else ""))

        cross_session = False
        if target_kind == "group":
            cross_session = not current_group or target_id != current_group
            if cross_session:
                if spec.operation_id == "qq_group_request.list":
                    allowed = is_admin and (
                        is_private or self.config["permissions"]["allow_cross_group"]
                    )
                    if not allowed:
                        raise QQToolError(
                            "permission_denied",
                            "全部群申请查询仅允许 AstrBot 管理员发起；"
                            "从群聊跨群查询时需开启跨群操作",
                        )
                else:
                    allowed = (
                        is_admin and self.config["permissions"]["allow_cross_group"]
                    )
                    if not allowed:
                        raise QQToolError(
                            "permission_denied",
                            "跨群操作仅允许开启该权限的 AstrBot 管理员发起",
                        )
                    group_invite_decision = (
                        spec.operation_id in GROUP_REQUEST_DECISION_OPERATIONS
                        and params.get("sub_type") == "invite"
                    )
                    if not group_invite_decision and not await self.target_exists(
                        event, "group", target_id
                    ):
                        raise QQToolError(
                            "target_not_found", "目标群不在机器人群列表中"
                        )
        elif target_kind == "private":
            cross_session = (
                params.get("target", {}).get("type") == "temporary"
                or not is_private
                or target_id != caller_id
            )
            if cross_session:
                if spec.operation_id == "qq_user_info.detail":
                    allowed = is_admin and (
                        is_private or self.config["permissions"]["allow_cross_private"]
                    )
                    if not allowed:
                        raise QQToolError(
                            "permission_denied",
                            "查询他人公开资料仅允许 AstrBot 管理员发起；"
                            "从群聊查询时需开启跨好友操作",
                        )
                else:
                    allowed = (
                        is_admin and self.config["permissions"]["allow_cross_private"]
                    )
                    if (
                        not allowed
                        and spec.operation_id == "qq_send_message.send"
                        and params.get("target", {}).get("type") == "private"
                        and self.config["permissions"]["allow_cross_private_to_admin"]
                    ):
                        astrbot_config = self.context.get_config()
                        admin_ids = astrbot_config.get("admins_id", [])
                        allowed = isinstance(admin_ids, list) and any(
                            str(admin_id) == target_id for admin_id in admin_ids
                        )
                    if not allowed:
                        raise QQToolError(
                            "permission_denied",
                            "跨好友操作仅允许开启该权限的 AstrBot 管理员发起；"
                            "普通用户仅可在配置允许时私聊 AstrBot 管理员",
                        )
                    if params.get("target", {}).get("type") == "temporary":
                        group_id = str(params["target"].get("group_id") or "")
                        if not group_id.isdecimal() or int(group_id) <= 0:
                            raise QQToolError(
                                "invalid_parameters",
                                "temporary target.group_id 必须是正整数",
                            )
                        if not await self.target_exists(event, "group", group_id):
                            raise QQToolError(
                                "target_not_found", "临时会话所属群不在机器人群列表中"
                            )
                        await self.group_role(event, int(group_id), int(target_id))
                    elif not await self.target_exists(event, "private", target_id):
                        raise QQToolError(
                            "target_not_found", "目标用户不在机器人好友列表中"
                        )

        if spec.permission == "astrbot_admin" and not is_admin:
            raise QQToolError("permission_denied", "该操作仅允许 AstrBot 管理员")
        caller_role = "member"
        if spec.permission in {"group_admin", "group_owner"} and not is_admin:
            if getattr(event, "notification_only", False):
                raise QQToolError("permission_denied", "平台事件不继承群管理权限")
            if not current_group or target_id != current_group:
                raise QQToolError("permission_denied", "该群管理操作只能作用于当前群")
            caller_role = await self.group_role(
                event, int(current_group), int(caller_id)
            )
            if spec.permission == "group_admin":
                allowed = (
                    caller_role == "admin"
                    and self.config["permissions"]["allow_group_admin"]
                ) or (
                    caller_role == "owner"
                    and self.config["permissions"]["allow_group_owner"]
                )
            else:
                allowed = (
                    caller_role == "owner"
                    and self.config["permissions"]["allow_group_owner"]
                )
            if not allowed:
                raise QQToolError("permission_denied", "调用者的当前群角色不足")

        group_invite_decision = (
            spec.operation_id in GROUP_REQUEST_DECISION_OPERATIONS
            and params.get("sub_type") == "invite"
        )
        if spec.bot_role != "member" and not group_invite_decision:
            if not target_id:
                raise QQToolError("permission_denied", "无法确定目标群")
            self_id = str(event.get_self_id() or "")
            if not self_id.isdigit():
                login = await self.call_action(
                    event, "get_login_info", {}, skip_contract=True
                )
                self_id = str(login.get("user_id") if isinstance(login, dict) else "")
            if not self_id.isdigit():
                raise QQToolError("permission_denied", "无法验证机器人 QQ 角色")
            bot_role = await self.group_role(event, int(target_id), int(self_id))
            if ROLE_RANK.get(bot_role, 0) < ROLE_RANK[spec.bot_role]:
                raise QQToolError("permission_denied", "机器人在目标群中的实际权限不足")

        if (
            not is_admin
            and caller_role in {"admin", "owner"}
            and spec.tool == "qq_group_member_manage"
            and "user_id" in params
        ):
            member_role = await self.group_role(
                event, int(target_id), int(params["user_id"])
            )
            if ROLE_RANK.get(member_role, 0) >= ROLE_RANK[caller_role]:
                raise QQToolError(
                    "permission_denied", "不能操作群角色不低于调用者的成员"
                )
        return target_kind, target_id, cross_session

    async def prepare_action(
        self, event: Any, spec: OperationSpec, params: dict[str, Any]
    ) -> tuple[str | None, dict[str, Any], Any]:
        """Convert validated resource parameters into exact OneBot parameters.

        Args:
            event: Current AstrBot event.
            spec: Whitelisted operation declaration.
            params: Validated operation parameters.

        Returns:
            Action name, exact action parameters, and optional local result.
        """

        operation_id = spec.operation_id
        provider = await self.verify_platform(event)
        provider.capability(spec).require()
        provider.validate_parameters(spec, params)
        action = spec.action
        action_params = deepcopy(params)
        if operation_id in REQUEST_DECISION_OPERATIONS:
            action_params.pop("request_id", None)
        local_result: Any = None
        cursor = action_params.pop("cursor", None)
        page_size = action_params.pop("page_size", self.config["limits"]["page_size"])
        if operation_id == "qq_status.capabilities":
            local_result = [
                {
                    "operation": item.operation_id,
                    "action": item.action,
                    "risk": item.risk,
                    "permission": item.permission,
                    "limitations": list(provider.capability(item).limitations),
                }
                for item in OPERATIONS
                if operation_availability(self.config, item, provider).enabled
            ]
        elif operation_id == "qq_friend_request.list":
            local_result = await self.storage.list_requests(
                "friend",
                str(action_params.pop("status", "pending")),
                self.config["limits"]["max_page_size"],
            )
        elif operation_id == "qq_private_files.url" and not action_params.get(
            "file_id"
        ):
            message_components = getattr(event.message_obj, "message", [])
            attachment = next(
                (
                    component
                    for component in reversed(message_components)
                    if isinstance(component, File) and component.url
                ),
                None,
            )
            if attachment is None:
                raise QQToolError(
                    "target_not_found",
                    "当前私聊没有带 QQ 下载地址的文件附件，请提供 file_id",
                )
            action = None
            action_params = {}
            local_result = [
                {
                    "file_name": attachment.name or "file",
                    "url": attachment.url,
                }
            ]
        elif operation_id == "qq_send_message.lookup_face":
            matches = lookup_qq_faces(
                action_params.get("query", ""), action_params.get("category", "all")
            )
            result = self.paginate(matches, cursor, page_size)
            while True:
                result["summary"] += (
                    f"；目录来源 {QQ_FACE_SOURCE}，包含隐藏条目和连击阶段，"
                    "未匹配仅表示当前目录未收录，不等于协议端不支持发送"
                )
                serialized = json.dumps(
                    self.success_result(
                        operation_id,
                        result,
                        params,
                        provider_name=provider.display_name,
                    ),
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                if len(serialized) <= self.config["limits"]["max_output_chars"]:
                    break
                # Fit the page before generic output clipping so the cursor
                # always retains the original query offset on later pages.
                result = self.paginate(
                    matches, cursor, max(1, len(result["data"]) // 2)
                )
            return None, {}, result
        elif operation_id == "qq_send_message.send":
            action, action_params = await self.prepare_message(event, action_params)
        elif operation_id == "qq_send_forward.send":
            action, action_params = await self.prepare_forward(event, action_params)
        else:
            resolved_media = None
            if operation_id in {
                "qq_account_manage.set_avatar",
                "qq_group_manage.avatar",
                "qq_group_files.upload",
                "qq_private_files.upload",
                "qq_media.ocr",
            }:
                if provider.media_input(spec) == "remote_image":
                    if "file_id" in action_params:
                        resolved_media = action_params["file_id"]
                    else:
                        # Validate DNS, redirects and response size through the
                        # same transport used for downloads; forward its final URL.
                        resource = await self.fetch_url(str(action_params["url"]))
                        try:
                            resolved_media = resource.url
                        finally:
                            resource.path.unlink(missing_ok=True)
                else:
                    resolved_media = str(
                        await self.resolve_input_file(event, action_params)
                    )
                for key in (*MEDIA_SOURCE_KEYS, "file_id"):
                    action_params.pop(key, None)
            if operation_id == "qq_notice.send":
                image = action_params.get("image")
                if image:
                    if not isinstance(image, dict):
                        raise QQToolError(
                            "invalid_parameters", "image 必须是媒体来源对象"
                        )
                    action_params["image"] = str(
                        await self.resolve_input_file(event, image)
                    )
            action, action_params = provider.prepare_action(
                spec, action_params, page_size=page_size, resolved_media=resolved_media
            )
        if local_result is not None:
            local_result = self.paginate(local_result, cursor, page_size)
        return action, action_params, local_result

    async def prepare_message(
        self, event: Any, params: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Build an explicit OneBot message chain from validated components.

        Args:
            event: Current AstrBot event.
            params: Target and component parameters.

        Returns:
            Send action and exact OneBot parameters.
        """

        target = params["target"]
        components = params["components"]
        if not components or len(components) > self.config["limits"]["max_components"]:
            raise QQToolError("invalid_parameters", "components 数量为空或超过配置上限")
        if len(components) != 1 and any(
            isinstance(component, dict) and component.get("type") == "music"
            for component in components
        ):
            raise QQToolError(
                "invalid_parameters",
                "音乐卡片必须作为唯一组件单独发送",
            )
        if len(components) != 1 and any(
            isinstance(component, dict) and component.get("type") == "share"
            for component in components
        ):
            raise QQToolError(
                "invalid_parameters",
                "分享卡片必须作为唯一组件单独发送",
            )
        message = []
        allowed_fields = {
            "text": {"type", "text"},
            "image": {"type", *MEDIA_SOURCE_KEYS, "summary", "sub_type"},
            "record": {"type", *MEDIA_SOURCE_KEYS},
            "video": {"type", *MEDIA_SOURCE_KEYS},
            "file": {"type", *MEDIA_SOURCE_KEYS, "name"},
            "at": {"type", "id"},
            "reply": {"type", "id"},
            "face": {"type", "id"},
            "dice": {"type"},
            "rps": {"type"},
            "share": {"type", "url", "title", "content", "image"},
            "music": {
                "type",
                "music_type",
                "id",
                "url",
                "audio",
                "title",
                "content",
                "image",
                "query",
                "artist",
            },
            "contact": {"type", "contact_type", "id"},
            "location": {"type", "lat", "lon", "title", "content"},
            "json": {"type", "data"},
        }
        required_fields = {
            "text": {"text"},
            "share": {"url", "title"},
            "music": {"music_type"},
            "at": {"id"},
            "reply": {"id"},
            "face": {"id"},
            "contact": {"contact_type", "id"},
            "location": {"lat", "lon"},
            "json": {"data"},
        }
        for index, component in enumerate(components):
            if not isinstance(component, dict):
                raise QQToolError(
                    "invalid_parameters", f"components[{index}] 必须是对象"
                )
            component_type = component.get("type")
            if component_type not in allowed_fields:
                raise QQToolError(
                    "invalid_parameters", f"components[{index}].type 不受支持"
                )
            unknown = set(component) - allowed_fields[component_type]
            missing = required_fields.get(component_type, set()) - set(component)
            if unknown or missing:
                raise QQToolError(
                    "invalid_parameters",
                    f"components[{index}] 字段无效，unknown={sorted(unknown)}, missing={sorted(missing)}",
                )
            if component_type in {"image", "record", "video", "file"}:
                path = await self.resolve_input_file(event, component)
                data = {"file": str(path)}
                for key in ("summary", "sub_type", "name"):
                    if key in component:
                        data[key] = component[key]
                message.append({"type": component_type, "data": data})
            elif component_type == "text":
                message.append(
                    {"type": "text", "data": {"text": str(component["text"])}}
                )
            elif component_type in {"at", "reply", "face"}:
                data_key = {"at": "qq", "reply": "id", "face": "id"}[component_type]
                message.append(
                    {"type": component_type, "data": {data_key: str(component["id"])}}
                )
            elif component_type in {"dice", "rps"}:
                message.append({"type": component_type, "data": {}})
            elif component_type == "share":
                invalid = [
                    key
                    for key in ("url", "title", "content", "image")
                    if key in component and not isinstance(component[key], str)
                ]
                if invalid:
                    raise QQToolError(
                        "invalid_parameters",
                        "分享卡片字段必须是字符串：" + "、".join(invalid),
                    )
                url = component["url"].strip()
                title = component["title"].strip()
                content = str(component.get("content") or "").strip()
                image = str(component.get("image") or "").strip()
                if not url or not title:
                    raise QQToolError(
                        "invalid_parameters",
                        "分享卡片的 url 和 title 不能为空",
                    )
                if (
                    len(url) > 4096
                    or len(image) > 4096
                    or len(title) > 200
                    or len(content) > 2000
                ):
                    raise QQToolError(
                        "invalid_parameters",
                        "分享卡片字段超过长度上限",
                    )
                await self.validate_url(url, resolve_dns=False)
                if image:
                    await self.validate_url(image, resolve_dns=False)
                news = {
                    "title": title,
                    "desc": content,
                    "jumpUrl": url,
                    "preview": image,
                    "tag": "链接分享",
                }
                encoded = json.dumps(
                    {
                        "app": "com.tencent.structmsg",
                        "config": {"autosize": 1, "forward": 1, "type": "normal"},
                        "desc": "新闻",
                        "meta": {"news": news},
                        "prompt": f"[分享] {title}",
                        "ver": "0.0.0.1",
                        "view": "news",
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                message.append({"type": "json", "data": {"data": encoded}})
            elif component_type == "music":
                music_type = component["music_type"]
                id_types = {"qq", "163", "kugou", "kuwo", "migu"}
                if not isinstance(music_type, str):
                    raise QQToolError(
                        "invalid_parameters",
                        "music.music_type 必须是字符串",
                    )
                if music_type == "qq_search":
                    unexpected = [
                        key
                        for key in (
                            "id",
                            "url",
                            "audio",
                            "title",
                            "content",
                            "image",
                        )
                        if component.get(key) not in (None, "")
                    ]
                    if unexpected:
                        raise QQToolError(
                            "invalid_parameters",
                            "qq_search 音乐组件不能提供解析结果字段："
                            + "、".join(unexpected),
                        )
                    query = component.get("query")
                    artist = component.get("artist")
                    if not isinstance(query, str) or not query.strip():
                        raise QQToolError(
                            "invalid_parameters",
                            "qq_search 音乐组件必须提供有效 query",
                        )
                    if len(query.strip()) > 100:
                        raise QQToolError(
                            "invalid_parameters",
                            "qq_search.query 不能超过 100 个字符",
                        )
                    if artist is not None and (
                        not isinstance(artist, str) or not artist.strip()
                    ):
                        raise QQToolError(
                            "invalid_parameters",
                            "qq_search.artist 必须是非空字符串",
                        )
                    data = await self.resolve_qq_music(
                        query.strip(), artist.strip() if artist else None
                    )
                elif music_type == "custom":
                    if component.get("id") not in (None, ""):
                        raise QQToolError(
                            "invalid_parameters",
                            "custom 音乐组件不能提供 id",
                        )
                    if component.get("query") not in (None, "") or component.get(
                        "artist"
                    ) not in (None, ""):
                        raise QQToolError(
                            "invalid_parameters",
                            "custom 音乐组件不能提供 query 或 artist",
                        )
                    invalid = [
                        key
                        for key in ("url", "audio", "title", "content", "image")
                        if component.get(key) is not None
                        and not isinstance(component[key], str)
                    ]
                    if invalid:
                        raise QQToolError(
                            "invalid_parameters",
                            "custom 音乐组件字段必须是字符串：" + "、".join(invalid),
                        )
                    missing = [
                        key
                        for key in ("url", "image")
                        if not isinstance(component.get(key), str)
                        or not component[key].strip()
                    ]
                    if missing:
                        raise QQToolError(
                            "invalid_parameters",
                            "custom 音乐组件缺少有效字段：" + "、".join(missing),
                        )
                    data = {
                        key: value for key, value in component.items() if key != "type"
                    }
                    data["type"] = data.pop("music_type")
                elif music_type in id_types:
                    music_id = component.get("id")
                    if (
                        isinstance(music_id, bool)
                        or not isinstance(music_id, (str, int))
                        or not str(music_id).strip()
                    ):
                        raise QQToolError(
                            "invalid_parameters",
                            "平台音乐组件必须提供有效 id",
                        )
                    raw_music_id = str(music_id).strip()
                    current_message = str(getattr(event, "message_str", "") or "")
                    if not re.search(
                        rf"(?<![A-Za-z0-9]){re.escape(raw_music_id)}(?![A-Za-z0-9])",
                        current_message,
                    ):
                        raise QQToolError(
                            "invalid_parameters",
                            "平台音乐 ID 必须由用户在当前消息中明确提供；"
                            "按歌名点歌必须使用 qq_search",
                        )
                    unexpected = [
                        key
                        for key in (
                            "url",
                            "audio",
                            "title",
                            "content",
                            "image",
                            "query",
                            "artist",
                        )
                        if component.get(key) not in (None, "")
                    ]
                    if unexpected:
                        raise QQToolError(
                            "invalid_parameters",
                            "平台音乐组件不能提供自定义字段：" + "、".join(unexpected),
                        )
                    data = {
                        key: value for key, value in component.items() if key != "type"
                    }
                    data["type"] = data.pop("music_type")
                else:
                    raise QQToolError(
                        "invalid_parameters",
                        "music.music_type 必须是 qq_search、qq、163、kugou、kuwo、migu 或 custom",
                    )
                for key in ("url", "audio", "image"):
                    if data.get(key):
                        await self.validate_url(str(data[key]))
                message.append({"type": "music", "data": data})
            elif component_type == "contact":
                if component["contact_type"] not in {"qq", "group"}:
                    raise QQToolError(
                        "invalid_parameters", "contact.contact_type 必须是 qq 或 group"
                    )
                message.append(
                    {
                        "type": "contact",
                        "data": {
                            "type": component["contact_type"],
                            "id": str(component["id"]),
                        },
                    }
                )
            elif component_type == "location":
                try:
                    latitude = float(component["lat"])
                    longitude = float(component["lon"])
                except (TypeError, ValueError, OverflowError) as exc:
                    raise QQToolError(
                        "invalid_parameters", "location.lat/lon 必须是数字"
                    ) from exc
                if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
                    raise QQToolError(
                        "invalid_parameters", "location.lat/lon 超出有效范围"
                    )
                message.append(
                    {
                        "type": "location",
                        "data": {
                            **{
                                key: value
                                for key, value in component.items()
                                if key not in {"type", "lat", "lon"}
                            },
                            "lat": latitude,
                            "lon": longitude,
                        },
                    }
                )
            elif component_type == "json":
                encoded = (
                    component["data"]
                    if isinstance(component["data"], str)
                    else json.dumps(component["data"], ensure_ascii=False)
                )
                if len(encoded) > 65536:
                    raise QQToolError("invalid_parameters", "json 组件超过 64 KiB")
                message.append({"type": "json", "data": {"data": encoded}})
            else:
                data = {key: value for key, value in component.items() if key != "type"}
                message.append({"type": component_type, "data": data})
        if len(json.dumps(message, ensure_ascii=False, default=str)) > 262144:
            raise QQToolError("invalid_parameters", "结构化消息超过 256 KiB")
        target_type = target["type"]
        if target_type == "current":
            if event.get_group_id():
                return "send_group_msg", {
                    "group_id": int(event.get_group_id()),
                    "message": message,
                }
            return "send_private_msg", {
                "user_id": int(tool_session_user_id(event)),
                "message": message,
            }
        if target_type == "group":
            return "send_group_msg", {"group_id": int(target["id"]), "message": message}
        action_params = {"user_id": int(target["id"]), "message": message}
        if target_type == "temporary":
            group_id = str(target.get("group_id") or "")
            if not group_id.isdigit() or int(group_id) <= 0:
                raise QQToolError(
                    "invalid_parameters", "temporary target.group_id 必须是正整数"
                )
            action_params["group_id"] = int(group_id)
        return "send_private_msg", action_params

    async def resolve_qq_music(self, query: str, artist: str | None) -> dict[str, str]:
        """Resolve an exact QQ Music title to a custom music card payload.

        Args:
            query: Exact song title requested by the user.
            artist: Optional artist name used to disambiguate results.

        Returns:
            OneBot custom music data backed by verified QQ Music metadata.

        Raises:
            QQToolError: If the search fails or has no exact matching result.
        """

        search_url = "https://c.y.qq.com/soso/fcgi-bin/client_search_cp"
        await self.validate_url(search_url)
        timeout = aiohttp.ClientTimeout(total=self.config["network"]["timeout_seconds"])
        connector = aiohttp.TCPConnector(resolver=_ValidatedResolver(False))
        try:
            async with aiohttp.ClientSession(
                timeout=timeout, trust_env=False, connector=connector
            ) as session:
                async with session.get(
                    search_url,
                    params={
                        "w": f"{query} {artist or ''}".strip(),
                        "p": 1,
                        "n": 10,
                        "format": "json",
                    },
                    headers={
                        "User-Agent": "Mozilla/5.0",
                        "Referer": "https://y.qq.com/",
                    },
                    allow_redirects=False,
                ) as response:
                    if response.status != 200:
                        raise QQToolError(
                            "network_error",
                            f"QQ 音乐搜索返回 HTTP {response.status}",
                        )
                    body = await response.content.read(1048577)
        except QQToolError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise QQToolError("network_error", "QQ 音乐搜索请求失败") from exc
        if len(body) > 1048576:
            raise QQToolError("response_invalid", "QQ 音乐搜索响应过大")
        try:
            payload = json.loads(body)
            songs = payload["data"]["song"]["list"]
        except (KeyError, TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise QQToolError("response_invalid", "QQ 音乐搜索响应格式无效") from exc
        if not isinstance(songs, list):
            raise QQToolError("response_invalid", "QQ 音乐搜索结果不是列表")

        normalized_query = query.casefold()
        normalized_artist = artist.casefold() if artist else None
        for song in songs:
            if not isinstance(song, dict):
                continue
            title = str(song.get("songname") or "").strip()
            song_mid = str(song.get("songmid") or "").strip()
            album_mid = str(song.get("albummid") or "").strip()
            raw_singers = song.get("singer")
            singer_names = (
                [
                    str(singer.get("name") or "").strip()
                    for singer in raw_singers
                    if isinstance(singer, dict) and singer.get("name")
                ]
                if isinstance(raw_singers, list)
                else []
            )
            if title.casefold() != normalized_query:
                continue
            if normalized_artist and not any(
                normalized_artist == name.casefold() for name in singer_names
            ):
                continue
            if not re.fullmatch(r"[A-Za-z0-9]+", song_mid) or not re.fullmatch(
                r"[A-Za-z0-9]+", album_mid
            ):
                continue
            song_url = f"https://y.qq.com/n/ryqq/songDetail/{song_mid}"
            return {
                "type": "custom",
                "url": song_url,
                "audio": song_url,
                "title": title,
                "content": "/".join(singer_names) or "QQ音乐",
                "image": (
                    "https://y.gtimg.cn/music/photo_new/"
                    f"T002R300x300M000{album_mid}.jpg"
                ),
            }
        detail = f"，歌手为“{artist}”" if artist else ""
        raise QQToolError(
            "target_not_found",
            f"未找到歌名完全匹配“{query}”{detail}的 QQ 音乐；不得改用猜测的歌曲 ID",
        )

    async def prepare_forward(
        self, event: Any, params: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Build bounded OneBot forward nodes.

        Args:
            event: Current AstrBot event.
            params: Target and node parameters.

        Returns:
            Forward send action and exact parameters.
        """

        nodes = params["nodes"]
        if not nodes or len(nodes) > self.config["limits"]["max_forward_nodes"]:
            raise QQToolError("invalid_parameters", "nodes 数量为空或超过配置上限")
        built_nodes = []
        for index, node in enumerate(nodes):
            if not isinstance(node, dict):
                raise QQToolError("invalid_parameters", f"nodes[{index}] 必须是对象")
            if set(node) == {"message_id"}:
                built_nodes.append(
                    {"type": "node", "data": {"id": str(node["message_id"])}}
                )
                continue
            unknown_fields = set(node) - {"sender_id", "sender_name", "components"}
            if unknown_fields:
                names = "、".join(sorted(unknown_fields))
                raise QQToolError(
                    "invalid_parameters",
                    f"nodes[{index}] 包含未知字段：{names}；节点只能使用 message_id，"
                    "或 sender_id、sender_name、components",
                )
            if not {"sender_id", "sender_name", "components"} <= set(node):
                raise QQToolError(
                    "invalid_parameters",
                    f'nodes[{index}] 必须是 {{"message_id":整数}}，或同时提供 '
                    "sender_id、sender_name、components",
                )
            _, prepared = await self.prepare_message(
                event, {"target": {"type": "current"}, "components": node["components"]}
            )
            built_nodes.append(
                {
                    "type": "node",
                    "data": {
                        "uin": str(node["sender_id"]),
                        "name": str(node["sender_name"]),
                        "content": prepared["message"],
                    },
                }
            )
        target = params["target"]
        target_type = target.get("type")
        if target_type == "current":
            if event.get_group_id():
                return "send_group_forward_msg", {
                    "group_id": int(event.get_group_id()),
                    "messages": built_nodes,
                }
            return "send_private_forward_msg", {
                "user_id": int(tool_session_user_id(event)),
                "messages": built_nodes,
            }
        if target_type == "group":
            return "send_group_forward_msg", {
                "group_id": int(target["id"]),
                "messages": built_nodes,
            }
        if target_type != "private":
            raise QQToolError("invalid_parameters", "合并转发不支持 temporary 目标")
        return "send_private_forward_msg", {
            "user_id": int(target["id"]),
            "messages": built_nodes,
        }

    async def call_action(
        self,
        event: Any,
        action: str,
        params: dict[str, Any],
        *,
        skip_contract: bool = False,
    ) -> Any:
        """Share private reply accounting with native message delivery."""

        event = self.resolve_tool_event(event)

        async def deliver():
            return await self._call_action(
                event, action, params, skip_contract=skip_contract
            )

        sessions = getattr(self, "temporary_sessions", None)
        if sessions is not None:
            return await sessions.send_action(event, action, params, deliver)
        return await deliver()

    async def _call_action(
        self,
        event: Any,
        action: str,
        params: dict[str, Any],
        *,
        skip_contract: bool = False,
    ) -> Any:
        """Call one explicitly permitted OneBot action with normalized errors.

        Args:
            event: Current AstrBot event.
            action: Exact OneBot action name.
            params: Exact validated parameters.
            skip_contract: Allow internal version and role probes.

        Returns:
            OneBot response data.

        Raises:
            QQToolError: If the action is unavailable, times out, or is rejected.
        """

        contract_actions = {item.action for item in OPERATIONS if item.action}
        internal_actions = {
            "get_version_info",
            "get_login_info",
            "get_group_member_info",
            "get_group_list",
            "get_friend_list",
            "fetch_ptt_text",
        }
        send_actions = {
            "send_group_msg",
            "send_private_msg",
            "send_group_forward_msg",
            "send_private_forward_msg",
        }
        if action not in contract_actions | send_actions and not (
            skip_contract and action in internal_actions
        ):
            raise QQToolError("capability_unavailable", f"action 未登记：{action}")
        platform = self.context.get_platform_inst(event.get_platform_id())
        if platform is None:
            raise QQToolError("unsupported_platform", "找不到当前平台实例")
        client = platform.get_client()
        call_action = getattr(client, "call_action", None)
        if not callable(call_action):
            raise QQToolError(
                "capability_unavailable", "当前平台客户端不支持 call_action"
            )
        try:
            result = await asyncio.wait_for(
                call_action(action, **params),
                timeout=self.config["network"]["timeout_seconds"],
            )
        except asyncio.TimeoutError as exc:
            raise QQToolError("timeout", f"QQ action {action} 调用超时") from exc
        except Exception as exc:
            name = type(exc).__name__
            if name == "ApiNotAvailable":
                code = "capability_unavailable"
            elif name in {"NetworkError", "ClientConnectionError"}:
                code = "network_error"
            else:
                code = "protocol_rejected"
            message = str(exc).strip()
            raise QQToolError(
                code, f"QQ action {action} 失败：{message or name}"
            ) from exc
        if isinstance(result, dict) and "retcode" in result:
            if result.get("retcode") not in (0, None):
                raise QQToolError(
                    "protocol_rejected",
                    f"QQ action {action} 被拒绝：retcode={result.get('retcode')}",
                )
            if "data" in result:
                return result["data"]
        return result

    async def group_role(self, event: Any, group_id: int, user_id: int) -> str:
        """Query and validate a QQ member role.

        Args:
            event: Current AstrBot event.
            group_id: Target group ID.
            user_id: Member QQ ID.

        Returns:
            ``member``, ``admin``, or ``owner``.

        Raises:
            QQToolError: If the role cannot be proven.
        """

        result = await self.call_action(
            event,
            "get_group_member_info",
            {"group_id": group_id, "user_id": user_id, "no_cache": True},
            skip_contract=True,
        )
        role = str(result.get("role") if isinstance(result, dict) else "")
        if role not in ROLE_RANK:
            raise QQToolError("permission_denied", "无法验证 QQ 群角色")
        return role

    async def target_exists(self, event: Any, target_kind: str, target_id: str) -> bool:
        """Verify that a configured cross-session target really exists.

        Args:
            event: Current AstrBot event.
            target_kind: ``group`` or ``private``.
            target_id: Exact target ID.

        Returns:
            Whether the target appears in the bot's current list.
        """

        action = "get_group_list" if target_kind == "group" else "get_friend_list"
        result = await self.call_action(event, action, {}, skip_contract=True)
        if isinstance(result, dict):
            for key in ("data", "items", "groups", "friends"):
                if isinstance(result.get(key), list):
                    result = result[key]
                    break
        if not isinstance(result, list):
            return False
        id_key = "group_id" if target_kind == "group" else "user_id"
        return any(
            isinstance(item, dict) and str(item.get(id_key, "")) == target_id
            for item in result
        )

    async def resolve_input_file(self, event: Any, source: dict[str, Any]) -> Path:
        """Resolve one controlled local, URL, Base64, or media-ref input.

        Args:
            event: Current AstrBot event.
            source: Object containing exactly one media source field.

        Returns:
            Safe local regular file path.

        Raises:
            QQToolError: If the source violates path, network, type, or size limits.
        """

        supplied = [
            key for key in MEDIA_SOURCE_KEYS if source.get(key) not in (None, "")
        ]
        if len(supplied) != 1:
            raise QQToolError(
                "invalid_parameters",
                "必须且只能提供 path、url、base64、media_ref 中的一项",
            )
        key = supplied[0]
        if key == "media_ref":
            path = await self.storage.resolve_media_ref(
                str(source[key]), str(event.get_sender_id() or "")
            )
            if path is None or not path.is_file():
                raise QQToolError(
                    "target_not_found", "media_ref 不存在、已过期或不属于调用者"
                )
            return path.resolve(strict=True)
        if key == "path":
            path = Path(str(source[key]))
            if not path.is_absolute():
                raise QQToolError("invalid_parameters", "path 必须是绝对路径")
            try:
                resolved = path.resolve(strict=True)
            except OSError as exc:
                raise QQToolError("target_not_found", "本地文件不存在") from exc
            roots = [
                Path(get_astrbot_temp_path()).resolve(strict=False),
                self.data_dir.resolve(strict=False),
                *[
                    Path(item).resolve(strict=False)
                    for item in self.config["files"]["allowed_roots"]
                ],
            ]
            if not any(resolved == root or root in resolved.parents for root in roots):
                raise QQToolError("permission_denied", "本地文件不在允许目录内")
            try:
                mode = resolved.stat().st_mode
            except OSError as exc:
                raise QQToolError("target_not_found", "无法读取本地文件") from exc
            if not stat.S_ISREG(mode):
                raise QQToolError("invalid_parameters", "path 必须指向普通文件")
            if (
                resolved.stat().st_size
                > self.config["files"]["max_file_size_mb"] * 1048576
            ):
                raise QQToolError("invalid_parameters", "本地文件超过配置大小上限")
            return resolved
        if key == "url":
            return await self.download_url(
                str(source[key]), str(event.get_sender_id() or "")
            )

        path, _media_ref = await self.store_base64_media(event, str(source[key]))
        return path

    async def store_base64_media(
        self, event: Any, raw: str, *, output_format: str | None = None
    ) -> tuple[Path, str]:
        """Store bounded inline bytes as plugin-owned media, eligible for cleanup."""
        if raw.startswith("data:"):
            header, separator, raw = raw.partition(",")
            if not separator or ";base64" not in header:
                raise QQToolError("invalid_parameters", "data URL 必须使用 Base64 编码")
        maximum = self.config["files"]["max_base64_size_mb"] * 1048576
        if len(raw) > ((maximum + 2) // 3) * 4:
            raise QQToolError("invalid_parameters", "Base64 解码结果超过配置上限")
        try:
            decoded = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise QQToolError("invalid_parameters", "Base64 编码无效") from exc
        if len(decoded) > maximum:
            raise QQToolError("invalid_parameters", "Base64 解码结果超过配置上限")
        if not decoded:
            raise QQToolError("invalid_parameters", "Base64 解码结果不能为空")
        suffix = ".bin"
        signatures = (
            (b"\x89PNG\r\n\x1a\n", ".png"),
            (b"\xff\xd8\xff", ".jpg"),
            (b"GIF8", ".gif"),
            (b"RIFF", ".wav"),
            (b"OggS", ".ogg"),
            (b"ID3", ".mp3"),
            (b"#!AMR", ".amr"),
        )
        for signature, detected_suffix in signatures:
            if decoded.startswith(signature):
                suffix = detected_suffix
                break
        if len(decoded) >= 12 and decoded[4:8] == b"ftyp":
            suffix = ".mp4"
        if decoded.startswith(b"RIFF") and decoded[8:12] == b"WEBP":
            suffix = ".webp"
        if output_format is not None:
            suffix = "." + output_format
        path = self.temp_dir / f"b64_{secrets.token_hex(12)}{suffix}"
        await asyncio.to_thread(path.write_bytes, decoded)
        try:
            media_ref = await self.register_owned_media(event, path, "base64")
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return path, media_ref

    async def download_url(self, raw_url: str, owner_id: str) -> Path:
        """Download media through the shared safe HTTP transport.

        Args:
            raw_url: Remote HTTP(S) resource.
            owner_id: Caller owning the resulting media reference.

        Returns:
            Registered plugin-owned file path.
        """

        resource = await self.fetch_url(raw_url)
        try:
            await self.storage.add_media_ref(
                secrets.token_hex(12),
                owner_id,
                "download",
                resource.path,
                int(time.time()) + self.config["files"]["temp_ttl_seconds"],
            )
        except BaseException:
            resource.path.unlink(missing_ok=True)
            raise
        return resource.path

    async def fetch_url(
        self,
        raw_url: str,
        *,
        maximum_bytes: int | None = None,
        content_types: frozenset[str] | None = None,
    ) -> DownloadedResource:
        """Download an HTTP(S) URL with DNS, redirect, and size validation.

        Args:
            raw_url: Untrusted remote URL.
            maximum_bytes: Optional stricter decoded response size limit.
            content_types: Optional allowlist of response media types.

        Returns:
            Download metadata; the caller must delete or register the file.

        Raises:
            QQToolError: If URL or response violates the configured boundary.
        """

        seconds = self.config["network"]["timeout_seconds"]
        timeout = aiohttp.ClientTimeout(total=seconds)
        deadline = asyncio.get_running_loop().time() + seconds
        maximum = self.config["network"]["max_download_size_mb"] * 1048576
        if maximum_bytes is not None:
            maximum = min(maximum, maximum_bytes)
        current = raw_url
        connector = aiohttp.TCPConnector(
            resolver=_ValidatedResolver(self.config["network"]["allow_private_network"])
        )
        async with aiohttp.ClientSession(
            timeout=timeout,
            trust_env=False,
            connector=connector,
            cookie_jar=aiohttp.DummyCookieJar(),
        ) as session:
            for _ in range(6):
                try:
                    await asyncio.wait_for(
                        self.validate_url(current),
                        timeout=max(
                            0.001, deadline - asyncio.get_running_loop().time()
                        ),
                    )
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        raise asyncio.TimeoutError
                    response = await session.get(
                        current,
                        allow_redirects=False,
                        timeout=aiohttp.ClientTimeout(total=remaining),
                    )
                except asyncio.TimeoutError as exc:
                    raise QQToolError("timeout", "资源下载超时") from exc
                except aiohttp.ClientError as exc:
                    raise QQToolError("network_error", "资源下载失败") from exc
                async with response:
                    if response.status in {301, 302, 303, 307, 308}:
                        location = response.headers.get("Location")
                        if not location:
                            raise QQToolError("network_error", "重定向缺少 Location")
                        current = urljoin(current, location)
                        continue
                    if response.status < 200 or response.status >= 300:
                        raise QQToolError(
                            "network_error", f"下载返回 HTTP {response.status}"
                        )
                    if content_types is not None and (
                        response.status == 206 or "Content-Range" in response.headers
                    ):
                        raise QQToolError(
                            "partial_response", "服务器仅返回部分网页，未生成完整快照"
                        )
                    if (
                        content_types is not None
                        and response.content_type not in content_types
                    ):
                        raise QQToolError(
                            "unsupported_content_type",
                            "仅支持 HTML 和纯文本网页，不支持此响应类型",
                        )
                    content_length = response.headers.get("Content-Length")
                    if content_length:
                        try:
                            declared_size = int(content_length)
                        except ValueError as exc:
                            raise QQToolError(
                                "response_invalid", "下载响应的 Content-Length 无效"
                            ) from exc
                        if declared_size < 0:
                            raise QQToolError(
                                "response_invalid", "下载响应的 Content-Length 无效"
                            )
                        if declared_size > maximum:
                            raise QQToolError(
                                "invalid_parameters", "下载文件超过配置上限"
                            )
                    suffix = Path(urlsplit(current).path).suffix[:10]
                    if not re.fullmatch(r"\.[A-Za-z0-9]{1,9}", suffix):
                        content_type = response.headers.get("Content-Type", "").split(
                            ";", 1
                        )[0]
                        suffix = {
                            "image/jpeg": ".jpg",
                            "image/png": ".png",
                            "image/gif": ".gif",
                            "image/webp": ".webp",
                            "audio/mpeg": ".mp3",
                            "audio/ogg": ".ogg",
                            "audio/wav": ".wav",
                            "video/mp4": ".mp4",
                        }.get(content_type.lower(), ".bin")
                    path = self.temp_dir / f"url_{secrets.token_hex(12)}{suffix}"
                    size = 0
                    try:
                        with path.open("wb") as output:
                            async for chunk in response.content.iter_chunked(65536):
                                size += len(chunk)
                                if size > maximum:
                                    raise QQToolError(
                                        "invalid_parameters", "下载文件超过配置上限"
                                    )
                                output.write(chunk)
                    except BaseException as exc:
                        path.unlink(missing_ok=True)
                        if isinstance(exc, asyncio.TimeoutError):
                            raise QQToolError("timeout", "资源下载超时") from exc
                        if isinstance(exc, aiohttp.ClientError):
                            raise QQToolError(
                                "network_error", "响应正文下载失败"
                            ) from exc
                        raise
                    return DownloadedResource(
                        path,
                        str(response.url),
                        response.content_type,
                        response.charset,
                    )
            raise QQToolError("network_error", "下载重定向次数超过 5 次")

    async def validate_url(self, raw_url: str, *, resolve_dns: bool = True) -> None:
        """Validate URL scheme, hostname policy, and all DNS answers.

        Args:
            raw_url: Untrusted URL.
            resolve_dns: Whether the plugin will connect to the host and must validate
                every resolved address. Disable only for URLs embedded without a
                server-side request.

        Raises:
            QQToolError: If any URL or resolved address is forbidden.
        """

        try:
            parsed = urlsplit(raw_url)
            port = parsed.port
        except ValueError as exc:
            raise QQToolError("invalid_parameters", "URL 的主机或端口格式无效") from exc
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise QQToolError("invalid_parameters", "只允许带域名的 HTTP(S) URL")
        if parsed.username or parsed.password:
            raise QQToolError("invalid_parameters", "URL 不允许包含用户凭据")
        hostname = parsed.hostname.lower().rstrip(".")
        blocked = self.config["network"]["blocked_domains"]
        allowed = self.config["network"]["allowed_domains"]
        if any(hostname == item or hostname.endswith("." + item) for item in blocked):
            raise QQToolError("permission_denied", "URL 域名位于禁止列表")
        if allowed and not any(
            hostname == item or hostname.endswith("." + item) for item in allowed
        ):
            raise QQToolError("permission_denied", "URL 域名不在允许列表")
        if not resolve_dns:
            try:
                literal_ip = ipaddress.ip_address(hostname)
            except ValueError:
                if "." not in hostname or hostname.endswith(
                    (".local", ".localhost", ".internal", ".lan", ".home.arpa")
                ):
                    raise QQToolError(
                        "permission_denied", "嵌入 URL 不允许使用本地主机名"
                    )
                return
            if self.config["network"]["allow_private_network"] or literal_ip.is_global:
                return
            raise QQToolError("permission_denied", "嵌入 URL 不允许使用私网或保留 IP")
        try:
            addresses = await asyncio.get_running_loop().getaddrinfo(
                hostname,
                port or (443 if parsed.scheme == "https" else 80),
                type=socket.SOCK_STREAM,
            )
        except socket.gaierror as exc:
            raise QQToolError("network_error", "URL 域名解析失败") from exc
        if not addresses:
            raise QQToolError("network_error", "URL 域名没有可用地址")
        if self.config["network"]["allow_private_network"]:
            return
        for address in addresses:
            ip = ipaddress.ip_address(address[4][0].split("%", 1)[0])
            if not ip.is_global:
                raise QQToolError("permission_denied", "URL 解析到了私网或保留地址")

    async def register_owned_media(self, event: Any, path: Path, source: str) -> str:
        """Register a plugin-owned file and return its opaque reference.

        Args:
            event: Current AstrBot event.
            path: Plugin-owned media path.
            source: Safe source category.

        Returns:
            Opaque media reference.
        """

        media_ref = secrets.token_hex(12)
        await self.storage.add_media_ref(
            media_ref,
            str(event.get_sender_id() or ""),
            source,
            path,
            int(time.time()) + self.config["files"]["temp_ttl_seconds"],
        )
        return media_ref

    async def normalize_media_result(
        self, event: Any, spec: OperationSpec, data: Any, params: dict[str, Any]
    ) -> Any:
        """Replace provider-generated absolute media paths with opaque refs.

        Args:
            event: Current AstrBot event.
            spec: Executed operation.
            data: Raw OneBot response data.
            params: Validated public parameters, including requested output format.

        Returns:
            Response safe to expose to the model.
        """

        if spec.tool != "qq_media":
            return self.sanitize_data(data)
        provider = await self.verify_platform(event)
        encoded = provider.encoded_media(spec, data, params)
        if encoded is not None:
            try:
                path, media_ref = await self.store_base64_media(
                    event, encoded.data, output_format=encoded.format
                )
            except QQToolError as exc:
                raise QQToolError(
                    "response_invalid", f"上游语音转码数据无效：{exc.message}"
                ) from exc
            result = self.sanitize_data(data)
            for key in ("file", "path", "url", "file_name", "file_size"):
                result.pop(key, None)
            result.update(
                {
                    "media_ref": media_ref,
                    "file_name": path.name,
                    "file_size": path.stat().st_size,
                }
            )
            return result
        if not isinstance(data, dict):
            return self.sanitize_data(data)
        media = provider.local_media(spec, data)
        result = self.sanitize_data(data)
        if (
            media is not None
            and Path(media.path).is_absolute()
            and Path(media.path).is_file()
        ):
            resolved_path = Path(media.path).resolve(strict=True)
            media_ref = secrets.token_hex(12)
            await self.storage.add_media_ref(
                media_ref,
                str(event.get_sender_id() or ""),
                provider.id,
                resolved_path,
                int(time.time()) + self.config["files"]["temp_ttl_seconds"],
            )
            if not isinstance(result, dict):
                result = {}
            for key in media.path_fields:
                result.pop(key, None)
            if media.include_metadata:
                if result.get("url") == "[local-path]":
                    result.pop("url")
                result["file_name"] = resolved_path.name
                result["file_size"] = resolved_path.stat().st_size
            result["media_ref"] = media_ref
        return result

    def success_result(
        self,
        operation_id: str,
        data: Any,
        params: dict[str, Any],
        *,
        provider_name: str,
    ) -> dict[str, Any]:
        """Build a stable successful result and apply local pagination.

        Args:
            operation_id: Global operation identifier.
            data: Sanitized operation data.
            params: Validated operation parameters.

        Returns:
            Stable result object.
        """

        cursor = params.get("cursor")
        page_size = params.get("page_size", self.config["limits"]["page_size"])
        if (
            operation_id == "qq_media.ocr"
            and isinstance(data, dict)
            and isinstance(data.get("texts"), list)
        ):
            paged = self.paginate(data["texts"], cursor, page_size)
            return {
                "ok": True,
                "operation": operation_id,
                "summary": paged["summary"],
                "data": {**data, "texts": paged["data"]},
                "next_cursor": paged["next_cursor"],
                "warnings": [],
            }
        if isinstance(data, list):
            paged = self.paginate(data, cursor, page_size)
            return {
                "ok": True,
                "operation": operation_id,
                "summary": paged["summary"],
                "data": paged["data"],
                "next_cursor": paged["next_cursor"],
                "warnings": [],
            }
        if isinstance(data, dict) and {"data", "next_cursor", "summary"} <= set(data):
            return {
                "ok": True,
                "operation": operation_id,
                "summary": data["summary"],
                "data": data["data"],
                "next_cursor": data["next_cursor"],
                "warnings": [],
            }
        if operation_id in {
            "qq_send_message.send",
            "qq_send_forward.send",
        }:
            summary = f"{provider_name} 已接受发送请求；最终回复不要重复消息正文或卡片"
            if isinstance(data, dict) and data.get("random_results"):
                summary = (
                    f"{provider_name} 已接受发送请求；随机组件最终结果见 data.random_results；"
                    "最终回复不要重复消息正文或卡片"
                )
            return {
                "ok": True,
                "operation": operation_id,
                "summary": summary,
                "data": self.sanitize_data(data),
                "next_cursor": None,
                "warnings": [],
            }
        return {
            "ok": True,
            "operation": operation_id,
            "summary": "操作成功",
            "data": self.sanitize_data(data),
            "next_cursor": None,
            "warnings": [],
        }

    def compact_history_result(self, value: Any) -> list[dict[str, Any]]:
        """Reduce OneBot history messages to model-relevant fields.

        Args:
            value: Raw ``get_group_msg_history`` or ``get_friend_msg_history`` data.

        Returns:
            Bounded messages retaining identity, sender, time, and message components.
        """

        messages = value.get("messages") if isinstance(value, dict) else value
        if not isinstance(messages, list):
            return []
        result = []
        for item in messages[: self.config["limits"]["max_page_size"]]:
            if not isinstance(item, dict):
                continue
            compact = {
                key: item[key]
                for key in ("message_id", "message_seq", "time", "user_id")
                if key in item
            }
            sender = item.get("sender")
            if isinstance(sender, dict):
                compact["sender"] = {
                    key: sender[key]
                    for key in ("user_id", "nickname", "card", "role")
                    if key in sender
                }
            if isinstance(item.get("message"), list):
                compact["message"] = self.sanitize_data(item["message"])
            elif "raw_message" in item:
                compact["raw_message"] = self.sanitize_data(item["raw_message"])
            result.append(compact)
        return result

    def filter_group_data(self, data: Any, group_id: int) -> Any:
        """Restrict global request responses to the authorized group.

        Args:
            data: OneBot request response.
            group_id: Authorized group ID.

        Returns:
            Response containing only entries for the target group.
        """

        if isinstance(data, list):
            return [
                item
                for item in data
                if isinstance(item, dict)
                and str(item.get("group_id", "")) == str(group_id)
            ]
        if isinstance(data, dict):
            result = deepcopy(data)
            for key, value in data.items():
                if isinstance(value, list):
                    result[key] = self.filter_group_data(value, group_id)
            return result
        return data

    async def expand_forward(self, event: Any, value: Any, depth: int) -> Any:
        """Expand nested forward segments within the configured depth boundary.

        Args:
            event: Current AstrBot event.
            value: OneBot forward response or nested message content.
            depth: Remaining expansion depth.

        Returns:
            Forward structure with reachable nested forwards expanded.
        """

        if depth <= 0:
            return self.sanitize_data(value)
        if isinstance(value, list):
            result = []
            for item in value[: self.config["limits"]["max_forward_nodes"]]:
                result.append(await self.expand_forward(event, item, depth))
            return result
        if not isinstance(value, dict):
            return self.sanitize_data(value)
        if value.get("type") == "forward" and isinstance(value.get("data"), dict):
            forward_id = value["data"].get("id") or value["data"].get("resid")
            if forward_id:
                nested = await self.call_action(
                    event, "get_forward_msg", {"message_id": str(forward_id)}
                )
                return {
                    "type": "forward",
                    "id": str(forward_id),
                    "content": await self.expand_forward(event, nested, depth - 1),
                }
        result = {}
        for key, item in value.items():
            result[str(key)] = await self.expand_forward(event, item, depth)
        return result

    def select_notice(self, data: Any, notice_id: str) -> Any:
        """Select one authorized notice from a group notice response.

        Args:
            data: OneBot group notice response.
            notice_id: Requested notice identifier.

        Returns:
            Matching notice object.

        Raises:
            QQToolError: If the notice is not present.
        """

        candidates = data
        if isinstance(data, dict):
            candidates = next(
                (
                    data[key]
                    for key in ("notices", "items", "list", "data")
                    if isinstance(data.get(key), list)
                ),
                [],
            )
        if isinstance(candidates, list):
            for item in candidates:
                if not isinstance(item, dict):
                    continue
                item_id = item.get("notice_id") or item.get("fid") or item.get("id")
                if str(item_id or "") == notice_id:
                    return item
        raise QQToolError("target_not_found", "未找到指定群公告")

    def paginate(self, items: list[Any], cursor: Any, page_size: int) -> dict[str, Any]:
        """Apply stable offset pagination to one bounded list.

        Args:
            items: Complete bounded item list.
            cursor: Opaque offset cursor from a prior response.
            page_size: Requested page size.

        Returns:
            Page data, summary, and next cursor.

        Raises:
            QQToolError: If the cursor is invalid.
        """

        try:
            offset = int(cursor or 0)
        except (TypeError, ValueError, OverflowError) as exc:
            raise QQToolError("invalid_parameters", "cursor 无效") from exc
        if offset < 0:
            raise QQToolError("invalid_parameters", "cursor 无效")
        page_size = min(page_size, self.config["limits"]["max_page_size"])
        page = [self.sanitize_data(item) for item in items[offset : offset + page_size]]
        next_offset = offset + len(page)
        return {
            "summary": f"已返回 {len(page)}/{len(items)} 项",
            "data": page,
            "next_cursor": str(next_offset) if next_offset < len(items) else None,
        }

    def sanitize_data(self, value: Any, depth: int = 0) -> Any:
        """Remove secrets, controls, and absolute local paths from responses.

        Args:
            value: Untrusted protocol response value.
            depth: Current recursion depth.

        Returns:
            Bounded sanitized data.
        """

        if depth >= 8:
            return "[max-depth]"
        if isinstance(value, dict):
            sanitized = {}
            for key, item in value.items():
                key_text = str(key)
                normalized_key = re.sub(r"[^a-z0-9]", "", key_text.lower())
                if normalized_key in REDACTED_KEYS:
                    continue
                if normalized_key in PATH_LIKE_IDENTIFIER_KEYS and isinstance(
                    item, str
                ):
                    sanitized[key_text] = "".join(
                        char for char in item if char >= " " or char in "\n\t"
                    )[:8000]
                else:
                    sanitized[key_text] = self.sanitize_data(item, depth + 1)
            return sanitized
        if isinstance(value, list):
            return [self.sanitize_data(item, depth + 1) for item in value[:200]]
        if isinstance(value, str):
            if WINDOWS_ABSOLUTE_PATH.match(value) or value.startswith("/"):
                return "[local-path]"
            return "".join(char for char in value if char >= " " or char in "\n\t")[
                :8000
            ]
        if value is None or isinstance(value, bool | int | float):
            return value
        return str(value)[:1000]

    def dumps_result(self, result: dict[str, Any]) -> str:
        """Serialize and shrink a result to the configured context limit.

        Args:
            result: Stable tool result.

        Returns:
            JSON string within the configured character budget.
        """

        maximum = self.config["limits"]["max_output_chars"]
        text = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        data = result.get("data")
        while len(text) > maximum and isinstance(data, list) and len(data) > 1:
            del data[(len(data) + 1) // 2 :]
            result["warnings"] = ["输出因上下文上限被裁剪，请使用游标继续查询"]
            result["next_cursor"] = str(len(data))
            text = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        if len(text) > maximum:
            result["data"] = "[output-truncated]"
            result["warnings"] = ["输出超过配置字符上限"]
            text = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        return text

    async def audit(
        self,
        event: Any,
        spec: OperationSpec,
        target_kind: str,
        target_id: str,
        decision: str,
        result_code: str,
        params_hash: str,
        pending_id: str,
        duration_ms: int,
    ) -> None:
        """Persist an audit record without bodies, Base64, or file paths.

        Args:
            event: Current AstrBot event.
            spec: Operation declaration.
            target_kind: Authorized target kind.
            target_id: Authorized target ID.
            decision: Authorization or confirmation decision.
            result_code: Stable result code.
            params_hash: Hash of exact action parameters.
            pending_id: Optional confirmation identifier.
            duration_ms: Execution duration.
        """

        await self.storage.add_audit(
            {
                "created_at": int(time.time()),
                "operation_id": spec.operation_id,
                "caller_id": str(event.get_sender_id() or ""),
                "session_id": hashlib.sha256(
                    str(event.unified_msg_origin).encode()
                ).hexdigest()[:16],
                "platform_id": event.get_platform_id(),
                "target_kind": target_kind,
                "target_id": target_id,
                "risk": spec.risk,
                "decision": decision,
                "result_code": result_code,
                "pending_id": pending_id,
                "params_hash": params_hash,
                "duration_ms": duration_ms,
            }
        )

    @staticmethod
    def hash_params(params: Any) -> str:
        """Hash exact parameters without logging their content.

        Args:
            params: Exact normalized parameters.

        Returns:
            SHA-256 hexadecimal digest.
        """

        encoded = json.dumps(
            params,
            sort_keys=True,
            ensure_ascii=False,
            default=str,
            separators=(",", ":"),
        ).encode()
        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def pending_summary(
        spec: OperationSpec,
        target_kind: str,
        target_id: str,
        params: dict[str, Any],
    ) -> str:
        """Build a confirmation summary without message bodies or paths.

        Args:
            spec: Operation declaration.
            target_kind: Target category.
            target_id: Exact target ID.
            params: Exact action parameters.

        Returns:
            Safe human-readable confirmation summary.
        """

        target = f"{target_kind}:{target_id}" if target_id else target_kind
        count = len(params.get("message", params.get("messages", [])))
        detail = f"，内容项数 {count}" if count else ""
        return f"待确认：执行 {spec.operation_id}，目标 {target}{detail}。"

    async def cleanup(self) -> None:
        """Remove expired plugin-owned files and retained metadata."""

        paths = await self.storage.cleanup(
            self.config["events"]["retention_days"],
            self.config["audit"]["retention_days"],
        )
        root = self.temp_dir.resolve(strict=False)
        for path in paths:
            try:
                resolved = path.resolve(strict=False)
                if root in resolved.parents and resolved.is_file():
                    resolved.unlink()
            except OSError:
                logger.warning("Failed to remove expired QQ plugin media")
