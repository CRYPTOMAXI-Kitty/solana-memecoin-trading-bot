"""
Strategy Engine — Main Pipeline.
Scan → Filter → Size → Execute.

Usage:
    python3 strategy_engine/main.py          # Full scan + execute
    python3 strategy_engine/main.py --dry-run # Scan only, no trades
"""

import subprocess
import json
import sys
import os
import logging
import argparse
from datetime import datetime, timezone
from typing import Optional, Tuple

# Add parent dirs to path so imports work from any cwd
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from strategy_engine.config_bsc import MAX_POSITIONS
from strategy_engine.filters.chris_dip import chris_dip_filter
from strategy_engine.filters.narrative import narrative_filter, og_coin_check
from strategy_engine.filters.bundle_detector import bundle_detection_gate
from strategy_engine.filters.volume import volume_gate
from strategy_engine.filters.social import check_social_quality
from strategy_engine.filters.momentum import momentum_cto_gate
from strategy_engine.filters.creator import creator_gate
from strategy_engine.filters.wallet_intel import wallet_intelligence_gate
from strategy_engine.filters.anti_rug import anti_rug_gate
from strategy_engine.filters.market_volume import market_volume_gate
from strategy_engine.filters.ta_enhance import ta_enhancement_gate
from strategy_engine.filters.holder_distribution import holder_distribution_gate
from strategy_engine.sizer import size_position, should_execute, gas_economics_check
from strategy_engine.executor import execute_swap, count_active_positions, POSITIONS_FILE
from strategy_engine.journal import log_skip, log_execution
from strategy_engine.audit import log_scan_result, log_candidate
from strategy_engine.shortcut_audit import audit_shortcuts

# Rug Hunter state — cross-scan wallet blacklist
RUG_HUNTER_STATE = "/tmp/agent_shared_bsc/rug_hunter_state.json"

def load_rug_blacklist() -> dict:
    """Load known rug wallets from Rug Hunter agent."""
    try:
        if os.path.exists(RUG_HUNTER_STATE):
            with open(RUG_HUNTER_STATE) as f:
                return json.load(f).get("known_rug_wallets", {})
    except Exception:
        pass
    return {}

def check_rug_blacklist(creator_address: str, rug_wallets: dict) -> Tuple[bool, str, int]:
    """
    Check if a creator wallet is on the Rug Hunter blacklist.
    
    Returns:
        (is_blacklisted, reason, score_penalty)
    """
    if not creator_address or creator_address not in rug_wallets:
        return False, "", 0
    
    profile = rug_wallets[creator_address]
    risk = profile.get("risk", "low")
    token_count = profile.get("token_count", 1)
    tokens = profile.get("tokens", [])
    signals = profile.get("signals", [])
    
    if risk == "high":
        return True, (
            f"🚩 RUG HUNTER BLACKLIST — Wallet {creator_address[:8]}... "
            f"flagged as {risk.upper()} risk. "
            f"{token_count} tokens tracked: {', '.join(tokens[:4])}. "
            f"Signals: {', '.join(signals[:3])}"
        ), -100  # Hard skip score
    elif risk == "medium":
        return False, (
            f"⚠️ Rug Hunter: wallet {creator_address[:8]}... is {token_count}-token serial deployer"
        ), -25  # Score penalty
    
    return False, "", 0

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("strategy_engine")


def fetch_trending(limit: int = 30) -> list[dict]:
    """
    Fetch trending tokens from gmgn-cli.
    Single call — all data needed for initial filter.
    """
    cmd = [
        "gmgn-cli", "market", "trending",
        "--chain", "bsc",
        "--interval", "1h",
        "--limit", str(limit),
        "--raw",
    ]
    
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        data = json.loads(result.stdout)
        tokens = data.get("data", {}).get("rank", [])
        log.info(f"Fetched {len(tokens)} trending tokens")
        return tokens
    except Exception as e:
        log.error(f"Failed to fetch trending: {e}")
        return []


def run_pipeline(dry_run: bool = False) -> str:
    """
    Run the full strategy pipeline.
    
    1. Fetch trending tokens
    2. Chris dip filter (drawdown + security + composite score)
    3. Volume structure gate
    4. Social verification
    5. Conviction sizing
    6. Execute (or skip if dry run)
    
    Returns formatted output for Discord/cron delivery.
    """
    output_lines = []
    output_lines.append("🎯 **Strategy Engine Scan**")
    output_lines.append("")
    
    # ── Fetch ──────────────────────────────────────────
    tokens = fetch_trending()
    if not tokens:
        return "❌ No trending data — GMGN may be down"
    
    # ── Market Volume Regime ────────────────────────────
    mv_passed, mv_label, mv_score, mv_min_raise = market_volume_gate(tokens)
    output_lines.append(f"📊 **Market Regime:** {mv_label}")
    output_lines.append("")
    
    # Write market state for other agents (Sentinel, Commander)
    market_state = "RISK_ON" if mv_score >= 0 else "RISK_OFF"
    try:
        os.makedirs("/tmp/agent_shared_bsc", exist_ok=True)
        with open("/tmp/agent_shared_bsc/market_state.json", "w") as f:
            json.dump({"market_state": market_state, "volume_label": mv_label, 
                       "updated": datetime.now(timezone.utc).isoformat()}, f)
    except Exception:
        pass
    
    # ── Filter pipeline ────────────────────────────────
    candidates = []
    skipped = []
    
    for token in tokens:
        passed, reason, info = chris_dip_filter(token)
        if not passed:
            skipped.append(reason)
            log_skip(token, "chris_dip", reason)
            continue
        
        # Chris dip passed — record the candidate
        candidates.append({
            "token": token,
            "info": info,
            "chris_reason": reason,
        })
    
    log.info(f"Chris dip: {len(candidates)} candidates from {len(tokens)} tokens")
    
    # ── Blacklist: skip recently traded tokens ──────────
    recently_traded = set()
    round_trip_counts = {}  # Track per-token entry counts
    
    # Source 1: position file (sold markers)
    if os.path.exists(POSITIONS_FILE):
        try:
            with open(POSITIONS_FILE) as f:
                old_positions = json.load(f)
            for addr, pos in old_positions.items():
                if isinstance(pos, dict):
                    if pos.get("sold"):
                        recently_traded.add(addr)
                    # Count entries even if not sold (for round-trip cap)
                    entries = pos.get("entries", pos.get("round_trips", 0))
                    if entries:
                        round_trip_counts[addr] = entries
        except Exception:
            pass
    
    # Source 2: trade_log.jsonl (catches Commander sells that aren't in position file)
    TRADE_LOG = "/tmp/agent_shared_bsc/trade_log.jsonl"
    if os.path.exists(TRADE_LOG):
        try:
            with open(TRADE_LOG) as f:
                for line in f:
                    try:
                        entry = json.loads(line.strip())
                        addr = entry.get("token_address", "")
                        if addr and entry.get("action") == "sell":
                            recently_traded.add(addr)
                            round_trip_counts[addr] = round_trip_counts.get(addr, 0) + 1
                    except (json.JSONDecodeError, KeyError):
                        pass
        except Exception:
            pass
    
    # Hard cap: max 2 entries per token per 24h (Chris dip rule)
    candidates = [c for c in candidates if c["info"]["address"] not in recently_traded]
    
    # Also block tokens with ≥2 entries already (round-trip cap)
    blocked_by_roundtrip = []
    filtered_candidates = []
    for c in candidates:
        addr = c["info"]["address"]
        count = round_trip_counts.get(addr, 0)
        if count >= 2:
            blocked_by_roundtrip.append(f"{c['info']['symbol']}: round-trip cap ({count} entries)")
        else:
            filtered_candidates.append(c)
    candidates = filtered_candidates
    
    if recently_traded:
        log.info(f"Blacklisted {len(recently_traded)} recently-sold tokens (position file + trade log)")
    if blocked_by_roundtrip:
        log.info(f"Round-trip blocked: {len(blocked_by_roundtrip)} tokens at entry cap")
        for b in blocked_by_roundtrip[:3]:
            log.info(f"  {b}")
    
    # ── Sort by composite score ────────────────────────
    candidates.sort(key=lambda c: c["info"]["total"], reverse=True)
    
    # ── Rug Hunter blacklist (cross-scan wallet tracking) ──
    rug_blacklist = load_rug_blacklist()
    
    # ── Volume + Social + Execute ──────────────────────
    active = count_active_positions()
    executed = 0
    run_id = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    
    for c in candidates[:10]:  # Max 10 deep-analysis candidates
        info = c["info"]
        token = c["token"]
        addr = info["address"]
        name = info["symbol"]
        total_score = info["total"]
        stages = {}  # Track all filter stages for audit
        
        # Stage: Chris dip (already passed)
        stages["chris_dip"] = {"passed": True, "reason": c["chris_reason"], 
                                "score": info.get("dip_zone", 0)}
        stages["security"] = {"passed": True, "reason": f"Score {info['security_score']}", 
                               "score": info.get("security_score", 0)}
        
        # Stage: Narrative strength (BSC-specific — primary alpha source)
        narr_passed, narr_reason, narr_score, narr_meta = narrative_filter(token, info)
        total_score += narr_score
        info["total"] = total_score
        info["narrative_score"] = narr_score
        info["narrative_reason"] = narr_reason
        stages["narrative"] = {"passed": narr_passed, "reason": narr_reason, "score": narr_score,
                                "meta": narr_meta}

        if not narr_passed:
            skipped.append(f"{name}: NARRATIVE GATE — {narr_reason}")
            log_skip(info, "narrative_gate", narr_reason)
            log_candidate(addr, name, run_id, stages, "SKIP:narrative", total_score)
            continue
        if narr_reason:
            output_lines.append(f"   {narr_reason}")

        # Stage: Bundle / launch detection (Four.meme/PancakeSwap early buyers)
        bundle_passed, bundle_reason, bundle_score, bundle_meta = bundle_detection_gate(token, info)
        total_score += bundle_score
        info["total"] = total_score
        info["bundle_score"] = bundle_score
        info["bundle_reason"] = bundle_reason
        stages["bundle_detection"] = {"passed": bundle_passed, "reason": bundle_reason,
                                       "score": bundle_score, "meta": bundle_meta}

        if not bundle_passed:
            skipped.append(f"{name}: BUNDLE DETECTION — {bundle_reason}")
            log_skip(info, "bundle_detection", bundle_reason)
            log_candidate(addr, name, run_id, stages, "SKIP:bundle", total_score)
            continue
        if bundle_reason and "unavailable" not in bundle_reason.lower():
            output_lines.append(f"   {bundle_reason}")

        # Stage: Rug Hunter blacklist (PRE-CHECK — no API calls)
        creator_addr = token.get("creator", "")
        blacklisted, blacklist_reason, blacklist_penalty = check_rug_blacklist(creator_addr, rug_blacklist)
        if blacklisted:
            skipped.append(f"{name}: RUG HUNTER BLACKLIST — {blacklist_reason}")
            log_skip(info, "rug_hunter_blacklist", blacklist_reason)
            log_candidate(addr, name, run_id, stages, "SKIP:rug_hunter", total_score)
            continue
        if blacklist_reason:
            total_score += blacklist_penalty
            info["total"] = total_score
            stages["rug_hunter"] = {"passed": True, "reason": blacklist_reason, 
                                     "score": blacklist_penalty}
            output_lines.append(f"   {blacklist_reason}")
        
        # Stage: Volume structure gate
        vol_passed, vol_reason, vol_score = volume_gate(addr, info)
        info["volume_structure"] = vol_score
        info["volume_reason"] = vol_reason
        total_score += vol_score
        stages["volume"] = {"passed": vol_passed, "reason": vol_reason, "score": vol_score}
        
        if not vol_passed:
            skipped.append(f"{name}: VOLUME GATE — {vol_reason}")
            log_skip(info, "volume_gate", vol_reason)
            log_candidate(addr, name, run_id, stages, "SKIP:volume", total_score)
            continue
        
        # Stage: Momentum + CTO filter (score penalty, min_score raise)
        # Compute token age
        age_hours = 0
        created_at = (
            info.get("open_timestamp")
            or info.get("migrated_timestamp")
            or info.get("creation_timestamp")
            or token.get("open_timestamp")
            or token.get("migrated_timestamp")
            or token.get("creation_timestamp")
        )
        if created_at:
            try:
                created_ts = float(str(created_at)) if str(created_at).isdigit() else 0
                if created_ts > 1000000000:  # Unix timestamp in seconds
                    age_hours = (datetime.now(timezone.utc).timestamp() - created_ts) / 3600
            except (ValueError, TypeError):
                pass
        
        mom_score, min_raise, mom_reason = momentum_cto_gate(info, token, age_hours)
        total_score += mom_score
        info["total"] = total_score
        stages["momentum_cto"] = {"passed": True, "reason": mom_reason or "Pass", "score": mom_score}
        
        if mom_reason:
            output_lines.append(f"   {mom_reason}")

        # Stage: Social verification (enhanced with Chinese/Binance analysis)
        soc_passed, soc_reason, soc_score = check_social_quality(name, addr, token)
        info["social"] = soc_score
        info["social_reason"] = soc_reason
        total_score += soc_score
        info["total"] = total_score
        stages["social"] = {"passed": soc_passed, "reason": soc_reason, "score": soc_score}
        
        if not soc_passed:
            skipped.append(f"{name}: SOCIAL GATE — {soc_reason}")
            log_skip(info, "social_gate", soc_reason)
            log_candidate(addr, name, run_id, stages, "SKIP:social", total_score)
            continue
        
        # Stage: Serial Creator check — detects rug factories
        creator_passed, creator_reason, creator_penalty, creator_risk = creator_gate(token)
        total_score += creator_penalty
        info["total"] = total_score
        stages["creator"] = {"passed": creator_passed, "reason": creator_reason or "Pass", 
                              "score": creator_penalty, "risk_level": creator_risk}
        
        if not creator_passed:
            skipped.append(f"{name}: CREATOR GATE — {creator_reason}")
            log_skip(info, "creator_gate", creator_reason)
            log_candidate(addr, name, run_id, stages, "SKIP:creator", total_score)
            continue
        
        if creator_reason:
            output_lines.append(f"   {creator_reason}")
        
        # Stage: Wallet Intelligence — smart money scoring layer (never hard-skips)
        wi_passed, wi_reason, wi_score = wallet_intelligence_gate(addr, "bsc")
        total_score += wi_score
        info["total"] = total_score
        info["wallet_intel"] = wi_score
        info["wallet_intel_reason"] = wi_reason
        stages["wallet_intel"] = {"passed": wi_passed, "reason": wi_reason, "score": wi_score}
        if wi_reason and "unavailable" not in wi_reason.lower():
            output_lines.append(f"   {wi_reason}")

        # Stage: Anti-Rug filters — catches tokens that pass security but are still rugs
        # (learned from WINDOWS7PC: 95/110 security score, rugged 88% in one candle)
        ar_passed, ar_reason, ar_penalty = anti_rug_gate(info, token, addr)
        total_score += ar_penalty
        info["total"] = total_score
        stages["anti_rug"] = {"passed": ar_passed, "reason": ar_reason or "Pass", "score": ar_penalty}
        
        if not ar_passed:
            skipped.append(f"{name}: ANTI-RUG GATE — {ar_reason}")
            log_skip(info, "anti_rug_gate", ar_reason)
            log_candidate(addr, name, run_id, stages, "SKIP:anti_rug", total_score)
            continue
        
        if ar_reason:
            output_lines.append(f"   {ar_reason}")

        # Stage: Holder Distribution — bundled supply / orchestrated distribution check
        hd_passed, hd_reason, hd_penalty = holder_distribution_gate(info, token)
        total_score += hd_penalty
        info["total"] = total_score
        stages["holder_distribution"] = {"passed": hd_passed, "reason": hd_reason or "Pass", "score": hd_penalty}

        if hd_reason:
            output_lines.append(f"   {hd_reason}")

        # Stage: TA Enhancement — dying token detection
        ta_passed, ta_reason, ta_score = ta_enhancement_gate(info, token)
        total_score += ta_score
        info["total"] = total_score
        stages["ta_enhance"] = {"passed": ta_passed, "reason": ta_reason or "Pass", "score": ta_score}
        
        if not ta_passed:
            skipped.append(f"{name}: DYING TOKEN — {ta_reason}")
            log_skip(info, "ta_enhance", ta_reason)
            log_candidate(addr, name, run_id, stages, "SKIP:ta_enhance", total_score)
            continue
        
        if ta_reason:
            output_lines.append(f"   {ta_reason}")

        # Stage: Market volume / Asian-hours regime (global BSC context)
        total_score += mv_score
        info["total"] = total_score
        stages["market_volume"] = {"passed": True, "reason": mv_label, "score": mv_score}

        # Stage: FORT Shortcut Audit — prevents Scout from taking shortcuts
        shortcut_ok, shortcut_reasons, shortcut_risk = audit_shortcuts(
            token, info, stages, total_score
        )
        stages["shortcut_audit"] = {"passed": shortcut_ok, "reason": "; ".join(shortcut_reasons[:2]) or "Pass",
                                     "score": -shortcut_risk}

        # Stage: OG coin revival check (after shortcut audit, before gas/sizing)
        og_passed, og_reason, og_score, og_meta = og_coin_check(token, info)
        total_score += og_score
        info["total"] = total_score
        stages["og_coin_check"] = {"passed": og_passed, "reason": og_reason or "Pass",
                                   "score": og_score, "meta": og_meta}
        if og_reason:
            output_lines.append(f"   {og_reason}")

        # Stage: Conviction sizing
        tier, size, size_desc = size_position(total_score)

        # Stage: Gas economics validator (BSC-specific)
        gas_passed, gas_reason, gas_score = gas_economics_check(size)
        total_score += gas_score
        info["total"] = total_score
        stages["gas_economics"] = {"passed": gas_passed, "reason": gas_reason, "score": gas_score}
        if not gas_passed:
            skipped.append(f"{name}: GAS ECONOMICS — {gas_reason}")
            log_skip(info, "gas_economics", gas_reason)
            log_candidate(addr, name, run_id, stages, "SKIP:gas", total_score)
            continue

        # Stage: Execution decision
        combined_min_raise = min_raise + mv_min_raise  # CTO + market volume
        exec_ok, exec_reason = should_execute(total_score, MAX_POSITIONS, active + executed, min_score_raise=combined_min_raise)
        
        if not shortcut_ok:
            exec_ok = False
            exec_reason = f"🛡️ SHORTCUT AUDIT FAILED (risk: {shortcut_risk}/100): {'; '.join(shortcut_reasons)}"
            log_skip(info, "shortcut_audit", exec_reason)
        elif shortcut_reasons:
            output_lines.append(f"   🛡️ Shortcut audit: risk {shortcut_risk}/100")
            for r in shortcut_reasons[:2]:
                output_lines.append(f"      {r}")
        
        # Format candidate output
        dd = info["drawdown"]
        mc = info["market_cap"]
        liq = info["liquidity"]
        
        output_lines.append(
            f"**{name}** | {info['zone_label']} | Score: {total_score}"
        )
        output_lines.append(
            f"   Dip: {dd}% from ATH | MC: ${mc:,.0f} | Liq: ${liq:,.0f}"
        )
        output_lines.append(f"   Security: {info['security_score']} | {vol_reason}")
        output_lines.append(f"   Social: {soc_reason}")
        output_lines.append(f"   Size: {size_desc}")
        
        if not exec_ok:
            output_lines.append(f"   ⏸️ {exec_reason}")
            log_skip(info, "score_filter" if "score" in exec_reason.lower() else "max_positions", exec_reason)
        elif dry_run:
            output_lines.append(f"   🧪 DRY RUN — would execute {size} BNB")
            log_skip(info, "dry_run", "Dry run mode — no execution")
        else:
            output_lines.append(f"   ⚡ Executing {size} BNB (LP gate: max 10% of ${liq:,.0f})...")
            success, msg, order_id = execute_swap(addr, name, size, mc, total_score, liquidity=liq)
            output_lines.append(f"   {msg}")
            if success:
                executed += 1
                log_execution(info, size, tier, order_id)
                stages["execution"] = {"passed": True, "reason": f"Order {order_id}", "score": 0}
                log_candidate(addr, name, run_id, stages, "EXECUTED", total_score)
            else:
                stages["execution"] = {"passed": False, "reason": msg[:100], "score": 0}
                log_candidate(addr, name, run_id, stages, "FAILED", total_score)
        
        output_lines.append("")
    
    # ── Summary ────────────────────────────────────────
    output_lines.append("---")
    output_lines.append(
        f"📊 **Scan Summary:** scanned {len(tokens)} | candidates {len(candidates)} | "
        f"executed {executed} | active {active + executed}/{MAX_POSITIONS} | skipped {len(skipped)}"
    )
    
    # Audit: log scan result
    market_state = "unknown"
    try:
        with open("/tmp/agent_shared_bsc/market_state.json") as f:
            ms = json.load(f)
            market_state = ms.get("market_state", "unknown")
    except Exception:
        pass
    log_scan_result(run_id, len(tokens), len(candidates), executed, len(skipped), market_state)
    
    if skipped:
        # Show first 5 skip reasons
        for s in skipped[:5]:
            output_lines.append(f"   · {s[:120]}")
    
    return "\n".join(output_lines)


def main():
    parser = argparse.ArgumentParser(description="Strategy Engine")
    parser.add_argument("--dry-run", action="store_true", help="Scan only, don't execute")
    parser.add_argument("--config", default="", help="Compatibility: config path is accepted; BSC engine uses config_bsc.py")
    args = parser.parse_args()
    
    output = run_pipeline(dry_run=args.dry_run)
    print(output)
    
    return 0


if __name__ == "__main__":
    sys.exit(main())
