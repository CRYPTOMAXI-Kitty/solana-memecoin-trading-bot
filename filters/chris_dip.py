"""
Chris Dip Filter — the heart of the strategy.
Filters tokens in 50-85% retrace from ATH, scores them on Chris's criteria.
"""

import math
import logging
import subprocess
import json
from typing import Optional, Tuple
from datetime import datetime, timezone

from strategy_engine.config import (
    DRAWDOWN_MIN, DRAWDOWN_MAX, IDEAL_ZONE,
    MC_MIN, MC_MAX, LIQ_MIN, AGE_MAX_HOURS,
    SECURITY_WEIGHTS, SECURITY_SCORE_MIN,
)

log = logging.getLogger(__name__)


def _float_or_zero(value) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _mc_from_price_supply(payload: dict) -> float:
    """Compute MC from price × circulating/total supply when GMGN rank MC is stale."""
    price_obj = payload.get("price") if isinstance(payload.get("price"), dict) else {}
    price = _float_or_zero(price_obj.get("price") if price_obj else payload.get("price"))
    supply = _float_or_zero(
        payload.get("circulating_supply")
        or payload.get("total_supply")
        or payload.get("max_supply")
    )
    return price * supply if price > 0 and supply > 0 else 0.0


def fetch_token_info(address: str) -> dict:
    """Fetch token info for fresher price×supply MC and social/launchpad fields."""
    if not address or address == "?":
        return {}
    try:
        result = subprocess.run(
            ["gmgn-cli", "token", "info", "--chain", "sol", "--address", address, "--raw"],
            capture_output=True, text=True, timeout=15
        )
        if result.returncode != 0 or not result.stdout.strip():
            return {}
        data = json.loads(result.stdout)
        return data if isinstance(data, dict) else {}
    except Exception as e:
        log.debug("token info fetch failed for %s: %s", address, e)
        return {}


def fetch_security(address: str) -> dict:
    """Fetch dedicated GMGN security payload when trending omits tax/honeypot fields."""
    if not address or address == "?":
        return {}
    try:
        result = subprocess.run(
            ["gmgn-cli", "token", "security", "--chain", "sol", "--address", address],
            capture_output=True, text=True, timeout=15
        )
        if result.returncode != 0 or not result.stdout.strip():
            return {}
        data = json.loads(result.stdout)
        return data if isinstance(data, dict) else {}
    except Exception as e:
        log.debug("security fetch failed for %s: %s", address, e)
        return {}


def calculate_drawdown(market_cap: float, ath_market_cap: float) -> float:
    """Calculate % drawdown from ATH. Returns 0-100."""
    if ath_market_cap <= 0:
        return 0.0
    return round(((ath_market_cap - market_cap) / ath_market_cap) * 100, 1)


def calculate_age_hours(creation_timestamp: Optional[int]) -> float:
    """Calculate token age in hours from unix timestamp."""
    if not creation_timestamp:
        return 999.0  # Unknown age = assume old
    now = datetime.now(timezone.utc).timestamp()
    return (now - creation_timestamp) / 3600


def compute_security_score(token: dict) -> int:
    """Compute composite security score (0-110) from GMGN trending fields."""
    score = 0
    
    if token.get("renounced_mint"):
        score += SECURITY_WEIGHTS["renounced_mint"]
    if token.get("renounced_freeze_account"):
        score += SECURITY_WEIGHTS["renounced_freeze_account"]
    if token.get("burn_status") == "burn":
        score += SECURITY_WEIGHTS["burn_status_burn"]
    if not token.get("is_honeypot"):
        score += SECURITY_WEIGHTS["not_honeypot"]
    
    buy_tax = float(token.get("buy_tax") or 0)
    sell_tax = float(token.get("sell_tax") or 0)
    if buy_tax == 0:
        score += SECURITY_WEIGHTS["buy_tax_zero"]
    if sell_tax == 0:
        score += SECURITY_WEIGHTS["sell_tax_zero"]
    
    top10 = float(token.get("top_10_holder_rate", 1))
    if top10 < 0.20:
        score += SECURITY_WEIGHTS["top10_under_20pct"]
    
    rug = float(token.get("rug_ratio", 1))
    if rug == 0:
        score += SECURITY_WEIGHTS["rug_ratio_zero"]
    
    return score


def score_dip_zone(drawdown: float) -> int:
    """Score the drawdown zone. Chris's 60-70% ideal zone gets max points."""
    if IDEAL_ZONE[0] <= drawdown <= IDEAL_ZONE[1]:
        return 40
    elif 50 <= drawdown < IDEAL_ZONE[0]:
        return 25
    elif IDEAL_ZONE[1] < drawdown <= 80:
        return 25
    elif 30 <= drawdown < 50:
        return 15
    else:
        return 5


def score_smart_money(token: dict) -> float:
    """Score smart money presence. Capped at 30."""
    degens = float(token.get("smart_degen_count", 0) or 0)
    renowned = float(token.get("renowned_count", 0) or 0)
    total = (degens + renowned) * 2.5
    return min(total, 30)


def score_liquidity(market_cap: float, liquidity: float) -> float:
    """Score liquidity on log scale. Capped at 25."""
    if liquidity <= 0:
        return 0
    return min(math.log10(liquidity) * 5, 25)


def score_volume_ratio(volume_24h: float, market_cap: float) -> float:
    """Score volume/MC ratio. Capped at 20."""
    if market_cap <= 0:
        return 0
    ratio = (volume_24h / market_cap) * 2
    return min(ratio, 20)


def score_age(age_hours: float) -> float:
    """Score token age. Younger tokens get higher score. Capped at 15."""
    if age_hours <= 6:
        return 15
    elif age_hours <= 48:
        return 10
    elif age_hours <= 168:  # 7 days
        return 5
    else:
        return -5


def score_holders(holder_count: float) -> float:
    """Score holder count on log scale. Capped at 15."""
    if holder_count <= 0:
        return 0
    return min(math.log10(holder_count) * 3, 15)


def score_blue_chip(token: dict) -> int:
    """Score based on blue chip holder percentage (GMGN field).
    
    Blue chip = GMGN-classified quality holders.
    Higher % = more organic distribution, less likely bundled/rug.
    Capped at +15.
    
    Returns:
        0-15 bonus points
    """
    bc_pct = float(token.get("bluechip_owner_percentage", 0) or 0)
    # GMGN returns this as a decimal (0-1) or percentage (0-100)
    if bc_pct > 1:
        bc_pct = bc_pct / 100  # Normalize to 0-1
    
    if bc_pct >= 0.20:
        return 15  # Strong organic holder base
    elif bc_pct >= 0.10:
        return 10
    elif bc_pct >= 0.05:
        return 5
    elif bc_pct > 0:
        return 2
    return 0


def chris_dip_filter(token: dict) -> Tuple[bool, str, dict]:
    """
    Run a single token through the Chris dip filter.
    
    Returns:
        (passed, reason, score_breakdown) — score_breakdown is a dict with component scores.
    """
    addr = token.get("address", "?")
    symbol = token.get("symbol", token.get("name", "?"))
    name = token.get("name", symbol)
    
    # ── Stage 1: Basic viability ──────────────────────
    token_info = fetch_token_info(addr)
    if token_info:
        for key in (
            "circulating_supply", "total_supply", "max_supply", "launchpad",
            "launchpad_platform", "website", "website_link", "twitter",
            "twitter_username", "telegram", "telegram_link", "price", "holder_count",
            "ath_price", "history_highest_market_cap",  # ATH data for drawdown calc
        ):
            if token_info.get(key) not in (None, "", {}):
                token[key] = token_info[key]

    mc_rank = _float_or_zero(token.get("market_cap"))
    mc_info = _mc_from_price_supply(token)
    mc = max(mc_rank, mc_info)
    if mc_info > 0 and abs(mc_info - mc_rank) / max(mc_rank, 1) > 0.25:
        token["market_cap_rank_raw"] = mc_rank
        token["market_cap_source"] = "token_info_price_supply"
        token["market_cap"] = mc
    if mc <= 0:
        return False, f"{name}: No market cap data", {}
    
    if mc < MC_MIN:
        return False, f"{name}: MC ${mc:,.0f} < ${MC_MIN:,.0f} minimum", {}
    
    if mc > MC_MAX:
        return False, f"{name}: MC ${mc:,.0f} > ${MC_MAX:,.0f} max (too large)", {}
    
    liq = _float_or_zero(token.get("liquidity"))
    if liq < LIQ_MIN:
        return False, f"{name}: Liquidity ${liq:,.0f} < ${LIQ_MIN:,.0f}", {}
    
    age_hours = calculate_age_hours(
        token.get("open_timestamp") or token.get("migrated_timestamp") or token.get("creation_timestamp")
    )
    if age_hours > AGE_MAX_HOURS:
        return False, f"{name}: {age_hours:.0f}h old > {AGE_MAX_HOURS}h max", {}
    
    # ── Stage 2: Drawdown check ───────────────────────
    ath_mc = _float_or_zero(token.get("history_highest_market_cap"))
    ath_price = _float_or_zero(token.get("ath_price"))
    supply = _float_or_zero(token.get("circulating_supply") or token.get("total_supply") or token.get("max_supply"))
    ath_info_mc = ath_price * supply if ath_price > 0 and supply > 0 else 0.0
    if ath_info_mc > 0:
        ath_mc = max(ath_mc, ath_info_mc)
    if ath_mc <= 0:
        return False, f"{name}: No ATH data for drawdown calc", {}
    
    dd = calculate_drawdown(mc, ath_mc)
    if dd < DRAWDOWN_MIN:
        return False, f"{name}: Only {dd}% off ATH (need {DRAWDOWN_MIN}%+)", {}
    if dd > DRAWDOWN_MAX:
        return False, f"{name}: {dd}% drawdown > {DRAWDOWN_MAX}% max (likely dead)", {}
    
    # ── Stage 3: Security score ───────────────────────
    if token.get("buy_tax") is None and token.get("sell_tax") is None and token.get("is_honeypot") is None:
        sec_data = fetch_security(addr)
        for key in ("buy_tax", "sell_tax", "is_honeypot", "is_renounced",
                    "renounced_mint", "renounced_freeze_account",
                    "burn_status", "top_10_holder_rate", "rug_ratio",
                    "is_open_source", "is_blacklist", "lock_summary"):
            if key in sec_data and token.get(key) in (None, "", {}):
                token[key] = sec_data[key]

    sec_score = compute_security_score(token)
    if sec_score < SECURITY_SCORE_MIN:
        return False, f"{name}: Security score {sec_score} < {SECURITY_SCORE_MIN}", {}
    
    # ── Stage 4: Chris composite scoring ──────────────
    breakdown = {
        "dip_zone": score_dip_zone(dd),
        "smart_money": score_smart_money(token),
        "liquidity": score_liquidity(mc, liq),
        "volume_ratio": score_volume_ratio(float(token.get("volume", 0)), mc),
        "age": score_age(age_hours),
        "holders": score_holders(float(token.get("holder_count", 0))),
        "blue_chip": score_blue_chip(token),  # 0-15: organic holder quality
        # Security bonus: 0-15 pts (security score 50-110 → 0-15 bonus)
        "security": min(15, max(0, (sec_score - 50) / 4)),
    }
    
    # Add volume structure bonus (filled in later by volume gate)
    breakdown["volume_structure"] = 0
    # Add social score (filled in later by social verification)
    breakdown["social"] = 0
    
    total = sum(breakdown.values())
    breakdown["total"] = total
    
    zone_label = "🟢 ideal" if IDEAL_ZONE[0] <= dd <= IDEAL_ZONE[1] else "🟡 zone"
    
    return True, (
        f"{name} | {dd}% dip | MC ${mc:,.0f} | "
        f"Score {total} ({zone_label}) | "
        f"Age {age_hours:.1f}h | "
        f"Liq ${liq:,.0f} | "
        f"Smart: {int(breakdown['smart_money']/2.5)} wallets"
    ), {
        **breakdown,
        "address": addr,
        "symbol": symbol,
        "name": name,
        "market_cap": mc,
        "market_cap_rank_raw": token.get("market_cap_rank_raw", mc_rank),
        "market_cap_source": token.get("market_cap_source", "trending_rank"),
        "ath_market_cap": ath_mc,
        "drawdown": dd,
        "liquidity": liq,
        "age_hours": age_hours,
        "security_score": sec_score,
        "zone_label": zone_label,
        # Preserve raw GMGN price/volume payload so downstream momentum and
        # volume-weighted whale checks can actually run.
        "price": token.get("price", {}),
    }
