"""Optional combine layer for Skimmer and P-Delay.

Skimmer (skimmer.py) and P-Delay (pdelay.py) are independent: neither imports the other. This module is the only
place that knows about both. It decides, for one request, whether Skimmer runs, whether P-Delay runs, and whether
they run as the combined chain (Skimmer first, then P-Delay, before the skill executes).
"""
from __future__ import annotations

import os
from typing import Any

from . import pdelay, skimmer

ON = ("1", "on", "true", "yes")


def chain_enabled(default: bool | None = None) -> bool:
    env = os.environ.get("SKILLAB_CHAIN_SKIMMER_PDELAY", "").strip().lower()
    if env:
        return env in ON
    return bool(default)


def plan(opts: dict[str, Any] | None = None, chain_default: bool | None = None) -> dict[str, bool]:
    """Return {"skim", "delay", "chain"} for one request.

    opts: per-request skim / pdelay / chain (None = not given). A per-request delay_ms also turns P-Delay on.
    """
    opts = opts or {}
    chain = opts.get("chain")
    chain = chain_enabled(chain_default) if chain is None else bool(chain)
    skim = opts.get("skim")
    if skim is None:
        skim = chain or bool(skimmer.load_config().get("enabled"))
    delay = opts.get("pdelay")
    if delay is None:
        delay = True if opts.get("delay_ms") is not None else (chain or bool(pdelay.load_config().get("enabled")))
    return {"skim": bool(skim), "delay": bool(delay), "chain": chain}
