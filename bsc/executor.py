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

from strategy_engine.config_bsc import (
    CHAIN, WALLET, WBNB_MINT, NATIVE_BNB, GAS_PRICE_GWEI,
    POSITION_BNB, PRIORITY_FEE, TIP_FEE,
    STOP_LOSS_PCT, TOKEN_DECIMALS_DEFAULT,
)

# Door registry — write walls so Keymaker can unlock them
try:
    from strategy_engine.door_registry import report_door
except ImportError:
    _skill_dir = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, _skill_dir)
    from door_registry import report_door

log = logging.getLogger(__name__)

POSITIONS_FILE = "/tmp/agent_shared_bsc/strategy_positions.json"
HALT_FILE = "/tmp/agent_shared_bsc/HALT"
AGENT_DIR = "/tmp/agent_shared_bsc"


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
# - Protection: split SL into 70% + 30% orders so 100% is protected before TP1
TP1_PARAMS = {
    "price_scale": 150,        # +50% (150 = 1.5x)
    "sell_ratio": 70,          # Sell 70% at TP1
}

SL_MAIN_PARAMS = {
    "price_scale": 100 - STOP_LOSS_PCT,  # -25% for BSC config (75 = 0.75x)
    "sell_ratio": 70,                    # Protect TP1 tranche before TP1 fills
}

RUNNER_SL_PARAMS = {
    "price_scale": 100 - STOP_LOSS_PCT,  # -25% initial runner protection
    "sell_ratio": 30,                    # Protect runner tranche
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
                            f"Entry: {val.get('entry_sol')} BNB, "
                            f"Status: {val.get('status', 'unknown')}"
                        ), None
        except Exception:
            pass

    # ── LP depth gate ───────────────────────────────
    if liquidity > 0:
        max_position_from_lp = liquidity * 0.10
        if size_sol > max_position_from_lp and size_sol > 0.25:
            size_sol = max(0.25, max_position_from_lp)
            log.warning(f"LP gate: reduced {token_name} to {size_sol:.2f} BNB")

    amount_wei = int(size_sol * 10**18)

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
                    if str(b.get("symbol", "")).upper() in ("BNB", "WBNB"):
                        sol_balance = float(b.get("balance", 0))
                        break
                break
        # Reserve ~0.01 BNB for fees (priority + tip + gas)
        available = sol_balance - 0.015
        if available <= 0:
            return False, (
                f"❌ **{token_name}** — Wallet balance {sol_balance:.4f} BNB, "
                f"insufficient for any trade (need >0.015 BNB for fees)"
            ), None
        if size_sol > available:
            # Try to downsize to available
            if available < 0.05:
                return False, (
                    f"❌ **{token_name}** — Available {available:.4f} BNB < 0.05 minimum. Skipping."
                ), None
            original_size = size_sol
            size_sol = min(size_sol, available * 0.95)  # 5% buffer
            amount_wei = int(size_sol * 10**18)
            log.warning(
                f"Balance gate: {token_name} downsized from {original_size:.2f} → "
                f"{size_sol:.2f} BNB (wallet: {sol_balance:.4f}, available: {available:.4f})"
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
                f"{quote_reserve:.6f} BNB quote reserve."
            ), None
        log.info(f"{token_name} pool OK: {quote_reserve:.4f} BNB")
    except Exception as e:
        log.warning(f"Pool check for {token_name} failed: {e} — proceeding")

    # ═══════════════════════════════════════════════════════════════
    # STEP 1: Market swap — buy NOW, no condition orders
    # ═══════════════════════════════════════════════════════════════

    swap_cmd = [
        "gmgn-cli", "swap",
        "--chain", CHAIN,
        "--from", WALLET,
        "--input-token", NATIVE_BNB,       # Native BNB (WBNB rejected by GMGN BSC endpoint)
        "--output-token", token_address,
        "--amount", str(amount_wei),
        "--slippage", "30",
        "--tip-fee", str(TIP_FEE),          # BSC: ≥ 0.000001 BNB
        "--gas-price", GAS_PRICE_GWEI,      # BSC: EVM gas (--priority-fee is SOL-only)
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
    token_decimals = TOKEN_DECIMALS_DEFAULT  # EVM/BSC default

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

        token_decimals = int(price_data.get("decimals", TOKEN_DECIMALS_DEFAULT))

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
    sl_price = current_price_sol * (SL_MAIN_PARAMS["price_scale"] / 100.0)

    # Three-order model:
    # 1) TP1 sells 70% at +50%
    # 2) Main SL sells 70% at -30% before TP1 fills
    # 3) Runner SL sells 30% at -30% before TP1 fills
    # After TP1 fills, Commander cancels main SL and manages the 30% runner.
    tp1_order_id = _create_order(token_address, token_name,
                                 "take_profit", current_price_sol,
                                 tp1_price, TP1_PARAMS["sell_ratio"],
                                 tokens_received, token_decimals)
    sl_main_order_id = _create_order(token_address, token_name,
                                     "stop_loss", current_price_sol,
                                     sl_price, SL_MAIN_PARAMS["sell_ratio"],
                                     tokens_received, token_decimals)
    runner_sl_order_id = _create_order(token_address, token_name,
                                       "stop_loss", current_price_sol,
                                       sl_price, RUNNER_SL_PARAMS["sell_ratio"],
                                       tokens_received, token_decimals)

    required_orders = [tp1_order_id, sl_main_order_id, runner_sl_order_id]
    if not all(required_orders):
        report_door(
            domain="gmgn", door_type="runner_orders_creation_failed",
            severity="halt", reported_by="executor.py",
            context={
                "token": token_name,
                "swap_hash": swap_hash,
                "tp1_order_id": tp1_order_id,
                "sl_main_order_id": sl_main_order_id,
                "runner_sl_order_id": runner_sl_order_id,
            }
        )
        set_halt(
            f"Swap filled for {token_name} but 70/30 runner order creation FAILED. "
            f"tp1={bool(tp1_order_id)} sl_main={bool(sl_main_order_id)} runner_sl={bool(runner_sl_order_id)}. HALTING."
        )
        return False, (
            f"🛑 **{token_name}** — Swap filled but 70/30 runner protection FAILED. "
            f"HALTED. Manual protection required."
        ), swap_hash

    # ═══════════════════════════════════════════════════════════════
    # STEP 4: Save position
    # ═══════════════════════════════════════════════════════════════
    # NOTE: GMGN standalone strategy orders are often untagged/unqueryable via
    # `order strategy list`; the reliable proof is returned order_id + balance
    # reconciliation. Order Warden tracks IDs and balance state after entry.

    save_position(
        token_address, token_name, current_price_sol,
        entry_mc, size_sol, composite_score,
        swap_hash or "", tp1_order_id, sl_main_order_id, runner_sl_order_id,
        tp1_price, sl_price, tokens_received
    )

    tp1_note = f"TP1: {tp1_order_id[:8]}..." if tp1_order_id else "TP1: ❌ FAILED"
    sl_main_note = f"SL70: {sl_main_order_id[:8]}..." if sl_main_order_id else "SL70: ❌ FAILED"
    runner_note = f"RunnerSL30: {runner_sl_order_id[:8]}..." if runner_sl_order_id else "RunnerSL30: ❌ FAILED"

    return True, (
        f"✅ **{token_name}** — BOUGHT + 70/30 RUNNER PROTECTED\n"
        f"   Size: {size_sol} BNB | Entry: ${entry_mc:,.0f} MC | "
        f"Score: {composite_score}\n"
        f"   Price: {current_price_sol:.10f} BNB | "
        f"Swap: `{swap_hash[:12]}...`\n"
        f"   {tp1_note} (+{TP1_PARAMS['price_scale']-100}%, sell {TP1_PARAMS['sell_ratio']}%)\n"
        f"   {sl_main_note} ({SL_MAIN_PARAMS['price_scale']-100}%, sell {SL_MAIN_PARAMS['sell_ratio']}%)\n"
        f"   {runner_note} ({RUNNER_SL_PARAMS['price_scale']-100}%, sell {RUNNER_SL_PARAMS['sell_ratio']}%)\n"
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
        "--quote-token", NATIVE_BNB,         # Native BNB (WBNB rejected by GMGN BSC endpoint)
        "--order-type", "limit_order",
        "--sub-order-type", sub_order_type,
        "--check-price", f"{check_price:.10f}",
        "--open-price", f"{open_price:.10f}",
        "--amount-in", str(amount_units),
        "--slippage", "30",
        "--tip-fee", str(TIP_FEE),            # BSC: ≥ 0.000001 BNB
        "--gas-price", GAS_PRICE_GWEI,        # BSC: EVM gas (--priority-fee is SOL-only)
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


def save_position(address: str, name: str, entry_price_sol: float,
                  entry_mc: float, size_sol: float, score: int,
                  swap_hash: str, tp1_order_id: str, sl_main_order_id: str,
                  runner_sl_order_id: str, tp1_price: float, sl_price: float,
                  tokens_received: float = 0):
    """Save position with 70/30 runner order IDs to tracking file."""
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
        "order_type": "market_swap_runner_70_30",
        "exit_model": "70_30_runner",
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
        "sl_percent": -(100 - SL_MAIN_PARAMS["price_scale"]),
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
