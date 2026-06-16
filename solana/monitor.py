"""
Position Monitor Watchdog — polls active positions, checks P&L,
detects time-stop, breakeven lock opportunity, and ghost positions.

Cron: every 5 min, no_agent=true, $0 tokens.
Output: silent when healthy, alert lines when action needed.
"""

import json
import os
import sys
import time
import subprocess
from datetime import datetime, timezone, timedelta
from typing import Optional, Tuple

from strategy_engine.journal import log_exit

# ─── Config ──────────────────────────────────────────
POSITIONS_FILE = os.path.expanduser(
    "~/.hermes/profiles/subc/cron/output/strategy_positions.json"
)
OLD_POSITIONS_FILE = os.path.expanduser(
    "~/.hermes/profiles/subc/cron/output/gmgn_positions.json"
)

TIME_STOP_HOURS = 4          # Alert if flat/down after this many hours
BREAKEVEN_LOCK_PCT = 10      # Suggest breakeven lock after +10%
GHOST_CHECK_HOURS = 1        # Alert if position untouched for this long

# ─── Price Fetching ──────────────────────────────────

def fetch_current_mc(token_address: str) -> Optional[float]:
    """Fetch current market cap from GeckoTerminal."""
    try:
        url = f"https://api.geckoterminal.com/api/v2/networks/solana/tokens/{token_address}/pools"
        result = subprocess.run(
            ["curl", "-s", "--max-time", "8",
             "-H", "Accept: application/json", url],
            capture_output=True, text=True, timeout=10
        )
        data = json.loads(result.stdout)
        
        pools = data.get("data", [])
        for pool in pools:
            attrs = pool.get("attributes", {})
            fdv = attrs.get("fdv_usd")
            if fdv:
                return float(fdv)
            mc = attrs.get("market_cap_usd")
            if mc:
                return float(mc)
    except Exception:
        pass
    
    # Fallback: try gmgn-cli token info
    try:
        result = subprocess.run(
            ["gmgn-cli", "token", "info", "--chain", "sol", 
             "--address", token_address, "--raw"],
            capture_output=True, text=True, timeout=15
        )
        data = json.loads(result.stdout)
        mc = data.get("data", {}).get("market_cap")
        if mc:
            return float(mc)
    except Exception:
        pass
    
    return None


# ─── Position Loading ────────────────────────────────

def load_positions() -> dict:
    """Load positions from both strategy and old gmgn files."""
    all_positions = {}
    
    for fpath in [POSITIONS_FILE, OLD_POSITIONS_FILE]:
        if not os.path.exists(fpath):
            continue
        try:
            with open(fpath) as f:
                pos = json.load(f) if os.path.getsize(fpath) > 0 else {}
            for addr, p in pos.items():
                if not p.get("sold"):
                    all_positions[addr] = p
        except Exception:
            pass
    
    return all_positions


# ─── Analysis ────────────────────────────────────────

def analyze_position(addr: str, pos: dict) -> list[str]:
    """
    Analyze a single position. Returns list of alert messages.
    Empty list = all good, nothing to report.
    """
    alerts = []
    name = pos.get("name", addr[:8])
    entry_mc = pos.get("entry_mc", 0)
    size_sol = pos.get("size_sol", 0.5)
    entry_time_str = pos.get("entry_time", "")
    
    # Calculate time held
    try:
        entry_time = datetime.fromisoformat(entry_time_str)
        now = datetime.now(timezone.utc)
        if entry_time.tzinfo is None:
            entry_time = entry_time.replace(tzinfo=timezone.utc)
        hours_held = (now - entry_time).total_seconds() / 3600
    except Exception:
        hours_held = 0
    
    # Fetch current MC
    current_mc = fetch_current_mc(addr)
    if current_mc is None:
        # Can't reach price — position might be dead or API issue
        if hours_held > GHOST_CHECK_HOURS:
            alerts.append(
                f"👻 **{name}** — GHOST POSITION\n"
                f"   No price data for {hours_held:.1f}h. "
                f"Token may be dead or delisted. Verify manually.\n"
                f"   Entry: ${entry_mc:,.0f} MC | Size: {size_sol} SOL"
            )
        return alerts
    
    # Calculate P&L
    pnl_pct = round(((current_mc - entry_mc) / entry_mc) * 100, 1)
    pnl_icon = "🟢" if pnl_pct > 0 else "🔴" if pnl_pct < 0 else "⚪"
    
    # Update position stats
    pos["current_mc"] = current_mc
    pos["pnl_pct"] = pnl_pct
    pos["last_checked"] = now.isoformat()
    
    # Track highest MC for trailing
    highest_mc = pos.get("highest_mc", entry_mc)
    if current_mc > highest_mc:
        pos["highest_mc"] = current_mc
        highest_mc = current_mc
    
    drawdown_from_peak = round(((highest_mc - current_mc) / highest_mc) * 100, 1) if highest_mc > 0 else 0
    
    # ── Time-stop check ──────────────────────────────
    if hours_held >= TIME_STOP_HOURS and pnl_pct <= 5:
        alerts.append(
            f"⏰ **{name}** — TIME-STOP TRIGGERED\n"
            f"   Held {hours_held:.1f}h | P&L: {pnl_pct:+.1f}%\n"
            f"   Entry: ${entry_mc:,.0f} MC → Now: ${current_mc:,.0f} MC\n"
            f"   🛑 Dead money — cut it. `gmgn-cli swap` to exit."
        )
    
    # ── Breakeven lock opportunity ───────────────────
    if pnl_pct >= BREAKEVEN_LOCK_PCT and not pos.get("breakeven_locked"):
        alerts.append(
            f"🔒 **{name}** — BREAKEVEN LOCK OPPORTUNITY\n"
            f"   Up {pnl_pct:+.1f}% | Move SL to entry\n"
            f"   Entry: ${entry_mc:,.0f} MC → Now: ${current_mc:,.0f} MC\n"
            f"   Consider canceling old SL, setting new SL at entry."
        )
    
    # ── Drawdown from peak alert ─────────────────────
    if drawdown_from_peak >= 15 and pnl_pct > 0:
        alerts.append(
            f"📉 **{name}** — {drawdown_from_peak:.0f}% OFF PEAK\n"
            f"   Was at ${highest_mc:,.0f} MC, now ${current_mc:,.0f}\n"
            f"   Still +{pnl_pct:.1f}% overall but giving back gains"
        )
    
    # ── Heavy loss alert ─────────────────────────────
    if pnl_pct <= -15:
        alerts.append(
            f"🔴 **{name}** — HEAVY LOSS {pnl_pct:+.1f}%\n"
            f"   Entry: ${entry_mc:,.0f} MC → Now: ${current_mc:,.0f} MC\n"
            f"   SL should've triggered at -20%. Check if condition order is alive."
        )
    
    return alerts


# ─── Main ────────────────────────────────────────────

def main():
    positions = load_positions()
    
    if not positions:
        return 0  # Silent — no positions to monitor
    
    all_alerts = []
    updated_positions = {}
    
    for addr, pos in positions.items():
        alerts = analyze_position(addr, pos)
        all_alerts.extend(alerts)
        updated_positions[addr] = pos
    
    # ── Exit journaling: detect closed positions ──────
    exited_addrs = []
    for addr, pos in updated_positions.items():
        if pos.get("sold") and pos.get("pnl_pct") is not None:
            try:
                entry_time = datetime.fromisoformat(pos.get("entry_time", ""))
                now = datetime.now(timezone.utc)
                if entry_time.tzinfo is None:
                    entry_time = entry_time.replace(tzinfo=timezone.utc)
                hold_hours = (now - entry_time).total_seconds() / 3600
            except Exception:
                hold_hours = 0

            log_exit(
                token_address=addr,
                token_name=pos.get("name", addr[:8]),
                entry_mc=pos.get("entry_mc", 0),
                exit_mc=pos.get("current_mc", 0),
                pnl_pct=pos.get("pnl_pct", 0),
                hold_hours=hold_hours,
                stopped_out=pos.get("stopped_out", pos.get("pnl_pct", 0) <= -15),
                composite_score=pos.get("composite_score", 0),
                size_sol=pos.get("size_sol", 0),
            )
            exited_addrs.append(addr)
    
    # Clean exited positions from tracking
    for addr in exited_addrs:
        del updated_positions[addr]
    
    # Save updated position data
    try:
        os.makedirs(os.path.dirname(POSITIONS_FILE), exist_ok=True)
        with open(POSITIONS_FILE, "w") as f:
            json.dump(updated_positions, f, indent=2)
    except Exception:
        pass
    
    # Output alerts (empty = silent, cron delivers nothing)
    if all_alerts:
        print("🔍 **Position Watchdog**")
        print("")
        for alert in all_alerts:
            print(alert)
            print("")
        print(f"_{len(positions)} positions monitored_")
    
    return 0


if __name__ == "__main__":
    sys.exit(main())
