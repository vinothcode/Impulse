# NSE ORB Pro — Live WebSocket Edition

## Included
- Upstox MarketDataStreamerV3 WebSocket client (`full` mode)
- 15-minute opening range (09:15–09:29 IST)
- Completed 5-minute breakout confirmation
- Both 1-minute and 5-minute retest entry models
- VWAP, EMA20/EMA50, relative volume, swing structure, retest and heuristic supply/demand filters
- Risk-based quantity, SL, 1.5R and 2.5R targets
- Streamlit live scanner, per-symbol chart, diagnostics, CSV export
- Historical Upstox V3 candle backtest with next-bar-open entry and estimated transaction costs
- Automatic NSE equity instrument master download from Upstox JSON.GZ (no CSV upload)
- Optional current-session candle backfill, throttled to 3 REST requests/second
- Auto-refreshing dashboard (3-second refresh)
- No live order placement

## Windows setup
1. Install Python 3.12 (recommended).
2. Extract this folder.
3. Run `run_windows.bat`, or:

```bat
py -3.12 -m venv .venv
.venv\\Scripts\\activate
pip install -r requirements.txt
streamlit run app.py
```

## Connect Upstox
- Create a current Upstox access token through your own Upstox developer app.
- Enter your Upstox access token in the sidebar.
- The app downloads the current NSE equity instrument master automatically from Upstox's public JSON.GZ file.
- Choose symbols and press **Start WebSocket**.
- Enable current-session backfill to reconstruct the opening range when starting after 09:15. Backfill makes one REST request per selected stock, throttled to 3 requests/second.

The app keeps the token in Streamlit session memory and does not write it to source files. Do not share screenshots containing credentials.

## Important implementation notes
- Upstox V3 feed uses Protobuf; the official Python SDK handles decoding.
- `full` feed subscriptions have plan-dependent limits. The app chunks subscription requests but cannot override account limits.
- Live 1-minute candles are read from the V3 I1 feed where present; tick aggregation is a fallback and is marked best-effort by its implementation.
- If the current-session backfill fails or is disabled and you start after 09:15, the opening range is incomplete. Do not act on signals until a verified candle backfill is available.
- Supply/demand is a simple displacement-origin heuristic, not a guarantee of institutional orders.
- Backtest results depend on uploaded data quality. Costs are approximate and do not model all exchange charges, taxes, liquidity, impact, gaps, partial fills or queue position.
- This is a research and paper-trading tool, not investment advice or an order execution system.

## Historical backtesting
Select an NSE equity and date range in the Backtesting tab. The app fetches 1-minute candles directly from Upstox V3. Upstox minute history is available from January 2022, with a one-month maximum retrieval window per request; the app splits longer date ranges into smaller requests. The app uses a conservative 3 requests/second throttle.

## Streamlit integration
This project is already a Streamlit application. `app.py` is the dashboard entry point and includes Live Scanner, Backtesting, and Diagnostics tabs. To launch on Windows, double-click `START_STREAMLIT.bat`. It creates a local virtual environment, installs dependencies, and runs `streamlit run app.py`.

For manual launch:
```bash
python -m pip install -r requirements.txt
python -m streamlit run app.py
```
The app is intended to run locally on the same machine that holds the Upstox access token. Keep the token private.