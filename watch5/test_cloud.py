import unittest, tempfile, base64, os
from unittest.mock import patch
from pathlib import Path
import cloud, store, kakao
from cryptography.exceptions import InvalidTag

class TestCloud(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.home=Path(t.name)
        env=patch.dict(os.environ,dict(SAPPORO_KEY=base64.b64encode(os.urandom(32)).decode(),
            SAPPORO_STATE=str(self.home/'watch5.enc'),KAKAO_ON='true',MAIL_ON='true',
            KAKAO_REFRESH_TOKEN='test-only',KAKAO_REST_API_KEY='fake'),clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.db=store.dbopen(self.home)
        self.addCleanup(self.db.close)
        self.ts=int(store.datetime(2026,12,18,17,17,tzinfo=store.KST).timestamp())
        for i in range(1,8):
            t=self.ts-86400*i
            store.add(self.db,self.packet(t,400000),t)
        self.archive=cloud.Archive()
        self.hit=[]
        self.memo=kakao.Delivery('sent',200)

    def packet(self,t,cost):
        return dict(observed=t*1000,total=len(store.dates(store.ktime(t).date())),
            rows=[['2027-01-07',cost]],area='SPK',requests=1)

    def cycle(self,fail=False):
        def memo(token,text,*args):
            self.hit.append(('memo',text))
            return self.memo
        def mail(text):
            self.hit.append(('mail',text))
            if fail:
                raise TimeoutError
        with patch.object(cloud,'scan',return_value=self.packet(self.ts,300000)), \
             patch.object(kakao.KakaoClient,'maintain'),patch.object(kakao.KakaoClient,'access',return_value='test'), \
             patch.object(kakao.KakaoClient,'send',side_effect=memo),patch.object(cloud,'send_mail',side_effect=mail):
            cloud.cycle(self.db,lambda:self.archive.save(self.db),lambda:self.ts)

    def test_order_and_duplicate(self):
        self.cycle()
        self.cycle()
        self.assertEqual([x[0] for x in self.hit],['memo','mail'])
        self.assertEqual(self.hit[0][1],self.hit[1][1])
        self.assertIn('예약가 미확인',self.hit[0][1])

    def test_unconfirmed(self):
        self.memo=kakao.Delivery('unknown',None)
        with self.assertRaises(RuntimeError):self.cycle()
        self.cycle()
        self.assertEqual(len(self.hit),1)

    def test_mail_timeout(self):
        with self.assertRaises(RuntimeError):self.cycle(True)
        self.cycle()
        self.assertEqual(len(self.hit),2)
        self.assertEqual(self.db.execute('SELECT status FROM mail').fetchone()[0],'unknown')

    def test_disabled(self):
        os.environ['MAIL_ON']='false'
        self.cycle()
        self.assertEqual(len(self.hit),1)

    def test_restore(self):
        self.cycle()
        data=self.archive.path.read_bytes()
        self.assertNotIn(b'test-only',data)
        self.archive.load(self.home/'restore')
        other=store.dbopen(self.home/'restore')
        self.addCleanup(other.close)
        self.assertEqual(other.execute('SELECT status FROM mail').fetchone()[0],'sent')
        self.archive.path.write_bytes(data[:-1]+bytes([data[-1]^1]))
        with self.assertRaises(InvalidTag):self.archive.load(self.home/'bad')

    def test_pause(self):
        with patch.object(cloud,'scan',side_effect=PermissionError) as scan:
            with self.assertRaises(PermissionError):cloud.cycle(self.db,lambda:None,lambda:self.ts)
            cloud.cycle(self.db,lambda:None,lambda:self.ts)
            scan.assert_called_once()

    def test_main_only(self):
        self.assertEqual(store.URL,'https://flight.naver.com/')
        self.assertTrue(kakao.safe_https(store.URL))
        self.assertFalse(kakao.safe_https(store.URL+'flights/city/'+'sapporo'))
        graph=(cloud.ROOT/'graph.cjs').read_text('utf8')
        self.assertIn("const url='https://flight.naver.com/';",graph)
        self.assertNotIn('flights/city/',graph)

    def test_recipient(self):
        os.environ.update(GMAIL_USER='me@example.com',FRIEND_EMAIL='a@example.com,b@example.com')
        with self.assertRaises(ValueError):cloud.send_mail('test')

if __name__=='__main__':unittest.main()
