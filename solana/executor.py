"""
Executor — market swap + separate TP/SL orders.

DESIGN (v3 — market swap, NOT smart_trade):
  1. gmgn-cli swap → fills NOW at market
  2. gmgn-cli token info → fetch ACTUAL price
  3. gmgn-cli order strategy create → TP (profit_stop, sell 50% at +50%)
  4. gmgn-cli order strategy create → SL (profit_stop, sell 100% at -20%)
  5. gmgn-cli order strategy list → VERIFY both orders exist

Previous approaches that FAILED:
  ❌ swap --condition-orders → TRANSIENT (orders evaporate)
  ❌ swap → expect report.price_usd → FIELD DOESN'T EXIST (SPCX naked)
  ❌ smart_trade buy_low → LIMIT ORDER NEVER FILLS (TURTLE phantom)

This version: market buy fills immediately, price is fetched from token info
(not swap response), TP/SL orders created as separate limit orders with
verification.
"""

import subprocess
import json
import logging
import os
import sys
import time as _time
from datetime import datetime
from typing import Tuple, Optional

from strategy_engine.config import (
    CHAIN, WALLET, SOL_MINT,
    POSITION_SOL, PRIORITY_FEE, TIP_FEE,
)

# Door registry — write walls so Keymaker can unlock them
try:
    from strategy_engine.door_registry import report_door
except ImportError:
    _skill_dir = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, _skill_dir)
    from door_registry import report_door

log = logging.getLogger(__name__)

POSITIONS_FILE = "/tmp/agent_shared/strategy_positions.json"
HALT_FILE = "/tmp/agent_shared/HALT"
AGENT_DIR = "/tmp/agent_shared"


def check_halt() -> Tuple[bool, str]:
    if os.path.exists(HALT_FILE):
        try:
            with open(HALT_FILE) as f:
                reason = f.read().strip() or "No reason given"
        except Exception:
            reason = "HALT file unreadable"
        return True, reason
    return False, ""


def set_halt(reason: str):
    os.makedirs(AGENT_DIR, exist_ok=True)
    with open(HALT_FILE, "w") as f:
        f.write(f"{datetime.now().isoformat()}: {reason}")


def clear_halt():
    if os.path.exists(HALT_FILE):
        os.remove(HALT_FILE)


# ─── Trade Parameters ──────────────────────────────────────────────

# 70/30 Runner Model (2026-06-14)
# - TP1: sell 70% at +50% to lock profit
# - Runner: keep 30% for +100-200% moves
# - Solana protection: no hard price SL; thesis-exit-check.py monitors fundamentals
TP1_PARAMS = {
    "price_scale": 150,        # +50% (150 = 1.5x)
    "sell_ratio": 70,          # Sell 70% at TP1
}

RUNNER_PARAMS = {
    "runner_ratio": 30,        # Remaining percent after TP1
    "activation_pct": 75,      # Start runner trailing after +75%
    "trail_drawdown_pct": 30,  # Sell runner after -30% from peak
    "floor_pct": 0,            # After TP1, runner floor is breakeven
}


# ─── Execution ─────────────────────────────────────────────────────

def execute_swap(token_address: str, token_name: str, size_sol: float,
                 entry_mc: float, composite_score: int, liquidity: float = 0,
                 max_retries: int = 3) -> Tuple[bool, str, Optional[str]]:
    """
    Market swap + separate TP/SL orders.

    Returns:
        (success, message, swap_tx_hash)
    """
    # ── HALT sentinel check ─────────────────────────
    halted, halt_reason = check_halt()
    if halted:
        return False, f"🛑 **HALTED** — {halt_reason}", None

    # ── Duplicate position guard ────────────────────
    if os.path.exists(POSITIONS_FILE):
        try:
            with open(POSITIONS_FILE) as f:
                existing = json.load(f)
            for key, val in existing.items():
                if isinstance(val, dict) and val.get("address") == token_address:
                    if not val.get("sold"):
                        return False, (
                            f"⏭️ **{token_name}** — Already holding. "
                            f"Entry: {val.get('entry_sol')} SOL, "
                            f"Status: {val.get('status', 'unknown')}"
                        ), None
        except Exception:
            pass

    # ── LP depth gate ───────────────────────────────
    if liquidity > 0:
        max_position_from_lp = liquidity * 0.10
        if size_sol > max_position_from_lp and size_sol > 0.25:
            size_sol = max(0.25, max_position_from_lp)
            log.warning(f"LP gate: reduced {token_name} to {size_sol:.2f} SOL")

    amount_lamports = int(size_sol * 1_000_000_000)

    # ── Wallet balance gate ─────────────────────────
    try:
        bal_result = subprocess.run(
            ["gmgn-cli", "portfolio", "info", "--raw"],
            capture_output=True, text=True, timeout=10
        )
        bal_data = json.loads(bal_result.stdout)
        wallets = bal_data.get("wallets", [])
        sol_balance = 0.0
        for w in wallets:
            if w.get("chain") == CHAIN:
                for b in w.get("balances", []):
                    if b.get("symbol") == "SOL":
                        sol_balance = float(b.get("balance", 0))
                        break
                break
        # Reserve ~0.01 SOL for fees (priority + tip + gas)
        available = sol_balance - 0.015
        if available <= 0:
            return False, (
                f"❌ **{token_name}** — Wallet balance {sol_balance:.4f} SOL, "
                f"insufficient for any trade (need >0.015 SOL for fees)"
            ), None
        if size_sol > available:
            # Try to downsize to available
            if available < 0.05:
                return False, (
                    f"❌ **{token_name}** — Available {available:.4f} SOL < 0.05 minimum. Skipping."
                ), None
            original_size = size_sol
            size_sol = min(size_sol, available * 0.95)  # 5% buffer
            amount_lamports = int(size_sol * 1_000_000_000)
            log.warning(
                f"Balance gate: {token_name} downsized from {original_size:.2f} → "
                f"{size_sol:.2f} SOL (wallet: {sol_balance:.4f}, available: {available:.4f})"
            )
    except Exception as e:
        log.warning(f"Balance check for {token_name} failed: {e} — proceeding blindly")

    # ── Pool liquidity verification ──────────────────
    try:
        pool_result = subprocess.run(
            ["gmgn-cli", "token", "pool", "--chain", CHAIN,
             "--address", token_address, "--raw"],
            capture_output=True, text=True, timeout=10
        )
        pool_data = json.loads(pool_result.stdout)
        quote_reserve = float(pool_data.get("quote_reserve", 0))
        if quote_reserve < 0.01:
            return False, (
                f"❌ **{token_name}** — POOL DEAD: "
                f"{quote_reserve:.6f} SOL quote reserve."
            ), None
        log.info(f"{token_name} pool OK: {quote_reserve:.4f} SOL")
    except Exception as e:
        log.warning(f"Pool check for {token_name} failed: {e} — proceeding")

    # ═══════════════════════════════════════════════════════════════
    # STEP 1: Market swap — buy NOW, no condition orders
    # ═══════════════════════════════════════════════════════════════

    swap_cmd = [
        "gmgn-cli", "swap",
        "--chain", CHAIN,
        "--from", WALLET,
        "--input-token", SOL_MINT,
        "--output-token", token_address,
        "--amount", str(amount_lamports),
        "--slippage", "30",
        "--anti-mev",
        "--priority-fee", str(PRIORITY_FEE),
        "--tip-fee", str(TIP_FEE),
        "--raw",
    ]

    swap_hash = None
    swap_success = False
    last_error = ""

    for attempt in range(1, max_retries + 1):
        try:
            result = subprocess.run(swap_cmd, capture_output=True, text=True, timeout=30)
            raw = result.stdout + result.stderr

            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                data = {}
                for line in raw.split("\n"):
                    try:
                        data = json.loads(line)
                        break
                    except json.JSONDecodeError:
                        continue

            swap_hash = data.get("hash") or data.get("tx_hash") or data.get("txHash") or ""

            if swap_hash:
                swap_success = True
                log.info(f"Swap filled: {swap_hash[:20]}...")
                break

            # Check for actual error
            status = data.get("status", "")
            error = data.get("error", "") or data.get("message", "")
            if "insufficient" in str(raw).lower() or "insufficient" in str(error).lower():
                report_door(
                    domain="gmgn", door_type="insufficient_funds",
                    severity="halt", reported_by="executor.py",
                    context={"token": token_name, "raw": raw[:300]}
                )
                return False, f"❌ **{token_name}** — Insufficient funds", None

            last_error = raw[:300]
            is_transient = any(x in raw.lower() for x in [
                "http 400", "http 500", "http 502", "http 503",
                "timeout", "rate"
            ])
            if is_transient and attempt < max_retries:
                backoff = 2 ** (attempt - 1)
                log.warning(f"Swap attempt {attempt} failed, retry in {backoff}s")
                _time.sleep(backoff)
                continue

            break  # non-transient — skip retries

        except subprocess.TimeoutExpired:
            last_error = "timeout"
            if attempt < max_retries:
                _time.sleep(2 ** (attempt - 1))
                continue
        except Exception as e:
            last_error = str(e)
            if attempt < max_retries:
                _time.sleep(2 ** (attempt - 1))
                continue

    if not swap_success:
        return False, f"❌ **{token_name}** — Swap failed: {last_error[:200]}", None

    # ═══════════════════════════════════════════════════════════════
    # STEP 2: Fetch actual price (NOT from swap response)
    # ═══════════════════════════════════════════════════════════════

    current_price_sol = 0.0
    tokens_received = 0
    token_decimals = 6  # default

    try:
        price_result = subprocess.run(
            ["gmgn-cli", "token", "info", "--chain", CHAIN,
             "--address", token_address, "--raw"],
            capture_output=True, text=True, timeout=10
        )
        price_data = json.loads(price_result.stdout)
        price_raw = price_data.get("price", {})

        if isinstance(price_raw, dict):
            current_price_sol = float(price_raw.get("price", 0))
        elif isinstance(price_raw, (int, float)):
            current_price_sol = float(price_raw)

        token_decimals = int(price_data.get("decimals", 6))

    except Exception as e:
        log.warning(f"Post-swap price lookup for {token_name} failed: {e}")

    # Fetch actual token balance (NOT from token info, which may lack wallet_balance)
    if tokens_received == 0:
        try:
            bal_result = subprocess.run(
                ["gmgn-cli", "portfolio", "token-balance",
                 "--chain", CHAIN, "--wallet", WALLET,
                 "--token", token_address],
                capture_output=True, text=True, timeout=10
            )
            bal_data = json.loads(bal_result.stdout)
            balances = bal_data.get("balances", [])
            if balances:
                tokens_received = float(balances[0].get("balance", 0))
        except Exception as e:
            log.warning(f"Token balance lookup for {token_name} failed: {e}")

    if current_price_sol <= 0:
        # Fallback: estimate from entry_mc
        if entry_mc > 0:
            current_price_sol = entry_mc / 1_000_000_000
        else:
            report_door(
                domain="gmgn", door_type="missing_post_swap_price",
                severity="degraded", reported_by="executor.py",
                context={"token": token_name, "swap_hash": swap_hash}
            )
            return False, (
                f"⚠️ **{token_name}** — Swap filled ({swap_hash[:12]}...) "
                f"but cannot fetch price for TP/SL. Manual protection needed."
            ), swap_hash

    # ═══════════════════════════════════════════════════════════════
    # STEP 3: Create 70/30 runner protection orders
    # ═══════════════════════════════════════════════════════════════

    tp1_price = current_price_sol * (TP1_PARAMS["price_scale"] / 100.0)

    # Solana model:
    # 1) TP1 sells 70% at +50%
    # 2) No hard price SL orders — orders often fail/evaporate on Solana
    # 3) thesis-exit-check.py exits if ≥2 fundamental invalidation signals trigger
    tp1_order_id = _create_order(token_address, token_name,
                                 "take_profit", current_price_sol,
                                 tp1_price, TP1_PARAMS["sell_ratio"],
                                 tokens_received, token_decimals)

    if not tp1_order_id:
        report_door(
            domain="gmgn", door_type="tp_order_creation_failed",
            severity="halt", reported_by="executor.py",
            context={
                "token": token_name,
                "swap_hash": swap_hash,
                "tp1_order_id": tp1_order_id,
            }
        )
        set_halt(f"Swap filled for {token_name} but TP1 order creation FAILED. HALTING.")
        return False, (
            f"🛑 **{token_name}** — Swap filled but TP1 creation FAILED. "
            f"HALTED. Manual protection required."
        ), swap_hash

    thesis_baseline = _build_thesis_baseline(price_data if 'price_data' in locals() else {}, liquidity)

    # ═══════════════════════════════════════════════════════════════
    # STEP 4: Save position
    # ═══════════════════════════════════════════════════════════════
    # NOTE: GMGN standalone strategy orders are often untagged/unqueryable via
    # `order strategy list`; the reliable proof is returned order_id + balance
    # reconciliation. Order Warden tracks IDs and balance state after entry.

    save_position(
        token_address, token_name, current_price_sol,
        entry_mc, size_sol, composite_score,
        swap_hash or "", tp1_order_id, "", "",
        tp1_price, 0.0, tokens_received, thesis_baseline=thesis_baseline
    )

    tp1_note = f"TP1: {tp1_order_id[:8]}..." if tp1_order_id else "TP1: ❌ FAILED"

    return True, (
        f"✅ **{token_name}** — BOUGHT + TP1 SET + THESIS EXIT ARMED\n"
        f"   Size: {size_sol} SOL | Entry: ${entry_mc:,.0f} MC | "
        f"Score: {composite_score}\n"
        f"   Price: {current_price_sol:.10f} SOL | "
        f"Swap: `{swap_hash[:12]}...`\n"
        f"   {tp1_note} (+{TP1_PARAMS['price_scale']-100}%, sell {TP1_PARAMS['sell_ratio']}%)\n"
        f"   No hard price SL; thesis baseline liq=${thesis_baseline['entry_liq']:,.0f}, "
        f"holders={thesis_baseline['entry_holders']}, volume=${thesis_baseline['entry_volume']:,.0f}\n"
        f"   Runner: {RUNNER_PARAMS['runner_ratio']}% trails after +{RUNNER_PARAMS['activation_pct']}%"
    ), swap_hash


# ─── Helpers ────────────────────────────────────────────────────────

def _create_order(token_address: str, token_name: str,
                  sub_order_type: str, open_price: float,
                  check_price: float, sell_ratio: int,
                  token_balance: float = 0,
                  token_decimals: int = 6) -> str:
    """Create a single TP or SL order. Returns order_id or empty string.

    Uses absolute --amount-in (NOT --amount-in-percent, which GMGN rejects).
    """
    # Calculate absolute amount in smallest units
    if token_balance > 0:
        amount_units = int(token_balance * (sell_ratio / 100.0) * (10 ** token_decimals))
    else:
        log.error(f"{sub_order_type} creation: token_balance is 0, cannot compute amount")
        return ""

    cmd = [
        "gmgn-cli", "order", "strategy", "create",
        "--chain", CHAIN,
        "--from", WALLET,
        "--base-token", token_address,
        "--quote-token", SOL_MINT,
        "--order-type", "limit_order",
        "--sub-order-type", sub_order_type,
        "--check-price", f"{check_price:.10f}",
        "--open-price", f"{open_price:.10f}",
        "--amount-in", str(amount_units),
        "--slippage", "30",
        "--priority-fee", str(PRIORITY_FEE),
        "--tip-fee", str(TIP_FEE),
        "--raw",
    ]

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        raw = result.stdout + result.stderr

        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = {}
            for line in raw.split("\n"):
                try:
                    data = json.loads(line)
                    break
                except json.JSONDecodeError:
                    continue

        order_id = data.get("order_id", "")
        if order_id:
            log.info(f"{sub_order_type} order created: {order_id[:20]}...")
            return order_id

        log.error(f"{sub_order_type} creation failed: {raw[:200]}")
        return ""

    except Exception as e:
        log.error(f"{sub_order_type} creation error: {e}")
        return ""


def _build_thesis_baseline(token_data: dict, fallback_liquidity: float = 0) -> dict:
    """Extract entry liquidity/holders/volume for thesis invalidation monitoring."""
    price_data = token_data.get("price", {}) if isinstance(token_data, dict) else {}
    liquidity = (
        token_data.get("liquidity")
        or token_data.get("liquidity_usd")
        or token_data.get("pool_liquidity_usd")
        or fallback_liquidity
        or 0
    )
    holders = (
        token_data.get("holders")
        or token_data.get("holder_count")
        or token_data.get("holders_count")
        or 0
    )
    volume = 0
    if isinstance(price_data, dict):
        volume = (
            price_data.get("volume_1h")
            or price_data.get("volume_h1")
            or price_data.get("volume_24h")
            or price_data.get("volume_h24")
            or price_data.get("volume")
            or 0
        )
    volume = volume or token_data.get("volume_1h") or token_data.get("volume_24h") or token_data.get("volume") or 0

    def _float(value, default=0.0):
        try:
            return float(value or default)
        except (TypeError, ValueError):
            return float(default)

    return {
        "entry_liq": _float(liquidity),
        "entry_holders": int(_float(holders)),
        "entry_volume": _float(volume),
        "baseline_time": datetime.now().isoformat(),
    }


def save_position(address: str, name: str, entry_price_sol: float,
                  entry_mc: float, size_sol: float, score: int,
                  swap_hash: str, tp1_order_id: str, sl_main_order_id: str,
                  runner_sl_order_id: str, tp1_price: float, sl_price: float,
                  tokens_received: float = 0, thesis_baseline: dict | None = None):
    """Save position with TP order IDs and thesis invalidation baseline."""
    pos = {}
    if os.path.exists(POSITIONS_FILE):
        try:
            with open(POSITIONS_FILE) as f:
                pos = json.load(f)
        except (json.JSONDecodeError, OSError):
            pos = {}

    pos[address] = {
        "name": name,
        "address": address,
        "entry_mc": entry_mc,
        "entry_price_sol": entry_price_sol,
        "entry_sol": size_sol,
        "composite_score": score,
        "swap_hash": swap_hash,
        "order_type": "market_swap_tp_thesis_exit",
        "exit_model": "thesis_invalidation",
        "tp_order_id": tp1_order_id,              # Backcompat alias for TP1
        "tp1_order_id": tp1_order_id,
        "sl_order_id": sl_main_order_id,          # Backcompat alias for main SL
        "sl_main_order_id": sl_main_order_id,
        "runner_sl_order_id": runner_sl_order_id,
        "tp_price_sol": tp1_price,                # Backcompat alias for TP1 price
        "tp1_price_sol": tp1_price,
        "sl_price_sol": sl_price,
        "tp_percent": TP1_PARAMS["price_scale"] - 100,
        "tp1_sell_ratio": TP1_PARAMS["sell_ratio"],
        "runner_ratio": RUNNER_PARAMS["runner_ratio"],
        "runner_activation_pct": RUNNER_PARAMS["activation_pct"],
        "runner_trail_drawdown_pct": RUNNER_PARAMS["trail_drawdown_pct"],
        "runner_floor_pct": RUNNER_PARAMS["floor_pct"],
        "runner_active": False,
        "tp1_filled": False,
        "sl_percent": None,
        "thesis_baseline": thesis_baseline or {},
        "thesis_exit_armed": True,
        "tokens_received": tokens_received,
        "entry_time": datetime.now().isoformat(),
        "status": "active",
        "sold": False,
    }
    pos["updated"] = datetime.now().isoformat()

    os.makedirs(os.path.dirname(POSITIONS_FILE), exist_ok=True)
    with open(POSITIONS_FILE, "w") as f:
        json.dump(pos, f, indent=2)


def count_active_positions() -> int:
    if not os.path.exists(POSITIONS_FILE):
        return 0
    try:
        with open(POSITIONS_FILE) as f:
            pos = json.load(f)
        return len({k: v for k, v in pos.items()
                    if isinstance(v, dict) and not v.get("sold")})
    except Exception:
        return 0
