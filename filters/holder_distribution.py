"""
Holder Distribution Check — bundled supply / orchestrated distribution detection.

Detects rug-pull preparatory patterns by analyzing holder balance clusters.
Key insight from Reddit research: when many holders have identical small amounts
(especially in the 1K-2K range per holder), it suggests bundled supply =
orchestrated distribution = potential rug.

This is NOT a hard gate — it's a score penalty. Bundled supply doesn't
automatically mean rug, but it's a strong warning signal that raises the
bar for entry.
"""

import logging
import subprocess
import json
from typing import Tuple
from collections import Counter

log = logging.getLogger(__name__)

# ─── Thresholds ──────────────────────────────────────────
IDENTICAL_CLUSTER_MIN_SIZE = 5       # Min identical holders to flag a cluster
IDENTICAL_CLUSTER_PCT_THRESHOLD = 0.30  # If ≥30% of top holders have clustered amounts
BUNDLED_PENALTY = -20                # Score penalty for bundled supply
SUSPICIOUS_PENALTY = -10             # Milder penalty for minor clustering
SMALL_HOLDER_RANGE = (500, 5000)     # Token balance range that's suspicious (in USD? No — token units)

# ─── Detection ────────────────────────────────────────────

def fetch_holders(token_address: str, limit: int = 50) -> list[dict]:
    """Fetch top holders from GMGN CLI. Returns list of holder dicts."""
    try:
        cmd = [
            "gmgn-cli", "token", "holders",
            "--chain", "sol",
            "--address", token_address,
            "--limit", str(limit),
            "--raw",
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        data = json.loads(result.stdout)
        holders = data.get("data", data.get("holders", data.get("list", [])))
        if isinstance(holders, dict):
            holders = holders.get("holders", holders.get("list", []))
        return holders if isinstance(holders, list) else []
    except Exception as e:
        log.warning(f"Holder fetch failed for {token_address[:8]}: {e}")
        return []


def analyze_holder_distribution(holders: list[dict]) -> Tuple[bool, str, int]:
    """
    Analyze holder balances for bundled supply patterns.

    Detection logic:
    1. Group holders by rounded balance (nearest 100 tokens)
    2. Find clusters of identical balances
    3. If 30%+ of holders are in identical-balance clusters → suspicious
    4. Cross-check with holder's buy amounts (if all bought same qty → bundled)

    Returns:
        (passed, reason, score_penalty)
    """
    if not holders or len(holders) < 10:
        return True, "", 0  # Not enough data, pass through

    # ── Balance clustering ──────────────────────────
    balances = []
    for h in holders:
        balance = 0
        # Multiple possible balance fields
        if isinstance(h, dict):
            balance = float(h.get("balance", 0) or 0)
            if balance == 0:
                balance = float(h.get("amount", 0) or 0)
            if balance == 0:
                balance = float(h.get("token_amount", 0) or 0)
        if balance > 0:
            balances.append(balance)

    if len(balances) < 10:
        return True, "", 0

    # Round to nearest 100 for clustering — use log scale for small balances
    # Small balances (<100 tokens) round to nearest 10 instead to avoid
    # all balances collapsing to 0 and triggering false bundled-supply flag
    def cluster_round(b: float) -> int:
        if b < 100:
            return round(b / 10) * 10  # Nearest 10 for micro positions
        return round(b / 100) * 100   # Nearest 100 for normal positions
    
    rounded = [cluster_round(b) for b in balances]
    # Filter out 0-clusters (balances too small to meaningfully cluster)
    rounded = [r for r in rounded if r > 0]
    if len(rounded) < 10:
        return True, "", 0
    
    clusters = Counter(rounded)

    # Count how many holders are in clusters (balance appearing 5+ times)
    clustered_holders = sum(count for val, count in clusters.items() if count >= IDENTICAL_CLUSTER_MIN_SIZE)
    clustered_pct = clustered_holders / len(balances) if balances else 0

    # Count holders in the suspicious range (1K-2K token units)
    # Only count if the cluster values are in the small range
    small_cluster_holders = sum(
        count for val, count in clusters.items()
        if count >= IDENTICAL_CLUSTER_MIN_SIZE
        and SMALL_HOLDER_RANGE[0] <= val <= SMALL_HOLDER_RANGE[1]
    )

    # ── Also check buy amounts (bundlers buy same amount across wallets) ──
    # NOTE: Use raw integer comparison — rounding to decimals collapses
    # micro-priced token avg_cost values to 0.0, causing false positives.
    # Bundlers have EXACTLY identical buy costs per wallet.
    buy_amounts = []
    for h in holders:
        if isinstance(h, dict):
            cost = float(h.get("avg_cost", 0) or 0)
            if cost > 1e-12:  # Filter out near-zero
                # Keep full precision for exact-match clustering
                buy_amounts.append(cost)

    buy_clusters_pct = 0
    if len(buy_amounts) >= 10:
        # Use raw float equality with a tiny tolerance (1e-15)
        # Exact-match detection: bundlers have identical avg_cost
        buy_rounded = [(a * 1e12) // 1 for a in buy_amounts]  # Normalize to picoscale ints
        buy_counter = Counter(buy_rounded)
        clustered_buys = sum(c for c in buy_counter.values() if c >= IDENTICAL_CLUSTER_MIN_SIZE)
        buy_clusters_pct = clustered_buys / len(buy_amounts)

    # ── Decision ────────────────────────────────────
    if clustered_pct >= 0.50 or buy_clusters_pct >= 0.50:
        reason = (
            f"🚩 Bundled supply: {clustered_pct*100:.0f}% holders in identical-balance clusters "
            f"({clustered_holders}/{len(balances)} holders share {len([c for c in clusters.values() if c >= 5])} balance values)"
        )
        return True, reason, BUNDLED_PENALTY  # Pass with penalty (not hard block)

    if clustered_pct >= IDENTICAL_CLUSTER_PCT_THRESHOLD or buy_clusters_pct >= 0.30:
        reason = (
            f"⚠️ Suspect holder pattern: {clustered_pct*100:.0f}% in balance clusters "
            f"({clustered_holders}/{len(balances)} holders)"
        )
        return True, reason, SUSPICIOUS_PENALTY

    return True, "", 0  # Clean distribution


def holder_distribution_gate(info: dict, token: dict) -> Tuple[bool, str, int]:
    """
    Main gate function — called from the pipeline.

    Args:
        info: Token info dict from chris_dip_filter
        token: Raw trending token dict

    Returns:
        (passed, reason, score_penalty)
    """
    addr = info.get("address", "")
    if not addr:
        return True, "", 0

    try:
        holders = fetch_holders(addr, limit=50)
        passed, reason, penalty = analyze_holder_distribution(holders)
        return passed, reason, penalty
    except Exception as e:
        log.warning(f"Holder distribution check failed for {addr[:8]}: {e}")
        return True, "", 0  # Fail open — don't block on API errors
