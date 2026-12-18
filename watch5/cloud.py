"""One scheduled run. Only the parent has storage and messaging credentials."""
import base64, json, os, re, smtplib, ssl, subprocess, sys, tempfile, time, zlib
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import store, kakao, notify

ENV = os.environ
ROOT = Path(__file__).resolve().parent


class Archive:
    def __init__(self):
        self.key = base64.b64decode(ENV['SAPPORO_KEY'], validate=True)
        if len(self.key) != 32:
            raise ValueError('key')
        self.bucket = ENV.get('SAPPORO_BUCKET')
        if self.bucket:
            from google.cloud import storage
            self.blob = storage.Client().bucket(self.bucket).blob('watch5.enc')
            self.generation = 0
        else:
            self.path = Path(ENV.get('SAPPORO_STATE', 'watch5.enc')).resolve()

    def load(self, home):
        if self.bucket:
            if not self.blob.exists():
                return
            self.blob.reload()
            self.generation = self.blob.generation
            data = self.blob.download_as_bytes(if_generation_match=self.generation)
        else:
            if not self.path.exists():
                return
            data = self.path.read_bytes()
        raw = AESGCM(self.key).decrypt(data[:12], data[12:], b'Sapporo5')
        store.atomic(home/'watch.sqlite3', zlib.decompress(raw))

    def save(self, db):
        nonce = os.urandom(12)
        data = nonce + AESGCM(self.key).encrypt(nonce, zlib.compress(db.serialize()), b'Sapporo5')
        if self.bucket:
            self.blob.upload_from_string(data, if_generation_match=self.generation)
            self.generation = self.blob.generation
        else:
            store.atomic(self.path, data)
            if ENV.get('GITHUB_ACTIONS') == 'true':
                for args in (['add','--',str(self.path)],
                             ['-c','user.name=Sapporo','-c','user.email=41898282+github-actions[bot]@users.noreply.github.com','commit','-qm','Update encrypted watch state','--',str(self.path)],
                             ['push','origin','HEAD:refs/heads/watch5-state']):
                    subprocess.run(['git',*args], check=True, timeout=40, capture_output=True)


def scan():
    keys = ('PATH','SYSTEMROOT','WINDIR','TEMP','TMP','PATHEXT','COMSPEC','PROGRAMFILES',
            'PROGRAMFILES(X86)','LOCALAPPDATA','APPDATA','USERPROFILE','HOME','DISPLAY','XAUTHORITY','LANG')
    env = {k:v for k,v in ENV.items() if k.upper() in keys}
    env['NODE_PATH'] = str(ROOT/'node_modules')
    with tempfile.TemporaryDirectory() as d:
        r = subprocess.run(['node',str(ROOT/'graph.cjs')], cwd=d, env=env,
                           capture_output=True, timeout=460)
        log = r.stdout.decode('utf8','replace')
        for line in log.splitlines():
            if line.startswith('GRAPH | ') and '왕복 참고가' not in line and '미확인 출발일' not in line:
                print(line[:300],flush=True)
        if re.search('접근 중지|인증 화면|접근 확인|경로 불허|진단 요청 상한|탐색 규칙 대신|HTTP (401|403|429)|탐색 규칙 요청 한도',log):
            raise PermissionError()
        r.check_returncode()
        return json.loads((Path(d)/'quotes.json').read_text('utf8'))


def send_mail(text):
    sender, target = ENV['GMAIL_USER'], ENV['FRIEND_EMAIL']
    if not all(re.fullmatch(r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}', x) for x in (sender,target)):
        raise ValueError('address')
    message = EmailMessage()
    message['From'], message['To'] = sender, target
    message['Subject'] = '삿포로 직항 왕복 참고가 하락'
    message.set_content(text+'\n'+store.URL)
    with smtplib.SMTP_SSL('smtp.gmail.com',465,timeout=15,context=ssl.create_default_context()) as smtp:
        smtp.login(sender, ENV['GMAIL_APP_PASSWORD'])
        smtp.send_message(message)


def cycle(db, checkpoint, now=time.time):
    if not store.dates(store.ktime(now()).date()):
        print('Season ended')
        return
    if store.get(db,'halt') and ENV.get('RESUME')!='true':
        print('Paused. Review previous failure before resume.')
        return
    if ENV.get('RESUME')=='true':
        store.put(db,'halt',False)
        store.put(db,'errors',0)
    try:
        packet=scan()
        store.add(db,packet,now())
    except Exception as ex:
        count=store.get(db,'errors',0)+1
        store.failure(db,now(),'error')
        store.put(db,'errors',count)
        store.put(db,'halt',isinstance(ex,PermissionError) or count>=3)
        checkpoint()
        raise
    store.put(db,'errors',0)
    checkpoint()
    if ENV.get('KAKAO_ON')!='true':
        print('Collection only')
        return
    state=kakao.State(kakao=store.get(db,'oauth',{}))
    def save(s):
        if s.kakao!=store.get(db,'oauth',{}):
            store.put(db,'oauth',s.kakao)
            checkpoint()
    c=kakao.KakaoClient.from_env(state,save,lambda:datetime.now(timezone.utc))
    if not ENV.get('KAKAO_REST_API_KEY') or not ENV.get('KAKAO_REFRESH_TOKEN'):
        raise ValueError('Kakao credentials missing')
    c.seed(ENV['KAKAO_REFRESH_TOKEN'])
    store.put(db,'notify',True)
    db.execute('CREATE TABLE IF NOT EXISTS mail(alert INTEGER PRIMARY KEY,status TEXT)')
    errors=[]
    def forward(a,text):
        with db:
            db.execute("INSERT INTO mail VALUES(?,'unknown')",(a['id'],))
        checkpoint()
        try:
            send_mail(text)
        except Exception:
            errors.append('mail')
            return
        with db:
            db.execute("UPDATE mail SET status='sent' WHERE alert=?",(a['id'],))
        checkpoint()
    notify.deliver(db,c,now,checkpoint,forward if ENV.get('MAIL_ON')=='true' else None)
    checkpoint()
    if errors or db.execute("SELECT 1 FROM alerts WHERE run=(SELECT max(id) FROM runs) AND attempt IS NOT NULL AND state!='sent'").fetchone():
        raise RuntimeError('delivery')


def main():
    if '--probe' in sys.argv:
        with tempfile.TemporaryDirectory() as d:
            db=store.dbopen(Path(d))
            try:
                store.add(db,scan(),time.time())
            finally:
                db.close()
        return
    archive=Archive()
    with tempfile.TemporaryDirectory() as d:
        archive.load(Path(d))
        db=store.dbopen(Path(d))
        try:
            cycle(db,lambda:archive.save(db))
        finally:
            db.close()


if __name__=='__main__':
    try:
        main()
    except Exception as e:
        print('Watch failed:',type(e).__name__,flush=True)
        sys.exit(1)
