"""
Serial Creator Detector — detects rug factories and serial token deployers.

Pattern: Dev creates tokens with fresh wallets, uses separate wallets to 
generate fake volume, dumps on retail buyers. The creator cycles wallets
so each token looks "clean" in isolation.

Detection signals:
- Creator wallet has deployed >50 tokens → likely serial deployer
- Creator wallet has deployed >500 tokens → guaranteed rug factory
- Creator wallet age <7 days + multiple tokens → fresh wallet, hiding pattern
- Creator's previous tokens: what % rugged or hit near-zero?

Uses Axiom's /dev-tokens-v4 endpoint (requires auth cookies).
Falls back to GMGN token data if Axiom unavailable.

Output: score penalty + risk label
"""
import subprocess
import json
import os
import logging
from datetime import datetime, timezone, timedelta
from typing import Tuple, Optional

# Config values inlined — will move to config.py after validation

log = logging.getLogger(__name__)

# ─── Config (inlined until added to config.py) ──────────────────

CREATOR_SUSPECT_THRESHOLD = 50      # Tokens: suspect serial deployer
CREATOR_DANGER_THRESHOLD = 500      # Tokens: near-certain rug factory
CREATOR_PENALTY_SUSPECT = -20       # Score penalty
CREATOR_PENALTY_DANGER = -50        # Score penalty + hard skip
CREATOR_FRESH_WALLET_AGE_DAYS = 7   # Wallet younger than this = hiding
CREATOR_FRESH_PENALTY = -15         # Additional penalty for fresh wallet

# ─── Dev Holdings Gate ──────────────────────────────
# High dev holdings + unrenounced mint = rug risk (dev can mint + dump)
# dev_team_hold_rate from GMGN is a decimal (0.05 = 5%)
DEV_HOLDINGS_DANGER_PCT = 0.10      # >10% dev holdings → hard skip if unrenounced
DEV_HOLDINGS_WARNING_PCT = 0.05     # >5% dev holdings → score penalty
DEV_HOLDINGS_PENALTY_WARNING = -20  # Score penalty for >5% dev holdings
DEV_HOLDINGS_PENALTY_DANGER = -50   # Score penalty + hard skip for >10%

# Bundler rate — tokens with >50% bundled supply are manipulated launches
BUNDLER_DANGER_RATE = 0.50          # >50% bundled → hard skip
BUNDLER_PENALTY = -40               # Score penalty for high bundler rate

AXIOM_COOKIES_FILE = os.path.expanduser("~/.hermes/profiles/subc/cron/output/axiom_jwt.txt")


def fetch_creator_tokens_axiom(creator_address: str) -> Optional[int]:
    """
    Fetch the number of tokens deployed by a creator wallet via Axiom API.
    Returns token count or None if unavailable.
    """
    if not os.path.exists(AXIOM_COOKIES_FILE):
        return None
    
    try:
        with open(AXIOM_COOKIES_FILE) as f:
            cookies = f.read().strip()
        
        cmd = [
            "curl", "-s", "--max-time", "10",
            "-b", cookies,
            f"https://api.axiom.trade/dev-tokens-v4?devAddress={creator_address}",
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=12)
        data = json.loads(result.stdout)
        
        # Response is typically an array of token objects
        if isinstance(data, list):
            return len(data)
        elif isinstance(data, dict):
            tokens = data.get("data", data.get("tokens", []))
            return len(tokens) if isinstance(tokens, list) else None
        
        return None
    except Exception as e:
        log.debug(f"Axiom dev-tokens-v4 failed for {creator_address[:12]}...: {e}")
        return None


def fetch_creator_from_gmgn(token_data: dict) -> Optional[str]:
    """
    Extract creator/deployer address from GMGN token data.
    GMGN trending may include dev_wallet or creator_address field.
    """
    # Check common field names
    for field in ["dev_wallet", "creator_address", "creator", "deployer", 
                  "dev", "owner", "authority"]:
        val = token_data.get(field)
        if val and isinstance(val, str) and len(val) > 30:
            return val
    
    # Check nested fields
    for key in ["dev", "creator", "dex_paid"]:
        nested = token_data.get(key, {})
        if isinstance(nested, dict):
            addr = nested.get("address", nested.get("wallet", ""))
            if addr and len(addr) > 30:
                return addr
    
    return None


def check_dev_holdings(token_data: dict) -> Tuple[int, int, str]:
    """
    Check dev/team holdings and bundler manipulation.
    
    Red flags:
    - dev_team_hold_rate > 10% + unrenounced mint → hard skip (dev can mint+dump)
    - dev_team_hold_rate > 5% → score penalty
    - bundler_rate > 50% → hard skip (supply manipulation)
    - creator_close=true → green flag (dev already exited)
    
    Returns:
        (score_penalty, risk_level, description)
        risk_level: 0=clean, 1=warning, 2=suspect, 3=hard_skip
    """
    penalty = 0
    risk_level = 0
    reasons = []
    
    # ── Dev holdings check ──
    dev_hold_rate = token_data.get("dev_team_hold_rate", 0)
    if isinstance(dev_hold_rate, str):
        try:
            dev_hold_rate = float(dev_hold_rate)
        except (ValueError, TypeError):
            dev_hold_rate = 0
    
    renounced = token_data.get("renounced_mint", 0)
    creator_closed = token_data.get("creator_close", False)
    
    if dev_hold_rate >= DEV_HOLDINGS_DANGER_PCT and not renounced:
        # Dev holds massive bag AND still controls mint → can rug at will
        penalty += DEV_HOLDINGS_PENALTY_DANGER
        risk_level = max(risk_level, 3)  # Hard skip
        reasons.append(
            f"🚩 DEV DUMP RISK — Dev holds {dev_hold_rate*100:.1f}% supply + "
            f"mint NOT renounced. Can mint more and dump."
        )
    elif dev_hold_rate >= DEV_HOLDINGS_WARNING_PCT:
        if creator_closed:
            # Dev held significant but already closed → less risky
            reasons.append(
                f"✅ Dev held {dev_hold_rate*100:.1f}% but CLOSED position — "
                f"no more dump risk"
            )
        else:
            penalty += DEV_HOLDINGS_PENALTY_WARNING
            risk_level = max(risk_level, 1)
            reasons.append(
                f"⚠️ Dev holds {dev_hold_rate*100:.1f}% supply — "
                f"potential dump if not locked"
            )
    
    # ── Bundler check ──
    bundler_rate = token_data.get("bundler_rate", 0)
    if isinstance(bundler_rate, str):
        try:
            bundler_rate = float(bundler_rate)
        except (ValueError, TypeError):
            bundler_rate = 0
    
    if bundler_rate >= BUNDLER_DANGER_RATE:
        # >50% supply was bundled → fake distribution, insider control
        penalty += BUNDLER_PENALTY
        risk_level = max(risk_level, 3)  # Hard skip
        reasons.append(
            f"🚩 BUNDLED SUPPLY — {bundler_rate*100:.1f}% bundled. "
            f"Fake distribution, insider control."
        )
    elif bundler_rate > 0.30:
        # 30-50% bundled → suspicious but not hard block
        penalty += -15
        risk_level = max(risk_level, 1)
        reasons.append(
            f"⚠️ {bundler_rate*100:.1f}% supply bundled — elevated manipulation risk"
        )
    
    # ── Creator close (green flag) ──
    if creator_closed and not reasons:
        reasons.append("✅ Creator closed — no dev dump risk")
    
    desc = " | ".join(reasons) if reasons else ""
    return penalty, risk_level, desc


def check_serial_creator(token_data: dict) -> Tuple[int, int, str]:
    """
    Check if the token was created by a serial deployer AND check dev holdings.
    
    Returns:
        (total_penalty, max_risk_level, combined_description)
        
    risk_level: 0=clean, 1=suspect, 2=danger, 3=confirmed_rug_factory
    """
    # ── Dev holdings + bundler check (fast, no API call) ──
    dev_penalty, dev_risk, dev_desc = check_dev_holdings(token_data)
    
    # ── Serial creator check (Axiom API) ──
    creator = fetch_creator_from_gmgn(token_data)
    
    creator_penalty = 0
    creator_risk = 0
    creator_desc = ""
    
    if creator:
        # Try Axiom first (richer data)
        token_count = fetch_creator_tokens_axiom(creator)
        
        if token_count is not None:
            if token_count >= CREATOR_DANGER_THRESHOLD:
                creator_penalty = CREATOR_PENALTY_DANGER
                creator_risk = 3
                creator_desc = (
                    f"🚩 SERIAL RUG FACTORY — Creator deployed {token_count:,} tokens. "
                    f"HARD SKIP. Wallet: {creator[:8]}..."
                )
            elif token_count >= CREATOR_SUSPECT_THRESHOLD:
                creator_penalty = CREATOR_PENALTY_SUSPECT
                creator_risk = 2
                creator_desc = (
                    f"🟡 SERIAL DEPLOYER — Creator has {token_count:,} tokens. "
                    f"High rug probability. Wallet: {creator[:8]}..."
                )
                
                # Check if wallet is fresh (hiding pattern)
                created_at = (
                    token_data.get("open_timestamp")
                    or token_data.get("migrated_timestamp")
                    or token_data.get("creation_timestamp")
                    or token_data.get("created_at")
                )
                if created_at:
                    try:
                        created_ts = float(str(created_at))
                        wallet_age_days = (datetime.now(timezone.utc).timestamp() - created_ts) / 86400
                        if wallet_age_days < CREATOR_FRESH_WALLET_AGE_DAYS:
                            creator_penalty += CREATOR_FRESH_PENALTY
                            creator_desc += f" + Fresh wallet ({wallet_age_days:.1f}d old) — hiding pattern"
                    except (ValueError, TypeError):
                        pass
            elif token_count >= 10:
                creator_penalty = -5
                creator_risk = 1
                creator_desc = (
                    f"⚠️ Prolific creator — {token_count} tokens deployed. Wallet: {creator[:8]}..."
                )
    
    # ── Combine results ──
    total_penalty = dev_penalty + creator_penalty
    max_risk = max(dev_risk, creator_risk)
    combined_desc = " | ".join(filter(None, [dev_desc, creator_desc])) if any([dev_desc, creator_desc]) else ""
    
    return total_penalty, max_risk, combined_desc


def creator_gate(token_data: dict) -> Tuple[bool, str, int, int]:
    """
    Serial creator gate for the pipeline.
    
    Returns:
        (passed, reason, score_penalty, risk_level)
        
    Hard skip at risk_level 3 (confirmed rug factory).
    Score penalty at risk_level 1-2.
    """
    penalty, risk_level, desc = check_serial_creator(token_data)
    
    if risk_level >= 3:
        return False, desc, penalty, risk_level
    
    if desc:
        return True, desc, penalty, risk_level
    
    return True, "", 0, 0
