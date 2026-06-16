# Solana Memecoin Trading Bot

Autonomous AI-powered memecoin trading system operating on Solana and BNB Chain via GMGN API integration.

## Architecture

```
solana-memecoin-trading-bot/
├── solana/              # Solana Momentum Pullback Strategy
│   ├── main.py          # Scanner entry point (12-gate pipeline)
│   ├── executor.py      # GMGN swap execution + TP/SL order placement
│   ├── config.py        # Strategy parameters (all tunable constants)
│   ├── sizer.py         # Tiered position sizing (flyer/standard/conviction)
│   ├── limit_finder.py  # Momentum pullback zone detection
│   ├── monitor.py       # Position monitoring + dashboard
│   ├── wallet_registry.py  # Smart wallet tracking
│   ├── journal.py       # Trade audit log
│   ├── analyzer.py      # Market structure analysis
│   └── audit.py         # Post-trade performance analysis
├── bsc/                 # BSC Deep Dip Recovery Strategy
│   ├── main.py          # BSC scanner + execution
│   ├── executor.py      # EVM-compatible GMGN swap (native BNB)
│   ├── config_bsc.py    # BSC-specific parameters
│   └── ...
└── filters/             # Shared filter pipeline
    ├── chris_dip.py     # Chris Dip detection (ATH drawdown scoring)
    ├── anti_rug.py      # Rug pull security checks
    ├── holder_distribution.py  # Holder concentration analysis
    ├── momentum.py      # Price momentum trajectory
    ├── volume.py        # Volume structure analysis
    ├── social.py        # Social media verification
    ├── wallet_intel.py  # Smart money flow tracking
    ├── creator.py       # Creator wallet analysis (CTO detection)
    ├── market_volume.py # Market regime scoring
    └── ta_enhance.py    # Technical analysis enhancements
```

## Strategy Overview

### Solana — Momentum Pullback
- **MC range:** $1M–$20M (liquid tokens only)
- **Entry zone:** 25–50% drawdown from local high (not ATH)
- **Liquidity min:** $100K
- **Token age:** 1–14 days
- **Exit:** Thesis invalidation (liquidity drop + holder flight + volume collapse)
- **Sizing:** Tiered 0.10 / 0.20 / 0.35 SOL (flyer / standard / conviction)
- **Max positions:** 2

### BSC — Deep Dip Recovery
- **MC range:** $50K–$5M (Four.meme bonding curve graduates)
- **Entry zone:** 40–75% drawdown from ATH
- **Liquidity min:** $20K
- **No age limit** (BSC dips recover slower)
- **Exit:** Hard SL -25% + TP +50% with 70/30 runner
- **Sizing:** Tiered 0.05 / 0.10 / 0.15 BNB
- **Max positions:** 1

## Filter Pipeline (12 Gates)

Each token passes through sequential filters before execution:

| Gate | Filter | Type |
|------|--------|------|
| 1 | Age Gate | Hard block |
| 2 | Market Cap Gate | Hard block |
| 3 | Security Score | Hard block (<50) |
| 4 | Anti-Rug Detection | Hard block |
| 5 | Chris Dip Detection | Scoring |
| 6 | Volume Structure | Scoring |
| 7 | Holder Distribution | Scoring |
| 8 | Wallet Intelligence | Scoring |
| 9 | Creator Analysis (CTO) | Warning / score penalty |
| 10 | Momentum Trajectory | Scoring |
| 11 | Social Verification | Scoring |
| 12 | Market Volume Regime | Score modifier |

Final composite score → tiered position sizing → execution.

## Key Innovations

- **Thesis Invalidation Exit** (Solana) — replaces unreliable hard price SL on Solana with 3-signal thesis check (liquidity, holders, volume)
- **Volume-Weighted Whale Detection** — distinguishes real accumulation from whale distribution even when buy count > sell count
- **CTO-Aware Scoring** — applies penalties to old CTO tokens instead of hard-skipping them
- **Market Volume Regime** — adjusts conviction thresholds based on overall Solana DEX volume
- **Tiered Sizing** — flies on score, not flat entries

## Dependencies

- Python 3.11+
- [gmgn-cli](https://github.com/gmgn/cli) — GMGN API trading client
- `curl`, `jq` — for API interactions
- OpenAI API — for strategy optimization (GPT-5.5 / GPT-4)

## Quickstart

```bash
# Clone
git clone https://github.com/CRYPTOMAXI-Kitty/solana-memecoin-trading-bot.git
cd solana-memecoin-trading-bot

# Install gmgn-cli
# See: https://github.com/gmgn/cli

# Configure wallet (public address only — no private keys in code)
cp solana/config.py.example solana/config.py
# Edit config.py with your settings

# Run scanner
python solana/main.py
```

## Status

**Current:** Fleet paused pending capital replenishment after -93.5% drawdown cycle. Strategy improved with lessons from 11 Solana trades and 4 BSC trades. Actively seeking API credits to resume operations.

## License

MIT — see [LICENSE](LICENSE)
