"""
Performance Analyzer — weekly analysis of the trade journal.

Computes:
- Win rate, avg win, avg loss, profit factor, Sharpe-like ratio
- Pattern detection: best/worst dip zones, score ranges, conviction tiers
- Skip analysis: most common rejection reasons
- Parameter adjustment recommendations

Usage:
    # Standalone:
    python3 strategy_engine/analyzer.py
    
    # From cron wrapper:
    from strategy_engine.analyzer import run_weekly_analysis
    output = run_weekly_analysis(days=7)
"""

import json
import os
import sys
import math
import logging
from datetime import datetime, timezone, timedelta
from typing import List, Dict, Any, Tuple, Optional

# Allow imports from strategy_engine
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from strategy_engine.journal import (
    load_journal, get_executed_trades, get_exited_trades,
    get_skipped_trades, count_events_by_category,
)
from strategy_engine.config import (
    DRAWDOWN_MIN, DRAWDOWN_MAX, IDEAL_ZONE,
    SECURITY_SCORE_MIN, CONVICTION_TIERS,
    TAKE_PROFIT_PCT, STOP_LOSS_PCT,
)

log = logging.getLogger(__name__)


# ─── Statistics ───────────────────────────────────────

def compute_stats(exited_trades: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Compute performance statistics from exited trades.

    Returns dict with:
        total_trades, winners, losers, win_rate,
        avg_win_pct, avg_loss_pct, best_win, worst_loss,
        profit_factor, expectancy, sharpe_approx,
        avg_hold_hours, stopped_out_count
    """
    if not exited_trades:
        return {
            "total_trades": 0, "winners": 0, "losers": 0,
            "win_rate": 0, "avg_win_pct": 0, "avg_loss_pct": 0,
            "best_win": 0, "worst_loss": 0,
            "profit_factor": 0, "expectancy": 0, "sharpe_approx": 0,
            "avg_hold_hours": 0, "stopped_out_count": 0,
        }

    pnls = [t.get("pnl_pct", 0) for t in exited_trades]
    winners = [p for p in pnls if p > 0]
    losers = [p for p in pnls if p <= 0]
    stopped = sum(1 for t in exited_trades if t.get("stopped_out"))

    total = len(pnls)
    win_rate = (len(winners) / total * 100) if total > 0 else 0
    avg_win = (sum(winners) / len(winners)) if winners else 0
    avg_loss = (sum(losers) / len(losers)) if losers else 0
    best_win = max(winners) if winners else 0
    worst_loss = min(losers) if losers else 0

    # Profit factor: gross gains / gross losses
    gross_gains = sum(winners) if winners else 0
    gross_losses = abs(sum(losers)) if losers else 0
    profit_factor = (gross_gains / gross_losses) if gross_losses > 0 else (999 if gross_gains > 0 else 0)

    # Expectancy (avg P&L per trade)
    expectancy = sum(pnls) / total if total > 0 else 0

    # Sharpe-like ratio approximation (weekly context)
    # Using weekly trades: assume ~N trades per week, annualized
    if len(pnls) >= 2:
        mean_pnl = sum(pnls) / len(pnls)
        variance = sum((p - mean_pnl) ** 2 for p in pnls) / (len(pnls) - 1)
        std_pnl = math.sqrt(variance) if variance > 0 else 1
        sharpe_approx = (mean_pnl / std_pnl) * math.sqrt(min(len(pnls) * 4, 52))
    else:
        sharpe_approx = 0

    # Average hold time
    hold_times = [t.get("hold_hours", 0) for t in exited_trades if t.get("hold_hours")]
    avg_hold = (sum(hold_times) / len(hold_times)) if hold_times else 0

    return {
        "total_trades": total,
        "winners": len(winners),
        "losers": len(losers),
        "win_rate": round(win_rate, 1),
        "avg_win_pct": round(avg_win, 2),
        "avg_loss_pct": round(abs(avg_loss), 2),
        "best_win": round(best_win, 2),
        "worst_loss": round(worst_loss, 2),
        "profit_factor": round(profit_factor, 2),
        "expectancy": round(expectancy, 2),
        "sharpe_approx": round(sharpe_approx, 2),
        "avg_hold_hours": round(avg_hold, 1),
        "stopped_out_count": stopped,
    }


def detect_zone_patterns(exited_trades: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Analyze which dip zones perform best/worst.

    Returns {zone_name: {count, win_rate, avg_pnl, total_pnl}}
    """
    zones = {}
    for t in exited_trades:
        dd = t.get("drawdown_pct", 0)
        zone = classify_zone(dd)
        zone_label = zone["label"]

        if zone_label not in zones:
            zones[zone_label] = {"count": 0, "wins": 0, "pnls": [], "total_size_sol": 0}

        pnl = t.get("pnl_pct", 0)
        zones[zone_label]["count"] += 1
        zones[zone_label]["pnls"].append(pnl)
        zones[zone_label]["total_size_sol"] += t.get("size_sol", 0)
        if pnl > 0:
            zones[zone_label]["wins"] += 1

    result = {}
    for zone_name, data in zones.items():
        n = data["count"]
        result[zone_name] = {
            "count": n,
            "win_rate": round((data["wins"] / n * 100), 1) if n > 0 else 0,
            "avg_pnl": round(sum(data["pnls"]) / n, 2) if n > 0 else 0,
            "total_pnl_sum": round(sum(data["pnls"]), 2),
            "total_size_sol": round(data["total_size_sol"], 3),
        }

    # Sort by avg_pnl descending
    return dict(sorted(result.items(), key=lambda x: x[1]["avg_pnl"], reverse=True))


def classify_zone(drawdown_pct: float) -> Dict[str, str]:
    """Classify a drawdown % into a zone label."""
    if IDEAL_ZONE[0] <= drawdown_pct <= IDEAL_ZONE[1]:
        return {"label": "Ideal (60-70%)", "rank": 1}
    elif 50 <= drawdown_pct < IDEAL_ZONE[0]:
        return {"label": "Upper (50-60%)", "rank": 2}
    elif IDEAL_ZONE[1] < drawdown_pct <= 80:
        return {"label": "Lower (70-80%)", "rank": 3}
    elif 30 <= drawdown_pct < 50:
        return {"label": "Shallow (30-50%)", "rank": 4}
    elif 80 < drawdown_pct <= DRAWDOWN_MAX:
        return {"label": "Deep (80-85%)", "rank": 5}
    else:
        return {"label": "Edge", "rank": 6}


def detect_score_patterns(exited_trades: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Analyze which score ranges perform best.

    Returns {range_label: {count, win_rate, avg_pnl}}
    """
    ranges = {
        "0-49 (flyer)": {"min": 0, "max": 49},
        "50-69 (low)": {"min": 50, "max": 69},
        "70-89 (standard)": {"min": 70, "max": 89},
        "90-110 (conviction)": {"min": 90, "max": 110},
    }

    result = {}
    for label, rng in ranges.items():
        trades = [t for t in exited_trades
                  if rng["min"] <= t.get("composite_score", 0) <= rng["max"]]
        if not trades:
            result[label] = {"count": 0, "win_rate": 0, "avg_pnl": 0, "total_size_sol": 0}
            continue

        pnls = [t.get("pnl_pct", 0) for t in trades]
        wins = sum(1 for p in pnls if p > 0)
        n = len(trades)
        total_size = sum(t.get("size_sol", 0) for t in trades)

        result[label] = {
            "count": n,
            "win_rate": round((wins / n * 100), 1),
            "avg_pnl": round(sum(pnls) / n, 2),
            "total_size_sol": round(total_size, 3),
        }

    return result


def detect_tier_patterns(exited_trades: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Analyze which conviction tiers perform best.

    Returns {tier_name: {count, win_rate, avg_pnl, total_profit_sol}}
    """
    tiers = {}
    for t in exited_trades:
        tier = t.get("tier", "unknown")
        if tier not in tiers:
            tiers[tier] = {"count": 0, "wins": 0, "pnls": [], "total_size_sol": 0}

        pnl = t.get("pnl_pct", 0)
        size = t.get("size_sol", 0)
        tiers[tier]["count"] += 1
        tiers[tier]["pnls"].append(pnl)
        tiers[tier]["total_size_sol"] += size
        if pnl > 0:
            tiers[tier]["wins"] += 1

    result = {}
    for tier_name, data in tiers.items():
        n = data["count"]
        avg_pnl = sum(data["pnls"]) / n if n > 0 else 0
        # Estimated SOL profit: size_sol * (pnl_pct/100)
        total_profit_sol = sum(
            t.get("size_sol", 0) * (t.get("pnl_pct", 0) / 100)
            for t in exited_trades if t.get("tier") == tier_name
        )
        result[tier_name] = {
            "count": n,
            "win_rate": round((data["wins"] / n * 100), 1) if n > 0 else 0,
            "avg_pnl": round(avg_pnl, 2),
            "total_size_sol": round(data["total_size_sol"], 3),
            "total_profit_sol": round(total_profit_sol, 4),
        }

    return result


def analyze_grid_performance(exited_trades: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Analyze how often each grid level is hit.
    """
    grid_stats = {"TP1 (+30%)": 0, "TP2 (+75%)": 0, "TP3 (+150%)": 0}
    total = len(exited_trades)

    for t in exited_trades:
        levels = t.get("grid_levels_hit", [])
        if 1 in levels:
            grid_stats["TP1 (+30%)"] += 1
        if 2 in levels:
            grid_stats["TP2 (+75%)"] += 1
        if 3 in levels:
            grid_stats["TP3 (+150%)"] += 1

    result = {}
    for label, count in grid_stats.items():
        result[label] = {
            "hit_count": count,
            "hit_rate": round((count / total * 100), 1) if total > 0 else 0,
        }
    return result


# ─── Parameter Recommendations ────────────────────────

def generate_recommendations(
    stats: Dict[str, Any],
    zone_patterns: Dict[str, Any],
    score_patterns: Dict[str, Any],
    tier_patterns: Dict[str, Any],
    skip_counts: Dict[str, int],
) -> List[Dict[str, str]]:
    """
    Generate actionable parameter adjustment recommendations.

    Each recommendation: {"parameter": "...", "current": "...", "suggested": "...",
                          "reason": "...", "priority": "high|medium|low"}
    """
    recs = []

    # ── DRAWDOWN_MIN adjustment ──────────────────────
    upper_zone = zone_patterns.get("Upper (50-60%)", {})
    ideal_zone = zone_patterns.get("Ideal (60-70%)", {})

    if upper_zone.get("count", 0) >= 3 and ideal_zone.get("count", 0) >= 3:
        if upper_zone.get("avg_pnl", 0) < 0 and ideal_zone.get("avg_pnl", 0) > 0:
            recs.append({
                "parameter": "DRAWDOWN_MIN",
                "current": str(DRAWDOWN_MIN),
                "suggested": "60",
                "reason": (
                    f"Upper zone (50-60%) avg P&L: {upper_zone['avg_pnl']:.1f}% — "
                    f"underperforms Ideal zone (60-70%) at {ideal_zone['avg_pnl']:.1f}%. "
                    f"Tightening entry to 60%+ drawdowns may improve win rate."
                ),
                "priority": "high",
            })
        elif upper_zone.get("avg_pnl", 0) > 0:
            recs.append({
                "parameter": "DRAWDOWN_MIN",
                "current": str(DRAWDOWN_MIN),
                "suggested": "50 (keep)",
                "reason": (
                    f"Upper zone performing well ({upper_zone['avg_pnl']:.1f}% avg). "
                    f"No change needed."
                ),
                "priority": "low",
            })

    # ── SECURITY_SCORE_MIN adjustment ─────────────────
    low_sec_zone = score_patterns.get("50-69 (low)", {})
    higher_zones = {
        k: v for k, v in score_patterns.items()
        if k not in ["50-69 (low)", "0-49 (flyer)"]
    }

    if low_sec_zone.get("count", 0) >= 3:
        low_avg = low_sec_zone.get("avg_pnl", 0)
        higher_avg = 0
        higher_count = 0
        for z in higher_zones.values():
            if z.get("count", 0) > 0:
                higher_avg += z["avg_pnl"] * z["count"]
                higher_count += z["count"]
        higher_avg = (higher_avg / higher_count) if higher_count > 0 else 0

        if low_avg < 0 and higher_avg > 0:
            recs.append({
                "parameter": "SECURITY_SCORE_MIN",
                "current": str(SECURITY_SCORE_MIN),
                "suggested": "70",
                "reason": (
                    f"Sub-70 score trades average {low_avg:.1f}% vs {higher_avg:.1f}% "
                    f"for 70+. Raising security floor may cut losing trades."
                ),
                "priority": "high",
            })

    # ── Conviction sizing shift ────────────────────────
    conv_data = tier_patterns.get("conviction", {})
    standard_data = tier_patterns.get("standard", {})
    flyer_data = tier_patterns.get("flyer", {})

    if conv_data.get("count", 0) >= 2 and flyer_data.get("count", 0) >= 2:
        conv_avg = conv_data.get("avg_pnl", 0)
        flyer_avg = flyer_data.get("avg_pnl", 0)

        if conv_avg > 0 and conv_avg > flyer_avg:
            # Conviction trades are clear winners
            recs.append({
                "parameter": "CONVICTION_TIERS (sizing)",
                "current": "flyer=0.25, standard=0.5, conviction=1.0",
                "suggested": "shift more capital to conviction tier (e.g., 1.25-1.5 SOL)",
                "reason": (
                    f"Conviction trades avg {conv_avg:.1f}% vs flyer {flyer_avg:.1f}%. "
                    f"Conviction total profit: {conv_data.get('total_profit_sol', 0):.4f} SOL. "
                    f"Increasing conviction size could amplify returns."
                ),
                "priority": "high",
            })

    if flyer_data.get("count", 0) >= 3 and flyer_data.get("avg_pnl", 0) < -5:
        recs.append({
            "parameter": "CONVICTION_TIERS (flyer min score)",
            "current": "min_score=0 for flyer tier",
            "suggested": "raise flyer min_score to 50",
            "reason": (
                f"Flyer trades losing avg {flyer_data['avg_pnl']:.1f}%. "
                f"Disabling sub-50 score entries may prevent low-quality trades."
            ),
            "priority": "medium",
        })

    # ── Position sizing based on win rate ──────────────
    if stats.get("total_trades", 0) >= 5:
        if stats.get("win_rate", 0) > 60 and stats.get("profit_factor", 0) > 2:
            recs.append({
                "parameter": "MAX_POSITIONS & POSITION_SOL",
                "current": "3 max, 0.5 default",
                "suggested": "Consider increasing to 4-5 positions or 0.75 SOL default",
                "reason": (
                    f"Strong performance: {stats['win_rate']}% win rate, "
                    f"profit factor {stats['profit_factor']}. "
                    f"Strategy is working — scaling up may be justified."
                ),
                "priority": "medium",
            })
        elif stats.get("win_rate", 0) < 30:
            recs.append({
                "parameter": "MAX_POSITIONS",
                "current": "3",
                "suggested": "Reduce to 1-2 until win rate improves",
                "reason": (
                    f"Low win rate ({stats['win_rate']}%). "
                    f"Reducing concurrent positions limits exposure while debugging."
                ),
                "priority": "high",
            })

    # ── Grid level adjustment ──────────────────────────
    grid_perf = analyze_grid_performance(
        get_exited_trades()
    )
    tp1 = grid_perf.get("TP1 (+30%)", {}).get("hit_rate", 0)
    tp2 = grid_perf.get("TP2 (+75%)", {}).get("hit_rate", 0)

    if tp1 > 50 and tp2 < 20 and stats.get("total_trades", 0) >= 5:
        recs.append({
            "parameter": "GRID_LEVELS (rebalance)",
            "current": "50% @ +30%, 25% @ +75%, 15% @ +150%, 10% moonbag",
            "suggested": "60% @ +30%, 20% @ +75%, 10% @ +150%, 10% moonbag",
            "reason": (
                f"TP1 hits {tp1}% of the time, TP2 only {tp2}%. "
                f"Shifting more size to TP1 banks more profit early."
            ),
            "priority": "medium",
        })

    # ── Stop loss comment ──────────────────────────────
    stopped = stats.get("stopped_out_count", 0)
    total = stats.get("total_trades", 0)
    if stopped > 0 and total > 0:
        stop_rate = (stopped / total) * 100
        if stop_rate > 40:
            recs.append({
                "parameter": "STOP_LOSS_PCT (review)",
                "current": f"{STOP_LOSS_PCT}%",
                "suggested": "Review stop placement or entry timing",
                "reason": (
                    f"{stopped}/{total} trades ({stop_rate:.0f}%) hit stop loss. "
                    f"Entries may be too early or SL too tight."
                ),
                "priority": "medium",
            })

    # ── Skip gate effectiveness ────────────────────────
    if skip_counts.get("volume_gate", 0) > 3:
        recs.append({
            "parameter": "VOLUME_STRUCTURE gate",
            "current": "volume_gate activated",
            "suggested": "Gate is working — blocked {n} bad entries".format(
                n=skip_counts["volume_gate"]
            ),
            "reason": f"Volume gate prevented {skip_counts['volume_gate']} trades with unfavorable structure.",
            "priority": "low",
        })

    return recs


# ─── Main Weekly Report ───────────────────────────────

def run_weekly_analysis(days: int = 7) -> str:
    """
    Run full weekly performance analysis.

    Args:
        days: number of days to look back (default 7 for weekly)

    Returns:
        Formatted markdown report string ready for Discord/Telegram delivery.
    """
    end_date = datetime.now(timezone.utc)
    start_date = end_date - timedelta(days=days)

    # Load data
    all_entries = load_journal(start_date, end_date)
    exited = [e for e in all_entries if e.get("event") == "exited"]
    executed = [e for e in all_entries if e.get("event") == "executed"]
    skipped = [e for e in all_entries if e.get("event") == "skipped"]

    # Compute stats
    stats = compute_stats(exited)
    zone_patterns = detect_zone_patterns(exited)
    score_patterns = detect_score_patterns(exited)
    tier_patterns = detect_tier_patterns(exited)
    grid_perf = analyze_grid_performance(exited)
    skip_counts = count_events_by_category(skipped)
    recs = generate_recommendations(
        stats, zone_patterns, score_patterns, tier_patterns, skip_counts
    )

    # ── Build report ──────────────────────────────────
    lines = []
    period_label = f"{start_date.strftime('%b %d')} – {end_date.strftime('%b %d')}"

    lines.append(f"📊 **Trading Performance Report** — {period_label}")
    lines.append("")

    # ▸ Summary stats
    lines.append("## 📈 Performance Summary")
    lines.append("")
    if stats["total_trades"] == 0:
        lines.append("No closed trades this period. Showing pipeline activity only.")
        lines.append("")
    else:
        lines.append(f"• **Trades closed:** {stats['total_trades']}")
        lines.append(f"• **Win rate:** {stats['win_rate']}% ({stats['winners']}W / {stats['losers']}L)")
        lines.append(f"• **Avg win:** +{stats['avg_win_pct']}% | **Avg loss:** -{stats['avg_loss_pct']}%")
        lines.append(f"• **Best:** +{stats['best_win']}% | **Worst:** -{stats['worst_loss']}%")
        lines.append(f"• **Profit factor:** {stats['profit_factor']}x")
        lines.append(f"• **Expectancy:** {stats['expectancy']:+.2f}% per trade")
        lines.append(f"• **Sharpe (approx):** {stats['sharpe_approx']}")
        lines.append(f"• **Avg hold time:** {stats['avg_hold_hours']:.1f}h")
        lines.append(f"• **Stopped out:** {stats['stopped_out_count']}/{stats['total_trades']}")
        lines.append("")

    # ▸ Pipeline activity
    lines.append("## 🔄 Pipeline Activity")
    lines.append("")
    lines.append(f"• **Executed entries:** {len(executed)}")
    lines.append(f"• **Skipped tokens:** {len(skipped)}")
    if skip_counts:
        lines.append(f"• **Skip breakdown:**")
        for cat, count in sorted(skip_counts.items(), key=lambda x: x[1], reverse=True):
            lines.append(f"  · {cat}: {count}")
    lines.append("")

    # ▸ Zone analysis
    if zone_patterns:
        lines.append("## 🎯 Performance by Dip Zone")
        lines.append("")
        for zone, data in zone_patterns.items():
            if data["count"] == 0:
                continue
            indicator = "🟢" if data["avg_pnl"] > 0 else "🔴"
            lines.append(
                f"• {indicator} **{zone}:** {data['count']} trades | "
                f"{data['win_rate']}% WR | avg {data['avg_pnl']:+.1f}% | "
                f"{data['total_size_sol']:.2f} SOL deployed"
            )
        lines.append("")

    # ▸ Score analysis
    if score_patterns:
        lines.append("## 📊 Performance by Score Range")
        lines.append("")
        for rng, data in score_patterns.items():
            if data["count"] == 0:
                continue
            indicator = "🟢" if data["avg_pnl"] > 0 else "🔴"
            lines.append(
                f"• {indicator} **{rng}:** {data['count']} trades | "
                f"{data['win_rate']}% WR | avg {data['avg_pnl']:+.1f}%"
            )
        lines.append("")

    # ▸ Tier analysis
    if tier_patterns:
        lines.append("## 💰 Performance by Conviction Tier")
        lines.append("")
        for tier, data in tier_patterns.items():
            if data["count"] == 0:
                continue
            indicator = "🟢" if data["avg_pnl"] > 0 else "🔴"
            lines.append(
                f"• {indicator} **{tier}:** {data['count']} trades | "
                f"{data['win_rate']}% WR | avg {data['avg_pnl']:+.1f}% | "
                f"profit: {data['total_profit_sol']:+.4f} SOL"
            )
        lines.append("")

    # ▸ Grid performance
    if stats["total_trades"] > 0:
        lines.append("## 🎚️ Grid Level Hit Rates")
        lines.append("")
        for level, data in grid_perf.items():
            lines.append(f"• **{level}:** {data['hit_count']} hits ({data['hit_rate']}%)")
        lines.append("")

    # ▸ Recommendations
    if recs:
        lines.append("## 💡 Parameter Recommendations")
        lines.append("")
        high_recs = [r for r in recs if r["priority"] == "high"]
        med_recs = [r for r in recs if r["priority"] == "medium"]
        low_recs = [r for r in recs if r["priority"] == "low"]

        if high_recs:
            lines.append("### 🔴 High Priority")
            for r in high_recs:
                lines.append(f"• **{r['parameter']}**")
                lines.append(f"  Current: `{r['current']}`")
                lines.append(f"  → Suggested: `{r['suggested']}`")
                lines.append(f"  Reason: {r['reason']}")
                lines.append("")

        if med_recs:
            lines.append("### 🟡 Medium Priority")
            for r in med_recs:
                lines.append(f"• **{r['parameter']}**")
                lines.append(f"  Current: `{r['current']}`")
                lines.append(f"  → Suggested: `{r['suggested']}`")
                lines.append(f"  Reason: {r['reason']}")
                lines.append("")

        if low_recs:
            lines.append("### 🟢 Info")
            for r in low_recs:
                lines.append(f"• **{r['parameter']}:** {r['reason']}")
                lines.append("")

    # ▸ Footer
    lines.append("---")
    lines.append(f"_Report generated {end_date.strftime('%Y-%m-%d %H:%M UTC')}_")
    lines.append(
        f"_Journal: {len(all_entries)} total entries "
        f"({len(executed)} executed, {len(exited)} closed, {len(skipped)} skipped)_"
    )

    return "\n".join(lines)


def main():
    """CLI entry point for standalone use."""
    import argparse
    parser = argparse.ArgumentParser(
        description="Trading Performance Analyzer — weekly report"
    )
    parser.add_argument(
        "--days", type=int, default=7,
        help="Days to analyze (default: 7 for weekly)"
    )
    args = parser.parse_args()

    report = run_weekly_analysis(days=args.days)
    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
