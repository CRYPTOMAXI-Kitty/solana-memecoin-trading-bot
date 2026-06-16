"""
Agent Audit Logger — DMAIC Measure Phase.
Logs every agent action, decision, and market condition for statistical analysis.

Output: ~/.hermes/profiles/subc/cron/output/audit_log.jsonl
Format: One JSON object per line, append-only, queryable with jq or Python.
"""

import json
import os
import logging
from datetime import datetime, timezone
from typing import Optional

log = logging.getLogger(__name__)

AUDIT_LOG = os.path.expanduser(
    "~/.hermes/profiles/subc/cron/output/audit_log.jsonl"
)


def _write_entry(entry: dict):
    """Append a line to the audit log. Creates file if needed."""
    entry["_timestamp"] = datetime.now(timezone.utc).isoformat()
    os.makedirs(os.path.dirname(AUDIT_LOG), exist_ok=True)
    try:
        with open(AUDIT_LOG, "a") as f:
            f.write(json.dumps(entry) + "\n")
    except Exception as e:
        log.warning(f"Failed to write audit entry: {e}")


# ─── Agent Run Logs ───────────────────────────────────

def log_agent_start(agent: str, run_id: str, context: dict = None):
    """Log when an agent starts a scan."""
    _write_entry({
        "type": "agent_start",
        "agent": agent,
        "run_id": run_id,
        "context": context or {},
    })


def log_agent_end(agent: str, run_id: str, summary: dict):
    """Log when an agent finishes a scan."""
    _write_entry({
        "type": "agent_end",
        "agent": agent,
        "run_id": run_id,
        "summary": summary,
    })


def log_agent_error(agent: str, run_id: str, error: str, details: dict = None):
    """Log agent errors."""
    _write_entry({
        "type": "agent_error",
        "agent": agent,
        "run_id": run_id,
        "error": error,
        "details": details or {},
    })


# ─── Market Conditions ─────────────────────────────────

def log_market_state(btc_price: float, sol_price: float, 
                     btc_change: float, sol_change: float,
                     state: str, reason: str):
    """Log market conditions (called by Sentinel)."""
    _write_entry({
        "type": "market_state",
        "btc_price": btc_price,
        "sol_price": sol_price,
        "btc_24h_change_pct": btc_change,
        "sol_24h_change_pct": sol_change,
        "market_state": state,
        "reason": reason,
    })


# ─── Scan Results ──────────────────────────────────────

def log_scan_result(run_id: str, tokens_scanned: int, candidates: int,
                    executed: int, skipped: int, market_state: str):
    """Log overall scan results."""
    _write_entry({
        "type": "scan_result",
        "run_id": run_id,
        "tokens_scanned": tokens_scanned,
        "candidates": candidates,
        "executed": executed,
        "skipped": skipped,
        "market_state": market_state,
    })


# ─── Candidate Pipeline ────────────────────────────────

def log_candidate(token_address: str, symbol: str, run_id: str,
                  stages: dict, final_verdict: str, score: float = 0):
    """
    Log a candidate token's journey through the filter pipeline.
    
    stages: dict of {stage_name: {"passed": bool, "reason": str, "score": int}}
    Example:
        {
            "chris_dip": {"passed": True, "reason": "68% dip, MC $53K", "score": 25},
            "security": {"passed": True, "reason": "Clean — no honeypot", "score": 110},
            "volume": {"passed": False, "reason": "Sellers accelerating 58% m5", "score": -10},
            "social": {"passed": True, "reason": "No X data available", "score": 0},
        }
    """
    _write_entry({
        "type": "candidate",
        "run_id": run_id,
        "token_address": token_address,
        "symbol": symbol,
        "stages": stages,
        "final_verdict": final_verdict,
        "composite_score": score,
    })


# ─── Position Events ───────────────────────────────────

def log_position_open(token_address: str, symbol: str, entry_mc: float,
                      size_sol: float, score: int, order_id: str, tier: str):
    """Log a position being opened."""
    _write_entry({
        "type": "position_open",
        "token_address": token_address,
        "symbol": symbol,
        "entry_mc": entry_mc,
        "size_sol": size_sol,
        "composite_score": score,
        "order_id": order_id,
        "tier": tier,
    })


def log_position_close(token_address: str, symbol: str, entry_mc: float,
                       exit_mc: float, pnl_pct: float, hold_hours: float,
                       exit_reason: str, grid_levels_hit: list = None):
    """Log a position being closed."""
    _write_entry({
        "type": "position_close",
        "token_address": token_address,
        "symbol": symbol,
        "entry_mc": entry_mc,
        "exit_mc": exit_mc,
        "pnl_pct": pnl_pct,
        "hold_hours": hold_hours,
        "exit_reason": exit_reason,
        "grid_levels_hit": grid_levels_hit or [],
    })


def log_position_update(token_address: str, symbol: str, current_mc: float,
                        pnl_pct: float, hold_hours: float):
    """Log periodic position check."""
    _write_entry({
        "type": "position_update",
        "token_address": token_address,
        "symbol": symbol,
        "current_mc": current_mc,
        "pnl_pct": pnl_pct,
        "hold_hours": hold_hours,
    })


# ─── Parameter Changes ─────────────────────────────────

def log_param_change(parameter: str, old_value, new_value, reason: str):
    """Log when a trading parameter is changed."""
    _write_entry({
        "type": "param_change",
        "parameter": parameter,
        "old_value": str(old_value),
        "new_value": str(new_value),
        "reason": reason,
    })


# ─── Query Helpers ─────────────────────────────────────

def query_audit_log(event_type: str = None, agent: str = None,
                    start_date: str = None, end_date: str = None,
                    limit: int = 1000) -> list[dict]:
    """
    Query the audit log with optional filters.
    Returns list of matching entries.
    """
    if not os.path.exists(AUDIT_LOG):
        return []
    
    results = []
    with open(AUDIT_LOG) as f:
        for line in f:
            if limit and len(results) >= limit:
                break
            try:
                entry = json.loads(line)
                
                # Filter by type
                if event_type and entry.get("type") != event_type:
                    continue
                
                # Filter by agent
                if agent and entry.get("agent") != agent:
                    continue
                
                # Filter by date range
                if start_date or end_date:
                    ts = entry.get("_timestamp", "")
                    if start_date and ts < start_date:
                        continue
                    if end_date and ts > end_date:
                        continue
                
                results.append(entry)
            except json.JSONDecodeError:
                continue
    
    return results


def get_dmaic_stats(days: int = 7) -> dict:
    """
    Compute DMAIC statistics from audit log.
    Returns structured stats for Green Belt analysis.
    """
    entries = query_audit_log(limit=10000)
    
    stats = {
        "period_days": days,
        "total_entries": len(entries),
        "agent_runs": {},
        "scans": [],
        "candidates": [],
        "positions_opened": [],
        "positions_closed": [],
        "errors": [],
        "market_states": [],
    }
    
    for e in entries:
        etype = e.get("type")
        if etype == "agent_start":
            agent = e.get("agent", "?")
            stats["agent_runs"][agent] = stats["agent_runs"].get(agent, 0) + 1
        elif etype == "scan_result":
            stats["scans"].append(e)
        elif etype == "candidate":
            stats["candidates"].append(e)
        elif etype == "position_open":
            stats["positions_opened"].append(e)
        elif etype == "position_close":
            stats["positions_closed"].append(e)
        elif etype == "agent_error":
            stats["errors"].append(e)
        elif etype == "market_state":
            stats["market_states"].append(e)
    
    return stats


if __name__ == "__main__":
    # Quick test
    import uuid
    rid = str(uuid.uuid4())[:8]
    log_agent_start("sentinel", rid, {"btc": 63000})
    log_market_state(63500, 66.85, 1.4, 2.5, "risk_on", "BTC +1.4%, SOL +2.5%")
    log_agent_end("sentinel", rid, {"state": "risk_on"})
    
    stats = get_dmaic_stats()
    print(f"Audit entries: {stats['total_entries']}")
    print(f"Agent runs: {stats['agent_runs']}")
    print(f"Market states: {len(stats['market_states'])}")
