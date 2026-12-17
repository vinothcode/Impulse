from __future__ import annotations
import threading, time
from datetime import datetime
from zoneinfo import ZoneInfo
import pandas as pd

IST=ZoneInfo('Asia/Kolkata')

class LiveFeedManager:
    """Upstox SDK V3 streamer; maintains in-memory 1-minute OHLCV bars from feed updates."""
    def __init__(self, token, universe, mode='full'):
        self.token=token; self.universe=universe.copy(); self.mode=mode
        self.lock=threading.RLock(); self.bars={}; self.latest={}; self.status='Initialising'; self.last_message=None
        self.streamer=None; self.thread=None; self.errors=[]
        self.key_to_symbol=dict(zip(self.universe.instrument_key,self.universe.symbol))
    def _extract(self,obj,key):
        """Extract an I1 candle from the V3 SDK's protobuf-to-dict message shape."""
        if not isinstance(obj,dict):return None
        feed=obj.get('feeds',{}).get(key,{})
        def walk_find(node,name):
            if isinstance(node,dict):
                if name in node:return node[name]
                for v in node.values():
                    z=walk_find(v,name)
                    if z is not None:return z
            elif isinstance(node,list):
                for v in node:
                    z=walk_find(v,name)
                    if z is not None:return z
            return None
        ohlc=walk_find(feed,'ohlc')
        if isinstance(ohlc,list):
            for c in ohlc:
                if isinstance(c,dict) and str(c.get('interval','')).upper() in ('I1','1M','1MIN'):
                    return c
        return None
    def _on_message(self,msg):
        try:
            if isinstance(msg,(bytes,bytearray)):
                import json
                msg=json.loads(msg.decode('utf-8'))
            feeds=msg.get('feeds',{}) if isinstance(msg,dict) else {}
            now=pd.Timestamp.now(tz=IST)
            with self.lock:
                self.last_message=now
                for key,feed in feeds.items():
                    symbol=self.key_to_symbol.get(key,key)
                    c=self._extract(msg,key)
                    if c:
                        raw_ts=c.get('ts')
                        if str(raw_ts).isdigit(): ts=pd.to_datetime(int(raw_ts),unit='ms',utc=True,errors='coerce')
                        else: ts=pd.to_datetime(raw_ts,utc=True,errors='coerce')
                        if pd.isna(ts):continue
                        ts=ts.tz_convert(IST).floor('min')
                        row={'open':float(c.get('open',0)),'high':float(c.get('high',0)),'low':float(c.get('low',0)),
                             'close':float(c.get('close',0)),'volume':float(c.get('vol',c.get('volume',0)))}
                        if row['close']<=0:continue
                        self.bars.setdefault(key,{})[ts]=row
                        self.latest[key]={'symbol':symbol,'ltp':row['close'],'time':now}
                    else:
                        # Fallback: aggregate trade ticks. Uses last-traded quantity; best-effort only.
                        def find_ltp(node):
                            if isinstance(node,dict):
                                if 'ltp' in node and ('ltq' in node or 'ltt' in node):return node
                                for v in node.values():
                                    z=find_ltp(v)
                                    if z:return z
                            return None
                        lt=find_ltp(feed)
                        if not lt:continue
                        px=float(lt.get('ltp',0)); qty=float(lt.get('ltq',0) or 0)
                        if px<=0:continue
                        rawts=lt.get('ltt')
                        ts=(pd.to_datetime(int(rawts),unit='ms',utc=True).tz_convert(IST) if rawts else now).floor('min')
                        bmap=self.bars.setdefault(key,{})
                        if ts not in bmap:bmap[ts]={'open':px,'high':px,'low':px,'close':px,'volume':qty}
                        else:
                            b=bmap[ts];b['high']=max(b['high'],px);b['low']=min(b['low'],px);b['close']=px;b['volume']+=qty
                        self.latest[key]={'symbol':symbol,'ltp':px,'time':now}
                # Keep today's and previous session's bars only; bound memory.
                for key,bmap in self.bars.items():
                    if len(bmap)>1200:
                        for t in sorted(bmap)[:-1200]:del bmap[t]
        except Exception as e:
            with self.lock:self.errors.append(f'message parse: {e}')
    def start(self):
        if self.thread and self.thread.is_alive():return
        self.thread=threading.Thread(target=self._run,daemon=True);self.thread.start()
    def _run(self):
        try:
            import upstox_client
            config=upstox_client.Configuration();config.access_token=self.token
            api=upstox_client.ApiClient(config)
            self.streamer=upstox_client.MarketDataStreamerV3(api,[],self.mode)
            def opened():
                self.status='Connected'
                keys=self.universe.instrument_key.astype(str).tolist()
                # Keep under documented Full-mode subscription limit.
                for i in range(0,len(keys),500):self.streamer.subscribe(keys[i:i+500],self.mode)
            def closed(*args):self.status='Disconnected'
            def error(err):
                self.status=f'Error: {err}'
                with self.lock:self.errors.append(str(err))
            def reconnecting(*args):self.status='Reconnecting'
            self.streamer.on('open',opened);self.streamer.on('message',self._on_message)
            self.streamer.on('close',closed);self.streamer.on('error',error);self.streamer.on('reconnecting',reconnecting)
            self.streamer.auto_reconnect(True,5,20)
            self.status='Connecting';self.streamer.connect()
        except Exception as e:
            self.status=f'Failed: {e}'
            with self.lock:self.errors.append(str(e))
    def snapshot(self):
        with self.lock:
            out={}
            for key,bmap in self.bars.items():
                if bmap:
                    d=pd.DataFrame.from_dict(bmap,orient='index').sort_index()
                    d.index=pd.DatetimeIndex(d.index)
                    out[key]=d
            return out,dict(self.latest),self.status,list(self.errors),self.last_message
    def stop(self):
        try:
            if self.streamer:self.streamer.disconnect()
        finally:self.status='Stopped'
