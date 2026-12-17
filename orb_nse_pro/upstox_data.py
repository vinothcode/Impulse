from __future__ import annotations
import gzip, json, time
from datetime import date, timedelta
from urllib.parse import quote
import requests
import pandas as pd
from orb_core import normalize_candles

API='https://api.upstox.com'
NSE_MASTER_URL='https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz'
TIMEOUT=20

def _headers(token):
    return {'Accept':'application/json','Authorization':f'Bearer {token}'}

def fetch_nse_equity_universe(timeout=TIMEOUT):
    """Download Upstox's public NSE instrument master (JSON.GZ); no CSV upload needed."""
    r=requests.get(NSE_MASTER_URL,headers={'Accept':'application/json'},timeout=timeout)
    r.raise_for_status()
    try: items=json.loads(gzip.decompress(r.content).decode('utf-8'))
    except (OSError,EOFError): items=r.json()
    df=pd.DataFrame(items)
    required={'instrument_key','trading_symbol','segment','instrument_type'}
    missing=required-set(df.columns)
    if missing: raise ValueError(f'Upstox NSE master is missing columns: {sorted(missing)}')
    df=df[(df.segment=='NSE_EQ')&(df.instrument_type=='EQ')].copy()
    return (df[['instrument_key','trading_symbol']]
            .rename(columns={'trading_symbol':'symbol'})
            .drop_duplicates('symbol').sort_values('symbol').reset_index(drop=True))

def _get_candles(url,token,timeout=TIMEOUT,max_retries=5):
    """
    Request candles with conservative Cloudflare/Upstox 429 recovery.
    Cloudflare Error 1015 commonly supplies retry_after=30; respect it,
    then use exponential backoff. Never hammer the endpoint after a block.
    """
    for attempt in range(max_retries+1):
        r=requests.get(url,headers=_headers(token),timeout=timeout)
        if r.status_code == 429:
            try: detail=r.json()
            except Exception: detail={'message':r.text[:500]}
            retry_after=detail.get('retry_after') if isinstance(detail,dict) else None
            try:
                wait=max(30.0,float(retry_after)) if retry_after is not None else 30.0*(2**attempt)
            except (TypeError,ValueError):
                wait=30.0*(2**attempt)
            if attempt >= max_retries:
                raise RuntimeError(
                    f'Upstox HTTP 429 rate limit persisted after {max_retries} retries. '
                    f'Last response: {detail}. Stop requests and try again later.'
                )
            time.sleep(wait)
            continue
        if not r.ok:
            try: detail=r.json()
            except Exception: detail=r.text[:500]
            raise RuntimeError(f'Upstox HTTP {r.status_code}: {detail}')
        payload=r.json()
        if payload.get('status')!='success': raise RuntimeError(f'Upstox candle response: {payload}')
        return normalize_candles(payload.get('data',{}).get('candles',[]))
    raise RuntimeError('Upstox candle request ended without a response.')

def backfill_current_session(token, universe, max_rps=3.0, timeout=TIMEOUT):
    """Fetch today's available 1m candles once per instrument; conservative 3 req/s throttle."""
    result={};errors=[];delay=1.0/max(float(max_rps),0.1)
    for row in universe.itertuples(index=False):
        try:
            key=quote(str(row.instrument_key),safe='')
            df=_get_candles(f'{API}/v3/historical-candle/intraday/{key}/minutes/1',token,timeout)
            if not df.empty: result[str(row.instrument_key)]=df
        except Exception as exc: errors.append(f'{row.symbol}: {exc}')
        time.sleep(delay)
    return result,errors

def fetch_historical_candles(token,instrument_key,from_date,to_date,interval=1,max_rps=3.0,timeout=TIMEOUT):
    """Fetch V3 minute candles over date range, split into <=28-day requests."""
    start=pd.Timestamp(from_date).date();end=pd.Timestamp(to_date).date()
    if end<start: raise ValueError('End date must be on or after start date.')
    if start<date(2022,1,1): raise ValueError('Upstox V3 minute history is available from January 2022.')
    if not 1<=int(interval)<=15: raise ValueError('ORB backtest supports 1–15 minute candle intervals.')
    key=quote(str(instrument_key),safe='')
    pieces=[];cursor=start;delay=1.0/max(float(max_rps),0.1)
    while cursor<=end:
        chunk_end=min(cursor+timedelta(days=27),end)
        url=f'{API}/v3/historical-candle/{key}/minutes/{int(interval)}/{chunk_end.isoformat()}/{cursor.isoformat()}'
        df=_get_candles(url,token,timeout)
        if not df.empty: pieces.append(df)
        cursor=chunk_end+timedelta(days=1)
        if cursor<=end: time.sleep(delay)
    if not pieces: return pd.DataFrame(columns=['open','high','low','close','volume'])
    combined=pd.concat(pieces).sort_index()
    return combined[~combined.index.duplicated(keep='last')]
