"""Deprecated alias: the Friday integration is now called Ved. Import from skillab_router.ved instead."""

from .ved import *  # noqa: F401,F403
from .ved import (  # noqa: F401
    WAKE,
    FridayAdapter,
    FridayClient,
    FridayReply,
    VedAdapter,
    VedClient,
    VedReply,
    friday_config_toml,
    mcp_server_entry,
    ved_config_toml,
)
