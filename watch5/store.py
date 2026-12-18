"""KST 일정별 관측, 비교, 알림 대기열."""
import os,json,sqlite3,time,uuid,contextlib,tempfile
from datetime import date,datetime,timedelta,timezone
from pathlib import Path
from urllib.parse import quote
KST=timezone(timedelta(hours=9))
DAY=timedelta(days=1)
FIRST=date(2026,12,1)
LAST=date(2027,1,28)
HOME=Path(os.getenv('LOCALAPPDATA',Path.home()))/'SapporoLocal4'
URL='https://flight.naver.com/'
AREAS={'SPK':'삿포로 전체 공항','CTS':'치토세 단독'}
def ktime(ts):return datetime.fromtimestamp(ts,KST)
def dates(today):
    first=max(today+DAY,FIRST)
    return [(first+i*DAY).isoformat() for i in range((LAST-first).days+1)]
def atomic(p,data):
    p.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=p.parent,delete=False) as f:f.write(data if isinstance(data,bytes) else data.encode('utf8'))
    try:os.replace(f.name,p)
    finally:Path(f.name).unlink(missing_ok=True)
def dump(obj):return json.dumps(obj,ensure_ascii=False,allow_nan=False)
def dbopen(home):
    home.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(home/'watch.sqlite3',timeout=8)
    db.row_factory=sqlite3.Row
    db.executescript('''
    CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY,t INT,status TEXT,area TEXT,total INT,n INT,hits INT);
    CREATE TABLE IF NOT EXISTS quotes(run INT,area TEXT,dep TEXT,cost INT,t INT,day TEXT,PRIMARY KEY(run,dep));
    CREATE INDEX IF NOT EXISTS bydate ON quotes(area,dep,day);
    CREATE TABLE IF NOT EXISTS alerts(id INTEGER PRIMARY KEY,run INT,area TEXT,dep TEXT,t INT,cost INT,avg REAL,discount REAL,state TEXT,attempt INT,code INT, UNIQUE(run,dep));
    CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY,v TEXT);
    PRAGMA user_version=1;
    ''')
    return db
def get(db,k,default=False):
    row=db.execute('SELECT v FROM settings WHERE k=?',(k,)).fetchone()
    return json.loads(row[0]) if row else default
def put(db,k,v):
    with db:db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',(k,dump(v)))
def add(db,packet,ts):
    today=ktime(ts).date()
    window=dates(today)
    area=packet['area']
    rows=packet['rows']
    if area not in AREAS or packet['total']!=len(window) or not rows or not 0<=ts-packet['observed']/1000<=120 or ktime(packet['observed']/1000).date()!=today:raise ValueError('시간 또는 노선 불일치')
    if len(dict(rows))!=len(rows) or not all(d in window and type(v)==int and 0<v<=999999999 for d,v in rows):raise ValueError('일정 또는 금액 오류')
    with db:
        ts=int(ts)
        rid=db.execute('INSERT INTO runs(t,status,area,total,n,hits) VALUES(?,?,?,?,?,?)',(ts,'ok' if len(rows)==len(window) else 'partial',area,len(window),len(rows),packet['requests'])).lastrowid
        db.executemany('INSERT INTO quotes VALUES(?,?,?,?,?,?)',[(rid,area,d,v,ts,today.isoformat()) for d,v in rows])
    return rid
def failure(db,ts,status):
    with db:db.execute("INSERT INTO runs(t,status,total,n,hits) VALUES(?,?,?,0,0)",(ts,status,len(dates(ktime(ts).date()))))
def history(db,area,d,today):
    first=today-7*DAY
    vals=dict(db.execute('SELECT day,min(cost) FROM quotes WHERE area=? AND dep=? AND day>=? AND day<? GROUP BY day',(area,d,str(first),str(today))))
    return [vals.get(str(first+i*DAY)) for i in range(7)]
def summary(db,ts):
    today=ktime(ts).date()
    window=dates(today)
    last=db.execute('SELECT * FROM runs ORDER BY id DESC LIMIT 1').fetchone()
    good=db.execute('SELECT * FROM runs WHERE n>0 ORDER BY id DESC LIMIT 1').fetchone()
    area=good['area'] if good else 'SPK'
    status=last['status'] if last else 'empty'
    if not window:status='ended'
    elif good and status in ['ok','partial'] and (not 0<=ts-good['t']<7200 or ktime(good['t']).date()!=today):status='stale'
    fresh=status in ['ok','partial']
    rows=[]
    for dep in window:
        q=db.execute('SELECT * FROM quotes WHERE area=? AND dep=? ORDER BY run DESC LIMIT 1',(area,dep)).fetchone()
        hist=history(db,area,dep,today)
        avg=sum(hist)/7 if None not in hist else None
        current=bool(fresh and q and q['run']==good['id'])
        cost=q['cost'] if q else None
        discount=round(100*(1-cost/avg),1) if avg and cost else None
        rows.append(dict(departure=dep,price_krw=cost,checked_at=q['t'] if q else None,average_7d_krw=avg,valid_days=7-hist.count(None),history=hist,discount_pct=discount,fresh=current,qualifies=bool(current and avg and cost*700<=sum(hist)*85),link=URL,carrier=None,baggage='unknown',**{'return':str(date.fromisoformat(dep)+3*DAY)}))
    eligible=sorted([r for r in rows if r['fresh']],key=lambda r:(r['price_krw'],r['departure']))
    n=len(eligible)
    return dict(schema_version=1,mode='indicative',source='네이버 그래프 참고가',status=status,generated_at=ts,last_success_at=good['t'] if good else None,area=area,route=AREAS[area],asof=str(today),coverage=dict(expected=len(window),fresh=n,attempted=last['total'] if last else 0,failed=len(window)-n),top3=eligible[:3],rows=rows,run=good['id'] if good else None,alerts=[dict(a) for a in db.execute('SELECT dep,cost,state,attempt FROM alerts ORDER BY id DESC LIMIT 15')],next_scan_estimate=get(db,'next',None) if get(db,'auto') else None)
def widget(s):
    data=dict(mode='indicative',status='stale' if s['status'] in ('empty','error') else s['status'],source=s['source'],message='새 조회 결과가 필요합니다',route=s['route'],generated_epoch=s['generated_at'],max_age=120,expected=s['coverage']['expected'],fresh=s['coverage']['fresh'])
    for i in range(3):
        r=s['top3'][i] if i<len(s['top3']) else {}
        for key in ['departure','return','price_krw','valid_days','discount_pct','link','epoch']:
            v=r.get('checked_at' if key=='epoch' else key)
            data[f'r{i+1}_{key}']='' if v is None else v
    return 'SFW1\n'+''.join(k+'='+quote(str(v),safe='')+'\n' for k,v in data.items())+'end=SFW1\n'
