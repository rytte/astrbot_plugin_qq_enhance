"""Resolve plugin and agent settings through AstrBot's effective session config."""

PLUGIN_NAME = "astrbot_plugin_qq_enhance"


def plugin_enabled(config):
    allowed = config.get("plugin_set", ["*"])
    disabled = config.get("disabled_plugins", [])
    return ("*" in allowed or PLUGIN_NAME in allowed) and PLUGIN_NAME not in disabled


def llm_enabled(config):
    return config.get("provider_settings", {}).get("enable", True)


def uses_local_agent(config):
    return config.get("agent", {}).get("runtime", "astrbot") == "astrbot"
