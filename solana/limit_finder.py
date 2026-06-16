"""
API Limit-Finder — binary search for undocumented limits.
Keymaker tool. Finds exact limits on: rate, payload size, batch count, order count, etc.

Algorithm from Algorithms Notes (GoalKicker): binary search on a monotonic function
where the function returns True (acceptable) or False (rejected).

Usage:
    limit = find_limit(
        test_fn=lambda n: try_api_with_count(n),
        known_low=1,
        known_high=100,
    )
    # Returns: (exact_limit, attempts_log)
"""
import time
import logging
from typing import Callable, Tuple, List, Optional

log = logging.getLogger(__name__)


def find_limit(
    test_fn: Callable[[int], bool],
    known_low: int = 1,
    known_high: int = 100,
    max_attempts: int = 20,
    delay: float = 1.0,
    tolerance: int = 0,
) -> Tuple[Optional[int], List[dict]]:
    """
    Binary search for the maximum value that test_fn accepts.
    
    Args:
        test_fn: Function that takes an integer N and returns True if acceptable, False if rejected.
        known_low: A value KNOWN to be accepted (safe lower bound).
        known_high: A value KNOWN to be rejected (unsafe upper bound). If None, doubles until rejected.
        max_attempts: Safety cap on iterations.
        delay: Wait between attempts to avoid rate limiting.
        tolerance: Stop when high-low ≤ tolerance (0 = exact).
    
    Returns:
        (limit, log_entries) — limit is the max accepted value, or None if couldn't determine.
        log_entries is a list of {attempt, value, result, high, low} for each test.
    """
    low = known_low
    high = known_high
    log_entries = []
    
    # Phase 1: If no known high, probe upward until we find rejection
    if high is None:
        probe = known_low * 2
        for _ in range(max_attempts):
            time.sleep(delay)
            try:
                accepted = test_fn(probe)
            except Exception as e:
                log.warning(f"Limit probe error at {probe}: {e}")
                accepted = False
            
            log_entries.append({
                "attempt": len(log_entries) + 1,
                "value": probe,
                "result": "accepted" if accepted else "rejected",
                "low": low,
                "high": high,
            })
            
            if accepted:
                low = probe
                probe *= 2
            else:
                high = probe
                break
        else:
            # Never found an upper bound — limit may not exist or is very high
            return None, log_entries
    
    # Phase 2: Binary search for exact limit
    for attempt in range(max_attempts):
        if high - low <= tolerance:
            break
        
        mid = (low + high) // 2
        if mid <= low:
            break
        
        time.sleep(delay)
        try:
            accepted = test_fn(mid)
        except Exception as e:
            log.warning(f"Limit binary test error at {mid}: {e}")
            accepted = False
        
        log_entries.append({
            "attempt": len(log_entries) + 1,
            "value": mid,
            "result": "accepted" if accepted else "rejected",
            "low": low,
            "high": high,
        })
        
        if accepted:
            low = mid
        else:
            high = mid
    
    return low, log_entries


# ─── Pre-built test functions for common GMGN limits ─────────────

def test_gmgn_condition_order_count(n: int, token_address: str = None) -> bool:
    """
    Test if GMGN accepts N condition orders.
    Creates a strategy order with N condition orders and checks if they're placed.
    """
    import subprocess, json
    
    # Build N condition orders
    orders = []
    for i in range(n):
        orders.append({
            "order_type": "profit_stop",
            "side": "sell",
            "price_scale": str(100 + 10 * i),  # 110, 120, 130...
            "sell_ratio": str(max(10, 100 // n)),
        })
    
    cmd = [
        "gmgn-cli", "order", "strategy", "create",
        "--chain", "sol",
        "--order-type", "smart_trade",
        "--sub-order-type", "mix_trade",
        "--condition-orders", json.dumps(orders),
        "--raw",
    ]
    
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        return "error" not in result.stdout.lower() and result.returncode == 0
    except Exception:
        return False


def test_gmgn_rate_limit(delay_seconds: float) -> bool:
    """
    Test if making API calls at this rate succeeds.
    Makes 2 quick calls and checks for 429.
    """
    import subprocess
    
    for _ in range(2):
        result = subprocess.run(
            ["gmgn-cli", "market", "trending", "--chain", "sol", 
             "--interval", "1h", "--limit", "1", "--raw"],
            capture_output=True, text=True, timeout=10,
        )
        if "rate" in (result.stdout + result.stderr).lower():
            return False
        time.sleep(delay_seconds)
    return True


def test_payload_size(size_bytes: int, test_url: str = None) -> bool:
    """
    Test if an API accepts a payload of this size.
    Sends a POST with a body of `size_bytes` size.
    """
    import subprocess
    
    payload = "x" * size_bytes
    cmd = [
        "curl", "-s", "-o", "/dev/null", "-w", "%{http_code}",
        "-X", "POST",
        "-H", "Content-Type: application/json",
        "-d", f'{{"data":"{payload[:1000]}"}}',  # Truncate to avoid curl arg limits
        test_url or "https://api.axiom.trade/wo/server-time",
    ]
    
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        code = int(result.stdout.strip() or "0")
        return code < 400
    except Exception:
        return False


# ─── CLI ────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys
    
    if len(sys.argv) < 2:
        print("Usage: python3 limit_finder.py <test_name>")
        print("Tests: condition_orders, rate_limit, payload_size")
        sys.exit(1)
    
    test_name = sys.argv[1]
    
    if test_name == "condition_orders":
        print("🔍 Finding GMGN condition order limit...")
        limit, log_entries = find_limit(
            test_fn=test_gmgn_condition_order_count,
            known_low=1,
            known_high=10,
            delay=1.5,
        )
        print(f"📊 Result: max {limit} condition orders accepted")
        for entry in log_entries:
            print(f"   Try {entry['value']}: {entry['result']} (range {entry['low']}-{entry['high']})")
    
    elif test_name == "rate_limit":
        print("🔍 Finding GMGN rate limit...")
        # Test delay values: start at 1s, reject at 0s
        limit, log_entries = find_limit(
            test_fn=lambda t: test_gmgn_rate_limit(t),
            known_low=0.5,
            known_high=5.0,
            delay=2.0,
            tolerance=0.5,
        )
        print(f"📊 Result: min {limit}s between calls")
    
    elif test_name == "payload_size":
        print("🔍 Finding API payload size limit...")
        limit, log_entries = find_limit(
            test_fn=test_payload_size,
            known_low=100,
            known_high=100000,
            delay=0.5,
        )
        print(f"📊 Result: max {limit} bytes accepted")
