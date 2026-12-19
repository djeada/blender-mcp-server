"""Load the same pure policy and wire contract as the Blender add-on."""

from pathlib import Path
from typing import TYPE_CHECKING

ADDON_PATH = Path(__file__).with_name("_addon")
if not TYPE_CHECKING and ADDON_PATH.is_dir():
    from blender_mcp_server._addon import job_state, models, policy, protocol, script_source
else:
    # Editable installs read the add-on directly from the checkout.
    ADDON_PATH = Path(__file__).resolve().parents[2] / "addon"
    from addon import job_state, models, policy, protocol, script_source

__all__ = ["ADDON_PATH", "job_state", "models", "policy", "protocol", "script_source"]
