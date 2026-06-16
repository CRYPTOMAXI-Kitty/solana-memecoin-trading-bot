"""
Market Volume Regime Filter — scores entries based on aggregate memecoin volume.
Uses GMGN trending token volume as a proxy for market health.
Low aggregate volume = fewer participants = lower bounce probability.

Fallback: DeFiLlama /overview/solana if GMGN data is unavailable.
"""

import json
import logging
from typing import Tuple

from strategy_engine.config import (
    MARKET_VOL_HOT, MARKET_VOL_NORMAL, MARKET_VOL_COLD,
    MARKET_VOL_HOT_BONUS, MARKET_VOL_COLD_PENALTY, MARKET_VOL_COLD_MIN_RAISE,
)

log = logging.getLogger(__name__)


def compute_market_volume(tokens: list[dict]) -> float:
    """
    Compute aggregate 24h volume from GMGN trending tokens.
    Uses top 20 tokens by volume to avoid micro-cap noise.
    Returns total USD volume or 0.
    """
    volumes = []
    for t in tokens:
        vol = float(t.get("volume", 0) or 0)
        if vol > 0:
            volumes.append(vol)
    
    # Sort descending, take top 20
    volumes.sort(reverse=True)
    top_volumes = volumes[:20]
    
    total_vol = sum(top_volumes)
    return total_vol


def check_market_volume(tokens: list[dict]) -> Tuple[str, int, int]:
    """
    Check current memecoin market volume regime from trending token data.
    
    Returns:
        (regime_label, score_modifier, min_score_raise)
    """
    volume = compute_market_volume(tokens)
    
    if volume <= 0:
        # Try DeFiLlama fallback
        volume = _fetch_defillama()
    
    if volume <= 0:
        return "⚪ UNKNOWN", 0, 0
    
    vol_millions = volume / 1_000_000
    
    # Scale thresholds down — GMGN trending aggregate volume is smaller than total DEX
    # Hot: >$50M aggregate, Normal: >$25M, Cold: <$10M
    if volume >= 50_000_000:
        return (
            f"🟢 HOT (${vol_millions:.0f}M aggregate trending volume)",
            MARKET_VOL_HOT_BONUS,
            0,
        )
    elif volume >= 25_000_000:
        return (
            f"🟡 NORMAL (${vol_millions:.0f}M aggregate trending volume)",
            0,
            0,
        )
    elif volume >= 10_000_000:
        return (
            f"🔴 COLD (${vol_millions:.0f}M aggregate trending volume) — caution",
            MARKET_VOL_COLD_PENALTY,
            0,
        )
    else:
        return (
            f"🔴 COLD (${vol_millions:.0f}M aggregate trending volume) — high caution",
            MARKET_VOL_COLD_PENALTY,
            MARKET_VOL_COLD_MIN_RAISE,
        )


def _fetch_defillama() -> float:
    """Fallback: fetch 24h Solana DEX volume from DeFiLlama."""
    import subprocess
    try:
        result = subprocess.run(
            ["curl", "-s", "--max-time", "8",
             "-H", "Accept: application/json",
             "https://api.llama.fi/overview/solana"],
            capture_output=True, text=True, timeout=10
        )
        data = json.loads(result.stdout)
        return float(data.get("totalVolume", 0))
    except Exception:
        return 0


def market_volume_gate(tokens: list[dict]) -> Tuple[bool, str, int, int]:
    """
    Market volume gate for the pipeline.
    Always passes (no hard block) but modifies score.
    
    Returns:
        (passed, reason, score_delta, min_score_raise)
    """
    label, score, min_raise = check_market_volume(tokens)
    
    return True, label, score, min_raise
