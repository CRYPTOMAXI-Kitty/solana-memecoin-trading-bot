"""
Anti-Rug Filters — catches tokens that pass security checks but are still rugs.
Learned from WINDOWS7PC: perfect security score (95/110), rugged 88% in one candle.

These are SCORE MODIFIERS (penalties), not hard blocks.
Only extreme cases trigger hard skip.
"""

import subprocess
import json
from datetime import datetime, timezone
from typing import Tuple


# ─── Config ────────────────────────────────────────────────────────

AGE_TO_MC_MAX_HOURS = 6          # Tokens younger than this get age-to-MC scrutiny
AGE_TO_MC_THRESHOLD = 100_000    # MC above this + young age → suspicious velocity
AGE_TO_MC_PENALTY = -30          # Score penalty for suspicious pump velocity

LP_BURN_FULL_SCORE = 20          # Already in security — but we subtract if incomplete
LP_BURN_PARTIAL_PENALTY = -20    # If LP <100% burned (dev can still rug remaining %)
LP_BURN_LOW_PENALTY = -50        # If LP <80% burned → heavy penalty

COMMUNITY_MISSING_PENALTY = -25  # No Twitter, no Telegram, no website → bot token

PRE_ENTRY_DROP_PCT = 10          # Price dropped >10% in last 30 min
PRE_ENTRY_DROP_PENALTY = -20     # Distribution pattern penalty

# ─── Filter Functions ──────────────────────────────────────────────

def check_age_to_mc(token_info: dict, token_raw: dict) -> Tuple[str, int]:
    """
    Check if a token's MC is suspiciously high for its age.
    Young token + high MC = likely bot-pumped, not organic growth.
    
    Returns (reason_string, score_penalty).
    """
    age_hours = 0
    created_at = (
        token_info.get("open_timestamp")
        or token_info.get("migrated_timestamp")
        or token_info.get("created_at")
        or token_info.get("creation_timestamp")
        or token_raw.get("open_timestamp")
        or token_raw.get("migrated_timestamp")
        or token_raw.get("creation_timestamp")
        or token_raw.get("token_create_time")
    )
    
    if created_at:
        try:
            created_ts = float(str(created_at))
            if created_ts > 1000000000:  # Unix timestamp in seconds
                age_hours = (datetime.now(timezone.utc).timestamp() - created_ts) / 3600
        except (ValueError, TypeError):
            pass
    
    mc = token_info.get("market_cap", 0) or token_raw.get("market_cap", 0)
    
    if age_hours > 0 and age_hours < AGE_TO_MC_MAX_HOURS and mc > AGE_TO_MC_THRESHOLD:
        return (
            f"⏱️ Age-to-MC: {age_hours:.1f}h old with ${mc:,.0f} MC — suspicious pump velocity",
            AGE_TO_MC_PENALTY
        )
    
    return "", 0


def check_lp_burn(token_raw: dict) -> Tuple[str, int]:
    """
    Check if LP is fully burned/locked.
    WINDOWS7PC had 95% burned — dev still pulled remaining 5% and rugged.
    Only 100% burn + blackhole is truly safe.
    
    Returns (reason_string, score_penalty).
    """
    burn_status = token_raw.get("burn_status", "")
    lock_summary = token_raw.get("lock_summary", {})
    
    if isinstance(lock_summary, dict) and lock_summary.get("is_locked"):
        lock_details = lock_summary.get("lock_detail", [])
        if lock_details:
            for detail in lock_details:
                percent_str = detail.get("percent", "0")
                is_blackhole = detail.get("is_blackhole", False)
                try:
                    percent = float(percent_str)
                except (ValueError, TypeError):
                    percent = 0
                
                if percent >= 1.0 and is_blackhole:
                    return "", 0  # 100% burned to blackhole → safe
                elif percent >= 1.0:
                    return (
                        f"🔓 LP 100% locked but NOT blackhole — dev may still control",
                        LP_BURN_PARTIAL_PENALTY // 2
                    )
                elif percent >= 0.95:
                    return (
                        f"🔓 LP {percent*100:.0f}% burned — {100-percent*100:.0f}% still withdrawable by dev",
                        LP_BURN_PARTIAL_PENALTY
                    )
                elif percent >= 0.80:
                    return (
                        f"⚠️ LP only {percent*100:.0f}% burned — {100-percent*100:.0f}% dev-controlled",
                        LP_BURN_LOW_PENALTY
                    )
                else:
                    return (
                        f"🚩 LP only {percent*100:.0f}% burned — majority dev-controlled. HIGH RUG RISK.",
                        LP_BURN_LOW_PENALTY * 2
                    )
    
    # No lock summary or not locked
    if burn_status == "burn":
        return "", 0  # Marked as burned but no details — assume OK
    elif burn_status:
        return (f"🔓 LP status: {burn_status} — not fully burned", LP_BURN_PARTIAL_PENALTY)
    
    return "", 0


def check_community(token_raw: dict) -> Tuple[str, int]:
    """
    Check if token has any community presence.
    No Twitter + no Telegram + no website = pure bot token, zero organic support.
    
    Returns (reason_string, score_penalty).
    """
    twitter = token_raw.get("twitter_username", "") or token_raw.get("twitter", "")
    telegram = token_raw.get("telegram", "") or token_raw.get("telegram_link", "")
    website = token_raw.get("website", "") or token_raw.get("website_link", "")
    
    if not twitter and not telegram and not website:
        return ("👻 No community: no Twitter, Telegram, or website — pure bot token", COMMUNITY_MISSING_PENALTY)
    
    return "", 0


def check_pre_entry_drop(addr: str) -> Tuple[str, int]:
    """
    Check if price has been declining in the last 30 minutes.
    Entering during a distribution phase catches falling knives.
    
    Fetches 5m klines for last 30 min and calculates price trajectory.
    
    Returns (reason_string, score_penalty).
    """
    try:
        now = int(datetime.now(timezone.utc).timestamp())
        thirty_min_ago = now - 1800
        
        cmd = [
            "gmgn-cli", "market", "kline",
            "--chain", "sol",
            "--address", addr,
            "--resolution", "5m",
            "--from", str(thirty_min_ago),
            "--to", str(now),
            "--raw",
        ]
        
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        data = json.loads(result.stdout)
        candles = data if isinstance(data, list) else data.get("data", data.get("list", []))
        
        if not candles or len(candles) < 2:
            return "", 0
        
        # Get first and last candle closes
        first_close = float(candles[0].get("close", 0))
        last_close = float(candles[-1].get("close", 0))
        
        if first_close <= 0 or last_close <= 0:
            return "", 0
        
        pct_change = ((last_close - first_close) / first_close) * 100
        
        if pct_change <= -PRE_ENTRY_DROP_PCT:
            return (
                f"📉 Pre-entry drop: {pct_change:+.1f}% in 30 min — distribution pattern",
                PRE_ENTRY_DROP_PENALTY
            )
        
        return "", 0
        
    except Exception:
        return "", 0  # Kline fetch failed — don't block, just skip this check


# ─── Main Gate ─────────────────────────────────────────────────────

def anti_rug_gate(token_info: dict, token_raw: dict, token_address: str) -> Tuple[bool, str, int]:
    """
    Run all anti-rug filters on a token.
    
    Args:
        token_info: dict from chris_dip_filter (has market_cap, created_at, etc.)
        token_raw: raw GMGN trending token dict (has burn_status, twitter, etc.)
        token_address: base58 token address for kline lookup
    
    Returns:
        (passed, reason, score_penalty)
        - passed: False if hard-skip required (extreme rug risk)
        - reason: human-readable explanation
        - score_penalty: total score modifier (negative)
    """
    reasons = []
    total_penalty = 0
    
    # 1. Age-to-MC ratio
    age_reason, age_penalty = check_age_to_mc(token_info, token_raw)
    if age_reason:
        reasons.append(age_reason)
        total_penalty += age_penalty
    
    # 2. LP burn completeness
    lp_reason, lp_penalty = check_lp_burn(token_raw)
    if lp_reason:
        reasons.append(lp_reason)
        total_penalty += lp_penalty
    
    # 3. Community existence
    comm_reason, comm_penalty = check_community(token_raw)
    if comm_reason:
        reasons.append(comm_reason)
        total_penalty += comm_penalty
    
    # 4. Pre-entry price trajectory
    drop_reason, drop_penalty = check_pre_entry_drop(token_address)
    if drop_reason:
        reasons.append(drop_reason)
        total_penalty += drop_penalty
    
    # Hard skip only for extreme cases (LP mostly dev-controlled AND no community)
    hard_skip = (lp_penalty <= LP_BURN_LOW_PENALTY * 2)  # LP <80% burned
    
    if hard_skip:
        return False, " | ".join(reasons), total_penalty
    
    if reasons:
        return True, " | ".join(reasons), total_penalty
    
    return True, "", 0
