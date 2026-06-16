"""
Wallet Intelligence Gate — smart money scoring layer.

This is intentionally NOT a hard gate. Missing/partial GMGN wallet data returns a
neutral score so the existing strategy gates remain authoritative.
"""

import json
import logging
import subprocess
from typing import Tuple

log = logging.getLogger(__name__)


def _run_json(cmd: list[str], timeout: int = 12) -> dict:
    """Run a GMGN CLI command and parse JSON output defensively."""
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        raw = (result.stdout or "") + (result.stderr or "")
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            for line in raw.splitlines():
                try:
                    return json.loads(line)
                except json.JSONDecodeError:
                    continue
    except Exception as exc:
        log.debug("Wallet intel command failed: %s (%s)", " ".join(cmd), exc)
    return {}


def _extract_wallet_events(data: dict) -> list[dict]:
    """Normalize likely GMGN smart-money response shapes into event dicts."""
    if not isinstance(data, dict):
        return []

    candidates = []
    root = data.get("data", data)
    if isinstance(root, dict):
        for key in (
            "smart_money",
            "smartMoney",
            "smart_money_trades",
            "smart_money_list",
            "wallets",
            "trades",
            "list",
            "rank",
        ):
            value = root.get(key)
            if isinstance(value, list):
                candidates.extend(value)
        if not candidates and isinstance(root.get("items"), list):
            candidates.extend(root["items"])
    elif isinstance(root, list):
        candidates.extend(root)

    return [event for event in candidates if isinstance(event, dict)]


def _gmgn_wallet_data(token_address: str, chain: str) -> list[dict]:
    """
    Fetch wallet/smart-money data using best-known gmgn-cli endpoints.

    gmgn-cli deployments have changed names over time, so this tries multiple
    read-only forms and returns the first non-empty event list.
    """
    commands = [
        ["gmgn-cli", "wallet", "smart-money", "--chain", chain, "--address", token_address, "--raw"],
        ["gmgn-cli", "token", "smart-money", "--chain", chain, "--address", token_address, "--raw"],
        ["gmgn-cli", "token", "wallets", "--chain", chain, "--address", token_address, "--raw"],
        ["gmgn-cli", "token", "holders", "--chain", chain, "--address", token_address, "--raw"],
    ]
    for cmd in commands:
        events = _extract_wallet_events(_run_json(cmd))
        if events:
            return events
    return []


def _truthy(event: dict, keys: tuple[str, ...]) -> bool:
    return any(bool(event.get(key)) for key in keys)


def wallet_intelligence_gate(token_address: str, chain: str) -> Tuple[bool, str, int]:
    """
    Score smart money behavior. Returns (passed, reason, score_adjustment).
    Always passes (returns True) — this is a scoring layer, not hard gate.

    Scoring:
    - Smart wallet buying: +20 if ≥3 smart buys in last hour
    - Smart wallet holding: +15 if no smart sells in last hour
    - Smart wallet selling: -25 if ≥2 smart sells detected
    - New whale entry: +15 if new whale position opened
    - Whale exit: -20 if whale sold
    - Wallet accumulation: +10 if top 20 wallets are accumulating
    - Wallet distribution: -15 if top 20 wallets are distributing
    """
    events = _gmgn_wallet_data(token_address, chain)
    if not events:
        return True, "🧠 Wallet intel unavailable — neutral", 0

    smart_buys = 0
    smart_sells = 0
    new_whale_entry = False
    whale_exit = False
    accumulating = False
    distributing = False

    for event in events:
        side = str(event.get("side") or event.get("type") or event.get("action") or "").lower()
        label = str(event.get("label") or event.get("tag") or event.get("wallet_tag") or "").lower()
        is_smart = _truthy(event, ("is_smart", "smart", "smart_wallet")) or "smart" in label
        is_whale = _truthy(event, ("is_whale", "whale")) or "whale" in label

        if is_smart and "buy" in side:
            smart_buys += 1
        if is_smart and "sell" in side:
            smart_sells += 1
        if is_whale and ("buy" in side or "entry" in side or _truthy(event, ("new_position", "new_entry"))):
            new_whale_entry = True
        if is_whale and ("sell" in side or "exit" in side or _truthy(event, ("closed_position", "whale_exit"))):
            whale_exit = True

        trend = str(event.get("trend") or event.get("wallet_trend") or event.get("top20_trend") or "").lower()
        if "accumul" in trend:
            accumulating = True
        if "distribut" in trend:
            distributing = True

    # Some endpoints return aggregate fields on the first object.
    aggregate = events[0]
    smart_buys = max(smart_buys, int(float(aggregate.get("smart_buys_1h", aggregate.get("smart_buy_count", 0)) or 0)))
    smart_sells = max(smart_sells, int(float(aggregate.get("smart_sells_1h", aggregate.get("smart_sell_count", 0)) or 0)))
    new_whale_entry = new_whale_entry or bool(aggregate.get("new_whale_entry"))
    whale_exit = whale_exit or bool(aggregate.get("whale_exit"))
    accumulating = accumulating or bool(aggregate.get("top20_accumulating"))
    distributing = distributing or bool(aggregate.get("top20_distributing"))

    score = 0
    reasons = []
    if smart_buys >= 3:
        score += 20
        reasons.append(f"{smart_buys} smart buys/1h")
    if smart_sells == 0:
        score += 15
        reasons.append("no smart sells/1h")
    if smart_sells >= 2:
        score -= 25
        reasons.append(f"{smart_sells} smart sells/1h")
    if new_whale_entry:
        score += 15
        reasons.append("new whale entry")
    if whale_exit:
        score -= 20
        reasons.append("whale exit")
    if accumulating:
        score += 10
        reasons.append("top wallets accumulating")
    if distributing:
        score -= 15
        reasons.append("top wallets distributing")

    if not reasons:
        reasons.append("neutral wallet flow")

    return True, f"🧠 Wallet intel: {', '.join(reasons)} ({score:+d})", score
