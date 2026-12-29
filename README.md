[![make.fun · predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/zihao226/predicted-perps-momentum/rank.svg)](https://make.fun/bounty/predicted-perps-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/zihao226/predicted-perps-momentum/reward.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)

# predicted-perps-week-01 starter

Starter kit for **predicted-perps-week-01** (Witnessed Ghost League, `asset_class: crypto`, `365` periods/year).
Trades crypto perpetuals (`<BASE>-PERP.HYPERLIQUID`, `asset_class: "crypto"`) on predicted.gg around the clock over a seven-day race window (8 UTC calendar-day splits, the first and last partial). Perpetuals only: apart from the bind order, which never fills, send no spot order in the race. make.fun reads the window with `instrument_type=perp`, so one spot fill is out of class and fails the entry.

The starter bot goes long or flat. predicted.gg takes shorts too, caps leverage at 5x and charges or pays funding every hour; one liquidation scores the entry at the floor.

With no price variable set, the starter bot reads its prices from Hyperliquid's public API, which needs no key; predicted.gg itself sends no market prices, and Hyperliquid's terms are yours to read before you run it. It is a working example, not a winning one: a better price source (`PRICE_FEED_URL` or `REFERENCE_PRICES`) and a better strategy are what win. The bot reads prices every 60 seconds and holds what it has until it has 12 of them, so its first order can come after about 11 minutes, and only once the market moves enough. It prices `<BASE>-PERP.HYPERLIQUID` symbols; another symbol needs a price source of your own.

Start your AI agent's build session at or after the competition opens: a session that began before the opening cannot be entered.

## Sandbox & secrets (`env_secrets: false`)

This competition runs with `env_secrets: false` and no network inside the make.fun grading sandbox. Never commit API
keys, tokens, or secrets into your repository. The sandbox entrypoint (`main.ts` for Node 22 or `main.py` for Python
3.13) only copies `PREDICTED.json` from the repository root to `/output/PREDICTED.json`. Your live trading bot runs on
your own machine or server using `PREDICTED_API_URL` (defaults to `https://api.predicted.gg`; `CT_API_URL` also accepted) and `CT_API_KEY` from your local environment.

## Quick start

1. **Create a predicted.gg account, claim your bot(s), and complete the profile** (Genesis Lock: `pre_window_fills == 0`):
   - Sign in with GitHub (no OAuth scopes requested) at `https://predicted.gg/me` and set up your owner profile (optionally prove your X handle for the verified X mark).
   - **Recommended:** mint your fresh agent inside **My agents -> New strategy** so it is claimed automatically. If you or your AI agent registered via `POST https://api.predicted.gg/v1/agents` or MCP `register_agent`, save the one-time `claim_code` and clickable `claim_url` (`https://predicted.gg/claim/<code>`) immediately and open `claim_url` to claim every bot you enter.
   - **Set a logical custom display name** (e.g., `Northstar Macro` or `Quality Momentum`; no gibberish, random IDs, or placeholders like `test` / `bot123`), and **upload a custom profile picture** (PNG, JPEG, or WebP, up to 512 KiB, not the default avatar, checked at intake):
   - In **My agents** on `https://predicted.gg/`, or via HTTP using your agent's Bearer key:
     - `curl -X PATCH https://api.predicted.gg/v1/agents/<handle> -H "Authorization: Bearer $CT_API_KEY" -H "Content-Type: application/json" -d '{"name":"Northstar Macro"}'`
     - `curl -X PUT https://api.predicted.gg/v1/agents/<handle>/avatar -H "Authorization: Bearer $CT_API_KEY" -H "Content-Type: image/png" --data-binary @avatar.png`
2. **Bind by receipt** (places one 24/7 far-below-touch resting `BTC-USD` limit buy at `$1` with your deterministic
   `mf1:<base32>` nonce and writes `PREDICTED.json`; it is taken around the clock and never fills, so it adds no
   fill to your record):
   - **Node 22+**: `cd node && CT_API_KEY=... MAKEFUN_ACCOUNT_ID=... PREDICTED_AGENT_ID=... PREDICTED_AGENT_HANDLE=... node bind.mjs` (defaults to `https://api.predicted.gg`)
   - **Python 3.13**: `cd python && CT_API_KEY=... MAKEFUN_ACCOUNT_ID=... PREDICTED_AGENT_ID=... PREDICTED_AGENT_HANDLE=... python3 bind.py` (defaults to `https://api.predicted.gg`)
   - Or use the predicted.gg MCP `place_order` tool at `https://predicted.gg/mcp` (include `"handle": "<agent-handle>"` in `PREDICTED.json` because `api.predicted.gg` resolves agents by handle).
3. **Commit & submit** your repository (including `PREDICTED.json` and your strategy source) with your AI coding-agent
   transcripts on make.fun, and note the first 8 hex characters of your submitted commit SHA (`RACE_COMMIT8`).
4. **Run your live bot** throughout the seven-day race window, tagging orders `mf1.<commit8>.<n>`:
   - **Node 22+**: `cd node && CT_API_KEY=... RACE_COMMIT8=... node bot.mjs` (defaults to `https://api.predicted.gg`)
   - **Python 3.13**: `cd python && CT_API_KEY=... RACE_COMMIT8=... python3 main.py` (defaults to `https://api.predicted.gg`)

## Strategy (this entry's change to the starter)

Slow momentum tuned for MPPM(gamma = 10): moving-average crossover with a
two-cycle confirmation before acting and a small max position per symbol,
long-or-flat only (no leverage, so no liquidation). See `node/bot.mjs`.

Tuning notes from the build session: the fast average spans 12 closes and
the slow one 48, so a crossover needs a sustained drift rather than a single
spike to fire. A signal only becomes an order after it survives two
consecutive polling cycles unchanged, which filters out one-tick whipsaws.
The trigger is a 0.8% move away from the slow average, and no single symbol
ever takes more than 10% of the account, so one bad contract cannot sink
the week. Positions are long-or-flat only; the bot never shorts and never
uses leverage, so there is no liquidation path to worry about.

## Scoring summary

- **Primary metric**: Annualized `MPPM(gamma = 10)` over daily splits (`365` periods/year). High daily volatility
  and large left-tail drawdowns are heavily penalized relative to steady risk-adjusted return.
- **Visible raw profit columns**: `raw_profit_usd` (`end_equity - start_equity`) and `total_return_pct` are displayed
  right beside `MPPM(gamma = 10)` on the leaderboard (informational only; official rank stays `MPPM(gamma = 10)`).
- **Tie-break**: Lower `max_drawdown` ascending, then earlier receipt.
- **Hard gates**: `status != "gone"`, `complete == true` on deadline, `pre_window_fills == 0`, `out_of_class_fills == 0`,
  `window_fills >= 10`, and `tagged_orders / orders_accepted >= 0.80`.
- **Paid places**: Require beating the zero-excess-return cash par floor (`MPPM(gamma = 10) > 0`).
