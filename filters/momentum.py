"""
Momentum + CTO Filter — penalizes free-falling tokens and old CTO distributions.

Two checks:
1. 6h price trajectory: if price has collapsed >40% in 6h, penalize score.
   Prevents catching falling knives like spucex (-55% in 6h before entry).

2. CTO + age modifier: Community Takeover tokens older than 24h have known
   whale distribution patterns. Raises minimum score threshold — no hard block.
"""

import logging
from typing import Tuple, Optional

from strategy_engine.config import (
    MOMENTUM_6H_WARNING_PCT, MOMENTUM_6H_WARNING_PENALTY,
    MOMENTUM_6H_DANGER_PCT, MOMENTUM_6H_DANGER_PENALTY,
    CTO_AGE_WARNING_HOURS, CTO_MIN_SCORE_RAISE,
)

log = logging.getLogger(__name__)


def check_momentum(token_info: dict) -> Tuple[int, str]:
    """
    Check 6h price trajectory. Returns (score_delta, description).
    
    Negative score = penalty. Positive or zero = no penalty.
    Uses price data from GMGN token info to compare current price vs 6h ago.
    """
    price_data = token_info.get("price", {})
    if not price_data:
        return 0, ""
    
    # GMGN may return `price` as a scalar float rather than a dict with
    # timeframe fields. Scalar price cannot support a 6h momentum check.
    if not isinstance(price_data, dict):
        return 0, ""
    
    price_now = float(price_data.get("price", 0) or 0)
    price_6h = float(price_data.get("price_6h", 0) or 0)
    
    if price_6h <= 0 or price_now <= 0:
        return 0, ""
    
    change_6h_pct = ((price_now - price_6h) / price_6h) * 100
    
    if change_6h_pct <= -MOMENTUM_6H_DANGER_PCT:
        return MOMENTUM_6H_DANGER_PENALTY, (
            f"🔻 Freefall (-{abs(change_6h_pct):.0f}% in 6h) — catching a falling knife risk"
        )
    elif change_6h_pct <= -MOMENTUM_6H_WARNING_PCT:
        return MOMENTUM_6H_WARNING_PENALTY, (
            f"📉 Heavy decline (-{abs(change_6h_pct):.0f}% in 6h) — wait for stabilization"
        )
    
    return 0, ""


def check_cto(token_info: dict, raw_token: dict, age_hours: float) -> Tuple[bool, int, str]:
    """
    Check if token is a CTO (Community Takeover) and older than warning threshold.
    
    Returns:
        (is_cto_risk, min_score_raise, description)
    
    CTO tokens older than 24h: known whale distribution pattern.
    Instead of blocking, raise the minimum score threshold.
    """
    # Detect CTO tokens from raw GMGN trending data
    is_cto = False
    
    # GMGN fields: renounced_mint + renounced_freeze_account + LP locked = likely CTO
    renounced_mint = raw_token.get("renounced_mint") or token_info.get("renounced_mint")
    renounced_freeze = raw_token.get("renounced_freeze_account") or token_info.get("renounced_freeze_account")
    
    if renounced_mint and renounced_freeze:
        # Check LP lock — if >90% locked and renounced, likely CTO
        lock_info = raw_token.get("lock_summary", token_info.get("lock_summary", {}))
        if isinstance(lock_info, dict) and lock_info.get("is_locked"):
            is_cto = True
    
    # Also check for CTO flag in trending data
    flags = raw_token.get("flags", token_info.get("flags", []))
    if flags and isinstance(flags, list):
        if "cto" in [str(f).lower() for f in flags]:
            is_cto = True
    
    if is_cto and age_hours > CTO_AGE_WARNING_HOURS:
        return True, CTO_MIN_SCORE_RAISE, (
            f"🔧 CTO + {age_hours:.0f}h old — proven whale distribution window. "
            f"Min score raised by +{CTO_MIN_SCORE_RAISE}"
        )
    
    return False, 0, ""


def momentum_cto_gate(token_info: dict, raw_token: dict, age_hours: float) -> Tuple[int, int, str]:
    """
    Combined momentum + CTO gate. Returns (score_delta, min_score_raise, description).
    
    score_delta: negative = penalty, subtracted from composite score
    min_score_raise: added to SECURITY_SCORE_MIN for this token
    description: human-readable summary of all findings
    """
    parts = []
    score_delta = 0
    min_raise = 0
    
    # 6h momentum check
    momentum_score, momentum_desc = check_momentum(token_info)
    if momentum_score < 0:
        score_delta += momentum_score
        parts.append(momentum_desc)
    
    # CTO check
    is_cto, cto_raise, cto_desc = check_cto(token_info, raw_token, age_hours)
    if is_cto:
        min_raise += cto_raise
        parts.append(cto_desc)
    
    return score_delta, min_raise, " | ".join(parts) if parts else ""
