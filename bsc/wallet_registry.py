"""
Wallet Registry — manage curated list of tracked wallets.
Stores to /tmp/agent_shared_bsc/wallet_registry.json

Categories:
  alpha       — consistently early on trending tokens
  high_volume — large position sizes, moves markets
  sniper      — fast entries, high WR but short holds
  smart_money — GMGN smart money tag, mixed performance
  manual      — manually added by user
  side_wallet — detected as front-running side wallet
"""

import json
import os
from datetime import datetime
from typing import Optional, Dict, List

AGENT_DIR = "/tmp/agent_shared_bsc"
REGISTRY_FILE = os.path.join(AGENT_DIR, "wallet_registry.json")

os.makedirs(AGENT_DIR, exist_ok=True)


def _read() -> Dict:
    if not os.path.exists(REGISTRY_FILE):
        return {"wallets": {}, "updated": "", "stats": {"total": 0, "by_category": {}}}
    try:
        with open(REGISTRY_FILE) as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {"wallets": {}, "updated": "", "stats": {"total": 0, "by_category": {}}}


def _write(data: Dict):
    data["updated"] = datetime.now().isoformat()
    wallets = data.get("wallets", {})
    data["stats"] = {
        "total": len(wallets),
        "by_category": _category_counts(wallets),
    }
    with open(REGISTRY_FILE, "w") as f:
        json.dump(data, f, indent=2)


def _category_counts(wallets: Dict) -> Dict[str, int]:
    counts = {}
    for w in wallets.values():
        cat = w.get("category", "manual")
        counts[cat] = counts.get(cat, 0) + 1
    return counts


# ─── CRUD ──────────────────────────────────────────────────────────

def add_wallet(
    address: str,
    label: str = "",
    category: str = "manual",
    notes: str = "",
    source: str = "manual",
    meta: Optional[Dict] = None,
) -> bool:
    """
    Add a wallet to the registry.
    Returns True if added, False if already exists.
    """
    data = _read()
    if address in data["wallets"]:
        return False

    data["wallets"][address] = {
        "address": address,
        "label": label or address[:8] + "...",
        "category": category,
        "notes": notes,
        "source": source,
        "date_added": datetime.now().isoformat(),
        "meta": meta or {},
        "performance": {
            "trades_tracked": 0,
            "wins": 0,
            "losses": 0,
            "total_pnl_sol": 0.0,
            "first_seen": datetime.now().isoformat(),
            "last_seen": None,
        },
    }
    _write(data)
    return True


def remove_wallet(address: str) -> bool:
    """Remove a wallet from the registry. Returns True if removed."""
    data = _read()
    if address not in data["wallets"]:
        return False
    del data["wallets"][address]
    _write(data)
    return True


def update_wallet(address: str, updates: Dict) -> bool:
    """Update wallet metadata. Returns True if updated."""
    data = _read()
    if address not in data["wallets"]:
        return False
    wallet = data["wallets"][address]
    for key in ("label", "category", "notes", "source"):
        if key in updates:
            wallet[key] = updates[key]
    if "meta" in updates:
        wallet["meta"] = {**wallet.get("meta", {}), **updates["meta"]}
    data["wallets"][address] = wallet
    _write(data)
    return True


def get_wallet(address: str) -> Optional[Dict]:
    """Get a single wallet by address."""
    data = _read()
    return data["wallets"].get(address)


def list_wallets(category: Optional[str] = None) -> List[Dict]:
    """List all wallets, optionally filtered by category."""
    data = _read()
    wallets = list(data["wallets"].values())
    if category:
        wallets = [w for w in wallets if w.get("category") == category]
    wallets.sort(key=lambda w: w.get("date_added", ""), reverse=True)
    return wallets


def record_trade(address: str, pnl_sol: float, is_win: bool):
    """Update a wallet's tracked performance after observing a trade."""
    data = _read()
    if address not in data["wallets"]:
        return
    perf = data["wallets"][address]["performance"]
    perf["trades_tracked"] += 1
    if is_win:
        perf["wins"] += 1
    else:
        perf["losses"] += 1
    perf["total_pnl_sol"] += pnl_sol
    perf["last_seen"] = datetime.now().isoformat()
    _write(data)


def import_batch(wallets: List[Dict]) -> int:
    """Import multiple wallets at once. Returns count added."""
    added = 0
    for w in wallets:
        addr = w.get("address", "")
        if not addr:
            continue
        if add_wallet(
            address=addr,
            label=w.get("label", ""),
            category=w.get("category", "manual"),
            notes=w.get("notes", ""),
            source=w.get("source", "batch_import"),
            meta=w.get("meta"),
        ):
            added += 1
    return added


# ─── CLI ───────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("Usage: wallet_registry.py <add|remove|list|show|import> [args...]")
        sys.exit(1)

    cmd = sys.argv[1]

    if cmd == "list":
        cat = sys.argv[2] if len(sys.argv) > 2 else None
        wallets = list_wallets(cat)
        if not wallets:
            print("No wallets tracked.")
        else:
            for w in wallets:
                perf = w.get("performance", {})
                print(
                    f"  {w['label']:20s}  {w['address'][:12]:12s}...  "
                    f"cat={w['category']:12s}  "
                    f"trades={perf.get('trades_tracked',0):4d}  "
                    f"wins={perf.get('wins',0):3d}/{perf.get('trades_tracked',1)}  "
                    f"pnl={perf.get('total_pnl_sol',0):+.3f} BNB"
                )
        stats = _read().get("stats", {})
        print(f"\nTotal: {stats.get('total',0)} wallets")
        print(f"By category: {stats.get('by_category',{})}")

    elif cmd == "add":
        if len(sys.argv) < 3:
            print("Usage: wallet_registry.py add <ADDRESS> [label] [category] [notes]")
            sys.exit(1)
        addr = sys.argv[2]
        label = sys.argv[3] if len(sys.argv) > 3 else ""
        cat = sys.argv[4] if len(sys.argv) > 4 else "manual"
        notes = sys.argv[5] if len(sys.argv) > 5 else ""
        if add_wallet(addr, label=label, category=cat, notes=notes):
            print(f"✅ Added {label or addr[:12]}...")
        else:
            print(f"⚠️  {addr[:12]}... already tracked")

    elif cmd == "remove":
        if len(sys.argv) < 3:
            print("Usage: wallet_registry.py remove <ADDRESS>")
            sys.exit(1)
        if remove_wallet(sys.argv[2]):
            print(f"✅ Removed {sys.argv[2][:12]}...")
        else:
            print(f"⚠️  Not found: {sys.argv[2][:12]}...")

    elif cmd == "show":
        if len(sys.argv) < 3:
            print("Usage: wallet_registry.py show <ADDRESS>")
            sys.exit(1)
        w = get_wallet(sys.argv[2])
        if w:
            print(json.dumps(w, indent=2))
        else:
            print(f"⚠️  Not found: {sys.argv[2][:12]}...")

    elif cmd == "stats":
        stats = _read().get("stats", {})
        print(json.dumps(stats, indent=2))
