"""
TA Enhancement — Dying Token Detector.
Distinguishes real dip setups from tokens that are simply dying.

Key indicators:
1. Volume trend: dying tokens have COLLAPSING volume across timeframes
2. Support detection: has price bounced from this level before?
3. Buy pressure recovery: are buys starting to outnumber sells on 5m?
4. Volume-price divergence: lower lows with lower volume = bullish

Dying token = volume collapse + no support + sell dominance on all TFs
Real dip = decreasing volume + support bounce + buy recovery on 5m
"""

import logging
from typing import Tuple, Optional

from strategy_engine.config import (
    VOLUME_TREND_LOOKBACK_HOURS,
    VOLUME_COLLAPSE_THRESHOLD,
    VOLUME_COLLAPSE_PENALTY,
    SUPPORT_BOUNCE_BONUS,
    NO_SUPPORT_PENALTY,
    DIV_BUY_RECOVERY_BONUS,
)

log = logging.getLogger(__name__)


def detect_volume_collapse(token_info: dict, token_raw: dict) -> Tuple[bool, str, int]:
    """
    Check if volume has collapsed — key sign of a dying token.
    
    A real dip has DECREASING volume into support (selling exhaustion).
    A dying token has COLLAPSED volume — no one is trading it anymore.
    
    Uses GMGN price data which includes per-timeframe volume and swap counts.
    
    Returns:
        (is_dying, reason, score_penalty)
    """
    price_data = token_info.get("price", {})
    if not price_data:
        price_data = token_raw.get("price", {})
    
    if not price_data:
        return False, "", 0
    
    # Guard: price_data might be a float (price value) instead of a dict in some responses
    if not isinstance(price_data, dict):
        return False, "", 0
    
    # Get volume across timeframes
    vol_1h = float(price_data.get("volume_1h", 0) or 0)
    vol_6h = float(price_data.get("volume_6h", 0) or 0)
    vol_24h = float(price_data.get("volume_24h", 0) or 0)
    
    swaps_1h = int(price_data.get("swaps_1h", 0) or 0)
    swaps_6h = int(price_data.get("swaps_6h", 0) or 0)
    
    # Check for volume collapse: if all timeframes show very low activity
    # For a $100K MC token, healthy volume should be at least $2K/hour
    
    mc = token_info.get("market_cap", 0)
    min_healthy_vol = max(2000, mc * 0.05)  # 5% of MC or $2K minimum
    
    vol_ratio_1h = vol_1h / min_healthy_vol if min_healthy_vol > 0 else 0
    vol_ratio_6h = (vol_6h / 6) / min_healthy_vol if min_healthy_vol > 0 else 0  # Per-hour average
    
    reasons = []
    
    # CRITICAL: zero swaps = dead token
    if swaps_1h == 0 and swaps_6h < 5:
        return True, (
            f"💀 DEAD TOKEN — {swaps_1h} swaps in 1h, {swaps_6h} in 6h. "
            f"Nobody is trading. Not a dip, it's a corpse."
        ), VOLUME_COLLAPSE_PENALTY * 2
    
    # Very low swap count
    if swaps_1h < 5:
        reasons.append(f"Near-zero activity: {swaps_1h} swaps in 1h")
    
    # Volume collapse: far below healthy threshold
    if vol_ratio_1h < VOLUME_COLLAPSE_THRESHOLD and vol_ratio_6h < VOLUME_COLLAPSE_THRESHOLD:
        reasons.append(
            f"Volume collapse: ${vol_1h:,.0f}/h vs ${min_healthy_vol:,.0f} healthy minimum "
            f"({vol_ratio_1h:.0%} of threshold)"
        )
    
    if reasons:
        return True, "💀 " + " | ".join(reasons), VOLUME_COLLAPSE_PENALTY
    
    # Moderate: low but not collapsed
    if vol_ratio_1h < 0.5:
        return False, (
            f"⚠️ Low volume: ${vol_1h:,.0f}/h ({vol_ratio_1h:.0%} of healthy). "
            f"Proceed with caution."
        ), VOLUME_COLLAPSE_PENALTY // 2
    
    return False, "", 0


def check_buy_recovery(token_info: dict, token_raw: dict) -> Tuple[bool, str, int]:
    """
    Check if buy pressure is recovering on the 5-minute timeframe.
    
    During a real dip, selling exhausts and buyers start returning.
    During a dying token, sells dominate all timeframes.
    
    Returns:
        (recovering, reason, score_bonus)
    """
    price_data = token_info.get("price", {})
    if not price_data:
        price_data = token_raw.get("price", {})
    
    if not price_data:
        return False, "", 0
    
    # Guard: price_data might be a float (price value) instead of a dict in some responses
    if not isinstance(price_data, dict):
        return False, "", 0
    
    buys_5m = int(price_data.get("buys_5m", 0) or 0)
    sells_5m = int(price_data.get("sells_5m", 0) or 0)
    buys_1h = int(price_data.get("buys_1h", 0) or 0)
    sells_1h = int(price_data.get("sells_1h", 0) or 0)
    
    # Buy recovery: 5m buys > 5m sells (immediate recovery signal)
    if buys_5m > sells_5m and (buys_5m + sells_5m) >= 5:
        buy_ratio = buys_5m / max(buys_5m + sells_5m, 1)
        return True, (
            f"📈 Buy recovery: {buys_5m}B/{sells_5m}S on 5m ({buy_ratio:.0%} buy ratio)"
        ), DIV_BUY_RECOVERY_BONUS
    
    # Check 1h trend too
    if buys_1h > sells_1h and buys_1h > 50:
        buy_ratio_1h = buys_1h / max(buys_1h + sells_1h, 1)
        return True, (
            f"📈 Buy pressure: {buys_1h}B/{sells_1h}S on 1h ({buy_ratio_1h:.0%} buy ratio)"
        ), DIV_BUY_RECOVERY_BONUS // 2
    
    # Sell dominance on all timeframes = distribution
    if sells_5m > buys_5m * 2 and sells_1h > buys_1h * 1.5:
        return False, (
            f"🔻 Pure distribution: sells dominating 5m ({sells_5m}S/{buys_5m}B) "
            f"and 1h ({sells_1h}S/{buys_1h}B)"
        ), -15
    
    return False, "", 0


def check_support_level(token_info: dict, token_raw: dict) -> Tuple[bool, str, int]:
    """
    Check if the current price level has acted as support before.
    
    A real dip bounces from a level that previously held.
    A dying token is in freefall with no prior support.
    
    Uses ATH data to estimate support zones.
    For tokens <7d old, prior support may not exist — that's a risk signal.
    
    Returns:
        (has_support, reason, score_modifier)
    """
    ath_mc = token_info.get("ath_market_cap", 0)
    current_mc = token_info.get("market_cap", 0)
    
    if ath_mc <= 0 or current_mc <= 0:
        return False, "", 0
    
    # Estimate support zones from ATH
    # Common fib-like support levels for memecoins
    fib_levels = [0.786, 0.618, 0.50, 0.382, 0.236]
    retrace_pct = current_mc / ath_mc
    
    # Check if we're near a common support level (within 5%)
    near_support = False
    nearest_level = 0
    for level in fib_levels:
        if abs(retrace_pct - level) < 0.05:
            near_support = True
            nearest_level = level
            break
    
    if near_support:
        return True, (
            f"📐 Near fib support: {retrace_pct:.1%} retrace ≈ {nearest_level:.0%} level "
            f"(common bounce zone)"
        ), SUPPORT_BOUNCE_BONUS
    
    # Very deep retrace with no prior support = freefall risk
    if retrace_pct < 0.15:
        return False, (
            f"⚠️ Deep freefall: {retrace_pct:.1%} of ATH. No prior support zones established."
        ), NO_SUPPORT_PENALTY
    
    if retrace_pct < 0.30:
        return False, (
            f"⚠️ Extended decline: {retrace_pct:.1%} retrace without clear support level."
        ), NO_SUPPORT_PENALTY // 2
    
    return False, "", 0


def ta_enhancement_gate(token_info: dict, token_raw: dict) -> Tuple[bool, str, int]:
    """
    TA Enhancement Gate — detects dying tokens vs real dips.
    
    Combines volume collapse detection, buy recovery check, and support analysis.
    
    Returns:
        (passed, reason, score_delta)
        
    Hard fails: dead token (zero swaps), pure distribution + volume collapse.
    Score modifier: everything else.
    """
    reasons = []
    total_score = 0
    
    # 1. Volume collapse check (CRITICAL)
    is_dying, vol_reason, vol_score = detect_volume_collapse(token_info, token_raw)
    if vol_reason:
        reasons.append(vol_reason)
        total_score += vol_score
    
    # If truly dead (hard block from volume collapse at 2x penalty)
    if is_dying and vol_score <= VOLUME_COLLAPSE_PENALTY * 2:
        return False, " | ".join(reasons), total_score
    
    # 2. Buy recovery check
    recovering, buy_reason, buy_score = check_buy_recovery(token_info, token_raw)
    if buy_reason:
        reasons.append(buy_reason)
        total_score += buy_score
    
    # 3. Support level check
    has_support, support_reason, support_score = check_support_level(token_info, token_raw)
    if support_reason:
        reasons.append(support_reason)
        total_score += support_score
    
    # Combined: pure distribution + no support = hard skip
    if buy_score <= -15 and support_score < 0:
        return False, (
            f"🛑 DYING TOKEN — Pure distribution + no support. Skipping."
        ), total_score
    
    if reasons:
        return True, " | ".join(reasons), total_score
    
    return True, "", 0
