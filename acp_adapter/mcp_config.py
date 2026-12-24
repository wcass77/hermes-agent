"""Profile-local tool filters for MCP servers supplied by an ACP client."""


def client_mcp_tool_filters(home=None) -> dict[str, dict]:
    """Read policy from the owning profile, before editor names become session-specific."""
    from hermes_cli.config import load_config
    from hermes_cli.config_read_errors import FailedConfigRead
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    # health: allow HX016 -- reads one profile config.yaml only; no secrets, terminal or turn scope is used
    token = set_hermes_home_override(home) if home is not None else None
    try:
        config = load_config()
    finally:
        if token is not None:
            reset_hermes_home_override(token)
    # Interactive config recovery may return defaults or stale policy. Neither is
    # authority to expose client tools when the current profile cannot be read.
    if isinstance(config, FailedConfigRead):
        raise ValueError("Cannot load ACP MCP policy from unreadable or invalid profile configuration")
    acp = config.get("acp", {})
    if not isinstance(acp, dict):
        raise ValueError("acp must be a mapping")
    filters = acp.get("mcp_tool_filters", {})
    if not isinstance(filters, dict):
        raise ValueError("acp.mcp_tool_filters must map client server names to tool filters")
    return {name: _validated_tool_filter(rules) for name, rules in filters.items()}


def _validated_tool_filter(rules: dict) -> dict:
    """Malformed local policy must fail registration rather than accidentally expose all tools."""
    if not isinstance(rules, dict):
        raise ValueError("ACP MCP tool filters must be mappings")
    for key, names in rules.items():
        if key in {"resources", "prompts"}:
            if not isinstance(names, bool):
                raise ValueError(f"ACP MCP tools.{key} must be a boolean")
            continue
        if key not in {"include", "exclude"}:
            raise ValueError(f"Unknown ACP MCP tool filter key: {key}")
        if not (isinstance(names, str) or isinstance(names, list) and all(isinstance(n, str) for n in names)):
            raise ValueError(f"ACP MCP tools.{key} must be a name or a list of names")
    return dict(rules)
