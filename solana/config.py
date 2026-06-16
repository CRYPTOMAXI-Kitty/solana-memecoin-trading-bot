"""
Strategy Engine Config — single source of truth for all trading parameters.
Modify values here; everything else reads from this module.
"""

# ─── Position Sizing ──────────────────────────────────
POSITION_SOL = 0.25               # Default position size (halved — preserve capital, SL execution unreliable)
CONVICTION_TIERS = {
    "flyer":     {"min_score": 0,  "max_score": 59, "size_sol": 0.10, "label": "🟡 FLYER"},
    "standard":  {"min_score": 60, "max_score": 74, "size_sol": 0.20, "label": "🟢 STANDARD"},
    "conviction":{"min_score": 75, "max_score": 999,"size_sol": 0.35, "label": "💎 CONVICTION"},
}
MAX_POSITIONS = 2                 # Maximum concurrent positions (reduced from 3)

# ─── Chris Dip Strategy ───────────────────────────────
DRAWDOWN_MIN = 25                 # Solana momentum pullbacks, not deep dips
DRAWDOWN_MAX = 50                 # >50% on Solana is usually a dead-token regime
IDEAL_ZONE = (30, 45)             # Ideal momentum pullback zone for scoring
MC_MIN = 1_000_000                # Need real liquidity on Solana
MC_MAX = 20_000_000               # Maximum market cap
LIQ_MIN = 100_000                 # Deep liquidity required for Solana fills
AGE_MAX_HOURS = 336               # Fresh tokens only: 14 days max

# ─── Composite Security Score ─────────────────────────
SECURITY_WEIGHTS = {
    "renounced_mint":          20,
    "renounced_freeze_account":20,
    "burn_status_burn":        20,
    "not_honeypot":            15,
    "buy_tax_zero":            10,
    "sell_tax_zero":           10,
    "top10_under_20pct":       10,
    "rug_ratio_zero":           5,
}
SECURITY_SCORE_MIN = 50          # Must pass security check

# ─── Volume Structure Gate ────────────────────────────
VOLUME_STRUCTURE = {
    "decreasing":   {"score": +15, "action": "enter",   "label": "📉 Selling exhaustion — ENTER"},
    "flat":         {"score":  +5, "action": "caution",  "label": "⚠️ Choppy — wait for decrease"},
    "increasing":   {"score": -10, "action": "skip",     "label": "📈 Sellers active — SKIP"},
    "capitulation": {"score": +15, "action": "enter",    "label": "💥 Capitulation flush — STRONG"},
}

# ─── Data-Driven Activity Filters (from 535K Pump.fun swaps analysis) ──
# Hard gates derived from real recovery data. Tokens failing these rarely recover.
MIN_TOTAL_SWAPS = 50                # Min total lifetime swaps. Below 50 = 68% recovery only.
MIN_BUY_RATIO = 0.45               # Min buy ratio (buys / total txns). <35% = 52% recovery.
MIN_VOLUME_SOL = 3.0               # Min total volume in SOL. Losers median = 1.9 SOL.
DD_SWAP_COUNT_PENALTY = -15        # Penalty for low swap count (50-100 zone)
DD_BUY_RATIO_PENALTY = -10         # Penalty for low buy ratio (35-45% zone)
DD_VOLUME_PENALTY = -8             # Penalty for low volume (1-3 SOL zone)

# ─── Volume-Weighted Sell Dominance ────────────────────
# When sell VOLUME exceeds buy VOLUME (even if sell count < buy count),
# this signals whale distribution. Applied as score penalty, not hard block.
VOLUME_WEIGHTED_WHALE_THRESHOLD = 1.3    # Sell/buy volume ratio triggering penalty
VOLUME_WEIGHTED_WHALE_PENALTY = -25      # Score penalty when whale distribution detected
VOLUME_WEIGHTED_HEAVY_THRESHOLD = 2.0    # Extreme sell dominance
VOLUME_WEIGHTED_HEAVY_PENALTY = -40      # Heavy penalty + hard skip flag

# ─── Momentum Filter ───────────────────────────────────
# Price trajectory over 6h window. Penalizes free-falling tokens.
MOMENTUM_6H_WARNING_PCT = 40            # -40% in 6h → warning penalty
MOMENTUM_6H_WARNING_PENALTY = -15       # Score penalty
MOMENTUM_6H_DANGER_PCT = 60             # -60% in 6h → danger penalty  
MOMENTUM_6H_DANGER_PENALTY = -30        # Heavy penalty

# ─── CTO (Community Takeover) Modifier ─────────────────
# CTO tokens older than 24h have known whale distribution risk.
# Raise the minimum score threshold instead of blocking outright.
CTO_AGE_WARNING_HOURS = 24              # CTO tokens older than this get filtered
CTO_MIN_SCORE_RAISE = 15                # Raise MIN_SCORE by this much for old CTO tokens

# ─── Exit Rules ───────────────────────────────────────
TAKE_PROFIT_PCT = 50              # TP1 target (+50%)
TAKE_PROFIT_SELL_PCT = 70         # Sell 70% at TP1, keep 30% runner
RUNNER_PCT = 30                   # Runner size after TP1
RUNNER_ACTIVATION_PCT = 75        # Start runner trailing after +75%
STOP_LOSS_PCT = None              # Solana: no hard price SL; thesis invalidation handles exits
TRAILING_ACTIVATION = 75          # Runner trailing activation after +75%
TRAILING_DRAWDOWN = 30            # Runner trailing drawdown % from peak
TIME_STOP_HOURS = 24              # Cut if flat before TP1 after this many hours
BREAKEVEN_LOCK_PCT = 0            # Runner floor after TP1 is breakeven/entry

# ─── Thesis Invalidation Exit (replaces hard price SL) ──
THESIS_EXIT = {
    "liq_drop_pct": 25,        # Exit if liquidity drops 25% from entry
    "holder_drop_pct": 20,     # Exit if holders drop 20% in 1h
    "volume_collapse_pct": 30, # Exit if volume <30% of entry volume
    "signals_required": 2,     # Exit only if ≥2 of 3 trigger (no single-signal)
    "smart_wallet_exit": True, # Exit if smart wallets start selling heavily
}

# ─── Social Verification ──────────────────────────────
SOCIAL_RED_FLAGS = [
    "airdrop is live",
    "don't sleep on your bag",
    "fake airdrop",
    "claim now",
]
SOCIAL_SCORE_BOT_ONLY = -30       # 100% bot mentions → hard skip
SOCIAL_SCORE_NO_COMMUNITY = -10   # No organic discussion
SOCIAL_SCORE_ORGANIC = +20        # Real community found

# ─── TA Enhancement — Dying Token Detection ─────────────
# Distinguishes real dips (accumulation) from dying tokens (distribution).
# Key insight: dying tokens have COLLAPSING volume, real dips have DECREASING volume.
VOLUME_TREND_LOOKBACK_HOURS = 6    # Hours to analyze volume trend
VOLUME_COLLAPSE_THRESHOLD = 0.30   # Volume <30% of peak = dying (score penalty)
VOLUME_COLLAPSE_PENALTY = -25      # Score penalty for volume collapse
SUPPORT_BOUNCE_BONUS = +15         # Bonus if price bounced from this level before
NO_SUPPORT_PENALTY = -10           # Penalty if price never visited this range
DIV_BUY_RECOVERY_BONUS = +10       # Bonus if 5m buy count > sell count (recovery signal)

# ─── Market Volume Regime ──────────────────────────────
# Scores entries based on overall Solana memecoin market volume.
# Low market volume = fewer participants, lower bounce probability.
# Source: DeFiLlama /overview/solana (free, no API key)
MARKET_VOL_HOT = 2_000_000_000      # >$2B/24h Solana DEX = hot market
MARKET_VOL_NORMAL = 1_000_000_000   # >$1B/24h = normal
MARKET_VOL_COLD = 500_000_000       # <$500M/24h = cold market
MARKET_VOL_HOT_BONUS = +10          # Score bonus in hot markets
MARKET_VOL_COLD_PENALTY = -20       # Score penalty in cold markets
MARKET_VOL_COLD_MIN_RAISE = 15      # Raise min score in cold markets

# ─── Chain / Wallet ───────────────────────────────────
CHAIN = "sol"
WALLET = "9HSAs7EsrW4Mja3VULK3ifJkKSp6f33fAfH5YQceMaps"
SOL_MINT = "So11111111111111111111111111111111111111112"
PRIORITY_FEE = 0.005             # Priority fee in SOL (required for condition orders)
TIP_FEE = 0.001                 # Tip fee in SOL (required for condition orders)
