from __future__ import annotations
import time, io
from datetime import datetime
from zoneinfo import ZoneInfo
import pandas as pd
import streamlit as st
import plotly.graph_objects as go
from streamlit_autorefresh import st_autorefresh
from orb_core import Config, build_signal, backtest_one, clean_ohlcv
from live_feed import LiveFeedManager
from upstox_data import backfill_current_session

IST=ZoneInfo('Asia/Kolkata')
st.set_page_config(page_title='NSE ORB Pro Live',page_icon='📈',layout='wide')
st.title('📈 NSE ORB Pro — Live WebSocket Scanner')
st.caption('15-minute opening range • 5-minute breakout confirmation • 1-minute / 5-minute retest entries • NSE equities')

with st.sidebar:
    st.header('Connection')
    token=st.text_input('Upstox access token',type='password',help='Used in memory for this session; do not paste it into source code.')
    uploaded=st.file_uploader('Upload Upstox instrument-master CSV',type=['csv'])
    master_path=st.text_input('Or instrument-master CSV path',value='complete.csv')
    symbol_filter=st.text_area('Symbols (optional; comma separated)',value='RELIANCE,SBIN,ICICIBANK,TCS,INFY')
    max_symbols=st.number_input('Maximum subscribed stocks',min_value=1,max_value=1500,value=100,step=25)
    backfill=st.checkbox('Backfill current-session 1-minute candles on start',value=True,help='Uses one REST request per stock, throttled to 3 requests/second, before starting WebSocket.')
    st.divider();st.header('Signal settings')
    risk=st.number_input('Risk per trade (₹)',min_value=50,max_value=50000,value=250,step=50)
    relvol=st.number_input('Minimum relative volume',min_value=1.0,max_value=5.0,value=1.25,step=0.05)
    retest=st.number_input('Retest tolerance (%)',min_value=0.05,max_value=1.0,value=0.25,step=0.05)/100
    st.caption('All signals are advisory. No order placement is enabled.')

cfg=Config(risk_per_trade=float(risk),relative_volume_min=float(relvol),retest_tolerance_pct=float(retest))

def load_universe(file_obj,path):
    raw=pd.read_csv(file_obj if file_obj is not None else path,low_memory=False)
    cols={c.lower().strip():c for c in raw.columns}
    def col(*names):
        for n in names:
            if n in cols:return cols[n]
        return None
    k=col('instrument_key','instrumentkey','instrument_token');s=col('trading_symbol','tradingsymbol','symbol','short_name')
    seg=col('segment','exchange_segment');typ=col('instrument_type','instrumenttype','type')
    if not k or not s:raise ValueError(f'Instrument key / symbol columns not found. Columns: {list(raw.columns)}')
    mask=raw[k].astype(str).str.startswith('NSE_EQ|')
    if seg:mask &= raw[seg].astype(str).str.upper().str.contains('NSE_EQ|NSE',regex=True)
    if typ:mask &= raw[typ].astype(str).str.upper().isin(['EQ','EQUITY','NA',''])
    u=pd.DataFrame({'instrument_key':raw.loc[mask,k].astype(str),'symbol':raw.loc[mask,s].astype(str)})
    u=u.drop_duplicates('symbol').sort_values('symbol')
    if symbol_filter.strip():
        wanted={x.strip().upper() for x in symbol_filter.split(',') if x.strip()}
        u=u[u.symbol.str.upper().isin(wanted)]
    return u.head(int(max_symbols)).reset_index(drop=True)

live_tab,bt_tab,diag_tab=st.tabs(['Live Scanner','Backtesting','Diagnostics & Method'])
with live_tab:
    st_autorefresh(interval=3000,key='orb_live_autorefresh')
    c1,c2,c3=st.columns([1,1,2])
    start=c1.button('▶ Start WebSocket',type='primary',use_container_width=True)
    stop=c2.button('■ Stop feed',use_container_width=True)
    refresh=c3.button('↻ Refresh dashboard',use_container_width=True)
    if start:
        try:
            if not token:st.error('Enter Upstox access token.');st.stop()
            u=load_universe(uploaded,master_path)
            if u.empty:st.error('No NSE_EQ instruments matched. Check master file and symbol filter.');st.stop()
            h=str(hash(tuple(u.instrument_key.tolist())))
            manager=LiveFeedManager(token,u,'full')
            if backfill:
                with st.spinner('Backfilling current-session candles (throttled to 3 requests/second)…'):
                    seed,backfill_errors=backfill_current_session(token,u)
                    with manager.lock:
                        for key,df_seed in seed.items():
                            manager.bars[key]={ts:row for ts,row in df_seed.to_dict(orient='index').items()}
                    if backfill_errors:st.warning(f'Backfill completed with {len(backfill_errors)} errors; see diagnostics after feed starts.')
                    manager.errors.extend(backfill_errors[:100])
            manager.start();st.session_state['orb_manager']=manager;st.session_state['orb_universe']=u
            st.success(f'Start requested for {len(u)} instruments. Current-session backfill: {len(seed) if backfill else 0} symbols.')
        except Exception as e:st.error(f'Cannot start feed: {e}')
    manager=st.session_state.get('orb_manager')
    if stop and manager:manager.stop();st.info('Feed stop requested.')
    if manager:
        bars,latest,status,errors,last_msg=manager.snapshot()
        a,b,c,d=st.columns(4)
        a.metric('Feed status',status)
        b.metric('Subscribed',len(manager.key_to_symbol))
        c.metric('Symbols with bars',len(bars))
        d.metric('Last update',last_msg.strftime('%H:%M:%S') if last_msg is not None else '—')
        if not bars:st.info('Waiting for market ticks. Ensure the NSE session is open and your access token is valid.')
        rows=[]
        for key,df in bars.items():
            sym=manager.key_to_symbol.get(key,key)
            # Ignore currently forming minute bar to avoid intrabar signals.
            if not df.empty:
                now=pd.Timestamp.now(tz=IST).floor('min')
                df=df[df.index<now]
            if len(df)<60:continue
            for tf in ('1m','5m'):
                sig=build_signal(df,sym,cfg,tf)
                if sig:rows.append({'instrument_key':key,**sig})
        result=pd.DataFrame(rows)
        if not result.empty:
            sigs=result[result.signal.isin(['BUY','SELL'])]
            buys=int((sigs.signal=='BUY').sum());sells=int((sigs.signal=='SELL').sum())
            a,b,c=st.columns(3);a.metric('BUY setups',buys);b.metric('SELL setups',sells);c.metric('Watch / wait',int((result.signal.isin(['WATCH','WAIT'])).sum()))
            st.subheader('Confirmed setups')
            cols=['symbol','entry_tf','signal','price','entry','sl','target1','target2','quantity','score','rel_volume','reason']
            st.dataframe(sigs[[x for x in cols if x in sigs]].sort_values('score',ascending=False),use_container_width=True,hide_index=True)
            st.subheader('Watchlist / no-trade')
            watch=result[result.signal.isin(['WATCH','WAIT'])]
            st.dataframe(watch[[x for x in ['symbol','entry_tf','signal','price','orh','orl','score','reason'] if x in watch]],use_container_width=True,hide_index=True)
            st.download_button('Download live scan CSV',result.to_csv(index=False).encode(),file_name='orb_live_scan.csv',mime='text/csv')
            choices=result.symbol.astype(str)+' · '+result.entry_tf.astype(str)
            selected=st.selectbox('Inspect stock',choices.tolist())
            chosen=result.iloc[choices.tolist().index(selected)]
            st.json(chosen.drop(labels=['instrument_key'],errors='ignore').to_dict())
            k=chosen.instrument_key
            chart=bars.get(k)
            if chart is not None and not chart.empty:
                fig=go.Figure(data=[go.Candlestick(x=chart.index,open=chart.open,high=chart.high,low=chart.low,close=chart.close,name=selected)])
                if pd.notna(chosen.get('orh')):fig.add_hline(y=float(chosen.orh),line_dash='dash',annotation_text='ORH')
                if pd.notna(chosen.get('orl')):fig.add_hline(y=float(chosen.orl),line_dash='dash',annotation_text='ORL')
                fig.update_layout(height=480,xaxis_rangeslider_visible=False,title=f'{selected} — 1-minute candles')
                st.plotly_chart(fig,use_container_width=True)
        else:st.warning('No eligible symbols yet. Need 60 completed 1-minute bars and a complete 09:15–09:29 opening range.')
        if errors:
            with st.expander(f'Feed diagnostics ({len(errors)})'):st.text('\n'.join(errors[-30:]))
        st.caption('The dashboard refresh button reruns the view. WebSocket callbacks continue in the background while this Streamlit process remains running.')
    else:
        st.info('Upload the Upstox instrument master, enter your token and press Start WebSocket. For an ORB session, start before 09:15 IST.')

with bt_tab:
    st.subheader('Historical ORB backtest')
    st.write('Upload 1-minute OHLCV candles. Required: timestamp, open, high, low, close, volume. Include multiple trading days for useful statistics.')
    f=st.file_uploader('Historical 1-minute CSV',type=['csv'],key='backtest_csv')
    symbol=st.text_input('Symbol for report',value='RELIANCE')
    entry_tf=st.radio('Entry model',['1m','5m'],horizontal=True)
    cost=st.number_input('Estimated round-trip costs + slippage (basis points)',min_value=0.0,max_value=100.0,value=11.0,step=1.0)
    if f and st.button('Run historical backtest',type='primary'):
        try:
            raw=pd.read_csv(f);raw.columns=[c.lower().strip() for c in raw.columns]
            if 'timestamp' not in raw:raise ValueError('CSV needs timestamp column')
            ts=pd.to_datetime(raw.timestamp,errors='coerce')
            ts=ts.dt.tz_localize(IST) if ts.dt.tz is None else ts.dt.tz_convert(IST)
            raw['timestamp']=ts
            df=clean_ohlcv(raw.set_index('timestamp'))
            trades=backtest_one(df,symbol,cfg,entry_tf,cost_bps=float(cost),slippage_bps=0)
            if trades.empty:st.warning('No trades. Confirm data includes complete 09:15–09:29 bars and multiple sessions.')
            else:
                wins=trades[trades.pnl>0];losses=trades[trades.pnl<0]
                gross_win=wins.pnl.sum();gross_loss=abs(losses.pnl.sum())
                a,b,c,d=st.columns(4);a.metric('Trades',len(trades));b.metric('Win rate',f'{len(wins)/len(trades):.1%}');c.metric('Net P&L',f"₹{trades.pnl.sum():,.2f}");d.metric('Profit factor',f'{gross_win/gross_loss:.2f}' if gross_loss else '∞')
                trades['equity']=trades.pnl.cumsum()
                fig=go.Figure(go.Scatter(x=trades.exit_time,y=trades.equity,mode='lines+markers',name='Net equity'))
                fig.update_layout(title='Backtest equity curve (after estimated costs)',height=380,xaxis_title='Exit time',yaxis_title='₹')
                st.plotly_chart(fig,use_container_width=True)
                st.dataframe(trades,use_container_width=True,hide_index=True)
                st.download_button('Download backtest CSV',trades.to_csv(index=False).encode(),file_name='orb_backtest.csv',mime='text/csv')
        except Exception as e:st.error(f'Backtest failed: {e}')

with diag_tab:
    st.subheader('How the live engine works')
    st.markdown('''
- **Feed:** official Upstox `MarketDataStreamerV3` SDK, `full` mode, with reconnect enabled. The SDK decodes the V3 protobuf feed.
- **Refresh:** dashboard view auto-refreshes every 3 seconds while the app is open.
- **Backfill:** optional current-session 1-minute candles are fetched once per symbol, throttled to 3 requests/second, so the opening range can be recovered when starting after the open.
- **Subscriptions:** instrument keys are chunked into groups of 500; Full-mode total subscription limits still apply to your Upstox plan.
- **Opening range:** first fifteen complete 1-minute bars, 09:15–09:29 IST. ORH = highest high; ORL = lowest low.
- **Breakout:** a completed 5-minute candle must close above ORH or below ORL.
- **Entry:** selected 1-minute or 5-minute candle must retest the breakout boundary and close back on the breakout side.
- **Filters:** VWAP, EMA20/EMA50 alignment, relative volume, higher-low/lower-high swing structure, retest and nearby supply/demand zone.
- **Risk:** quantity = floor(risk budget / entry-to-stop distance); targets use 1.5R and 2.5R.
- **Zones:** supply/demand are candle-displacement heuristics, not institutional order-flow identification.
- **Backtest:** signal evaluated on completed bars, entry at next bar open; stop is assumed to execute first if stop and target are both touched in one candle. Estimated costs are configurable.
''')
    st.warning('Important: Start the feed before 09:15 IST. If the app starts later, it cannot reconstruct the opening range from ticks received after startup. Use a historical/intraday candle backfill before trading if you start late. This build does not automatically place, modify or cancel orders. Paper-test and independently verify all fills, charges and market data.')
    st.markdown('**Official references:** [Upstox Market Data Feed V3](https://upstox.com/developer/api-documentation/v3/get-market-data-feed/) · [Upstox Python SDK](https://github.com/upstox/upstox-python)')
