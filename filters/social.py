"""
Social Verification Layer — checks X/Twitter for bot/scam patterns
before entering a position. A token with perfect on-chain but 100% bot social
is a whale exit, not a dip setup.
"""

import subprocess
import json
import logging
import re
from typing import Tuple

from strategy_engine.config import (
    SOCIAL_RED_FLAGS,
    SOCIAL_SCORE_BOT_ONLY,
    SOCIAL_SCORE_NO_COMMUNITY,
    SOCIAL_SCORE_ORGANIC,
)

log = logging.getLogger(__name__)


def search_twitter(query: str, limit: int = 15) -> list[dict]:
    """
    Search X/Twitter for mentions of a token.
    Uses xurl raw API (works on all tiers, unlike /search/recent which needs Basic).
    Strategy: search for the token name, get user IDs, pull their tweets.
    """
    results = []
    
    # Try searching for the token name/symbol
    # First, try the free search approach
    try:
        result = subprocess.run(
            ["xurl", "search", query, "-n", str(limit), "--auth", "oauth1"],
            capture_output=True, text=True, timeout=15
        )
        if result.returncode == 0:
            data = json.loads(result.stdout)
            for tweet in data.get("data", []):
                text = tweet.get("text", "")
                metrics = tweet.get("public_metrics", {})
                results.append({
                    "text": text,
                    "likes": metrics.get("like_count", 0),
                    "retweets": metrics.get("retweet_count", 0),
                    "author_id": tweet.get("author_id", ""),
                })
    except Exception as e:
        log.debug(f"xurl search failed (needs Basic tier, expected): {e}")
    
    return results


def check_social_quality(token_name: str, token_address: str) -> Tuple[bool, str, int]:
    """
    Check social quality for a token.
    
    Returns:
        (passed, reason, score_delta)
    """
    # Search for token name + "solana" or "pump"
    queries = [
        f"{token_name} solana",
        f"{token_name} memecoin",
        token_address[:8],
    ]
    
    all_tweets = []
    for q in queries[:2]:  # Limit to avoid rate issues
        tweets = search_twitter(q, limit=10)
        all_tweets.extend(tweets)
        if len(all_tweets) >= 10:
            break
    
    if not all_tweets:
        return True, "🟡 No X data (API tier or rate limit) — passing through", 0
    
    # Analyze tweet content for red flags
    red_flag_count = 0
    organic_count = 0
    bot_count = 0
    
    for tweet in all_tweets:
        text = tweet["text"].lower()
        
        # Check for red flag patterns
        for flag in SOCIAL_RED_FLAGS:
            if flag in text:
                red_flag_count += 1
                break
        
        # Check for organic signals (questions, discussion, news)
        organic_signals = ["?", "partner", "launch", "update", "building", "community", "announce"]
        if any(s in text for s in organic_signals):
            organic_count += 1
        
        # Bot indicators: very low engagement despite many tweets
        if tweet["likes"] == 0 and tweet["retweets"] == 0:
            bot_count += 1
    
    total = len(all_tweets)
    bot_ratio = bot_count / max(total, 1)
    red_flag_ratio = red_flag_count / max(total, 1)
    
    # Decision logic
    if red_flag_ratio > 0.5:
        # More than 50% of tweets are scam/bot patterns
        return False, (
            f"🛑 {red_flag_count}/{total} tweets are scam patterns "
            f"('airdrop is live', 'claim now', etc.) — HARD SKIP"
        ), SOCIAL_SCORE_BOT_ONLY
    
    if bot_ratio > 0.8 and organic_count == 0:
        # 80%+ bot tweets with zero organic
        return True, (
            f"🟡 {bot_count}/{total} appear to be bot posts — "
            f"no organic discussion found. Downgrade to flyer only."
        ), SOCIAL_SCORE_NO_COMMUNITY
    
    if organic_count >= 2:
        # Found real community discussion
        return True, (
            f"🟢 {organic_count} organic posts found — real community activity"
        ), SOCIAL_SCORE_ORGANIC
    
    return True, f"⚪ Social check neutral ({total} tweets, {organic_count} organic)", 5


if __name__ == "__main__":
    # Quick test
    passed, reason, score = check_social_quality("THREE", "FeMbDoX7R1Psc4GEcvJdsbNbZA3bfztcyDCatJVJpump")
    print(f"Passed: {passed} | Score: {score}")
    print(f"Reason: {reason}")
