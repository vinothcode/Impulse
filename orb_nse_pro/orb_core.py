from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd

IST = ZoneInfo("Asia/Kolkata")

@dataclass
class Config:
    opening_range_minutes: int = 15
    ema_fast: int = 20
    ema_slow: int = 50
    volume_lookback: int = 20
    relative_volume_min: float = 1.25
    retest_tolerance_pct: float = 0.0025
    risk_per_trade: float = 250.0
    min_rr: float = 1.5
    target2_rr: float = 2.5
    max_trades_per_day: int = 1
    market_open: dtime = dtime(9, 15)
    market_close: dtime = dtime(15, 25)
    pivot_left: int = 2
    pivot_right: int = 2


def normalize_candles(rows) -> pd.DataFrame:
    cols=['timestamp','open','high','low','close','volume','oi']
    if not rows:
        return pd.DataFrame(columns=['open','high','low','close','volume'])
    d=pd.DataFrame(rows, columns=cols[:len(rows[0])])
    d['timestamp']=pd.to_datetime(d.timestamp, utc=True, errors='coerce').dt.tz_convert(IST)
    for c in ['open','high','low','close','volume']:
        if c in d: d[c]=pd.to_numeric(d[c],errors='coerce')
    return (d.dropna(subset=['timestamp','open','high','low','close'])
             .sort_values('timestamp').drop_duplicates('timestamp',keep='last')
             .set_index('timestamp')[['open','high','low','close','volume']])


def clean_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty: return pd.DataFrame(columns=['open','high','low','close','volume'])
    x=df.copy()
    if not isinstance(x.index,pd.DatetimeIndex): raise ValueError('Candle index must be a DatetimeIndex')
    if x.index.tz is None: x.index=x.index.tz_localize(IST)
    else: x.index=x.index.tz_convert(IST)
    x=x[~x.index.duplicated(keep='last')].sort_index()
    for c in ['open','high','low','close','volume']:
        if c not in x: x[c]=0.0 if c=='volume' else np.nan
        x[c]=pd.to_numeric(x[c],errors='coerce')
    return x.dropna(subset=['open','high','low','close'])[['open','high','low','close','volume']]


def add_indicators(df: pd.DataFrame, cfg: Config) -> pd.DataFrame:
    x=clean_ohlcv(df)
    x['ema20']=x.close.ewm(span=cfg.ema_fast,adjust=False).mean()
    x['ema50']=x.close.ewm(span=cfg.ema_slow,adjust=False).mean()
    typical=(x.high+x.low+x.close)/3
    day_key=pd.Series(x.index.date,index=x.index)
    pv=typical*x.volume.fillna(0)
    x['vwap']=pv.groupby(day_key).cumsum()/x.volume.fillna(0).groupby(day_key).cumsum().replace(0,np.nan)
    x['vol_avg']=x.volume.shift(1).rolling(cfg.volume_lookback,min_periods=max(5,cfg.volume_lookback//2)).mean()
    x['rel_volume']=x.volume/x.vol_avg.replace(0,np.nan)
    return x


def opening_range(df: pd.DataFrame, cfg: Config):
    if df.empty:return None
    day=df.index[-1].date(); d=df[df.index.date==day]
    start=pd.Timestamp(datetime.combine(day,cfg.market_open),tz=IST)
    end=start+timedelta(minutes=cfg.opening_range_minutes)
    r=d[(d.index>=start)&(d.index<end)]
    # One-minute bars must cover the full 09:15–09:29 interval.
    expected=pd.date_range(start=start,periods=cfg.opening_range_minutes,freq='1min')
    if len(r)<cfg.opening_range_minutes or not expected.isin(r.index).all():return None
    hi=float(r.high.max()); lo=float(r.low.min())
    if hi<=lo:return None
    return {'orh':hi,'orl':lo,'range_end':end,'range_width':hi-lo}


def resample_5m(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:return df.copy()
    x=clean_ohlcv(df)
    out=x.resample('5min',origin='start_day',offset='9h15min',label='left',closed='left').agg(
        {'open':'first','high':'max','low':'min','close':'last','volume':'sum'})
    counts=x.close.resample('5min',origin='start_day',offset='9h15min',label='left',closed='left').count()
    return out[(counts>=5)&out.close.notna()]



def resample_15m(df: pd.DataFrame) -> pd.DataFrame:
    """Return only complete 15-minute candles aligned to the 09:15 NSE open."""
    if df.empty:
        return df.copy()
    x=clean_ohlcv(df)
    rule=dict(origin='start_day',offset='9h15min',label='left',closed='left')
    out=x.resample('15min',**rule).agg(
        {'open':'first','high':'max','low':'min','close':'last','volume':'sum'})
    counts=x.close.resample('15min',**rule).count()
    return out[(counts>=15)&out.close.notna()]


def identify_trend(df: pd.DataFrame):
    """
    Strict multi-timeframe trend gate.
    15m: EMA 3/8; 5m: EMA 5/13.
    Requires sufficient completed candles and rising/falling fast EMA on both TFs.
    """
    x=clean_ohlcv(df)
    five=resample_5m(x)
    fifteen=resample_15m(x)
    result={'trend_15m':'INSUFFICIENT','trend_5m':'INSUFFICIENT',
            'trend':'INSUFFICIENT','adx_15m':None,'trend_valid_buy':False,
            'trend_valid_sell':False,'trend_reason':'Waiting for enough completed trend candles'}
    if len(five)>=13:
        f5=five.close.ewm(span=5,adjust=False).mean()
        s5=five.close.ewm(span=13,adjust=False).mean()
        if f5.iloc[-1]>s5.iloc[-1] and f5.iloc[-1]>f5.iloc[-2] and five.close.iloc[-1]>f5.iloc[-1]:
            result['trend_5m']='UP'
        elif f5.iloc[-1]<s5.iloc[-1] and f5.iloc[-1]<f5.iloc[-2] and five.close.iloc[-1]<f5.iloc[-1]:
            result['trend_5m']='DOWN'
        else:
            result['trend_5m']='SIDEWAYS'
    if len(fifteen)>=8:
        f15=fifteen.close.ewm(span=3,adjust=False).mean()
        s15=fifteen.close.ewm(span=8,adjust=False).mean()
        if f15.iloc[-1]>s15.iloc[-1] and f15.iloc[-1]>f15.iloc[-2] and fifteen.close.iloc[-1]>f15.iloc[-1]:
            result['trend_15m']='UP'
        elif f15.iloc[-1]<s15.iloc[-1] and f15.iloc[-1]<f15.iloc[-2] and fifteen.close.iloc[-1]<f15.iloc[-1]:
            result['trend_15m']='DOWN'
        else:
            result['trend_15m']='SIDEWAYS'
    if result['trend_15m']==result['trend_5m']=='UP':
        result.update(trend='UP',trend_valid_buy=True,trend_reason='15m and 5m trends aligned UP')
    elif result['trend_15m']==result['trend_5m']=='DOWN':
        result.update(trend='DOWN',trend_valid_sell=True,trend_reason='15m and 5m trends aligned DOWN')
    elif 'INSUFFICIENT' not in (result['trend_15m'],result['trend_5m']):
        result.update(trend='MIXED',trend_reason='15m and 5m trends are not aligned')
    return result

def _pivot_values(s: pd.Series, left=2, right=2, is_high=True):
    vals=s.to_numpy(dtype=float); out=[]
    for i in range(left,len(vals)-right):
        w=vals[i-left:i+right+1]
        if is_high and vals[i]>=np.nanmax(w):out.append((i,float(vals[i])))
        if not is_high and vals[i]<=np.nanmin(w):out.append((i,float(vals[i])))
    return out


def market_structure(df: pd.DataFrame,cfg:Config):
    d=df.tail(100)
    hs=_pivot_values(d.high,cfg.pivot_left,cfg.pivot_right,True)
    ls=_pivot_values(d.low,cfg.pivot_left,cfg.pivot_right,False)
    return {'higher_low':len(ls)>=2 and ls[-1][1]>ls[-2][1],
            'lower_high':len(hs)>=2 and hs[-1][1]<hs[-2][1],
            'last_pivot_low':ls[-1][1] if ls else None,
            'last_pivot_high':hs[-1][1] if hs else None}


def supply_demand_zones(df:pd.DataFrame, lookback=80):
    """Heuristic displacement-origin zones; not true order-flow or institutional data."""
    d=df.tail(lookback)
    if len(d)<8:return {'demand':None,'supply':None}
    body=(d.close-d.open).abs(); span=(d.high-d.low).replace(0,np.nan)
    impulse=(body/span)>0.60
    demand=supply=None
    for i in range(len(d)-1,1,-1):
        if bool((d.close>d.open).iloc[i] and impulse.iloc[i]):
            b=d.iloc[i-1]; demand=(float(min(b.open,b.close,b.low)),float(max(b.open,b.close)));break
    for i in range(len(d)-1,1,-1):
        if bool((d.close<d.open).iloc[i] and impulse.iloc[i]):
            b=d.iloc[i-1]; supply=(float(min(b.open,b.close)),float(max(b.open,b.close,b.high)));break
    return {'demand':demand,'supply':supply}


def _nearest_valid_stop(side, px, trigger, pivot, width):
    if side=='BUY':
        candidates=[trigger-width*0.05]
        if pivot is not None:candidates.append(pivot)
        valid=[v for v in candidates if 0<v<px]
        return max(valid) if valid else px-max(width*0.5,px*0.002)
    candidates=[trigger+width*0.05]
    if pivot is not None:candidates.append(pivot)
    valid=[v for v in candidates if v>px]
    return min(valid) if valid else px+max(width*0.5,px*0.002)


def build_signal(df:pd.DataFrame,symbol:str,cfg:Config,entry_tf='1m'):
    """Evaluate only completed bars. A 5m close confirms breakout; selected TF retests it."""
    if entry_tf not in ('1m','5m'):raise ValueError('entry_tf must be 1m or 5m')
    x=add_indicators(df,cfg)
    if len(x)<max(60,cfg.ema_slow):return None
    r=opening_range(x,cfg)
    if not r:return {'symbol':symbol,'entry_tf':entry_tf,'signal':'WAIT','reason':'Complete 15-minute opening range not available'}
    day=x[x.index.date==x.index[-1].date()]
    one=day[day.index>=r['range_end']]
    five_all=resample_5m(day)
    five=five_all[five_all.index>=r['range_end']]
    if five.empty:return {'symbol':symbol,'entry_tf':entry_tf,'signal':'WAIT','orh':r['orh'],'orl':r['orl'],'reason':'Waiting for completed 5-minute candle'}
    # Capture the first close outside the range for the active direction.
    # Repeated closes outside the same boundary must not reset the retest clock.
    events=[]
    for t,row in five.iterrows():
        if row.close>r['orh']: events.append((t,'BUY'))
        elif row.close<r['orl']: events.append((t,'SELL'))
    if not events:
        return {'symbol':symbol,'entry_tf':entry_tf,'signal':'WAIT','price':float(day.close.iloc[-1]),'orh':r['orh'],'orl':r['orl'],'reason':'No completed 5-minute breakout'}
    # A new opposite-side breakout supersedes the previous setup.
    side=None; event_time=None
    for t,event_side in events:
        if side is None or event_side!=side:
            side=event_side;event_time=t
    trigger=r['orh'] if side=='BUY' else r['orl']
    bo_end=event_time+pd.Timedelta(minutes=5)
    if entry_tf=='1m': candidates=one[one.index>=bo_end]
    else: candidates=five[five.index>=bo_end]
    if candidates.empty:return {'symbol':symbol,'entry_tf':entry_tf,'signal':'WAIT','price':float(day.close.iloc[-1]),'orh':r['orh'],'orl':r['orl'],'reason':'Breakout confirmed; waiting for retest candle'}
    last=candidates.iloc[-1]; ts=candidates.index[-1]
    tol=cfg.retest_tolerance_pct
    if side=='BUY':
        retest=float(last.low)<=trigger*(1+tol) and float(last.close)>trigger
    else:
        retest=float(last.high)>=trigger*(1-tol) and float(last.close)<trigger
    px=float(last.close)
    # Use the 1-minute history for stable intraday EMA/VWAP/structure context.
    # Volume is compared on the selected entry timeframe (1m or 5m).
    ind=add_indicators(day,cfg)
    context_time=ts if entry_tf=='1m' else ts+pd.Timedelta(minutes=4)
    context=ind.loc[:context_time]
    if context.empty:return {'symbol':symbol,'entry_tf':entry_tf,'signal':'WAIT','price':px,'orh':r['orh'],'orl':r['orl'],'reason':'Indicator candle not aligned'}
    ir=context.iloc[-1]
    structure=market_structure(context,cfg); zones=supply_demand_zones(context)
    vwap=float(ir.vwap) if pd.notna(ir.vwap) else np.nan
    ema20=float(ir.ema20); ema50=float(ir.ema50)
    # Relative volume is measured on the 5-minute breakout candle, not the retest candle.
    # This tests participation in the move rather than penalising a quiet retest.
    ind5=add_indicators(five_all,cfg)
    breakout_row=ind5.loc[:event_time]
    relvol=float(breakout_row.iloc[-1].rel_volume) if len(breakout_row) and pd.notna(breakout_row.iloc[-1].rel_volume) else 0.0
    if side=='BUY':
        zone_clear=not(zones['supply'] and zones['supply'][0]>px and zones['supply'][0]<=px*1.01)
        checks={'VWAP':px>vwap,'EMA':px>ema20>ema50,'Volume':relvol>=cfg.relative_volume_min,
                'Higher low':structure['higher_low'],'Retest':retest,'Supply/demand':zone_clear}
        pivot=structure['last_pivot_low']
    else:
        zone_clear=not(zones['demand'] and zones['demand'][1]<px and zones['demand'][1]>=px*0.99)
        checks={'VWAP':px<vwap,'EMA':px<ema20<ema50,'Volume':relvol>=cfg.relative_volume_min,
                'Lower high':structure['lower_high'],'Retest':retest,'Supply/demand':zone_clear}
        pivot=structure['last_pivot_high']
    trend=identify_trend(day)
    checks['15m trend']=trend['trend_15m']==('UP' if side=='BUY' else 'DOWN')
    checks['5m trend']=trend['trend_5m']==('UP' if side=='BUY' else 'DOWN')
    score=sum(bool(v) for v in checks.values())
    if not retest: status='WAIT'; reason='Breakout confirmed; waiting for valid retest'
    else:
        sl=_nearest_valid_stop(side,px,trigger,pivot,r['range_width'])
        risk=abs(px-sl)
        if risk<=0: status='WAIT';reason='Invalid stop distance'
        else:
            t1=px+(cfg.min_rr*risk if side=='BUY' else -cfg.min_rr*risk)
            t2=px+(cfg.target2_rr*risk if side=='BUY' else -cfg.target2_rr*risk)
            qty=max(0,int(cfg.risk_per_trade/risk))
            passed=all(checks[k] for k in ('VWAP','EMA','Volume','15m trend','5m trend')) and checks['Retest'] and (checks['Higher low'] if side=='BUY' else checks['Lower high']) and checks['Supply/demand']
            status=side if passed else 'WATCH'
            reason='All confirmation filters passed' if passed else 'Retest found; one or more confirmation filters failed'
    out={'symbol':symbol,'entry_tf':entry_tf,'signal':status,'side':side,'timestamp':str(ts),'price':px,'entry':px,
         'sl':float(sl) if 'sl' in locals() else None,'target1':float(t1) if 't1' in locals() else None,
         'target2':float(t2) if 't2' in locals() else None,'quantity':int(qty) if 'qty' in locals() else 0,
         'risk_per_share':float(risk) if 'risk' in locals() else None,'orh':r['orh'],'orl':r['orl'],
         'vwap':vwap,'ema20':ema20,'ema50':ema50,'rel_volume':relvol,'score':score,'checks':checks,
         'demand_zone':zones['demand'],'supply_zone':zones['supply'],'trend_15m':trend['trend_15m'],'trend_5m':trend['trend_5m'],'trend':trend['trend'],'trend_reason':trend['trend_reason'],'reason':reason}
    return out



def build_open_extreme_signal(df: pd.DataFrame, symbol: str, cfg: Config,
                              entry_tf='1m', equality_tolerance_pct=0.0005,
                              min_move_pct=0.0015):
    """
    Intraday Open=High / Open=Low retest setup.
    Uses only candles available through the latest completed bar.
    Equality tolerance defaults to 0.05%; requires a 0.15% move away
    before a retest can trigger.
    """
    if entry_tf not in ('1m','5m'):
        raise ValueError("entry_tf must be '1m' or '5m'")
    x=clean_ohlcv(df)
    if x.empty:
        return None
    day_date=x.index[-1].date()
    start=pd.Timestamp(datetime.combine(day_date,cfg.market_open),tz=IST)
    end=pd.Timestamp(datetime.combine(day_date,cfg.market_close),tz=IST)
    day=x[(x.index>=start)&(x.index<end)]
    if len(day)<2 or day.index[0].time()!=cfg.market_open:
        return {'symbol':symbol,'entry_tf':entry_tf,'signal':'WAIT',
                'reason':'Waiting for the 09:15 opening candle and follow-through'}
    # For 5m entries, evaluate the latest fully completed 5-minute candle.
    if entry_tf=='5m':
        bars=resample_5m(day)
        if bars.empty:
            return {'symbol':symbol,'entry_tf':entry_tf,'signal':'WAIT','reason':'Waiting for completed 5-minute candle'}
        ts=bars.index[-1]+pd.Timedelta(minutes=4)
        if ts not in day.index:
            return {'symbol':symbol,'entry_tf':entry_tf,'signal':'WAIT','reason':'Waiting for full 5-minute candle'}
        last=bars.iloc[-1]
        history=day.loc[:ts]
    else:
        ts=day.index[-1]
        last=day.iloc[-1]
        history=day
    opening=float(day.iloc[0].open)
    running_high=float(history.high.max())
    running_low=float(history.low.min())
    high_gap=(running_high-opening)/opening
    low_gap=(opening-running_low)/opening
    tol=float(equality_tolerance_pct)
    near_open_high=high_gap<=tol
    near_open_low=low_gap<=tol
    # Require a meaningful move away from the opening level before retest.
    prior=history.iloc[:-1]
    moved_down=(not prior.empty) and float(prior.low.min())<=opening*(1-float(min_move_pct))
    moved_up=(not prior.empty) and float(prior.high.max())>=opening*(1+float(min_move_pct))
    side=None
    reason='No Open=High / Open=Low retest yet'
    # If both conditions somehow hold in a narrow range, do not force a direction.
    if near_open_high and moved_down:
        if float(last.high)>=opening*(1-tol) and float(last.close)<opening and float(last.close)<float(last.open):
            side='SELL'
            reason='Open=High resistance retest with bearish rejection'
    if near_open_low and moved_up:
        if float(last.low)<=opening*(1+tol) and float(last.close)>opening and float(last.close)>float(last.open):
            if side is None:
                side='BUY'
                reason='Open=Low support retest with bullish rejection'
            else:
                side=None
                reason='Ambiguous simultaneous Open=High and Open=Low conditions'
    if side is None:
        status='WATCH' if (near_open_high or near_open_low) else 'WAIT'
        setup='OPEN=HIGH' if near_open_high else ('OPEN=LOW' if near_open_low else 'NONE')
        return {'symbol':symbol,'entry_tf':entry_tf,'signal':status,'setup':setup,
                'price':float(last.close),'opening_price':opening,
                'running_high':running_high,'running_low':running_low,
                'open_high_gap_pct':high_gap*100,'open_low_gap_pct':low_gap*100,
                'reason':reason}
    trend=identify_trend(history)
    trend_ok=trend['trend_valid_sell'] if side=='SELL' else trend['trend_valid_buy']
    if not trend_ok:
        return {'symbol':symbol,'entry_tf':entry_tf,'signal':'WATCH',
                'setup':'OPEN=HIGH' if side=='SELL' else 'OPEN=LOW',
                'price':float(last.close),'opening_price':opening,
                'running_high':running_high,'running_low':running_low,
                'trend_15m':trend['trend_15m'],'trend_5m':trend['trend_5m'],
                'trend':trend['trend'],'trend_reason':trend['trend_reason'],
                'reason':'Setup rejected: both 15m and 5m trends must align with trade direction'}
    entry=float(last.close)
    if side=='SELL':
        sl=max(float(last.high),opening*(1+tol))
        risk=sl-entry
        direction=-1
    else:
        sl=min(float(last.low),opening*(1-tol))
        risk=entry-sl
        direction=1
    if risk<=0:
        return {'symbol':symbol,'entry_tf':entry_tf,'signal':'WAIT','setup':side,
                'reason':'Invalid retest stop distance'}
    return {'symbol':symbol,'entry_tf':entry_tf,'signal':side,'setup':'OPEN=HIGH' if side=='SELL' else 'OPEN=LOW',
            'timestamp':str(ts),'price':entry,'entry':entry,'sl':sl,
            'target1':entry+direction*cfg.min_rr*risk,
            'target2':entry+direction*cfg.target2_rr*risk,
            'quantity':max(0,int(cfg.risk_per_trade/risk)),
            'opening_price':opening,'running_high':running_high,'running_low':running_low,
            'open_high_gap_pct':high_gap*100,'open_low_gap_pct':low_gap*100,
            'trend_15m':trend['trend_15m'],'trend_5m':trend['trend_5m'],'trend':trend['trend'],'trend_reason':trend['trend_reason'],
            'reason':reason}


def backtest_open_extreme(df: pd.DataFrame, symbol: str, cfg: Config, entry_tf='1m',
                          cost_bps=11.0, equality_tolerance_pct=0.0005,
                          min_move_pct=0.0015):
    """Intraday Open=High/Open=Low retest backtest; signal at close, fill next bar open."""
    x=clean_ohlcv(df)
    trades=[]
    if x.empty:
        return pd.DataFrame()
    for day_date in sorted(set(x.index.date)):
        day=x[x.index.date==day_date]
        start=pd.Timestamp(datetime.combine(day_date,cfg.market_open),tz=IST)
        end=pd.Timestamp(datetime.combine(day_date,cfg.market_close),tz=IST)
        day=day[(day.index>=start)&(day.index<end)]
        if len(day)<3 or day.index[0].time()!=cfg.market_open:
            continue
        pos=None
        taken=False
        for i in range(1,len(day)):
            bar=day.iloc[i]
            ts=day.index[i]
            if pos:
                exit_px=None
                why=None
                if pos['side']=='BUY':
                    if bar.low<=pos['sl']:
                        exit_px=pos['sl'];why='SL'
                    elif bar.high>=pos['target2']:
                        exit_px=pos['target2'];why='TARGET2'
                    elif bar.high>=pos['target1']:
                        exit_px=pos['target1'];why='TARGET1'
                else:
                    if bar.high>=pos['sl']:
                        exit_px=pos['sl'];why='SL'
                    elif bar.low<=pos['target2']:
                        exit_px=pos['target2'];why='TARGET2'
                    elif bar.low<=pos['target1']:
                        exit_px=pos['target1'];why='TARGET1'
                if exit_px is not None:
                    gross=(exit_px-pos['entry'])*pos['qty']*(1 if pos['side']=='BUY' else -1)
                    turnover=abs(pos['entry']*pos['qty'])+abs(exit_px*pos['qty'])
                    costs=turnover*cost_bps/10000
                    trades.append({**pos,'exit_time':ts,'exit':float(exit_px),
                                   'gross_pnl':gross,'costs':costs,
                                   'pnl':gross-costs,'exit_reason':why})
                    pos=None
            if pos is None and not taken:
                hist=day.iloc[:i]
                sig=build_open_extreme_signal(hist,symbol,cfg,entry_tf,
                    equality_tolerance_pct=equality_tolerance_pct,
                    min_move_pct=min_move_pct)
                if sig and sig.get('signal') in ('BUY','SELL') and sig.get('sl') is not None:
                    entry=float(bar.open)
                    side=sig['signal']
                    sl=float(sig['sl'])
                    risk=abs(entry-sl)
                    valid=(side=='BUY' and sl<entry) or (side=='SELL' and sl>entry)
                    qty=int(cfg.risk_per_trade/risk) if risk>0 else 0
                    if valid and qty>=1:
                        direction=1 if side=='BUY' else -1
                        pos={'symbol':symbol,'side':side,'setup':sig.get('setup'),
                             'entry_time':ts,'signal_close':float(sig['price']),
                             'entry':entry,'sl':sl,
                             'target1':entry+direction*cfg.min_rr*risk,
                             'target2':entry+direction*cfg.target2_rr*risk,
                             'qty':qty,'risk_per_share':risk,'entry_tf':entry_tf}
                        taken=True
        if pos:
            last=day.iloc[-1]
            exit_px=float(last.close)
            gross=(exit_px-pos['entry'])*pos['qty']*(1 if pos['side']=='BUY' else -1)
            costs=(abs(pos['entry']*pos['qty'])+abs(exit_px*pos['qty']))*cost_bps/10000
            trades.append({**pos,'exit_time':day.index[-1],'exit':exit_px,
                           'gross_pnl':gross,'costs':costs,'pnl':gross-costs,
                           'exit_reason':'EOD'})
    return pd.DataFrame(trades)

def backtest_one(df:pd.DataFrame,symbol:str,cfg:Config,entry_tf='1m',cost_bps=8.0,slippage_bps=3.0):
    """Conservative bar-by-bar simulation. Signal at close; entry next bar open; stop wins if both touched."""
    x=clean_ohlcv(df); trades=[]
    if x.empty:return pd.DataFrame()
    for day_date in sorted(set(x.index.date)):
        day=x[x.index.date==day_date]
        pos=None; taken=0
        start=pd.Timestamp(datetime.combine(day_date,cfg.market_open),tz=IST)
        end=pd.Timestamp(datetime.combine(day_date,cfg.market_close),tz=IST)
        day=day[(day.index>=start)&(day.index<end)]
        for i in range(1,len(day)):
            bar=day.iloc[i]; ts=day.index[i]
            if pos:
                exit_px=None; why=None
                if pos['side']=='BUY':
                    if bar.low<=pos['sl']:exit_px=pos['sl'];why='SL'
                    elif bar.high>=pos['target2']:exit_px=pos['target2'];why='TARGET2'
                    elif bar.high>=pos['target1']:exit_px=pos['target1'];why='TARGET1'
                else:
                    if bar.high>=pos['sl']:exit_px=pos['sl'];why='SL'
                    elif bar.low<=pos['target2']:exit_px=pos['target2'];why='TARGET2'
                    elif bar.low<=pos['target1']:exit_px=pos['target1'];why='TARGET1'
                if exit_px is not None:
                    gross=(exit_px-pos['entry'])*pos['qty']*(1 if pos['side']=='BUY' else -1)
                    turnover=(abs(pos['entry']*pos['qty'])+abs(exit_px*pos['qty']))
                    costs=turnover*(cost_bps+slippage_bps)/10000
                    trades.append({**pos,'exit_time':ts,'exit':float(exit_px),'gross_pnl':gross,'costs':costs,'pnl':gross-costs,'exit_reason':why})
                    pos=None
            if pos is None and taken<cfg.max_trades_per_day and ts.time()>=dtime(9,30):
                hist=day.iloc[:i]
                sig=build_signal(hist,symbol,cfg,entry_tf)
                if sig and sig.get('signal') in ('BUY','SELL') and sig.get('sl') is not None:
                    # Fill occurs at the next candle open, not at the signal candle close.
                    # Keep the structural stop, but recalculate R-multiple targets from
                    # the actual simulated fill so gaps do not distort reward/risk.
                    entry=float(bar.open); side=sig['signal']; sl=float(sig['sl'])
                    risk_per_share=abs(entry-sl)
                    valid_stop=(side=='BUY' and sl<entry) or (side=='SELL' and sl>entry)
                    qty=int(cfg.risk_per_trade/risk_per_share) if risk_per_share>0 else 0
                    if valid_stop and qty>=1:
                        direction=1 if side=='BUY' else -1
                        t1=entry+direction*cfg.min_rr*risk_per_share
                        t2=entry+direction*cfg.target2_rr*risk_per_share
                        pos={'symbol':symbol,'side':side,'entry_time':ts,'signal_close':float(sig.get('price',entry)),
                             'entry':entry,'sl':sl,'target1':t1,'target2':t2,'qty':qty,
                             'risk_per_share':risk_per_share,'entry_tf':entry_tf}
                        taken+=1
        if pos:
            last=day.iloc[-1]; exit_px=float(last.close)
            gross=(exit_px-pos['entry'])*pos['qty']*(1 if pos['side']=='BUY' else -1)
            costs=(abs(pos['entry']*pos['qty'])+abs(exit_px*pos['qty']))*(cost_bps+slippage_bps)/10000
            trades.append({**pos,'exit_time':day.index[-1],'exit':exit_px,'gross_pnl':gross,'costs':costs,'pnl':gross-costs,'exit_reason':'EOD'})
    return pd.DataFrame(trades)
