"""
Volume Structure Gate — spicyofc method.
Analyzes whether volume is decreasing (exhaustion → good entry) 
or increasing (sellers active → skip) as price approaches the dip zone.
"""

import logging
import subprocess
import json
from typing import Tuple

from strategy_engine.config import VOLUME_STRUCTURE

log = logging.getLogger(__name__)


def fetch_volume_data(token_address: str) -> dict:
    """
    Fetch volume breakdown from GeckoTerminal API.
    Falls back to neutral pass if unavailable.
    """
    try:
        # Get pool data for this token
        url = f"https://api.geckoterminal.com/api/v2/networks/solana/tokens/{token_address}/pools"
        result = subprocess.run(
            ["curl", "-s", "--max-time", "8",
             "-H", "Accept: application/json",
             url],
            capture_output=True, text=True, timeout=10
        )
        data = json.loads(result.stdout)
        
        # Find the main SOL pool (highest volume)
        pools = data.get("data", [])
        best_pool = None
        best_vol = 0
        
        for pool in pools:
            attrs = pool.get("attributes", {})
            vol_h24 = attrs.get("volume_usd", {})
            if isinstance(vol_h24, dict):
                vol = float(vol_h24.get("h24", "0") or "0")
            else:
                vol = float(vol_h24 or 0)
            if vol > best_vol:
                best_vol = vol
                best_pool = attrs
        
        if not best_pool:
            return None
        
        # Extract per-timeframe transactions
        txns = best_pool.get("transactions", {})
        return {
            "m5": _parse_txn_period(txns.get("m5", {})),
            "m15": _parse_txn_period(txns.get("m15", {})),
            "m30": _parse_txn_period(txns.get("m30", {})),
            "h1": _parse_txn_period(txns.get("h1", {})),
            "h24": _parse_txn_period(txns.get("h24", {})),
            "volume_h24": best_vol,
        }
    except Exception as e:
        log.debug(f"Volume data fetch failed for {token_address}: {e}")
        return None


def _parse_txn_period(period: dict) -> dict:
    """Parse a single timeframe's transaction data."""
    return {
        "buys": int(period.get("buys", 0) or 0),
        "sells": int(period.get("sells", 0) or 0),
        "buyers": int(period.get("buyers", 0) or 0),
        "sellers": int(period.get("sellers", 0) or 0),
    }


def analyze_volume_structure(token_address: str, token_info: dict) -> Tuple[str, int, str]:
    """
    Analyze volume structure for a token approaching dip zone.
    
    Returns:
        (structure_type, score_delta, description)
        
    structure_type: 'decreasing', 'flat', 'increasing', 'capitulation', 'unknown'
    """
    vol_data = fetch_volume_data(token_address)
    
    if vol_data is None or not vol_data.get("m5"):
        return ("unknown", 0, "⚠️ Volume data unavailable")
    
    m5 = vol_data["m5"]
    m15 = vol_data["m15"]
    
    m5_buys = m5.get("buys", 0)
    m5_sells = m5.get("sells", 0)
    m15_buys = m15.get("buys", 0)
    m15_sells = m15.get("sells", 0)
    
    # Compute sell ratios
    m5_sell_ratio = m5_sells / max(m5_buys + m5_sells, 1)
    m15_sell_ratio = m15_sells / max(m15_buys + m15_sells, 1)
    
    # Capitulation detection: huge sell spike in m5, tapering in m15
    if m5_sells > m5_buys * 3 and m15_sells < m15_buys * 2:
        vtype = "capitulation"
    # Decreasing: m5 sell ratio < m15 sell ratio (sellers exhausting)
    elif m5_sell_ratio < m15_sell_ratio - 0.05:
        vtype = "decreasing"
    # Increasing: m5 sell ratio > m15 sell ratio (sellers getting stronger)
    elif m5_sell_ratio > m15_sell_ratio + 0.05:
        vtype = "increasing"
    else:
        vtype = "flat"
    
    from strategy_engine.config import (
        VOLUME_STRUCTURE,
        VOLUME_WEIGHTED_WHALE_THRESHOLD, VOLUME_WEIGHTED_WHALE_PENALTY,
        VOLUME_WEIGHTED_HEAVY_THRESHOLD, VOLUME_WEIGHTED_HEAVY_PENALTY,
        MIN_TOTAL_SWAPS, MIN_BUY_RATIO, MIN_VOLUME_SOL,
        DD_SWAP_COUNT_PENALTY, DD_BUY_RATIO_PENALTY, DD_VOLUME_PENALTY,
    )
    
    rule = VOLUME_STRUCTURE.get(vtype, {"score": 0, "action": "caution", "label": "⚠️ Unknown"})
    score = rule["score"]
    desc = f"{rule['label']} (m5: {m5_buys}B/{m5_sells}S, m15: {m15_buys}B/{m15_sells}S)"
    
    # ─── Data-Driven Activity Filters (from 535K Pump.fun swaps analysis) ──
    # Sum all transactions across available time windows
    m30 = vol_data["m30"]
    h1 = vol_data["h1"]
    h24 = vol_data["h24"]
    total_swaps = (
        m5_buys + m5_sells +
        m15_buys + m15_sells +
        m30["buys"] + m30["sells"] +
        h1["buys"] + h1["sells"] +
        h24["buys"] + h24["sells"]
    )
    
    total_txns = m5_buys + m5_sells + m15_buys + m15_sells
    buy_ratio = (m5_buys + m15_buys) / max(total_txns, 1)
    volume_sol = vol_data.get("volume_h24", 0) / 68.0
    
    data_warnings = []
    
    if total_swaps < MIN_TOTAL_SWAPS:
        score += DD_SWAP_COUNT_PENALTY
        data_warnings.append(f"Low activity: {total_swaps} swaps (min {MIN_TOTAL_SWAPS})")
    
    if buy_ratio < MIN_BUY_RATIO:
        score += DD_BUY_RATIO_PENALTY
        data_warnings.append(f"Seller-dominated: {buy_ratio:.0%} buys (min {MIN_BUY_RATIO:.0%})")
    
    if volume_sol < MIN_VOLUME_SOL and volume_sol > 0:
        score += DD_VOLUME_PENALTY
        data_warnings.append(f"Thin volume: {volume_sol:.1f} SOL (min {MIN_VOLUME_SOL})")
    
    if data_warnings:
        desc += " | 📊 DATA: " + "; ".join(data_warnings)
    
    # ─── Volume-Weighted Sell Dominance Check ──────────────────
    # Even when buy COUNT > sell COUNT, whales can dominate by SELL VOLUME.
    # This catches the spucex pattern: more buyers but bigger sellers.
    price_data = token_info.get("price", {})
    # GMGN sometimes returns `price` as a float instead of a timeframe dict.
    # Treat scalar price as "no per-timeframe volume data" rather than crashing.
    if price_data and isinstance(price_data, dict):
        # Check 5m and 1h windows for sell volume dominance
        sell_vol_5m = float(price_data.get("sell_volume_5m", 0) or 0)
        buy_vol_5m = float(price_data.get("buy_volume_5m", 0) or 0)
        sell_vol_1h = float(price_data.get("sell_volume_1h", 0) or 0)
        buy_vol_1h = float(price_data.get("buy_volume_1h", 0) or 0)
        
        vol_ratio_5m = sell_vol_5m / max(buy_vol_5m, 1)
        vol_ratio_1h = sell_vol_1h / max(buy_vol_1h, 1)
        
        if vol_ratio_5m >= VOLUME_WEIGHTED_HEAVY_THRESHOLD or vol_ratio_1h >= VOLUME_WEIGHTED_HEAVY_THRESHOLD:
            score += VOLUME_WEIGHTED_HEAVY_PENALTY
            desc += f" | 🐋 HEAVY SELL DOMINANCE (5m {vol_ratio_5m:.1f}x, 1h {vol_ratio_1h:.1f}x)"
            vtype = "increasing"  # Force skip
        elif vol_ratio_5m >= VOLUME_WEIGHTED_WHALE_THRESHOLD and vol_ratio_1h >= VOLUME_WEIGHTED_WHALE_THRESHOLD:
            score += VOLUME_WEIGHTED_WHALE_PENALTY
            desc += f" | ⚠️ Whale distribution (5m {vol_ratio_5m:.1f}x, 1h {vol_ratio_1h:.1f}x)"
    
    return (vtype, score, desc)


def volume_gate(token_address: str, token_info: dict) -> Tuple[bool, str, int]:
    """
    Volume structure gate — decides whether to enter based on volume analysis.
    
    Returns:
        (passed, reason, score_delta)
    """
    vtype, score, description = analyze_volume_structure(token_address, token_info)
    
    if vtype == "increasing":
        return False, description, score
    
    if vtype == "unknown":
        # Don't gate on missing data — let other filters decide
        return True, description, 0
    
    return True, description, score
