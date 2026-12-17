from __future__ import annotations
import time, io
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import pandas as pd
import streamlit as st
import plotly.graph_objects as go
from orb_core import Config, build_signal, build_open_extreme_signal, backtest_one, backtest_open_extreme, clean_ohlcv
from live_feed import LiveFeedManager
from upstox_data import backfill_current_session, fetch_nse_equity_universe, fetch_historical_candles

IST=ZoneInfo('Asia/Kolkata')
st.set_page_config(page_title='NSE ORB Pro Live',page_icon='📈',layout='wide')
st.title('📈 NSE ORB Pro — Live WebSocket Scanner')
st.caption('15-minute opening range • 5-minute breakout confirmation • 1-minute / 5-minute retest entries • NSE equities')

with st.sidebar:
    st.header('Connection')
    token=st.text_input('Upstox access token',type='password',help='Used in memory for this session; do not paste it into source code.')
    symbol_filter=st.text_area('Symbols (optional; comma separated)',value='RELIANCE,SBIN,ICICIBANK,TCS,INFY')
    max_symbols=st.number_input('Maximum subscribed stocks',min_value=1,max_value=1500,value=100,step=25)
    backfill=st.checkbox('Backfill current-session 1-minute candles on start',value=True,help='Uses one REST request per stock, throttled to 3 requests/second, before starting WebSocket.')
    st.divider();st.header('Signal settings')
    risk=st.number_input('Risk per trade (₹)',min_value=50,max_value=50000,value=250,step=50)
    relvol=st.number_input('Minimum relative volume',min_value=1.0,max_value=5.0,value=1.25,step=0.05)
    retest=st.number_input('Retest tolerance (%)',min_value=0.05,max_value=1.0,value=0.25,step=0.05)/100
    st.caption('All signals are advisory. No order placement is enabled.')

cfg=Config(risk_per_trade=float(risk),relative_volume_min=float(relvol),retest_tolerance_pct=float(retest))

@st.cache_data(ttl=21600,show_spinner=False)
def load_nse_master():
    return fetch_nse_equity_universe()

def load_universe():
    u=load_nse_master().copy()
    if symbol_filter.strip():
        wanted={x.strip().upper() for x in symbol_filter.split(',') if x.strip()}
        u=u[u.symbol.str.upper().isin(wanted)]
    return u.head(int(max_symbols)).reset_index(drop=True)

live_tab,bt_tab,diag_tab=st.tabs(['Live Scanner','Backtesting','Diagnostics & Method'])
with live_tab:
    c1,c2,c3=st.columns([1,1,2])
    start=c1.button('▶ Start WebSocket',type='primary',use_container_width=True)
    stop=c2.button('■ Stop feed',use_container_width=True)
    refresh=c3.button('↻ Refresh dashboard',use_container_width=True)
    if start:
        try:
            if not token:st.error('Enter Upstox access token.');st.stop()
            with st.spinner('Downloading latest NSE equity instrument master from Upstox…'):
                u=load_universe()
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
                if sig:rows.append({'instrument_key':key,'strategy':'ORB',**sig})
                oh=build_open_extreme_signal(df,sym,cfg,tf,equality_tolerance_pct=0.0005,min_move_pct=0.0015)
                if oh:rows.append({'instrument_key':key,'strategy':'Open=High/Low',**oh})
        result=pd.DataFrame(rows)
        if not result.empty:
            sigs=result[result.signal.isin(['BUY','SELL'])]
            buys=int((sigs.signal=='BUY').sum());sells=int((sigs.signal=='SELL').sum())
            a,b,c=st.columns(3);a.metric('BUY setups',buys);b.metric('SELL setups',sells);c.metric('Watch / wait',int((result.signal.isin(['WATCH','WAIT'])).sum()))
            st.subheader('Confirmed setups')
            cols=['symbol','entry_tf','signal','trend_15m','trend_5m','trend','price','entry','sl','target1','target2','quantity','score','rel_volume','reason']
            st.dataframe(sigs[[x for x in ['strategy']+cols if x in sigs]].sort_values('score',ascending=False) if 'score' in sigs else sigs[[x for x in ['strategy']+cols if x in sigs]],use_container_width=True,hide_index=True)
            st.subheader('Watchlist / no-trade')
            watch=result[result.signal.isin(['WATCH','WAIT'])]
            st.dataframe(watch[[x for x in ['strategy','symbol','entry_tf','setup','signal','trend_15m','trend_5m','trend','price','opening_price','orh','orl','score','reason'] if x in watch]],use_container_width=True,hide_index=True)
            st.download_button('Download live scan CSV',result.to_csv(index=False).encode(),file_name='orb_live_scan.csv',mime='text/csv')
            choices=result.symbol.astype(str)+' · '+result.entry_tf.astype(str)+' · '+result.strategy.astype(str)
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
        st.caption('Use Refresh dashboard to update live signals. Automatic page refresh is disabled so it cannot interrupt a historical backtest. WebSocket callbacks continue in the background while this Streamlit process remains running.')
    else:
        st.info('Enter your Upstox token and press Start WebSocket. The NSE equity instrument list is downloaded automatically from Upstox. For an ORB session, start before 09:15 IST.')

with bt_tab:
    st.subheader('Historical ORB backtest')
    st.write('Historical candles are fetched directly from Upstox V3. No CSV upload is required. The live dashboard no longer auto-refreshes this page, so it will not interrupt the backtest.')
    try:
        master=load_nse_master()
        bt_symbols=master.symbol.tolist()
    except Exception as e:
        master=pd.DataFrame(columns=['symbol','instrument_key']);bt_symbols=[];st.error(f'Could not load Upstox NSE instrument master: {e}')
    default_symbol=bt_symbols.index('RELIANCE') if 'RELIANCE' in bt_symbols else 0
    symbol=st.selectbox('NSE equity',bt_symbols,index=default_symbol) if bt_symbols else st.text_input('Symbol','RELIANCE')
    today=pd.Timestamp.now(tz=IST).date()
    start_date=st.date_input('From date',value=today-timedelta(days=20),max_value=today)
    end_date=st.date_input('To date',value=today,max_value=today)
    bt_strategy=st.radio('Strategy selection',
        ['Auto — run all 3 and select first valid setup','ORB only','Open=High only','Open=Low only','Compare all 3'],
        horizontal=False)
    entry_tf=st.radio('Entry model',['1m','5m'],horizontal=True)
    st.caption('Open=High/Open=Low: 0.05% equality tolerance; price must first move at least 0.15% away, then retest with a rejection candle.')
    cost=st.number_input('Estimated round-trip costs + slippage (basis points)',min_value=0.0,max_value=100.0,value=11.0,step=1.0)
    if st.button('Fetch Upstox candles & run backtest',type='primary'):
        try:
            if not token:raise ValueError('Enter your Upstox access token in the sidebar first.')
            if end_date<start_date:raise ValueError('End date must be on or after start date.')
            row=master.loc[master.symbol==symbol].iloc[0]
            with st.spinner(f'Fetching {symbol} 1-minute candles from Upstox…'):
                df=fetch_historical_candles(token,row.instrument_key,start_date,end_date,interval=1,max_rps=3.0)
            if df.empty:raise ValueError('Upstox returned no candles for this symbol/date range. Check token permissions, selected dates and instrument.')
            sessions=len(set(df.index.date))
            st.success(f'Fetched {len(df):,} one-minute candles across {sessions} trading sessions for {symbol}.')
            first_ts=df.index.min();last_ts=df.index.max()
            m1,m2,m3,m4=st.columns(4)
            m1.metric('Candles fetched',f'{len(df):,}')
            m2.metric('Trading sessions',sessions)
            m3.metric('First candle',first_ts.strftime('%d-%b %H:%M'))
            m4.metric('Last candle',last_ts.strftime('%d-%b %H:%M'))
            price_fig=go.Figure(data=[go.Candlestick(x=df.index,open=df.open,high=df.high,low=df.low,close=df.close,name=symbol)])
            price_fig.update_layout(title=f'{symbol} — Upstox 1-minute historical candles',height=430,xaxis_rangeslider_visible=False)
            st.plotly_chart(price_fig,use_container_width=True)

            orb_trades=pd.DataFrame()
            open_extreme_trades=pd.DataFrame()
            if bt_strategy in ('Auto — run all 3 and select first valid setup','ORB only','Compare all 3'):
                orb_trades=backtest_one(df,symbol,cfg,entry_tf,cost_bps=float(cost),slippage_bps=0)
                if not orb_trades.empty: orb_trades=orb_trades.copy();orb_trades['strategy']='ORB'
            if bt_strategy in ('Auto — run all 3 and select first valid setup','Open=High only','Open=Low only','Compare all 3'):
                open_extreme_trades=backtest_open_extreme(df,symbol,cfg,entry_tf,cost_bps=float(cost),
                    equality_tolerance_pct=0.0005,min_move_pct=0.0015)
                if not open_extreme_trades.empty:
                    open_extreme_trades=open_extreme_trades.copy()
                    open_extreme_trades['strategy']=open_extreme_trades['setup'].map(
                        {'OPEN=HIGH':'Open=High SELL','OPEN=LOW':'Open=Low BUY'}).fillna('Open=High/Low')
                    if bt_strategy=='Open=High only':
                        open_extreme_trades=open_extreme_trades[open_extreme_trades.setup=='OPEN=HIGH']
                    elif bt_strategy=='Open=Low only':
                        open_extreme_trades=open_extreme_trades[open_extreme_trades.setup=='OPEN=LOW']

            candidates=pd.concat([x for x in (orb_trades,open_extreme_trades) if not x.empty],ignore_index=True) if (not orb_trades.empty or not open_extreme_trades.empty) else pd.DataFrame()
            if bt_strategy=='Auto — run all 3 and select first valid setup' and not candidates.empty:
                # One position per symbol per session: whichever strategy produces
                # the earliest valid entry that day is selected; no overlapping signals.
                candidates['session_date']=pd.to_datetime(candidates.entry_time).dt.date
                candidates=candidates.sort_values(['entry_time','strategy'])
                trades=candidates.drop_duplicates('session_date',keep='first').drop(columns=['session_date']).reset_index(drop=True)
                st.info('Auto mode evaluates ORB, Open=High SELL and Open=Low BUY. It selects the earliest valid setup per trading day and prevents overlapping strategy trades.')
            else:
                trades=candidates.sort_values('entry_time').reset_index(drop=True) if not candidates.empty else pd.DataFrame()
            if bt_strategy=='Compare all 3' and not trades.empty:
                st.subheader('Strategy comparison')
                comparison=trades.groupby('strategy').agg(
                    trades=('pnl','count'),
                    wins=('pnl',lambda v:int((v>0).sum())),
                    net_pnl=('pnl','sum'),
                    avg_pnl=('pnl','mean')
                ).reset_index()
                comparison['win_rate_pct']=comparison.wins/comparison.trades*100
                st.dataframe(comparison,use_container_width=True,hide_index=True)
            if not trades.empty:
                st.caption('Strategy selected for each trade is shown in the trade table and CSV. In comparison mode, strategy trades are evaluated independently and may overlap; do not interpret their combined P&L as a single deployable portfolio.')
            if trades.empty:
                a,b,c,d=st.columns(4)
                a.metric('Completed trades',0)
                b.metric('Win rate','—')
                c.metric('Net P&L','₹0.00')
                d.metric('Profit factor','—')
                st.warning('Candles were fetched successfully, but no trade met the selected strategy rules in this date range. This is a valid zero-trade backtest, not a data-fetch failure.')
                st.info('For Open=High/Open=Low, the opening level must remain within 0.05%, price must move at least 0.15% away, then a completed 1m/5m candle must retest and reject the level.')
                with st.expander('Inspect fetched candle data'):
                    st.dataframe(df.tail(1000),use_container_width=True)
            else:
                wins=trades[trades.pnl>0];losses=trades[trades.pnl<0]
                gross_win=wins.pnl.sum();gross_loss=abs(losses.pnl.sum())
                a,b,c,d=st.columns(4)
                a.metric('Trades',len(trades))
                b.metric('Win rate',f'{len(wins)/len(trades):.1%}')
                c.metric('Net P&L',f"₹{trades.pnl.sum():,.2f}")
                d.metric('Profit factor',f'{gross_win/gross_loss:.2f}' if gross_loss else '∞')
                # Trade-by-trade up/down P&L bars: positive trades above zero, losses below.
                trades=trades.copy()
                trades['trade_no']=range(1,len(trades)+1)
                trades['equity']=trades.pnl.cumsum()
                trades['bar_color']=trades.pnl.apply(lambda value: 'Profit' if value>=0 else 'Loss')
                pnl_fig=go.Figure()
                for label, color in [('Profit','#16a34a'),('Loss','#dc2626')]:
                    part=trades[trades.bar_color==label]
                    pnl_fig.add_trace(go.Bar(x=part.trade_no,y=part.pnl,name=label,marker_color=color,
                        text=part.pnl.map(lambda value:f'₹{value:,.0f}'),textposition='outside',
                        hovertemplate='Trade %{x}<br>P&L ₹%{y:,.2f}<extra>'+label+'</extra>'))
                pnl_fig.add_hline(y=0,line_color='gray',line_width=1)
                pnl_fig.update_layout(title='Trade-wise P&L — Up / Down',height=400,
                    xaxis_title='Trade number',yaxis_title='Net P&L (₹)',barmode='overlay',
                    legend_title='Trade outcome',xaxis=dict(dtick=1))
                st.plotly_chart(pnl_fig,use_container_width=True)

                # Equity curve: cumulative realised P&L after each closed trade.
                equity_fig=go.Figure()
                equity_fig.add_trace(go.Scatter(x=trades.exit_time,y=trades.equity,
                    mode='lines+markers',name='Cumulative net P&L',
                    line=dict(width=3),fill='tozeroy'))
                equity_fig.add_hline(y=0,line_color='gray',line_dash='dash')
                equity_fig.update_layout(title='Equity curve — cumulative realised P&L',
                    height=420,xaxis_title='Exit time',yaxis_title='Cumulative net P&L (₹)')
                st.plotly_chart(equity_fig,use_container_width=True)

                # Daily up/down P&L gives a session-level view of consistency.
                daily=trades.assign(trading_day=pd.to_datetime(trades.exit_time).dt.strftime('%d %b %Y')).groupby('trading_day',sort=False).pnl.sum().reset_index()
                daily['outcome']=daily.pnl.apply(lambda value:'Profit' if value>=0 else 'Loss')
                daily_fig=go.Figure()
                for label,color in [('Profit','#16a34a'),('Loss','#dc2626')]:
                    part=daily[daily.outcome==label]
                    daily_fig.add_trace(go.Bar(x=part.trading_day,y=part.pnl,name=label,marker_color=color))
                daily_fig.add_hline(y=0,line_color='gray',line_width=1)
                daily_fig.update_layout(title='Daily realised P&L — Up / Down sessions',
                    height=360,xaxis_title='Trading day',yaxis_title='Net P&L (₹)',barmode='overlay')
                st.plotly_chart(daily_fig,use_container_width=True)

                st.dataframe(trades.drop(columns=['bar_color']),use_container_width=True,hide_index=True)
                st.download_button('Download backtest CSV',trades.to_csv(index=False).encode(),file_name='orb_backtest.csv',mime='text/csv')
        except Exception as e:st.error(f'Backtest failed: {e}')

with diag_tab:
    st.subheader('How the live engine works')
    st.markdown('''
- **Open=High/Open=Low:** intraday opening price is compared with the running session high/low using 0.05% tolerance. Price must first move at least 0.15% away, then a completed 1m/5m candle must retest the opening level and reject it. This is a separate strategy from ORB.
- **Feed:** official Upstox `MarketDataStreamerV3` SDK, `full` mode, with reconnect enabled. The SDK decodes the V3 protobuf feed.
- **Refresh:** use the Refresh dashboard button to update the view; automatic page refresh is disabled.
- **Instrument master:** latest NSE equity master is downloaded automatically from Upstox's public compressed JSON file; no master CSV upload.
- **Backfill:** optional current-session 1-minute candles are fetched once per symbol, throttled to 3 requests/second, so the opening range can be recovered when starting after the open.
- **Backtest data:** historical 1-minute candles are fetched directly from Upstox V3 for the selected equity and date range; no historical CSV upload.
- **Subscriptions:** instrument keys are chunked into groups of 500; Full-mode total subscription limits still apply to your Upstox plan.
- **Opening range:** first fifteen complete 1-minute bars, 09:15–09:29 IST. ORH = highest high; ORL = lowest low.
- **Breakout:** a completed 5-minute candle must close above ORH or below ORL.
- **Entry:** selected 1-minute or 5-minute candle must retest the breakout boundary and close back on the breakout side.
- **Filters:** VWAP, EMA20/EMA50 alignment, relative volume, higher-low/lower-high swing structure, retest and nearby supply/demand zone.
- **Risk:** quantity = floor(risk budget / entry-to-stop distance); targets use 1.5R and 2.5R.
- **Zones:** supply/demand are candle-displacement heuristics, not institutional order-flow identification.
- **Backtest:** signal evaluated on completed bars, entry at next bar open; stop is assumed to execute first if stop and target are both touched in one candle. Estimated costs are configurable.
''')
    st.warning('Upstox V3 minute history is available from January 2022, with a one-month retrieval limit per request; the app splits longer ranges into smaller requests. Start the feed before 09:15 IST. If the app starts later, it cannot reconstruct the opening range from ticks received after startup. Use a historical/intraday candle backfill before trading if you start late. This build does not automatically place, modify or cancel orders. Paper-test and independently verify all fills, charges and market data.')
    st.markdown('**Official references:** [Upstox Market Data Feed V3](https://upstox.com/developer/api-documentation/v3/get-market-data-feed/) · [Upstox Python SDK](https://github.com/upstox/upstox-python)')
