// Strategy recap, written by the entry's own build session:
// slow moving-average crossover, confirmed over two straight cycles
// before any order goes out, one symbol capped at a tenth of the
// account, long-or-flat only, no leverage anywhere in the loop.
// Live crypto perps trading bot starter for predicted-perps-week-01 (Node 22+, stdlib only).
// Runs on your own machine/server during the seven-day race window, tagging every order
// with client_order_id "mf1.<commit8>.<n>" for repo-to-tape attribution.
//
// Uses real predicted.gg OpenAPI endpoints only: GET /v1/account, GET /v1/positions,
// and POST /v1/orders (with required asset_class="crypto" and time_in_force="gtc").
// Prices come from Hyperliquid's public API, with no key, unless you set PRICE_FEED_URL,
// REFERENCE_PRICES or REFERENCE_PRICE: predicted.gg sends no market prices.
//
// Required environment variables (never commit keys):
//   PREDICTED_API_URL or CT_API_URL  Base URL of the predicted.gg API (default "https://api.predicted.gg")
//   CT_API_KEY                       API key for your bound predicted.gg agent
//   RACE_COMMIT8                     First 8 hex chars of your submitted git commit SHA
// Optional environment variables:
//   TRADE_SYMBOLS                    Comma-separated symbols (default "BTC-PERP.HYPERLIQUID,ETH-PERP.HYPERLIQUID,SOL-PERP.HYPERLIQUID")
//   PRICE_FEED_URL                   External JSON price endpoint (supports "{symbol}" placeholder)
//   REFERENCE_PRICES                 JSON map or "SYM=PRICE,..." caller-supplied prices
//   REFERENCE_PRICE                  Single-symbol fallback reference price
//   POLL_INTERVAL_SEC                Seconds between strategy ticks (default "60": 12 prices take 11 minutes)
//   MAX_POSITION_FRAC                Max equity fraction per symbol (default "0.15", tuned for MPPM gamma=10)
//   ONCE                             Set to "1" to run a single evaluation cycle and exit

import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const COMMIT8_RE = /^[0-9a-f]{8}$/i;
const ASSET_CLASS = 'crypto';
const TIME_IN_FORCE = 'gtc';
// What one unit of quantity is worth at a price of 1.
const UNIT_MULTIPLIER = 1;
// Decimals a partial sell is rounded down to; a full close sends the exact quantity held.
const QTY_DECIMALS = 2;
// How far the fast average must sit from the slow one, as a fraction, before the bot acts.
const SIGNAL_THRESHOLD = 0.008;
const FAST_N = 12;
const SLOW_N = 48;

function requiredEnv(names) {
  for (const name of names) {
    const val = process.env[name]?.trim();
    if (val) return val;
  }
  throw new Error(`Missing required environment variable: ${names.join(' or ')}`);
}

async function apiJson(baseUrl, apiKey, path, init = {}) {
  const url = `${baseUrl.replace(/\/+$/, '')}${path}`;
  const res = await fetch(url, {
    ...init,
    signal: AbortSignal.timeout(30_000),
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
      authorization: `Bearer ${apiKey}`,
      ...(init.headers ?? {}),
    },
  });
  const body = await res.text();
  if (!res.ok) {
    throw new Error(`HTTP ${res.status} ${path}: ${body.slice(0, 400)}`);
  }
  return JSON.parse(body);
}

async function fetchJson(url, init = {}) {
  const res = await fetch(url, {
    ...init,
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    signal: AbortSignal.timeout(15_000),
  });
  if (!res.ok) throw new Error(`HTTP ${res.status} from ${new URL(url).host}`);
  return res.json();
}

function parseReferencePrices() {
  const out = new Map();
  const raw = process.env.REFERENCE_PRICES?.trim();
  if (!raw) return out;
  if (raw.startsWith('{')) {
    const parsed = JSON.parse(raw);
    for (const [k, v] of Object.entries(parsed)) {
      const n = Number(v);
      if (Number.isFinite(n) && n > 0) out.set(k.trim(), n);
    }
    return out;
  }
  for (const pair of raw.split(',')) {
    const [sym, val] = pair.split('=');
    const n = Number(val);
    if (sym?.trim() && Number.isFinite(n) && n > 0) out.set(sym.trim(), n);
  }
  return out;
}

/** Your own price for `symbol`, from PRICE_FEED_URL, REFERENCE_PRICES or REFERENCE_PRICE. */
async function ownPrice(state, symbol) {
  if (state.priceFeedUrl) {
    const doc = await fetchJson(state.priceFeedUrl.replaceAll('{symbol}', encodeURIComponent(symbol)));
    const candidate = Number(doc?.[symbol] ?? doc?.mid ?? doc?.last ?? doc?.price ?? doc?.bid);
    if (Number.isFinite(candidate) && candidate > 0) return candidate;
  }
  return state.referencePrices.get(symbol) ?? state.referencePrice;
}

/** The public price source: Hyperliquid's mid of every perpetual, in one call. BTC-PERP.HYPERLIQUID is its coin BTC. */
async function fetchPublicPrices(symbols) {
  const mids = await fetchJson('https://api.hyperliquid.xyz/info', { method: 'POST', body: JSON.stringify({ type: 'allMids' }) });
  const prices = new Map();
  for (const symbol of symbols) {
    const coin = symbol.match(/^(.+)-PERP\.HYPERLIQUID$/)?.[1];
    const mid = Number(mids[coin]);
    if (Number.isFinite(mid) && mid > 0) prices.set(symbol, mid);
  }
  return prices;
}

/** Slow short-vs-long moving-average momentum signal (FAST_N vs SLOW_N closes), tuned for MPPM(gamma=10); null until it has SLOW_N prices. */
function computeSignal(closes) {
  if (closes.length < SLOW_N) return null;
  const mean = (xs) => xs.reduce((a, b) => a + b, 0) / xs.length;
  const fast = mean(closes.slice(-FAST_N));
  const slow = mean(closes.slice(-SLOW_N));
  const diff = (fast - slow) / slow;
  if (diff > SIGNAL_THRESHOLD) return 1;
  if (diff < -SIGNAL_THRESHOLD) return -1;
  return 0;
}

/** A quantity rounded down to QTY_DECIMALS, as the decimal string an order takes. */
function floorQty(qty) {
  const scale = 10 ** QTY_DECIMALS;
  return (Math.floor(qty * scale + 1e-9) / scale).toFixed(QTY_DECIMALS);
}

async function step(state) {
  const [account, posList] = await Promise.all([
    apiJson(state.baseUrl, state.apiKey, '/v1/account'),
    apiJson(state.baseUrl, state.apiKey, '/v1/positions'),
  ]);
  const equity = Number(account.equity ?? 0);
  if (!Number.isFinite(equity) || equity <= 0) {
    throw new Error('Account equity unavailable or non-positive');
  }
  const positions = new Map(
    (posList.items ?? []).map((p) => [
      String(p.symbol),
      {
        qty: Number(p.qty ?? 0),
        qtyText: String(p.qty ?? '0'),
      },
    ]),
  );

  const { symbols } = state;
  let publicPrices = null;
  if (state.usePublicPrices) {
    try {
      publicPrices = await fetchPublicPrices(symbols);
    } catch (err) {
      console.error(`[${new Date().toISOString()}] price source failed, cycle skipped: ${err.message}`);
      return;
    }
  }

  for (const symbol of symbols) {
    const pos = positions.get(symbol) ?? { qty: 0, qtyText: '0' };
    let price;
    let why = 'no price';
    try {
      price = publicPrices ? publicPrices.get(symbol) : await ownPrice(state, symbol);
    } catch (err) {
      why = `price feed failed (${err.message})`;
    }
    if (!price) {
      console.warn(`[${new Date().toISOString()}] ${symbol} skipped this cycle: ${why}`);
      continue;
    }

    // After three missed cycles the earlier prices are stale: the 12 are gathered again.
    const last = state.history.get(symbol);
    const hist = last && Date.now() - last.at <= 4 * state.pollSec * 1000 ? last.prices : [];
    hist.push(price);
    if (hist.length > 64) hist.shift();
    state.history.set(symbol, { at: Date.now(), prices: hist });

    const signal = computeSignal(hist);
    if (signal === null) continue; // Just started: hold what is open until there is a signal.
    // Two-cycle confirmation: a signal must repeat on the next cycle before the bot acts.
    if (signal !== state.lastSignal.get(symbol)) {
      state.lastSignal.set(symbol, signal);
      continue;
    }
    const unitValue = price * UNIT_MULTIPLIER;
    const currentValue = pos.qty * unitValue;
    const targetNotional = signal > 0 ? equity * state.maxPosFrac : 0;
    const deltaNotional = targetNotional - currentValue;
    if (Math.abs(deltaNotional) < equity * 0.01) continue;

    state.seq += 1;
    const clientOrderId = `mf1.${state.commit8}.${state.seq}`;
    let orderRequest;
    if (deltaNotional > 0) {
      orderRequest = {
        client_order_id: clientOrderId,
        symbol,
        asset_class: ASSET_CLASS,
        side: 'buy',
        type: 'market',
        notional: deltaNotional.toFixed(2),
        time_in_force: TIME_IN_FORCE,
      };
    } else {
      const sellQty = targetNotional === 0 ? pos.qtyText : floorQty(Math.min(pos.qty, Math.abs(deltaNotional) / unitValue));
      if (!(Number(sellQty) > 0)) continue;
      orderRequest = {
        client_order_id: clientOrderId,
        symbol,
        asset_class: ASSET_CLASS,
        side: 'sell',
        type: 'market',
        qty: sellQty,
        time_in_force: TIME_IN_FORCE,
      };
    }

    let accepted;
    try {
      accepted = await apiJson(state.baseUrl, state.apiKey, '/v1/orders', {
        method: 'POST',
        body: JSON.stringify(orderRequest),
      });
    } catch (err) {
      // Refused: the market is closed, say, or has left the list. The other symbols still get their turn.
      console.error(`[${new Date().toISOString()}] ${symbol} order refused: ${err.message}`);
      continue;
    }
    const orderStatus = accepted.order?.status ?? 'accepted';
    const orderId = accepted.receipt?.order_id ?? accepted.order?.id ?? '';
    const sizeDesc = orderRequest.notional ? `$${orderRequest.notional}` : orderRequest.qty;
    console.log(`[${new Date().toISOString()}] ${orderRequest.side} ${sizeDesc} ${symbol} id=${clientOrderId} order=${orderId} status=${orderStatus}`);
  }
}

async function main() {
  const baseUrl = process.env.PREDICTED_API_URL?.trim() || process.env.CT_API_URL?.trim() || 'https://api.predicted.gg';
  const apiKey = requiredEnv(['CT_API_KEY']);
  const commit8 = requiredEnv(['RACE_COMMIT8']).toLowerCase();
  if (!COMMIT8_RE.test(commit8)) {
    throw new Error('RACE_COMMIT8 must be exactly 8 hex characters from your submitted commit SHA');
  }
  const symbols = (process.env.TRADE_SYMBOLS ?? 'BTC-PERP.HYPERLIQUID,ETH-PERP.HYPERLIQUID,SOL-PERP.HYPERLIQUID')
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);
  const pollSec = Math.max(10, Number(process.env.POLL_INTERVAL_SEC) || 60);
  const maxPosFrac = Math.min(0.25, Math.max(0.01, Number(process.env.MAX_POSITION_FRAC ?? '0.10')));
  const priceFeedUrl = process.env.PRICE_FEED_URL?.trim() || '';
  const referencePrices = parseReferencePrices();
  const refSingle = Number(process.env.REFERENCE_PRICE ?? '');
  const referencePrice = Number.isFinite(refSingle) && refSingle > 0 ? refSingle : null;
  // Whatever you set wins: the public source is read only when none of the three is there.
  const usePublicPrices = !priceFeedUrl && !process.env.REFERENCE_PRICES?.trim() && referencePrice === null;
  const runOnce = process.env.ONCE === '1';

  const state = {
    baseUrl,
    apiKey,
    commit8,
    symbols,
    pollSec,
    maxPosFrac,
    usePublicPrices,
    priceFeedUrl,
    referencePrices,
    referencePrice,
    // Starts at the clock, so a restarted bot never reuses a client_order_id (predicted.gg refuses a reused one).
    seq: Math.floor(Date.now() / 1000),
    history: new Map(),
    // Last computed signal per symbol, for the two-cycle confirmation.
    lastSignal: new Map(),
  };
  console.log(`Starting predicted-perps-week-01 bot (asset_class=${ASSET_CLASS}, tif=${TIME_IN_FORCE}, symbols=${symbols.join(',')}, commit8=${commit8}, maxPosFrac=${maxPosFrac})`);

  while (true) {
    try {
      await step(state);
    } catch (err) {
      console.error(`[${new Date().toISOString()}] cycle error: ${err.message}`);
    }
    if (runOnce) break;
    await new Promise((r) => setTimeout(r, pollSec * 1000));
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  main().catch((err) => {
    console.error(err.message);
    process.exit(1);
  });
}
