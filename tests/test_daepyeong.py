"""대중평 (daepyeong/): 예시 데이터·회원·리뷰 쓰기 권한·가게 주인 권한·사진·운영자·주소 나누기."""
import io
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import daepyeong  # noqa: E402


@pytest.fixture
def dp(tmp_path, monkeypatch):
    monkeypatch.setenv('DAEPYEONG_ADMIN_PASSWORD', 'pw')
    app = daepyeong.create_app(str(tmp_path / 'd.sqlite3'))
    app.config['TESTING'] = True
    return app


def token(cl, path='/'):
    html = cl.get(path).get_data(as_text=True)
    m = re.search(r'window\.DP_CSRF="([^"]+)"', html) or re.search(r'name="_csrf" value="([^"]+)"', html)
    return m.group(1)


def join(cl, nick='먹보', pw='secret1'):
    t = token(cl, '/join')
    return cl.post('/join', data={'_csrf': t, 'nick': nick, 'pw': pw, 'pw2': pw, 'agree': '1', 'next': '/'})


def put(cl, op, col, id, data):
    return cl.post('/api/doc', json={'op': op, 'col': col, 'id': id, 'data': data}, headers={'X-CSRF': token(cl)})


def test_home_has_boot_and_sample_data(dp):
    cl = dp.test_client()
    html = cl.get('/').get_data(as_text=True)
    assert '대중평' in html and '<!--DP_BOOT-->' not in html and '%%B%%' not in html
    assert '/static/dp.js' in html and 'window.DP_USER=null' in html
    st = cl.get('/api/state').get_json()
    assert len(st['shops']) == 6 and len(st['reviews']) == 12 and st['uid'] is None
    assert {s['data']['cat'] for s in st['shops']} >= {'뷰티', '운동', '카페', '놀거리'}  # 맛집만이 아니라 생활 가게 전체
    assert cl.get('/static/dp.js').status_code == 200
    assert cl.get('/manifest.webmanifest').get_json()['short_name'] == '대평'


def test_write_needs_login_and_csrf(dp):
    cl = dp.test_client()
    assert put(cl, 'set', 'reviews', 'r1x', {'shop': 's1', 'text': '맛있어요'}).status_code == 401
    join(cl)
    r = cl.post('/api/doc', json={'op': 'set', 'col': 'reviews', 'id': 'r1x', 'data': {'shop': 's1', 'text': 'x'}})
    assert r.status_code == 400  # CSRF 헤더 없음


def test_join_login_and_review(dp):
    cl = dp.test_client()
    assert join(cl).status_code == 302
    st = cl.get('/api/state').get_json()
    uid = st['uid']
    assert uid and st['nick'] == '먹보'
    assert put(cl, 'set', 'reviews', 'rnew', {'shop': 's1', 'stars': 5, 'text': '줄 설 만해요', 'uid': 'someone-else', 'nick': '가짜'}).status_code == 200
    rv = next(r for r in cl.get('/api/state').get_json()['reviews'] if r['id'] == 'rnew')['data']
    assert rv['uid'] == uid and 'nick' not in rv  # 남의 이름으로 못 씀
    assert rv['dishes'] == [] and rv['likes'] == 0 and rv['taste'] == 5  # 빠진 칸은 기본값
    assert put(cl, 'set', 'reviews', 'rbad', {'shop': 's1', 'text': 'x', 'stars': 99, 'photos': ['https://evil/x.jpg']}).status_code == 200
    rb = next(r for r in cl.get('/api/state').get_json()['reviews'] if r['id'] == 'rbad')['data']
    assert rb['stars'] == 5 and rb['photos'] == []
    assert put(cl, 'set', 'reviews', 'rnew', {'shop': 's1', 'text': '덮어쓰기'}).status_code == 409
    assert cl.get('/api/names?ids=' + uid).get_json()[uid]['name'] == '먹보'
    # 같은 닉네임은 가입 안 됨, 로그인은 됨
    cl2 = dp.test_client()
    assert '이미 있는 닉네임' in join(cl2).get_data(as_text=True)
    t = token(cl2, '/login')
    cl2.post('/login', data={'_csrf': t, 'nick': '먹보', 'pw': 'secret1'})
    assert cl2.get('/api/state').get_json()['uid'] == uid
    cl3 = dp.test_client()
    t = token(cl3, '/login')
    assert '맞지 않아요' in cl3.post('/login', data={'_csrf': t, 'nick': '먹보', 'pw': 'nope'}).get_data(as_text=True)


def test_profile_only_mine(dp):
    cl = dp.test_client()
    join(cl)
    uid = cl.get('/api/state').get_json()['uid']
    assert put(cl, 'set', 'profiles', uid, {'points': 10, 'favs': ['s1']}).status_code == 200
    assert cl.get('/api/state').get_json()['me']['favs'] == ['s1']
    assert put(cl, 'set', 'profiles', 'u-other', {'points': 999}).status_code == 403


def test_shop_owner_rights(dp):
    owner, other = dp.test_client(), dp.test_client()
    join(owner, '사장님')
    join(other, '손님')
    assert put(owner, 'set', 'shops', 'snew', {'name': '새 국밥집', 'mine': True, 'owner': 'x', 'deals': [], 'dishes': []}).status_code == 200
    shop = next(s for s in owner.get('/api/state').get_json()['shops'] if s['id'] == 'snew')
    assert shop['data']['owner'] == owner.get('/api/state').get_json()['uid']
    assert put(other, 'update', 'shops', 'snew', {'views': 999}).status_code == 200  # 조회수는 누구나, 1씩만
    assert put(dp.test_client(), 'update', 'shops', 'snew', {'views': 999}).status_code == 200  # 로그인 안 해도
    assert next(s for s in owner.get('/api/state').get_json()['shops'] if s['id'] == 'snew')['data']['views'] == 2
    assert put(other, 'update', 'shops', 'snew', {'wait': 3}).status_code == 200
    assert put(other, 'update', 'shops', 'snew', {'name': '바꿔치기'}).status_code == 403
    assert put(owner, 'update', 'shops', 'snew', {'name': '진짜 국밥집', 'owner': 'stolen'}).status_code == 200
    shop = next(s for s in owner.get('/api/state').get_json()['shops'] if s['id'] == 'snew')['data']
    assert shop['name'] == '진짜 국밥집' and shop['owner'] != 'stolen'
    # 답글은 그 가게 주인만, 좋아요는 누구나
    put(other, 'set', 'reviews', 'rq', {'shop': 'snew', 'text': '국물 좋아요'})
    assert put(other, 'update', 'reviews', 'rq', {'reply': '셀프 답글'}).status_code == 403
    assert put(owner, 'update', 'reviews', 'rq', {'reply': '감사합니다'}).status_code == 200
    assert put(owner, 'update', 'reviews', 'rq', {'likes': 1}).status_code == 200
    assert put(owner, 'update', 'reviews', 'rq', {'text': '남의 리뷰 고치기'}).status_code == 403


def test_reports_and_bad_input(dp):
    cl = dp.test_client()
    join(cl)
    assert put(cl, 'set', 'reports', 'f1', {'shop': 's1', 'kind': '영업시간', 'text': '월요일 휴무'}).status_code == 200
    assert put(cl, 'update', 'reports', 'f1', {'text': 'x'}).status_code == 403
    assert put(cl, 'set', 'secrets', 'x', {}).status_code == 400
    assert put(cl, 'set', 'reviews', '../x', {'text': 'a'}).status_code == 400
    assert put(cl, 'set', 'reviews', 'big', {'shop': 's1', 'text': 'a' * 70000}).status_code == 400


def test_photo_upload(dp):
    from PIL import Image
    cl = dp.test_client()
    buf = io.BytesIO()
    Image.new('RGB', (2400, 1200), 'orange').save(buf, 'PNG')
    def up():
        buf.seek(0)
        return cl.post('/api/upload', data={'f': (io.BytesIO(buf.getvalue()), 'a.png')}, headers={'X-CSRF': token(cl)}, content_type='multipart/form-data')
    assert up().status_code == 401
    join(cl)
    url = up().get_json()['id']
    assert re.fullmatch(r'/img/[0-9a-f]{24}\.jpg', url)
    r = cl.get(url)
    assert r.status_code == 200 and r.mimetype == 'image/jpeg'
    assert max(Image.open(io.BytesIO(r.data)).size) == 1600
    assert cl.get('/img/../d.sqlite3').status_code == 404


def test_admin(dp):
    cl = dp.test_client()
    assert cl.get('/admin').status_code == 302
    t = token(cl, '/admin/login')
    cl.post('/admin/login', data={'_csrf': t, 'pw': 'pw'})
    html = cl.get('/admin').get_data(as_text=True)
    assert '예시 데이터 18' in html
    cl.post('/admin', data={'_csrf': t, 'act': 'clear_sample'})
    st = cl.get('/api/state').get_json()
    assert st['shops'] == [] and st['reviews'] == []
    cl.post('/admin', data={'_csrf': t, 'act': 'seed'})
    assert len(cl.get('/api/state').get_json()['shops']) == 6
    cl.post('/admin', data={'_csrf': t, 'act': 'del', 'col': 'shops', 'id': 's1', 'tab': 'shops'})
    st = cl.get('/api/state').get_json()
    assert 's1' not in {s['id'] for s in st['shops']} and all(r['data']['shop'] != 's1' for r in st['reviews'])


def test_blocked_user_cannot_write(dp):
    cl = dp.test_client()
    join(cl)
    uid = cl.get('/api/state').get_json()['uid']
    adm = dp.test_client()
    t = token(adm, '/admin/login')
    adm.post('/admin/login', data={'_csrf': t, 'pw': 'pw'})
    adm.post('/admin', data={'_csrf': t, 'act': 'block', 'id': uid, 'tab': 'users'})
    assert put(cl, 'set', 'reviews', 'rb', {'shop': 's1', 'text': '광고'}).status_code == 401


def test_mount(monkeypatch, tmp_path):
    def main(env, start):
        start('200 OK', [('Content-Type', 'text/plain')])
        return [b'MAIN']

    from werkzeug.test import Client
    monkeypatch.setenv('DAEPYEONG_DB', str(tmp_path / 'm.sqlite3'))
    monkeypatch.delenv('DAEPYEONG_HOST', raising=False)
    monkeypatch.delenv('DAEPYEONG_PREVIEW', raising=False)
    assert daepyeong.mount(main) is main
    monkeypatch.setenv('DAEPYEONG_PREVIEW', '1')
    c = Client(daepyeong.mount(main))
    assert c.get('/').get_data() == b'MAIN'
    assert c.get('/daepyeong').headers['Location'].endswith('/daepyeong/')
    html = c.get('/daepyeong/').get_data(as_text=True)
    assert 'window.DP_BASE="/daepyeong"' in html and '/daepyeong/static/dp.js' in html
    monkeypatch.setenv('DAEPYEONG_HOST', 'daepyeong.kr')
    c = Client(daepyeong.mount(main))
    assert 'window.DP_BASE=""' in c.get('/', headers={'Host': 'www.daepyeong.kr'}).get_data(as_text=True)
    r = c.get('/daepyeong/admin?x=1')
    assert r.status_code == 302 and r.headers['Location'] == 'https://daepyeong.kr/admin?x=1'


def _img(cl):
    from PIL import Image
    b = io.BytesIO()
    Image.new('RGB', (40, 30), 'yellow').save(b, 'PNG')
    r = cl.post('/api/upload', data={'f': (io.BytesIO(b.getvalue()), 'a.png')}, headers={'X-CSRF': token(cl)},
                content_type='multipart/form-data')
    return r.get_json()['id']


def test_real_review_tags_sponsored_and_receipt(dp):
    """진짜 리뷰: 키워드는 5개까지, 협찬 표시, 방문 인증은 본인이 못 붙이고 운영자가 영수증을 보고 붙인다."""
    cl = dp.test_client()
    join(cl)
    rc = _img(cl)
    data = {'shop': 's3', 'text': '좋아요', 'tags': ['맛있어요', 1, '', 'a' * 30, 'b', 'c', 'd', 'e'],
            'sponsored': 1, 'verified': True, 'receipt': rc}
    assert put(cl, 'set', 'reviews', 'rv1', data).status_code == 200
    put(cl, 'set', 'reviews', 'rv2', {'shop': 's3', 'text': '그냥', 'receipt': 'https://evil.example/x.jpg'})
    st = {r['id']: r['data'] for r in cl.get('/api/state').get_json()['reviews']}
    r = st['rv1']
    assert r['tags'] == ['맛있어요', 'a' * 12, 'b', 'c', 'd'] and r['sponsored'] is True and r['verified'] is False
    assert 'receipt' not in r and r['pending'] is True  # 영수증 주소는 아무에게도 안 보임
    assert 'receipt' not in st['rv2'] and 'pending' not in st['rv2']
    # 운영자 화면에서 인증
    ad = dp.test_client()
    t = token(ad, '/admin/login')
    ad.post('/admin/login', data={'_csrf': t, 'pw': 'pw'})
    page = ad.get('/admin?tab=receipts').get_data(as_text=True)
    assert rc in page and '인증 붙이기' in page
    ad.post('/admin', data={'_csrf': t, 'act': 'verify', 'id': 'rv1', 'tab': 'receipts'})
    r = {r['id']: r['data'] for r in cl.get('/api/state').get_json()['reviews']}['rv1']
    assert r['verified'] is True and 'pending' not in r
    assert rc not in ad.get('/admin?tab=receipts').get_data(as_text=True)


def test_owner_cannot_review_own_shop_and_report_review(dp):
    cl = dp.test_client()
    join(cl, '사장')
    assert put(cl, 'set', 'shops', 'my1', {'name': '내 가게', 'cat': '뷰티', 'mine': True}).status_code == 200
    r = put(cl, 'set', 'reviews', 'self1', {'shop': 'my1', 'text': '최고예요'})
    assert r.status_code == 403
    assert put(cl, 'set', 'reports', 'p1', {'shop': 's1', 'review': 'r0', 'kind': '리뷰 신고', 'text': '광고 같아요'}).status_code == 200


def test_intro_page(dp):
    cl = dp.test_client()
    html = cl.get('/intro').get_data(as_text=True)
    assert '진짜 리뷰' in html and 'intro/home.jpg' in html
    assert cl.get('/static/intro/reviews.jpg').status_code == 200
    assert b'/intro' in cl.get('/sitemap.xml').data


def test_old_sample_data_is_replaced_but_real_data_kept(tmp_path, monkeypatch):
    import json, sqlite3
    db = tmp_path / 'old.sqlite3'
    daepyeong.create_app(str(db))
    con = sqlite3.connect(db)
    with con:
        con.execute("DELETE FROM docs WHERE col='meta'")
        con.execute("INSERT INTO docs(col,id,data,uid) VALUES('shops','old1',?, 'sample')", (json.dumps({'name': '옛 예시'}),))
        con.execute("INSERT INTO docs(col,id,data,uid) VALUES('shops','real1',?, 'u1')", (json.dumps({'name': '진짜 가게'}),))
    con.close()
    cl = daepyeong.create_app(str(db)).test_client()
    ids = {s['id'] for s in cl.get('/api/state').get_json()['shops']}
    assert 'old1' not in ids and 'real1' in ids and len(ids) == 7


def test_social_login_creates_member_and_logs_in(dp, monkeypatch):
    monkeypatch.setenv('KAKAO_REST_API_KEY', 'k')
    monkeypatch.delenv('NAVER_CLIENT_ID', raising=False)
    monkeypatch.setenv('GOOGLE_CLIENT_ID', 'g')
    monkeypatch.setenv('GOOGLE_CLIENT_SECRET', 'gs')
    monkeypatch.setattr(daepyeong, 'fetch_social', lambda p, code, state, ru: {'uid': '42', 'nickname': '먹보 곰!'})
    cl = dp.test_client()
    assert '구글로 로그인' in cl.get('/login').get_data(as_text=True)
    assert 'accounts.google.com' in cl.get('/auth/google/start').headers['Location']
    assert '카카오로 로그인' in cl.get('/login').get_data(as_text=True)
    assert '네이버' not in cl.get('/login').get_data(as_text=True)  # 키 없으면 버튼 안 보임
    r = cl.get('/auth/kakao/start?next=/')
    assert r.status_code == 302 and 'kauth.kakao.com' in r.headers['Location'] and '%2Fauth%2Fkakao%2Fcallback' in r.headers['Location']
    with cl.session_transaction() as s:
        state = s['dp_oauth']['state']
    assert cl.get('/auth/kakao/callback?code=c&state=bad').status_code == 302
    with cl.session_transaction() as s:
        s['dp_oauth'] = {'p': 'kakao', 'state': state, 'next': '/'}
    r = cl.get(f'/auth/kakao/callback?code=c&state={state}')
    assert r.status_code == 302
    st = cl.get('/api/state').get_json()
    assert st['uid']
    first = st['uid']
    # 같은 카카오 계정으로 다시 로그인하면 같은 회원
    cl.post('/logout', headers={'X-CSRF': ''})
    with cl.session_transaction() as s:
        s.clear(); s['dp_oauth'] = {'p': 'kakao', 'state': 'x', 'next': '/'}
    cl.get('/auth/kakao/callback?code=c&state=x')
    assert cl.get('/api/state').get_json()['uid'] == first


def test_terms_and_privacy_pages(dp):
    cl = dp.test_client()
    t = cl.get('/terms')
    assert t.status_code == 200 and '이용약관' in t.get_data(as_text=True)
    p = cl.get('/privacy')
    assert p.status_code == 200 and '개인정보' in p.get_data(as_text=True)
    assert '/privacy' in cl.get('/join').get_data(as_text=True)


def test_customer_can_register_visited_shop_and_review_it(dp):
    guest = dp.test_client()
    join(guest, '단골손님')
    assert put(guest, 'set', 'shops', 'svisit', {'name': '다녀온 국밥집', 'deals': [], 'dishes': []}).status_code == 200
    shop = next(s for s in guest.get('/api/state').get_json()['shops'] if s['id'] == 'svisit')['data']
    assert shop['owner'] == '' and shop['by'] == guest.get('/api/state').get_json()['uid']
    assert put(guest, 'set', 'reviews', 'rvisit', {'shop': 'svisit', 'text': '국물이 진해요', 'stars': 5}).status_code == 200
