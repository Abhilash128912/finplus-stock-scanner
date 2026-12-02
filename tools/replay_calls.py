"""Replay the scanner rules; for every first call per stock per day record features and outcomes."""
# Usage (from the scanner folder): python tools/replay_calls.py 2026-12-02,2026-12-01 data/candles.db
import sys, json, datetime, collections, multiprocessing as mp
sys.path.insert(0, __import__('os').path.dirname(__import__('os').path.dirname(__import__('os').path.abspath(__file__))))
import logging; logging.disable(logging.CRITICAL)
import warnings; warnings.filterwarnings('ignore')
from src.storage.candle_store import CandleStore
from src.analytics.range_detector_engine import RangeDetectorEngine
DB=sys.argv[2] if len(sys.argv) > 2 else 'data/candles.db'
DAYS=sys.argv[1].split(',')
SYMS=[x['symbol'] for x in json.load(open('config/cash_stocks_master.json'))
      if (x.get('last_price') or 0)>=50 and (x.get('turnover_cr') or 0)>=15]
BREADTH={}; DAYCHG={}
def prep():
    cs=CandleStore(db_path=DB); up=collections.Counter(); tot=collections.Counter(); chg=collections.defaultdict(list)
    for s in SYMS:
        df=cs.get_candles_as_dataframe(s,'15m',limit=3000)
        for d in DAYS:
            day=df[[str(t).startswith(d) for t in df.index]]
            if not len(day): continue
            o=day.iloc[0].Open
            for t,r in day.iterrows():
                k=(d,t.strftime('%H:%M')); tot[k]+=1; up[k]+= r.Close>o; chg[k].append((r.Close/o-1)*100)
    for k in tot:
        BREADTH[k]=up[k]/tot[k]
        v=sorted(chg[k]); DAYCHG[k]=v[len(v)//2]
def outcome(df, idx_after, dr, entry, stop):
    risk=abs(entry-stop); res={}
    for R in (1.0,1.5,2.0):
        tgt=entry+dr*R*risk; out='TIME'; ex=None
        for j in idx_after:
            b=df.iloc[j]
            if b.name.time()>datetime.time(15,15): break
            if (dr>0 and b.Low<=stop) or (dr<0 and b.High>=stop): out='STOP'; ex=stop; break
            if (dr>0 and b.High>=tgt) or (dr<0 and b.Low<=tgt): out='TARGET'; ex=tgt; break
            ex=b.Close
        if ex is None: ex=entry
        res[f'o{R}']=out; res[f'r{R}']=round(dr*(ex-entry)/risk,2)
    return res
def run(sym):
    cs=CandleStore(db_path=DB); det=RangeDetectorEngine()
    df=cs.get_candles_as_dataframe(sym,'15m',limit=3000); res=[]
    if len(df)<300: return res
    for d in DAYS:
        idx=[i for i,t in enumerate(df.index) if str(t).startswith(d)]
        if not idx: continue
        o=df.iloc[idx[0]].Open
        for n,i in enumerate(idx):
            t=df.index[i]
            if not (datetime.time(9,30)<=t.time()<=datetime.time(14,45)): continue
            sub=df.iloc[:i+1]
            try: r=det.evaluate_instrument(sub,{"symbol":sym,"category":"INTRADAY_CASH","live_ltp":float(sub.Close.iloc[-1])})
            except Exception: continue
            dr=int(r.get('signal_direction') or 0)
            if dr==0 or not r.get('stop_level'): continue
            entry=float(sub.Close.iloc[-1]); stop=float(r['stop_level'])
            if abs(entry-stop)<=0: continue
            k=(d,t.strftime('%H:%M')); b=BREADTH.get(k,0.5); mchg=DAYCHG.get(k,0.0); schg=(entry/o-1)*100
            row=dict(sym=sym,day=d,time=t.strftime('%H:%M'),state=r.get('ignition_state'),dir=dr,score=r.get('confluence_score'),
                     vol=r.get('vol_pace'),stop_pct=round(abs(entry-stop)/entry*100,2),
                     breadth_with=round(b if dr>0 else 1-b,2), rel=round(dr*(schg-mchg),2), daychg=round(dr*schg,2),
                     pts=r.get('points_breakdown'))
            row.update(outcome(df, idx[n+1:], dr, entry, stop)); res.append(row); break
    return res
if __name__=='__main__':
    prep()
    with mp.Pool(2) as p: out=[r for rs in p.map(run,SYMS,chunksize=8) for r in rs]
    json.dump(out,open('replay_result.json','w')); print(len(out),'calls')
