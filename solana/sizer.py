"""
Conviction-Based Position Sizer.
Maps composite score → position size tier.
"""

from typing import Tuple

from strategy_engine.config import CONVICTION_TIERS


def size_position(total_score: int) -> Tuple[str, float, str]:
    """
    Determine position size based on composite conviction score.
    
    Returns:
        (tier_name, size_in_sol, description)
    """
    for tier_name, tier in CONVICTION_TIERS.items():
        if tier["min_score"] <= total_score <= tier["max_score"]:
            return (
                tier_name,
                tier["size_sol"],
                f"{tier['label']} {tier['size_sol']} SOL (score {total_score})"
            )
    
    # Fallback: score above max tier → use conviction tier size
    return ("conviction", CONVICTION_TIERS["conviction"]["size_sol"],
            f"💎 CONVICTION {CONVICTION_TIERS['conviction']['size_sol']} SOL (score {total_score})")


def should_execute(total_score: int, max_positions: int, current_positions: int, min_score_raise: int = 0) -> Tuple[bool, str]:
    """
    Final decision gate: should we execute this trade?
    """
    if current_positions >= max_positions:
        return False, f"Max positions ({max_positions}) reached"
    
    effective_min = 50 + min_score_raise
    
    if total_score < effective_min:
        return False, f"Score {total_score} < {effective_min} minimum (+{min_score_raise} CTO penalty) — SKIP"
    
    return True, "✅ Ready to execute"
