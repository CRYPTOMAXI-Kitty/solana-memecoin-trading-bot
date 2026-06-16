"""
Trade Journal — logs every trade decision (executed AND skipped) in JSONL format.

Usage:
    from strategy_engine.journal import log_execution, log_skip, log_exit, load_journal
    
    # In main.py pipeline:
    log_execution(token_info, size_sol, tier, order_id)
    log_skip(token_info, category, reason)
    
    # In monitor.py or post-trade:
    log_exit(address, name, entry_mc, exit_mc, hold_hours, grid_levels_hit, stopped_out=False)
"""

import json
import os
import logging
from datetime import datetime, timezone
from typing import Optional, List, Dict, Any

log = logging.getLogger(__name__)

JOURNAL_FILE = os.path.expanduser(
    "~/.hermes/profiles/subc/cron/output/trade_journal.jsonl"
)


def _write_entry(entry: dict):
    """Append a journal entry as one JSON line."""
    os.makedirs(os.path.dirname(JOURNAL_FILE), exist_ok=True)
    try:
        with open(JOURNAL_FILE, "a") as f:
            f.write(json.dumps(entry) + "\n")
    except Exception as e:
        log.error(f"Failed to write journal entry: {e}")


def log_skip(
    token_info: dict,
    category: str,
    reason: str,
):
    """
    Log a skipped trade decision.

    Args:
        token_info: dict with address, symbol, name, market_cap, drawdown,
                    zone_label, total score, etc.
        category: skip category — one of:
            'mc_filter', 'liquidity_filter', 'age_filter', 'drawdown_filter',
            'security_filter', 'score_filter', 'volume_gate', 'social_gate',
            'max_positions', 'blacklist', 'halt'
        reason: human-readable reason string
    """
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "event": "skipped",
        "token_address": token_info.get("address", ""),
        "token_name": token_info.get("name", token_info.get("symbol", "?")),
        "entry_mc": token_info.get("market_cap", 0),
        "composite_score": token_info.get("total", 0),
        "drawdown_pct": token_info.get("drawdown", 0),
        "zone_label": token_info.get("zone_label", ""),
        "size_sol": 0,
        "tier": "",
        "order_id": None,
        "skip_category": category,
        "skip_reason": reason,
        "exit_mc": None,
        "pnl_pct": None,
        "hold_hours": None,
        "grid_levels_hit": [],
        "stopped_out": False,
    }
    _write_entry(entry)


def log_execution(
    token_info: dict,
    size_sol: float,
    tier: str,
    order_id: str,
):
    """
    Log an executed trade.

    Args:
        token_info: dict with all token fields
        size_sol: position size in SOL
        tier: conviction tier ('flyer', 'standard', 'conviction')
        order_id: GMGN order ID
    """
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "event": "executed",
        "token_address": token_info.get("address", ""),
        "token_name": token_info.get("name", token_info.get("symbol", "?")),
        "entry_mc": token_info.get("market_cap", 0),
        "composite_score": token_info.get("total", 0),
        "drawdown_pct": token_info.get("drawdown", 0),
        "zone_label": token_info.get("zone_label", ""),
        "size_sol": size_sol,
        "tier": tier,
        "order_id": order_id,
        "skip_category": None,
        "skip_reason": None,
        "exit_mc": None,
        "pnl_pct": None,
        "hold_hours": None,
        "grid_levels_hit": [],
        "stopped_out": False,
    }
    _write_entry(entry)


def log_exit(
    token_address: str,
    token_name: str,
    entry_mc: float,
    exit_mc: float,
    pnl_pct: float,
    hold_hours: float,
    grid_levels_hit: Optional[List[int]] = None,
    stopped_out: bool = False,
    composite_score: int = 0,
    drawdown_pct: float = 0,
    zone_label: str = "",
    size_sol: float = 0,
    tier: str = "",
):
    """
    Log a closed trade (exit).

    Called by the monitor when a position is detected as closed,
    or manually after verifying the exit.

    Args:
        token_address: token mint address
        token_name: token name/symbol
        entry_mc: market cap at entry
        exit_mc: market cap at exit (or 0 if unknown)
        pnl_pct: realized P&L percentage
        hold_hours: how long the position was held
        grid_levels_hit: which grid TP levels were triggered (e.g., [1, 2] for TP1+TP2)
        stopped_out: True if stopped out by SL (including trailing)
        composite_score: original composite score
        drawdown_pct: original drawdown %
        zone_label: original zone label
        size_sol: position size
        tier: conviction tier
    """
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "event": "exited",
        "token_address": token_address,
        "token_name": token_name,
        "entry_mc": entry_mc,
        "exit_mc": exit_mc,
        "pnl_pct": pnl_pct,
        "hold_hours": hold_hours,
        "grid_levels_hit": grid_levels_hit or [],
        "stopped_out": stopped_out,
        "composite_score": composite_score,
        "drawdown_pct": drawdown_pct,
        "zone_label": zone_label,
        "size_sol": size_sol,
        "tier": tier,
        "order_id": None,
        "skip_category": None,
        "skip_reason": None,
    }
    _write_entry(entry)


def load_journal(
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """
    Load all journal entries, optionally filtered by date range.

    Returns list of entry dicts.
    """
    entries = []
    if not os.path.exists(JOURNAL_FILE):
        return entries

    try:
        with open(JOURNAL_FILE) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue

                ts = entry.get("timestamp", "")
                if not ts:
                    continue

                try:
                    entry_time = datetime.fromisoformat(ts)
                except (ValueError, TypeError):
                    continue

                if start_date and entry_time < start_date:
                    continue
                if end_date and entry_time > end_date:
                    continue

                entries.append(entry)
    except Exception as e:
        log.error(f"Failed to load journal: {e}")

    return entries


def get_executed_trades(
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Get only executed trades from the journal."""
    all_entries = load_journal(start_date, end_date)
    return [e for e in all_entries if e.get("event") == "executed"]


def get_exited_trades(
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Get only exited (closed) trades from the journal."""
    all_entries = load_journal(start_date, end_date)
    return [e for e in all_entries if e.get("event") == "exited"]


def get_skipped_trades(
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Get only skipped trade decisions from the journal."""
    all_entries = load_journal(start_date, end_date)
    return [e for e in all_entries if e.get("event") == "skipped"]


def count_events_by_category(
    entries: List[Dict[str, Any]],
) -> Dict[str, int]:
    """Count skip events by category. Returns {category: count}."""
    counts = {}
    for e in entries:
        if e.get("event") == "skipped":
            cat = e.get("skip_category", "unknown")
            counts[cat] = counts.get(cat, 0) + 1
    return counts
