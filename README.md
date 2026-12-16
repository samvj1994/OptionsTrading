# Option Trade Analyzer

A local dashboard for NIFTY and SENSEX. All market data shown—underlying price, expiry, option-chain OI, and the rolling 5-minute OI comparison—comes from SAHI only. While the dashboard is open, its market view refreshes every five minutes. The NSE holiday calendar is shown for session planning; verify BSE notices separately for SENSEX.

## P&L and Journal

The **P&L** tab is for today's SAHI F&O orders, executions, open positions, realized P&L, and contract-note charges. It refreshes every five minutes. SAHI provides order history for the current day; its API does not provide the app with a full historical order archive. The dashboard never places, changes, or cancels orders.

The separate **Journal** tab analyzes closed trade cycles captured while this dashboard is running. Choose a day, month, or year to review net/gross P&L, win rate, profit factor, expectancy, maximum drawdown, average holding time, plan adherence, setup performance, tagged execution mistakes, and lessons. Tables show session summaries and captured trade cycles; pie charts show win/loss outcomes and mistake-tag frequency. These behavioral patterns describe the journaled sample and do not establish that a mistake caused a particular result.

The app saves captured closed cycles, review notes, and entered charges to `.dashboard_data/journal.sqlite3` on this computer. The local archive starts when the updated app first captures a cycle; it cannot backfill earlier trades through SAHI's daily order-list endpoint. Reviews let you record setup, entry trigger, emotions, exit reason, mistake tag, plan adherence, and a lesson. Stop and target inputs are not required. Charges are entered from the contract note because SAHI's documented APIs do not return charge totals. Delete `.dashboard_data/` to remove this local archive, notes, and charges.

The trade-cycle P&L is reconstructed from individual SAHI fills and may not represent positions carried across sessions. SAHI's realized P&L from the positions endpoint remains the account-level figure; unrealized mark-to-market and contract-note charges are not returned by the documented API.

## Holiday calendar

The dashboard loads NSE India's official live cash-market holiday calendar from `https://www.nseindia.com/api/holiday-master?type=trading`. It lists upcoming sessions and holidays for planning in the P&L tab. The calendar is NSE's; BSE SENSEX closure dates can differ, so confirm BSE notices separately before trading SENSEX. If the official feed is unavailable, the dashboard warns rather than pretending the holiday list is current.

The Market & OI view uses one combined card per index so the expiry/spot, option positioning, and CE/PE strike setups are visible together instead of repeating the same index in separate cards. Each side shows the full-chain highest-OI strike and OI, the largest strike-level 5-minute OI build, and net chain OI change alongside its candidate. Highest OI and 5-minute OI build are context only; they are not the candidate recommendation.

The card's expiry selector is populated from SAHI's available upcoming expiries; the nearest expiry is selected by default. Changing an expiry fetches that index's chain for the selected date. Strike candidates are strictly limited to an inclusive ±500 index points from spot for NIFTY and ±1,000 points for SENSEX. The top candidate and up to two alternatives are ranked only from contracts within that index's selected-expiry range; the card displays the configured range. OI changes use the closest in-memory SAHI snapshot to 5 minutes earlier. The bounded snapshot window is never written to disk and is cleared when the server restarts. A full comparison appears after enough snapshots have been collected, and net change compares strikes present in both snapshots.

The market screen is designed for a quick scan: NIFTY and SENSEX appear side by side, with spot, expiry, highest-OI strikes, 5-minute OI changes, the leading CE/PE strike, its latest premium, and a concise status/timing explanation. The screen refreshes every five minutes; OI positioning is compared over a rolling 5-minute window. Research scores and detailed factor weights remain internal to candidate ranking and are not shown on the main screen. If the system is waiting, it shows the first blocking check and when to reassess.

Each index card also shows 14-period RSI calculated from the latest complete 5-minute and 15-minute underlying candles, with their timestamps. Its expandable Fibonacci daily pivot levels use the previous trading session's high, low, and close: pivot, R1–R3, and S1–S3. Levels are unavailable when prior-session candle data is missing. Synthetic preview figures are labeled and are not live market data.

The internal relative ranking considers premium movement, 5- and 15-minute trend alignment, volume, bid/ask spread, absolute OI concentration, 5-minute OI change, IV level/change, and option Greeks (including delta and theta). Trend checks use EMA, VWAP, RSI, Supertrend, recent index movement, and opening-range/recent-swing breaks. Candidates are compared only with nearby strikes for the selected expiry; the score is not a probability of profit. The default absolute-delta range is 0.45–0.70, and the bid/ask spread rejection limit is configurable as `OI_MAX_BID_ASK_SPREAD_PERCENT` (default 2%). Weights are configurable through `OI_SCORE_WEIGHT_*` and must total 100. Missing inputs reduce the available scoring weight and remain visible in the candidate details.

The screen identifies a leading scan candidate and keeps it in **WAIT / CHECK GATES** when market data is stale or incomplete, the live spread is unavailable/too wide, the required trend checks do not align, or 5-minute premium confirmation is missing. It does not require you to enter a stop or target, and it never places orders. High OI is a liquidity/positioning measure, not proof of direction or volatility; IV and observed premium movement are shown separately. Neither the relative score nor an aligned scan is a success probability or a validated strategy. Verify the live contract and your own risk plan before acting.

## Run

### Before you start

- Install Git if you plan to clone the repository; downloading the ZIP works too.
- Install Python 3.11 or newer. Check with `python3 --version` (Windows: `py --version`). On first start, the Python launcher creates a private `.venv` environment and installs Streamlit, the Python interface framework. You do not need to install it by hand.
- Have an internet connection on first start to install Streamlit and the SAHI SDK, and for live market data from SAHI and the NSE holiday calendar. Synthetic preview mode works without API credentials after setup.
- Use a modern web browser. The dashboard is served only on your computer at `http://127.0.0.1:8000`; choose another free port with `PORT` if 8000 is already in use.
- SAHI API access is optional for opening the dashboard, but required for live market and account data. Create a SAHI API key with the required read scopes first; the [Connect SAHI](#connect-sahi) section explains the local `.env` setup. Without credentials, run the synthetic preview to explore the interface.

### Quick start

After the prerequisites are ready, clone the repository and start it directly with Python.

```console
git clone https://github.com/samvj1994/OptionsTrading.git
cd OptionsTrading
python3 run_dashboard.py
```

On Windows, run `py -3 run_dashboard.py`.

Open <http://127.0.0.1:8000>. To stop it manually, run `python3 run_dashboard.py --stop` (Windows: `py -3 run_dashboard.py --stop`). If port 8000 is already in use, set `PORT` to another port before starting (for example, `PORT=8001 python3 run_dashboard.py` on macOS/Linux).

On macOS, install an automatic weekday 9:00 AM start and 4:00 PM stop (local Mac time) with `python3 schedule_dashboard.py install`. This uses two native `launchd` jobs; no shell scripts are added. The first start happens at the next scheduled time, and the dashboard does not start immediately during installation. Remove the schedule with `python3 schedule_dashboard.py remove`. Windows users can create Task Scheduler actions to run `py -3 C:\path\to\OptionsTrading\run_dashboard.py` at 9 AM and append `--stop` to the 4 PM action.

The local dashboard starts without SAHI credentials, but live market and account data require SAHI API credentials. Follow [Connect SAHI](#connect-sahi) to configure them. The dashboard stays available outside market hours and refreshes its market view every five minutes while open.

To see the interface without credentials or outside market hours, start the clearly labeled synthetic preview (not market data or trading signals):

```console
python3 run_dashboard.py --preview
```

On Windows, run `py -3 run_dashboard.py --preview`. Preview mode affects only `/api/oi`; it does not contact SAHI for option data. The banner labels all example values as synthetic and disables live contract links. Stop the preview server and start normally to return to the real SAHI feed.

The dashboard interface, market-data processing, and local journal are written in Python. Streamlit renders the Python interface in your browser; Certifi provides trusted TLS roots for secure API connections.

## SMC market structure research

The Market & OI cards include a Smart Money Concepts research panel calculated from the same completed SAHI 5-minute OHLCV candles used by the dashboard. The independent [`smc_engine.py`](./smc_engine.py) module confirms internal and major swings only after the configured right-side candles exist, then derives HH/HL/LH/LL labels, BOS, CHoCH, liquidity levels and sweeps, displacement scores, three-candle FVGs, qualifying order blocks, premium/discount dealing ranges, 15-minute alignment, and conservative continuation setups. It does not use future candles for a historical decision and the currently forming candle is excluded.

The panel is intentionally fail-closed: a sweep, high OI, FVG, premium/discount location, or score alone does not create an entry. All levels are OHLCV-derived research context, not institutional order-flow proof or a probability of winning. Annotation layers can be toggled per index. Thresholds can be passed to `smc_engine.analyze()` for replay or research; the default profile is 2/2 internal pivots and 4/4 major pivots.

Run the deterministic engine tests with:

```console
python3 -m unittest test_smc_engine.py
```

The included backtest processes candles chronologically and assumes the stop is hit first when stop and target share a candle; brokerage and slippage should be added before using it for research with a real account.

## Connect SAHI

Create a SAHI API key from the SAHI API Dashboard with `marketdata.read`, `orders.read`, and `positions.read` scopes. Use a TOTP key if the dashboard will run unattended.

1. In the dashboard folder, copy `.env.example` to a new file named `.env`.
2. In `.env`, fill in:
   - `SAHI_KEY_ID` with the `pk_...` key id.
   - `SAHI_API_SECRET` with the `sahi_sk_...` secret shown once at creation.
   - `SAHI_TOTP_SECRET` optionally, for an unattended TOTP key.
3. Save `.env`, stop the server with `python3 run_dashboard.py --stop` (or `py -3 run_dashboard.py --stop` on Windows), then start it again with `python3 run_dashboard.py` (or `py -3 run_dashboard.py` on Windows).

The server obtains and keeps the SAHI access token locally, then reads SAHI's scrip master, expiry list, option chain, quotes, and candles for each index. The dashboard reports the highest-OI strike separately from the multi-factor strike rankings. If SAHI credentials are absent or SAHI rejects a request, the dashboard reports an error instead of using another provider. The dashboard also reads account trade data for the P&L tab; it never places, modifies, or cancels orders.

`.env` is ignored by Git. Keep API keys, secrets, TOTP codes, and QR codes private; never put them in browser code or send them in chat.

See [SAHI's official API documentation](https://docs.sahi.com/) for current authentication, market-data, portfolio, and order-read details.
