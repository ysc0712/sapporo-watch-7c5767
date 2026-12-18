import ctypes as ct
from store import *
import kakao
KEY=HOME/'kakao.bin'
class Blob(ct.Structure):
    _fields_=[('size',ct.c_uint32),('data',ct.c_void_p)]
def protect(raw,lock):
    src=ct.create_string_buffer(raw)
    x,y=Blob(len(raw),ct.addressof(src)),Blob()
    dll=ct.windll.crypt32
    func=dll.CryptProtectData if lock else dll.CryptUnprotectData
    if not func(ct.byref(x),None,None,None,None,1,ct.byref(y)):raise OSError('Windows 암호화 실패')
    try:return ct.string_at(y.data,y.size)
    finally:ct.windll.kernel32.LocalFree(ct.c_void_p(y.data))
def client(keys=None):
    if keys:
        app,secret=keys
        token={}
    else:app,secret,token=json.loads(protect(KEY.read_bytes(),False))
    def save(state):
        if state.kakao.get('refresh_token'):atomic(KEY,protect(dump([app,secret,state.kakao]).encode(),True))
    return kakao.KakaoClient(kakao.State(kakao=token),save,lambda:datetime.now(timezone.utc),app,secret)
def msg(a):
    dep=date.fromisoformat(a['dep'])
    return (f"✈ 네이버 참고가 · 예약가 미확인\n서울 ↔ {AREAS[a['area']]} · 직항 3박 4일\n"
            f"{dep:%m/%d} → {dep+3*DAY:%m/%d} 성인 1명 일반석\n왕복 {a['cost']:,}원 · 7일 평균 {a['avg']:,.0f}원\n"
            f"{a['discount']:.1f}% 하락 · {ktime(a['t']):%m/%d %H:%M} KST\n카드·수하물 미확인 · 홈에서 날짜 재검색")
def plan(db,s):
    with db:
        db.execute("UPDATE alerts SET state='expired' WHERE state='pending' AND run<>?",(s['run'],))
        for r in s['rows']:
            if not r['fresh'] or r['valid_days']!=7:continue
            d,area,p=r['departure'],s['area'],r['price_krw']
            t=r['checked_at']
            k=area+d
            if not r['qualifies']:
                db.execute("INSERT OR REPLACE INTO settings VALUES(?, 'true')",(k,))
                continue
            last=db.execute("SELECT * FROM alerts WHERE area=? AND dep=? AND state IN ('sent','unknown') ORDER BY id DESC LIMIT 1",(area,d)).fetchone()
            if last and (t-last['attempt']<86400 or (not get(db,k) and p*100>last['cost']*95)):continue
            db.execute("INSERT OR IGNORE INTO alerts(run,area,dep,t,cost,avg,discount,state) VALUES(?,?,?,?,?,?,?,'pending')",(s['run'],area,d,t,p,r['average_7d_krw'],r['discount_pct']))
def deliver(db,c,now=time.time,checkpoint=lambda:None,forward=None):
    ts=int(now())
    s=summary(db,ts)
    if not get(db,'notify') or not s['top3']:return
    plan(db,s)
    if ts<get(db,'pause',0):return
    c.maintain()
    start=int(ktime(ts).replace(hour=0,minute=0,second=0,microsecond=0).timestamp())
    n=db.execute('SELECT count(*) FROM alerts WHERE attempt>=?',(start,)).fetchone()[0]
    batch=db.execute("SELECT * FROM alerts WHERE run=? AND state='pending' AND attempt IS NULL ORDER BY discount DESC,cost,dep LIMIT ?",(s['run'],max(0,10-n))).fetchall()
    for a in batch:
        token=c.access()
        at=int(now())
        if not 0<=at-a['t']<7200 or ktime(at).date()!=ktime(ts).date():break
        with db:
            db.execute("UPDATE alerts SET state='unknown',attempt=? WHERE id=?",(at,a['id']))
            db.execute("DELETE FROM settings WHERE k=?",(a['area']+a['dep'],))
        checkpoint()
        out=c.send(token,msg(a),URL,('flight.naver.com',))
        with db:db.execute('UPDATE alerts SET state=?,code=? WHERE id=?',(out.state,out.code,a['id']))
        if out.retry_seconds:put(db,'pause',at+out.retry_seconds)
        c.save(c.state)
        checkpoint()
        if out.state!='sent':break
        if forward:
            forward(a,msg(a))
