"""
BSC Strategy Engine Config — single source of truth for Binance Smart Chain
GMGN Chris Dip trading parameters.

Everything in this BSC replica is intentionally separate from the BSC engine:
- chain = bsc
- state directory = /tmp/agent_shared_bsc
- wallet/input quote = BNB/WBNB
"""

# ─── Position Sizing ──────────────────────────────────
POSITION_BNB = 0.10                # Default BSC position size in BNB (reduced from 0.15 - SL liquidation)
POSITION_SIZE = POSITION_BNB       # Alias requested by build spec
POSITION_BNB = POSITION_BNB        # Backcompat alias for copied chain-agnostic sizer
CONVICTION_TIERS = {
    "flyer":     {"min_score": 0,  "max_score": 59, "size_sol": 0.05, "size_bnb": 0.05, "label": "🟡 FLYER"},
    "standard":  {"min_score": 60, "max_score": 74, "size_sol": 0.10, "size_bnb": 0.10, "label": "🟢 STANDARD"},
    "conviction":{"min_score": 75, "max_score": 999,"size_sol": 0.15, "size_bnb": 0.15, "label": "💎 CONVICTION"},
}
MAX_POSITIONS = 1

# ─── Chris Dip Strategy ───────────────────────────────
# BSC-specific: deep dip recovery; fills and stop losses are more reliable than Solana.
# Four.meme bonding curve ≈ 14K; 50K MC catches post-migration tokens
DRAWDOWN_MIN = 40
DRAWDOWN_MAX = 75
IDEAL_ZONE = (50, 65)
MC_MIN = 50_000
MC_MAX = 10_000_000
LIQ_MIN = 20_000
AGE_MAX_HOURS = None  # BSC: no age limit — liquidity/holders determine viability, not age

# ─── Composite Security Score ─────────────────────────
# BSC/EVM has additional rug vectors. These weights are compatible with GMGN's
# BSC security fields while preserving the BSC filter interface.
SECURITY_WEIGHTS = {
    "renounced_mint":           20,
    "renounced_freeze_account": 20,
    "burn_status_burn":         20,
    "not_honeypot":             15,
    "buy_tax_zero":             10,
    "sell_tax_zero":            10,
    "top10_under_20pct":        10,
    "rug_ratio_zero":            5,
}
SECURITY_SCORE_MIN = 25  # BSC: most tokens don't renounce mint/freeze (Four.meme bonding curve)

# BSC-specific audit knobs for executor / manual review notes
TOKEN_DECIMALS_DEFAULT = 18
DEX = "PancakeSwap"
LAUNCHPAD = "Four.meme"
PUBLIC_MEMPOOL = True
ANTI_MEV_REQUIRED = True

# ─── Volume Structure Gate ────────────────────────────
VOLUME_STRUCTURE = {
    "decreasing":   {"score": +15, "action": "enter",   "label": "📉 Selling exhaustion — ENTER"},
    "flat":         {"score":  +5, "action": "caution",  "label": "⚠️ Choppy — wait for decrease"},
    "increasing":   {"score": -10, "action": "skip",     "label": "📈 Sellers active — SKIP"},
    "capitulation": {"score": +15, "action": "enter",   "label": "💥 Capitulation flush — STRONG"},
}

# ─── Data-Driven Activity Filters ─────────────────────
MIN_TOTAL_SWAPS = 50
MIN_BUY_RATIO = 0.45
MIN_VOLUME_SOL = 3.0               # Backcompat name; interpreted as native BNB volume by copied filters
MIN_VOLUME_BNB = 3.0
DD_SWAP_COUNT_PENALTY = -15
DD_BUY_RATIO_PENALTY = -10
DD_VOLUME_PENALTY = -8

# ─── Volume-Weighted Sell Dominance ───────────────────
VOLUME_WEIGHTED_WHALE_THRESHOLD = 1.3
VOLUME_WEIGHTED_WHALE_PENALTY = -25
VOLUME_WEIGHTED_HEAVY_THRESHOLD = 2.0
VOLUME_WEIGHTED_HEAVY_PENALTY = -40

# ─── Momentum Filter ───────────────────────────────────
MOMENTUM_6H_WARNING_PCT = 40
MOMENTUM_6H_WARNING_PENALTY = -15
MOMENTUM_6H_DANGER_PCT = 60
MOMENTUM_6H_DANGER_PENALTY = -30

# ─── CTO Modifier ─────────────────────────────────────
CTO_AGE_WARNING_HOURS = 24
CTO_MIN_SCORE_RAISE = 15

# ─── Exit Rules ───────────────────────────────────────
TAKE_PROFIT_PCT = 50
TAKE_PROFIT_SELL_PCT = 70
RUNNER_PCT = 30
RUNNER_ACTIVATION_PCT = 75
STOP_LOSS_PCT = 25
TRAILING_ACTIVATION = 75
TRAILING_DRAWDOWN = 30
TIME_STOP_HOURS = 24
BREAKEVEN_LOCK_PCT = 0

# ─── LP Stability Scoring ──
LP_STABILITY = {
    "locked_80pct_plus": 20,   # 80%+ LP locked
    "locked_50pct_plus": 10,   # 50%+ LP locked
    "unlocked_warning": -15,   # Unlocked LP = rug risk
    "lp_growth_bonus": 5,      # LP increasing = bullish
}

# ─── Social Verification ──────────────────────────────
SOCIAL_RED_FLAGS = [
    "airdrop is live",
    "don't sleep on your bag",
    "fake airdrop",
    "claim now",
]
SOCIAL_SCORE_BOT_ONLY = -30
SOCIAL_SCORE_NO_COMMUNITY = -10
SOCIAL_SCORE_ORGANIC = +20

# ─── TA Enhancement ───────────────────────────────────
VOLUME_TREND_LOOKBACK_HOURS = 6
VOLUME_COLLAPSE_THRESHOLD = 0.30
VOLUME_COLLAPSE_PENALTY = -25
SUPPORT_BOUNCE_BONUS = +15
NO_SUPPORT_PENALTY = -10
DIV_BUY_RECOVERY_BONUS = +10

# ─── BSC Narrative / Launch Intelligence ──────────────
NARRATIVE_SOURCES = {
    "CZ_BINANCE": {"score": 40, "accounts": ["cz_binance"]},
    "BINANCE_CEO": {"score": 35, "accounts": ["richardteng"]},
    "BINANCE_OFFICIAL": {"score": 25, "accounts": ["binance", "BNBCHAIN", "BinanceFutures"]},
    "CHINESE_MEME": {"score": 20},
    "OG_COIN": {"score": 10},
}
GMGN_SMART_MONEY_MIN_BUYS = 3
GMGN_SMART_MONEY_SCORE = 15
GMGN_HEAVY_SMART_MONEY_BUYS = 5
GMGN_HEAVY_SMART_MONEY_SCORE = 25
FOURMEME_CURATED_SCORE = 10
FOURMEME_OG_SCORE = 15
PCS_MIGRATION_SCORE = 10
VERIFIED_ACCOUNT_10K_SCORE = 10
VERIFIED_ACCOUNT_100K_SCORE = 15
ASIAN_PEAK_BONUS = 10
DEAD_ZONE_PENALTY = -15
MIN_VIABLE_POSITION_BNB = 0.05  # Match tiered BSC flyer size; gas_pct still enforces viability
MAX_GAS_PCT = 5.0
BUNDLE_UNIQUE_BUYER_WARN = 0.30
BUNDLE_UNIQUE_BUYER_HARD_SKIP = 0.15

# ─── Market Volume Regime ─────────────────────────────
# Kept under original names for copied market_volume filter compatibility.
# Calibrated from live BSC scanner output: top-20 GMGN trending aggregate is
# typically ~$0.5M-$1.0M, not Solana-style hundreds of millions/billions.
MARKET_VOL_HOT = 2_000_000
MARKET_VOL_NORMAL = 500_000
MARKET_VOL_COLD = 200_000
MARKET_VOL_HOT_BONUS = +10
MARKET_VOL_COLD_PENALTY = -10
MARKET_VOL_COLD_MIN_RAISE = 5

# ─── Chain / Wallet ───────────────────────────────────
CHAIN = "bsc"
WALLET = "0x3c652764eeccc20101731789a56bd1d68886781a"
QUOTE_MINT = "0xbb4CdB9CBd36B01bD1cBaEBF2De08d9173bc095c"  # WBNB
WBNB_MINT = QUOTE_MINT
WBNB_MINT = QUOTE_MINT       # Backcompat alias for copied code; means WBNB on BSC
NATIVE_SYMBOL = "BNB"
QUOTE_SYMBOL = "BNB"
NATIVE_BNB = "0x0000000000000000000000000000000000000000"  # Native BNB for swap input (WBNB rejected by GMGN)
PRIORITY_FEE = 0.001  # SOL-only; not used for BSC
TIP_FEE = 0.0005
GAS_PRICE_GWEI = "1"  # BSC gas price in gwei (≥ 0.05 required by GMGN)

# ─── Isolated State ───────────────────────────────────
AGENT_DIR = "/tmp/agent_shared_bsc"
POSITIONS_FILE = f"{AGENT_DIR}/strategy_positions.json"
HALT_FILE = f"{AGENT_DIR}/HALT"
MARKET_STATE_FILE = f"{AGENT_DIR}/market_state.json"
TRADE_LOG = f"{AGENT_DIR}/trade_log.jsonl"
RUG_HUNTER_STATE = f"{AGENT_DIR}/rug_hunter_state.json"
