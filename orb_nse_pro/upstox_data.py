from __future__ import annotations
import time
from urllib.parse import quote
import requests
import pandas as pd
from orb_core import normalize_candles

BASE='https://api.upstox.com'

def backfill_current_session(token, universe, max_rps=3.0, timeout=15):
    """Fetch today's available 1m candles once per instrument, respecting a 3 req/s ceiling."""
    session=requests.Session()
    session.headers.update({'Accept':'application/json','Authorization':f'Bearer {token}'})
    result={};errors=[];delay=1.0/max(float(max_rps),0.1)
    for row in universe.itertuples(index=False):
        try:
            key=quote(str(row.instrument_key),safe='')
            url=f'{BASE}/v3/historical-candle/intraday/{key}/minutes/1'
            response=session.get(url,timeout=timeout);response.raise_for_status()
            payload=response.json()
            if payload.get('status')!='success':raise RuntimeError(str(payload))
            df=normalize_candles(payload.get('data',{}).get('candles',[]))
            if not df.empty:result[str(row.instrument_key)]=df
        except Exception as exc:
            errors.append(f'{row.symbol}: {exc}')
        time.sleep(delay)
    return result,errors
