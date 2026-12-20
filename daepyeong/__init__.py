"""대중평: 대중이 매긴 별점, 우리 동네 진짜 맛집 (운영자 2026-12-20).

따종디엔핑(大众点评)식 생활 가게 리뷰(맛집·카페·뷰티·운동·숙소 등). 화면은 한 장짜리 앱(page/index.html)이고, 데이터는 이 서버의 JSON API로 주고받는다.
- 손님: /  (검색·랭킹·공동구매·체험단·리뷰 피드·내 정보 모두 한 화면 안에서)
- 회원: /join  /login  /logout  (닉네임 + 비밀번호), /auth/kakao|naver/start → callback (소보루와 같은 키, members.fetch_profile)
- API: /api/state  /api/doc  /api/upload  /api/names  /img/<파일>
- 운영자: /admin  (제보·리뷰·가게 관리, 예시 데이터 넣기/지우기)
데이터는 문서(docs) 표 하나에 모음: shops / reviews / reports / profiles. 화면이 쓰는 모양 그대로 JSON으로 둔다.
처음 켤 때 가게가 하나도 없으면 예시 가게 6곳·리뷰 12개(sample.json)를 넣는다. 예시 데이터 판(SAMPLE_VER)이 바뀌면
예시(uid='sample')만 새 판으로 바꾼다. 실제 사용자 데이터는 건드리지 않는다. 운영자 화면에서 지울 수 있다.

소보루 서버(app.py) 안에서 따로 돈다: DAEPYEONG_HOST 주소로 오면 이 앱, DAEPYEONG_PREVIEW=1이면 /daepyeong 아래에서도 열림.
DB는 따로 (DAEPYEONG_DB). 사진은 DB 옆 daepyeong-img 폴더.
"""
import contextlib
import datetime
import hmac
import io
import json
import os
import re
import secrets
import sqlite3
from pathlib import Path

import bcrypt
from flask import Flask, Response, abort, flash, jsonify, redirect, render_template, request, send_from_directory, session, url_for

BASE = Path(__file__).parent
GOOGLE = dict(name='구글', key='GOOGLE_CLIENT_ID', secret='GOOGLE_CLIENT_SECRET',
              authorize='https://accounts.google.com/o/oauth2/v2/auth', token='https://oauth2.googleapis.com/token',
              me='https://openidconnect.googleapis.com/v1/userinfo')


def provider_cfg(p):
    if p == 'google':
        return GOOGLE
    import members
    return members.PROVIDERS.get(p)


def fetch_social(p, code, state, redirect_uri):
    """인가 코드 → {'uid','nickname',...}. 카카오·네이버는 소보루(members)와 같은 코드, 구글은 여기서. 실패하면 None."""
    import members
    if p != 'google':
        return members.fetch_profile(p, code, state, redirect_uri)
    form = dict(grant_type='authorization_code', client_id=os.getenv(GOOGLE['key'], '').strip(),
                client_secret=os.getenv(GOOGLE['secret'], '').strip(), code=code, redirect_uri=redirect_uri)
    try:
        st, tok = members.http('POST', GOOGLE['token'], form)
        access = tok.get('access_token') if st == 200 else None
        if not access:
            return None
        st, me = members.http('GET', GOOGLE['me'], headers={'Authorization': 'Bearer ' + access})
    except (OSError, ValueError):
        return None
    if st != 200 or not me.get('sub'):
        return None
    return dict(uid=str(me['sub']), nickname=(me.get('name') or me.get('given_name') or '').strip())
COLS = ('shops', 'reviews', 'reports', 'profiles')
IMG_RE = r'(/[a-z]+)*/img/[0-9a-f]{24}\.jpg'
# 가게 주인이 아닌 회원이 바꿀 수 있는 가게 칸 (추천 메뉴 수, 공구 판매 수, 대기 팀 수). 조회수는 따로 1씩
SHOP_PUBLIC_FIELDS = {'dishes', 'deals', 'wait'}
MAX_DOC = 64 * 1024
SCHEMA = """
CREATE TABLE IF NOT EXISTS social(provider TEXT NOT NULL, sub TEXT NOT NULL, uid TEXT NOT NULL, created TEXT, PRIMARY KEY(provider, sub));
CREATE TABLE IF NOT EXISTS docs(col TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL, uid TEXT DEFAULT '', created TEXT, updated TEXT, PRIMARY KEY(col, id));
CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, nick TEXT UNIQUE NOT NULL, pw TEXT NOT NULL, created TEXT, blocked INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS docs_uid ON docs(uid);
"""
NICK_RE = re.compile(r'^[0-9A-Za-z가-힣_]{2,12}$')


def now():
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def create_app(db_path=None):
    dp = Flask(__name__, template_folder=str(BASE / 'templates'), static_folder=str(BASE / 'static'), static_url_path='/static')
    dp.secret_key = os.getenv('SECRET_KEY') or secrets.token_hex(32)
    dp.config.update(SESSION_COOKIE_NAME='daepyeong', SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax',
                     SESSION_COOKIE_SECURE=os.getenv('HTTPS_ONLY') == '1', MAX_CONTENT_LENGTH=12 * 1024 * 1024,
                     PERMANENT_SESSION_LIFETIME=datetime.timedelta(days=180))
    DB = Path(db_path or os.getenv('DAEPYEONG_DB', str(BASE.parent / 'daepyeong.sqlite3')))
    IMG = DB.parent / 'daepyeong-img'
    PAGE = (BASE / 'page' / 'index.html').read_text(encoding='utf-8')

    @contextlib.contextmanager
    def conn():
        db = sqlite3.connect(DB, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    SAMPLE_VER = '2026-12-20c'

    def seed(db):
        data = json.loads((BASE / 'sample.json').read_text(encoding='utf-8'))
        t = now()
        db.execute("INSERT OR REPLACE INTO docs(col,id,data,uid,created,updated) VALUES('meta','sample_ver',?,'',?,?)",
                   (json.dumps(SAMPLE_VER), t, t))
        for sid, s in data['shops'].items():
            db.execute('INSERT OR IGNORE INTO docs(col,id,data,uid,created,updated) VALUES(?,?,?,?,?,?)',
                       ('shops', sid, json.dumps({**s, 'sample': 1}, ensure_ascii=False), 'sample', t, t))
        for rid, r in data['reviews'].items():
            db.execute('INSERT OR IGNORE INTO docs(col,id,data,uid,created,updated) VALUES(?,?,?,?,?,?)',
                       ('reviews', rid, json.dumps(r, ensure_ascii=False), 'sample', t, t))

    def init():
        DB.parent.mkdir(parents=True, exist_ok=True)
        with conn() as db:
            db.executescript(SCHEMA)
            if os.getenv('DAEPYEONG_SEED', '1') == '1':
                if not db.execute("SELECT 1 FROM docs WHERE col='shops'").fetchone():
                    seed(db)
                elif db.execute("SELECT 1 FROM docs WHERE uid='sample'").fetchone():
                    row = db.execute("SELECT data FROM docs WHERE col='meta' AND id='sample_ver'").fetchone()
                    if not row or json.loads(row['data']) != SAMPLE_VER:
                        db.execute("DELETE FROM docs WHERE uid='sample'")
                        seed(db)
    init()
    dp.conn = conn

    # ── 공통 ─────────────────────────────────────────
    def csrf():
        if '_csrf' not in session:
            session['_csrf'] = secrets.token_urlsafe(24)
        return session['_csrf']

    @dp.before_request
    def check_csrf():
        if request.method == 'POST':
            sent = request.headers.get('X-CSRF') or request.form.get('_csrf', '')
            if not (session.get('_csrf') and hmac.compare_digest(sent, session['_csrf'])):
                if request.path.startswith('/api/') or request.path == '/logout':
                    return jsonify(error='화면을 새로고침한 뒤 다시 해 주세요.'), 400
                abort(400, '화면을 새로고침한 뒤 다시 해 주세요.')

    @dp.after_request
    def headers(resp):
        resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
        resp.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
        if request.path.startswith('/api/'):
            resp.headers['Cache-Control'] = 'no-store'
        return resp

    def me():
        uid = session.get('uid')
        if not uid:
            return None
        with conn() as db:
            u = db.execute('SELECT id,nick,blocked FROM users WHERE id=?', (uid,)).fetchone()
        if not u or u['blocked']:
            session.pop('uid', None)
            return None
        return u

    def admin_ok():
        return session.get('dp_admin') is True

    def safe_next(n):
        n = n or '/'
        return n if n.startswith('/') and not n.startswith('//') else '/'

    @dp.context_processor
    def ctx():
        return dict(csrf=csrf)

    # ── 화면 ─────────────────────────────────────────
    @dp.route('/')
    def home():
        u = me()
        b = request.script_root
        boot = ('<script>window.DP_BASE=%s;window.DP_CSRF=%s;window.DP_USER=%s;</script>\n'
                '<script src="%s/static/dp.js?v=%d"></script>') % (
            json.dumps(b), json.dumps(csrf()),
            json.dumps({'uid': u['id'], 'name': u['nick']} if u else None, ensure_ascii=False).replace('<', '\\u003c'),
            b, int((BASE / 'static' / 'dp.js').stat().st_mtime))
        html = PAGE.replace('<!--DP_BOOT-->', boot).replace('%%B%%', b)
        return Response(html, mimetype='text/html')

    @dp.route('/manifest.webmanifest')
    def manifest():
        b = request.script_root
        m = {'name': '대중평', 'short_name': '대평', 'description': '대중이 매긴 별점, 동네 가게 진짜 리뷰',
             'start_url': b + '/', 'scope': b + '/', 'display': 'standalone', 'lang': 'ko',
             'background_color': '#FFD21F', 'theme_color': '#FFD21F',
             'icons': [{'src': f'{b}/static/icon-192.png', 'sizes': '192x192', 'type': 'image/png'},
                       {'src': f'{b}/static/icon-512.png', 'sizes': '512x512', 'type': 'image/png'}]}
        return Response(json.dumps(m, ensure_ascii=False), mimetype='application/manifest+json')

    @dp.route('/favicon.ico')
    def favicon():
        return send_from_directory(BASE / 'static', 'favicon-32.png')

    @dp.route('/intro')
    def intro():
        return render_template('dp_intro.html')

    def legal(kind):
        contact = os.environ.get('DAEPYEONG_CONTACT') or '서비스 안의 문의 또는 운영자에게 연락해 주세요.'
        return render_template('dp_legal.html', kind=kind, contact=contact,
                               effective=os.environ.get('DAEPYEONG_TERMS_DATE', '2026년 12월 21일'))

    @dp.route('/terms')
    def terms():
        return legal('terms')

    @dp.route('/privacy')
    def privacy():
        return legal('privacy')

    @dp.route('/robots.txt')
    def robots():
        return Response(f'User-agent: *\nDisallow: /admin\nDisallow: /api/\nSitemap: {request.url_root}sitemap.xml\n', mimetype='text/plain')

    @dp.route('/sitemap.xml')
    def sitemap():
        return Response(f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                        f'<url><loc>{request.url_root}</loc></url><url><loc>{request.url_root}intro</loc></url></urlset>', mimetype='application/xml')

    # ── 회원 ─────────────────────────────────────────
    @dp.route('/join', methods=['GET', 'POST'])
    def join():
        nxt = safe_next(request.values.get('next'))
        if request.method == 'POST':
            f = request.form
            nick, pw = f.get('nick', '').strip(), f.get('pw', '')
            if not NICK_RE.match(nick):
                flash('닉네임은 한글·영어·숫자 2~12자로 정해 주세요.')
            elif len(pw) < 6:
                flash('비밀번호는 6자 이상으로 해 주세요.')
            elif pw != f.get('pw2', ''):
                flash('비밀번호 확인이 맞지 않아요.')
            elif not f.get('agree'):
                flash('이용약관과 개인정보 처리에 동의해 주세요.')
            else:
                uid = 'u' + secrets.token_hex(8)
                try:
                    with conn() as db:
                        db.execute('INSERT INTO users(id,nick,pw,created) VALUES(?,?,?,?)',
                                   (uid, nick, bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode(), now()))
                except sqlite3.IntegrityError:
                    flash('이미 있는 닉네임이에요. 다른 닉네임으로 해 주세요.')
                else:
                    session.clear()
                    session.permanent = True
                    session['uid'] = uid
                    return redirect(request.script_root + nxt)
        return render_template('dp_auth.html', mode='join', nxt=nxt)

    @dp.route('/login', methods=['GET', 'POST'])
    def login():
        nxt = safe_next(request.values.get('next'))
        if request.method == 'POST':
            nick, pw = request.form.get('nick', '').strip(), request.form.get('pw', '')
            with conn() as db:
                u = db.execute('SELECT id,pw,blocked FROM users WHERE nick=?', (nick,)).fetchone()
            if u and not u['blocked'] and bcrypt.checkpw(pw.encode(), u['pw'].encode()):
                session.clear()
                session.permanent = True
                session['uid'] = u['id']
                return redirect(request.script_root + nxt)
            flash('닉네임이나 비밀번호가 맞지 않아요.')
        return render_template('dp_auth.html', mode='login', nxt=nxt)

    # ── 카카오·네이버 로그인 ─────────────────────────
    # 키는 소보루 사이트와 같은 것(KAKAO_REST_API_KEY·KAKAO_CLIENT_SECRET, NAVER_CLIENT_ID·NAVER_CLIENT_SECRET)과
    # 구글(GOOGLE_CLIENT_ID·GOOGLE_CLIENT_SECRET)을 쓴다. 키가 있는 것만 버튼이 보인다.
    # 각 개발자 콘솔에 Redirect URI  https://<대중평 주소>/auth/<kakao|naver|google>/callback 을 추가해야 한다.
    SOCIAL = {'kakao': '카카오', 'naver': '네이버', 'google': '구글'}

    def social_ready(p):
        cfg = provider_cfg(p)
        if p not in SOCIAL or not cfg or os.getenv('DAEPYEONG_' + p.upper(), '1') == '0':
            return False
        return bool(os.getenv(cfg['key'], '').strip()) and (p == 'kakao' or bool(os.getenv(cfg['secret'], '').strip()))

    def social_list():
        return [(p, SOCIAL[p]) for p in SOCIAL if social_ready(p)]
    dp.jinja_env.globals['social_list'] = social_list

    def social_redirect(p):
        base = os.getenv('DAEPYEONG_OAUTH_BASE', '').strip().rstrip('/') or ('https://' + request.host)
        return f'{base}{request.script_root}/auth/{p}/callback'

    def new_nick(db, want):
        want = re.sub(r'[^0-9A-Za-z가-힣_]', '', want or '')[:9]
        if len(want) < 2:
            want = '대평'
        for i in range(50):
            n = want if i == 0 and len(want) >= 2 else f'{want}{secrets.randbelow(9000) + 1000}'
            if not db.execute('SELECT 1 FROM users WHERE nick=?', (n,)).fetchone():
                return n
        return 'u' + secrets.token_hex(5)

    @dp.route('/auth/<p>/start')
    def social_start(p):
        if not social_ready(p):
            abort(404)
        import urllib.parse
        cfg = provider_cfg(p)
        state = secrets.token_urlsafe(24)
        session['dp_oauth'] = {'p': p, 'state': state, 'next': safe_next(request.args.get('next'))}
        q = dict(response_type='code', client_id=os.getenv(cfg['key'], '').strip(), redirect_uri=social_redirect(p), state=state)
        if p == 'google':
            q['scope'] = 'openid profile'
        return redirect(cfg['authorize'] + '?' + urllib.parse.urlencode(q))

    @dp.route('/auth/<p>/callback')
    def social_callback(p):
        if not social_ready(p):
            abort(404)
        info = session.pop('dp_oauth', None)
        if not info or info.get('p') != p or not hmac.compare_digest(str(info.get('state', '')), request.args.get('state', '')):
            flash('로그인을 다시 시작해 주세요.')
            return redirect(url_for('login'))
        if request.args.get('error') or not request.args.get('code'):
            flash(SOCIAL[p] + ' 로그인을 취소했어요.')
            return redirect(url_for('login'))
        prof = fetch_social(p, request.args['code'], request.args.get('state', ''), social_redirect(p))
        if not prof:
            flash(SOCIAL[p] + ' 로그인에 실패했어요. 잠시 뒤 다시 해 주세요.')
            return redirect(url_for('login'))
        with conn() as db:
            row = db.execute('SELECT uid FROM social WHERE provider=? AND sub=?', (p, prof['uid'])).fetchone()
            uid = row['uid'] if row else None
            if uid:
                u = db.execute('SELECT blocked FROM users WHERE id=?', (uid,)).fetchone()
                if not u:
                    db.execute('DELETE FROM social WHERE provider=? AND sub=?', (p, prof['uid']))
                    uid = None
                elif u['blocked']:
                    flash('이용이 제한된 계정이에요.')
                    return redirect(url_for('login'))
            if not uid:
                uid = 'u' + secrets.token_hex(8)
                db.execute('INSERT INTO users(id,nick,pw,created) VALUES(?,?,?,?)',
                           (uid, new_nick(db, prof.get('nickname')), bcrypt.hashpw(secrets.token_bytes(24), bcrypt.gensalt()).decode(), now()))
                db.execute('INSERT INTO social(provider,sub,uid,created) VALUES(?,?,?,?)', (p, prof['uid'], uid, now()))
        session.clear()
        session.permanent = True
        session['uid'] = uid
        return redirect(request.script_root + info.get('next', '/'))

    @dp.route('/logout', methods=['POST'])
    def logout():
        session.pop('uid', None)
        return jsonify(ok=True)

    # ── API ──────────────────────────────────────────
    def load(rows):
        out = []
        for r in rows:
            try:
                out.append({'id': r['id'], 'data': json.loads(r['data'])})
            except ValueError:
                pass
        return out

    @dp.route('/api/state')
    def state():
        u = me()
        with conn() as db:
            shops = load(db.execute("SELECT id,data FROM docs WHERE col='shops' ORDER BY created"))
            reviews = load(db.execute("SELECT id,data FROM docs WHERE col='reviews' ORDER BY created"))
            for r in reviews:  # 영수증은 운영자만 봄
                if 'receipt' in r['data']:
                    r['data'].pop('receipt')
                    r['data']['pending'] = True
            prof = db.execute("SELECT data FROM docs WHERE col='profiles' AND id=?", (u['id'],)).fetchone() if u else None
        return jsonify(uid=u['id'] if u else None, nick=u['nick'] if u else None, shops=shops, reviews=reviews,
                       me=json.loads(prof['data']) if prof else None)

    @dp.route('/api/names')
    def names():
        ids = [i for i in request.args.get('ids', '').split(',') if i][:200]
        if not ids:
            return jsonify({})
        with conn() as db:
            rows = db.execute(f"SELECT id,nick FROM users WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()
        return jsonify({r['id']: {'name': r['nick']} for r in rows})

    def err(msg, code=400):
        return jsonify(error=msg), code

    @dp.route('/api/doc', methods=['POST'])
    def doc():
        u = me()
        body = request.get_json(silent=True) or {}
        op, col, did, data = body.get('op'), body.get('col'), str(body.get('id', '')), body.get('data')
        if col == 'shops' and op == 'update' and isinstance(data, dict) and set(data) == {'views'}:
            # 조회수: 로그인 안 해도 세고, 보낸 숫자 대신 서버에서 1씩 올림
            with conn() as db:
                db.execute("UPDATE docs SET data=json_set(data,'$.views',COALESCE(json_extract(data,'$.views'),0)+1) WHERE col='shops' AND id=?", (did,))
            return jsonify(ok=True)
        if not u:
            return err('로그인해야 쓸 수 있어요.', 401)
        if op not in ('set', 'update') or col not in COLS or not re.fullmatch(r'[0-9A-Za-z_-]{1,64}', did) or not isinstance(data, dict):
            return err('잘못된 요청이에요.')
        if len(json.dumps(data, ensure_ascii=False)) > MAX_DOC:
            return err('내용이 너무 길어요.')
        uid = u['id']
        with conn() as db:
            row = db.execute('SELECT data,uid FROM docs WHERE col=? AND id=?', (col, did)).fetchone()
            old = json.loads(row['data']) if row else None
            if col == 'profiles':
                if did != uid:
                    return err('내 정보만 바꿀 수 있어요.', 403)
                new = data if op == 'set' else {**(old or {}), **data}
            elif col == 'reports':
                if row or op != 'set':
                    return err('제보는 새로 보내기만 할 수 있어요.', 403)
                new = {**data, 'uid': uid}
            elif col == 'shops':
                if op == 'set':
                    if row:
                        return err('이미 있는 가게예요.', 409)
                    if not str(data.get('name', '')).strip():
                        return err('가게 이름을 넣어 주세요.')
                    # 손님이 다녀온 가게를 등록할 수도 있으니, '내 가게'라고 한 경우만 주인으로 둔다
                    mine = bool(data.pop('mine', False))
                    data.pop('owner', None)
                    new = {**data, 'owner': uid if mine else '', 'by': uid}
                else:
                    if not row:
                        return err('없는 가게예요.', 404)
                    is_owner = old.get('owner') == uid
                    if not is_owner and not set(data) <= SHOP_PUBLIC_FIELDS:
                        return err('가게 주인만 바꿀 수 있어요.', 403)
                    data.pop('owner', None)
                    new = {**old, **data}
            else:  # reviews
                if op == 'set':
                    if row:
                        return err('이미 있는 리뷰예요.', 409)
                    if not str(data.get('text', '')).strip():
                        return err('리뷰 내용을 써 주세요.')
                    data['text'] = str(data['text'])[:2000]
                    data.pop('nick', None)
                    shop = db.execute("SELECT data FROM docs WHERE col='shops' AND id=?", (str(data.get('shop', '')),)).fetchone()
                    if shop and json.loads(shop['data']).get('owner') == uid:
                        return err('내 가게에는 리뷰를 쓸 수 없어요.', 403)
                    new = {'stars': 5, 'taste': 5, 'mood': 5, 'service': 5, 'spend': 0, 'dishes': [], 'photos': [], 'pics': 0,
                           'likes': 0, 'reply': '', **data, 'uid': uid}
                    for k in ('stars', 'taste', 'mood', 'service'):
                        try:
                            new[k] = min(5, max(1, int(new[k])))
                        except (TypeError, ValueError):
                            new[k] = 5
                    if not isinstance(new['dishes'], list) or not isinstance(new['photos'], list):
                        return err('잘못된 리뷰예요.')
                    new['photos'] = [p for p in new['photos'] if isinstance(p, str) and re.fullmatch(IMG_RE, p)][:6]
                    tags = new.get('tags') if isinstance(new.get('tags'), list) else []
                    new['tags'] = [str(t).strip()[:12] for t in tags if isinstance(t, str) and t.strip()][:5]
                    new['sponsored'] = bool(new.get('sponsored'))
                    new['verified'] = False  # 방문 인증은 운영자가 영수증을 보고 붙임
                    rc = new.pop('receipt', None)
                    if isinstance(rc, str) and re.fullmatch(IMG_RE, rc):
                        new['receipt'] = rc
                else:
                    if not row:
                        return err('없는 리뷰예요.', 404)
                    allowed = {'likes'}
                    shop = db.execute("SELECT data FROM docs WHERE col='shops' AND id=?", (str(old.get('shop', '')),)).fetchone()
                    if shop and json.loads(shop['data']).get('owner') == uid:
                        allowed.add('reply')  # 사장님 답글은 그 가게 주인만
                    if not set(data) <= allowed:
                        return err('이 리뷰에서 바꿀 수 없는 내용이에요.', 403)
                    if 'likes' in data:
                        data['likes'] = max(0, int(data.get('likes') or 0))
                    if 'reply' in data:
                        data['reply'] = str(data['reply'])[:1000]
                    new = {**old, **data}
            t = now()
            db.execute('INSERT INTO docs(col,id,data,uid,created,updated) VALUES(?,?,?,?,?,?) '
                       'ON CONFLICT(col,id) DO UPDATE SET data=excluded.data, updated=excluded.updated',
                       (col, did, json.dumps(new, ensure_ascii=False), row['uid'] if row else uid, t, t))
        return jsonify(ok=True)

    @dp.route('/api/upload', methods=['POST'])
    def upload():
        u = me()
        if not u:
            return err('로그인해야 사진을 올릴 수 있어요.', 401)
        f = request.files.get('f')
        if not f:
            return err('사진이 없어요.')
        from PIL import Image, ImageOps
        try:
            im = ImageOps.exif_transpose(Image.open(f.stream))
            im = im.convert('RGB')
            im.thumbnail((1600, 1600))
        except Exception:
            return err('사진 파일을 열 수 없어요.')
        IMG.mkdir(parents=True, exist_ok=True)
        name = f'{secrets.token_hex(12)}.jpg'
        buf = io.BytesIO()
        im.save(buf, 'JPEG', quality=82)
        (IMG / name).write_bytes(buf.getvalue())
        return jsonify(id=f'{request.script_root}/img/{name}')

    @dp.route('/img/<name>')
    def img(name):
        if not re.fullmatch(r'[0-9a-f]{24}\.jpg', name):
            abort(404)
        return send_from_directory(IMG, name, max_age=30 * 86400)

    # ── 운영자 ───────────────────────────────────────
    @dp.route('/admin/login', methods=['GET', 'POST'])
    def admin_login():
        pw = os.getenv('DAEPYEONG_ADMIN_PASSWORD', '')
        if request.method == 'POST':
            if pw and hmac.compare_digest(request.form.get('pw', ''), pw):
                session['dp_admin'] = True
                return redirect(url_for('admin'))
            flash('비밀번호가 맞지 않아요.' if pw else '서버에 DAEPYEONG_ADMIN_PASSWORD가 아직 없어요.')
        return render_template('dp_auth.html', mode='admin', nxt='/admin')

    @dp.before_request
    def admin_gate():
        if request.path.startswith('/admin') and request.endpoint != 'admin_login' and not admin_ok():
            return redirect(url_for('admin_login'))

    @dp.route('/admin', methods=['GET', 'POST'])
    def admin():
        if request.method == 'POST':
            f = request.form
            act, did = f.get('act'), f.get('id', '')
            with conn() as db:
                if act == 'del' and f.get('col') in COLS:
                    db.execute('DELETE FROM docs WHERE col=? AND id=?', (f.get('col'), did))
                    if f.get('col') == 'shops':
                        db.execute("DELETE FROM docs WHERE col='reviews' AND json_extract(data,'$.shop')=?", (did,))
                    flash('지웠어요.')
                elif act == 'clear_sample':
                    n = db.execute("DELETE FROM docs WHERE uid='sample'").rowcount
                    flash(f'예시 데이터 {n}개를 지웠어요.')
                elif act == 'seed':
                    seed(db)
                    flash('예시 데이터를 넣었어요.')
                elif act in ('verify', 'reject'):
                    row = db.execute("SELECT data FROM docs WHERE col='reviews' AND id=?", (did,)).fetchone()
                    if row:
                        d = json.loads(row['data'])
                        d.pop('receipt', None)
                        d['verified'] = act == 'verify'
                        db.execute("UPDATE docs SET data=?, updated=? WHERE col='reviews' AND id=?",
                                   (json.dumps(d, ensure_ascii=False), now(), did))
                        flash('방문 인증을 붙였어요.' if act == 'verify' else '영수증을 반려했어요.')
                elif act == 'block':
                    db.execute('UPDATE users SET blocked=1-blocked WHERE id=?', (did,))
                    flash('회원 상태를 바꿨어요.')
            return redirect(url_for('admin', tab=f.get('tab', 'reviews')))
        tab = request.args.get('tab', 'reviews')
        with conn() as db:
            counts = {c: db.execute('SELECT COUNT(*) FROM docs WHERE col=?', (c,)).fetchone()[0] for c in COLS}
            counts['users'] = db.execute('SELECT COUNT(*) FROM users').fetchone()[0]
            counts['receipts'] = db.execute("SELECT COUNT(*) FROM docs WHERE col='reviews' AND json_extract(data,'$.receipt') IS NOT NULL").fetchone()[0]
            counts['sample'] = db.execute("SELECT COUNT(*) FROM docs WHERE uid='sample'").fetchone()[0]
            nick = {r['id']: r['nick'] for r in db.execute('SELECT id,nick FROM users')}
            shops = {r['id']: json.loads(r['data']) for r in db.execute("SELECT id,data FROM docs WHERE col='shops'")}
            if tab == 'receipts':
                rows = [{'id': r['id'], 'uid': r['uid'], 'created': r['created'], **json.loads(r['data'])}
                        for r in db.execute("SELECT id,uid,created,data FROM docs WHERE col='reviews' AND json_extract(data,'$.receipt') IS NOT NULL ORDER BY created LIMIT 300")]
            elif tab == 'users':
                rows = [dict(r) for r in db.execute('SELECT id,nick,created,blocked FROM users ORDER BY created DESC LIMIT 300')]
            else:
                col = tab if tab in ('reviews', 'shops', 'reports') else 'reviews'
                rows = [{'id': r['id'], 'uid': r['uid'], 'created': r['created'], **json.loads(r['data'])}
                        for r in db.execute('SELECT id,uid,created,data FROM docs WHERE col=? ORDER BY created DESC LIMIT 300', (col,))]
        return render_template('dp_admin.html', tab=tab, rows=rows, counts=counts, nick=nick, shops=shops)

    @dp.route('/admin/logout', methods=['POST'])
    def admin_logout():
        session.pop('dp_admin', None)
        return redirect(url_for('home'))

    return dp


def mount(main_wsgi):
    """소보루 서버 앞에서 주소를 보고 나눔: DAEPYEONG_HOST로 오면 대중평, DAEPYEONG_PREVIEW=1이면 /daepyeong 아래도 대중평."""
    hosts = {h.strip().lower() for x in os.getenv('DAEPYEONG_HOST', '').split(',') if x.strip() for h in (x, 'www.' + x.strip())}
    preview = os.getenv('DAEPYEONG_PREVIEW') == '1'
    if not hosts and not preview:
        return main_wsgi
    try:
        dp = create_app()
    except Exception as e:  # 대중평이 못 떠도 다른 사이트는 그대로
        import sys
        print(f'[daepyeong] 시작 실패, 꺼 둠: {e!r}', file=sys.stderr, flush=True)
        return main_wsgi
    dp_wsgi = dp.wsgi_app
    if os.getenv('TRUST_PROXY') == '1':
        from werkzeug.middleware.proxy_fix import ProxyFix
        dp_wsgi = ProxyFix(dp_wsgi, x_for=1, x_proto=1, x_host=1)

    def app(environ, start_response):
        host = (environ.get('HTTP_X_FORWARDED_HOST') or environ.get('HTTP_HOST') or '').split(',')[0].split(':')[0].strip().lower()
        if host in hosts:
            return dp_wsgi(environ, start_response)
        path = environ.get('PATH_INFO', '')
        if preview and (path == '/daepyeong' or path.startswith('/daepyeong/')):
            if hosts:  # 도메인을 연결한 뒤에는 /daepyeong 주소를 새 주소로 넘김
                q = environ.get('QUERY_STRING', '')
                loc = 'https://' + sorted(hosts, key=len)[0] + (path[len('/daepyeong'):] or '/') + ('?' + q if q else '')
                start_response('302 Found', [('Location', loc), ('Content-Length', '0')])
                return [b'']
            if path == '/daepyeong':  # 화면 안의 상대 주소가 맞게 끝에 / 를 붙임
                start_response('301 Moved Permanently', [('Location', environ.get('SCRIPT_NAME', '') + '/daepyeong/'), ('Content-Length', '0')])
                return [b'']
            environ = dict(environ, SCRIPT_NAME=environ.get('SCRIPT_NAME', '') + '/daepyeong', PATH_INFO=path[len('/daepyeong'):] or '/')
            return dp_wsgi(environ, start_response)
        return main_wsgi(environ, start_response)
    return app
