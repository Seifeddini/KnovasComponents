"""The thread view ("KI-Threads") of the Platform (SS-1243, E12): the Agents service's threads, shown and steered
by the person who started them. Nothing about a thread is stored on the Platform: every page reads the Agents
service through the secured-gateway (``/agents/v1/*``) with the person's caller token."""

SWITCH_ENV = "AGENTS_VIEW_ENABLED"
ON_VALUES = frozenset({"an", "on", "true", "1", "ja", "yes"})


def view_enabled(environ=None) -> bool:
    import os

    env = os.environ if environ is None else environ
    return str(env.get(SWITCH_ENV, "")).strip().lower() in ON_VALUES
