"""Compatibility shim for copied chain-agnostic modules.

BSC code should import config_bsc directly where possible; copied filters/sizer
that still reference strategy_engine.config resolve to these BSC constants.
"""
from strategy_engine.config_bsc import *  # noqa: F401,F403
