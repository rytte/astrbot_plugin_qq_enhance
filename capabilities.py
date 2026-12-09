from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .catalog import OPERATION_MAP, OPERATIONS, OperationSpec
from .providers.base import OneBotProvider


@dataclass(frozen=True, slots=True)
class OperationAvailability:
    configured: bool
    supported: bool | None
    disabled_reason: str = ""

    @property
    def enabled(self) -> bool:
        # Before platform detection, tool schemas are configuration candidates.
        # Execution always requires a verified provider and supported capability.
        return self.configured and self.supported is not False


def operation_availability(
    config: dict[str, Any],
    spec: OperationSpec,
    provider: OneBotProvider | None = None,
) -> OperationAvailability:
    """Keep configuration switches separate from upstream contract support."""
    reason = ""
    if spec.category == "web" and not config["web_reader"]["enabled"]:
        reason = "web_reader_disabled"
    elif (
        config["toolsets"]["enabled_packs"]
        and spec.category not in config["toolsets"]["enabled_packs"]
    ):
        reason = "pack_not_enabled"
    elif (
        spec.tool in config["toolsets"]["disabled_operations"]
        or spec.operation_id in config["toolsets"]["disabled_operations"]
    ):
        reason = "disabled_by_config"
    configured = not reason
    # Web reading is local and independent of the OneBot implementation.
    capability = (
        provider.capability(spec) if provider and spec.category != "web" else None
    )
    supported = (
        True if spec.category == "web" else capability.supported if capability else None
    )
    if configured and capability and not capability.supported:
        reason = "provider_unsupported"
    return OperationAvailability(configured, supported, reason)


def update_operation_switches(config: dict[str, Any], changes: Any) -> None:
    """Apply row edits to the validated config without enabling neighboring operations."""
    if not isinstance(changes, dict) or not changes:
        raise ValueError("请选择要修改的操作")

    enabled = set()
    disabled = set()
    confirmations = dict.fromkeys(config["confirmation"]["operations"])
    for operation_id, switches in changes.items():
        spec = OPERATION_MAP.get(operation_id)
        if spec is None:
            raise ValueError(f"未知操作：{operation_id}")
        if (
            not isinstance(switches, dict)
            or not switches
            or switches.keys() - {"model_enabled", "confirmation_required"}
            or any(type(value) is not bool for value in switches.values())
        ):
            raise ValueError(f"无效的操作开关：{operation_id}")

        if "model_enabled" in switches:
            requested = switches["model_enabled"]
            if (
                spec.category == "web"
                and not config["web_reader"]["enabled"]
                and requested
            ):
                raise ValueError("请先在插件设置中启用网页阅读")
            if requested != operation_availability(config, spec).configured:
                (enabled if requested else disabled).add(operation_id)
        if "confirmation_required" in switches:
            if spec.category == "web":
                raise ValueError("网页只读操作不支持二次确认")
            if switches["confirmation_required"]:
                confirmations.setdefault(operation_id, None)
            else:
                confirmations.pop(operation_id, None)

    config["confirmation"]["operations"] = list(confirmations)
    if not enabled and not disabled:
        return

    toolsets = config["toolsets"]
    packs = toolsets["enabled_packs"]
    rules = dict.fromkeys(toolsets["disabled_operations"])
    enabled_specs = [spec for spec in OPERATIONS if spec.operation_id in enabled]
    added_packs = dict.fromkeys(
        spec.category for spec in enabled_specs if packs and spec.category not in packs
    )
    opened_tools = {spec.tool for spec in enabled_specs if spec.tool in rules}
    for tool in opened_tools:
        rules.pop(tool)

    # Enabling a single operation can open its pack or split a tool-wide rule.
    # Carry the previous restrictions onto the sibling operations in either case.
    for spec in OPERATIONS:
        operation_id = spec.operation_id
        if operation_id in enabled:
            rules.pop(operation_id, None)
        elif operation_id in disabled or (
            spec.tool not in rules
            and (spec.category in added_packs or spec.tool in opened_tools)
        ):
            rules.setdefault(operation_id, None)

    packs.extend(added_packs)
    toolsets["disabled_operations"] = list(rules)
