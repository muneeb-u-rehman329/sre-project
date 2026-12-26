"""Redis channel and key names shared by publishers and subscribers."""
from __future__ import annotations

CONFIG_CHANNEL = "trialrun:config"    # {"org", "team", "env", "version"}
KILL_CHANNEL = "trialrun:kill"        # {"org", "team", "env", "flag", "killed"}
KEYS_CHANNEL = "trialrun:keys"        # API keys changed: reload the key cache
COMPUTE_CHANNEL = "trialrun:compute"  # {"experiment_id"}: compute now (stop, demo)
PUBLISH_CHANNEL = "trialrun:publish"  # {"org", "team", "env"}: ask the management API to sign + publish


def config_key(org: int, team: int, env: str) -> str:
    return f"trialrun:config:{org}:{team}:{env}"


def killed_key(org: int, team: int, env: str) -> str:
    return f"trialrun:killed:{org}:{team}:{env}"


def sticky_key(org: int, env: str, experiment: str, user_id: str) -> str:
    return f"trialrun:sticky:{org}:{env}:{experiment}:{user_id}"
