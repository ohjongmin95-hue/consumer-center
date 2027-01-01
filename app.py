import os, re, urllib.parse, io, types, json, time, sqlite3, secrets, hashlib, hmac, datetime, functools, contextlib
from pathlib import Path
from flask import Flask, g, has_request_context, render_template, request, redirect, url_for, session, flash, abort, send_file, after_this_request
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename
import company_fix  # 큰 기업 이름 오타 바로잡기 (company_fix.py)
from werkzeug.middleware.proxy_fix import ProxyFix
from markupsafe import Markup, escape
import site_content
import casetalk
import soboru_art
import naverhub
import lawask
import soboru_writer
import lawrag
import notify
import indexnow
import jebo
import soboru
import members
import appready
import companydesk
import triage
import ops

BASE=Path(__file__).parent
DB=Path(os.getenv('DATABASE_PATH',str(BASE/'cases.sqlite3')))
UPLOAD=Path(os.getenv('UPLOAD_DIR',str(BASE/'private_uploads')))
UPLOAD.mkdir(parents=True,exist_ok=True)
app=Flask(__name__)
if os.getenv('TRUST_PROXY')=='1':app.wsgi_app=ProxyFix(app.wsgi_app,x_for=1,x_proto=1,x_host=1)
app.secret_key=os.getenv('SECRET_KEY',secrets.token_hex(32))
if (os.getenv('ENABLE_INTAKE')=='1' or os.getenv('ENABLE_BOARD')=='1') and (not os.getenv('SECRET_KEY') or not os.getenv('ADMIN_PASSWORD_HASH')):
    raise RuntimeError('제보 접수나 게시판을 활성화하려면 SECRET_KEY와 ADMIN_PASSWORD_HASH가 필요합니다.')
app.config['MAX_CONTENT_LENGTH']=205*1024*1024  # 첨부 합계 200MB + 글 내용 (운영자 2026-11-09: 폰 영상도 올라가게)
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax', SESSION_COOKIE_SECURE=os.getenv('HTTPS_ONLY')=='1')
STATUSES=site_content.STATUSES
HOME_LATEST=20  # 최신 제보 수 기본값 (소비자고발제보센터 메인은 관리자 문구 home.latest_count로 3~20)
REPORTS_PAGE_SIZE=20
def status_step(status):return STATUSES.index(status)+1 if status in STATUSES else 1

@contextlib.contextmanager
def conn():
    # 커밋(오류 시 롤백) 후 연결을 닫음. sqlite3 기본 with 문은 연결을 닫지 않음.
    db=sqlite3.connect(DB,timeout=10); db.row_factory=sqlite3.Row
    try:
        with db:yield db
    finally:db.close()

def init():
    with conn() as db:
        db.execute('''CREATE TABLE IF NOT EXISTS cases(id INTEGER PRIMARY KEY,receipt TEXT UNIQUE NOT NULL,lookup_hash TEXT NOT NULL,category TEXT NOT NULL,company TEXT NOT NULL,subject TEXT NOT NULL,description TEXT NOT NULL,request_text TEXT NOT NULL,contact TEXT,share_company INTEGER NOT NULL DEFAULT 0,status TEXT NOT NULL DEFAULT '접수',created TEXT NOT NULL)''')
        db.execute('''CREATE TABLE IF NOT EXISTS attachments(id INTEGER PRIMARY KEY,case_id INTEGER NOT NULL,stored TEXT NOT NULL,original TEXT NOT NULL,FOREIGN KEY(case_id) REFERENCES cases(id))''')
        db.execute('''CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,case_id INTEGER NOT NULL,author TEXT NOT NULL,body TEXT NOT NULL,created TEXT NOT NULL,FOREIGN KEY(case_id) REFERENCES cases(id))''')
init()
with conn() as db:
    db.execute('''CREATE TABLE IF NOT EXISTS company_invites(id INTEGER PRIMARY KEY,case_id INTEGER NOT NULL UNIQUE,token_hash TEXT NOT NULL,company_name TEXT NOT NULL,created TEXT NOT NULL,FOREIGN KEY(case_id) REFERENCES cases(id))''')
    if 'link' not in {r['name'] for r in db.execute('PRAGMA table_info(company_invites)')}:db.execute("ALTER TABLE company_invites ADD COLUMN link TEXT NOT NULL DEFAULT ''")  # 입장 요청서에 넣을 답변 링크 (운영자 2026-11-13)
    if 'used_at' not in {r['name'] for r in db.execute('PRAGMA table_info(company_invites)')}:db.execute("ALTER TABLE company_invites ADD COLUMN used_at TEXT NOT NULL DEFAULT ''")  # 1회용: 답변을 한 번 남기면 그 링크는 닫힘 (운영자 2026-11-06)
    db.execute('''CREATE TABLE IF NOT EXISTS internal_notes(id INTEGER PRIMARY KEY,case_id INTEGER NOT NULL,note TEXT NOT NULL,created TEXT NOT NULL,FOREIGN KEY(case_id) REFERENCES cases(id))''')
    cols={row['name'] for row in db.execute('PRAGMA table_info(cases)')}
    if 'assignee' not in cols: db.execute("ALTER TABLE cases ADD COLUMN assignee TEXT DEFAULT ''")
    if 'public_consent' not in cols: db.execute('ALTER TABLE cases ADD COLUMN public_consent INTEGER NOT NULL DEFAULT 0')
    if 'published' not in cols: db.execute('ALTER TABLE cases ADD COLUMN published INTEGER NOT NULL DEFAULT 0')
    if 'use_consent' not in cols: db.execute('ALTER TABLE cases ADD COLUMN use_consent INTEGER NOT NULL DEFAULT 0')
    if 'user_id' not in cols: db.execute('ALTER TABLE cases ADD COLUMN user_id INTEGER')
    if 'rating' not in cols: db.execute('ALTER TABLE cases ADD COLUMN rating INTEGER')  # 제보자가 처리 결과를 확인하며 남긴 만족도 1~5
    if 'rating_note' not in cols: db.execute("ALTER TABLE cases ADD COLUMN rating_note TEXT NOT NULL DEFAULT ''")  # 운영자 2026-11-13: 해결 확인 때 남긴 한마디 (헤이마오 만족도 한마디, 앱 첫 화면 소식 줄)
    if 'title_hidden' not in cols: db.execute('ALTER TABLE cases ADD COLUMN title_hidden INTEGER NOT NULL DEFAULT 0')
    if 'company_hidden' not in cols: db.execute('ALTER TABLE cases ADD COLUMN company_hidden INTEGER NOT NULL DEFAULT 0')  # 운영자가 업체명을 공개 화면에서 가림 (2026-11-10)  # 비밀글 제목·업체명을 목록에서 숨김(운영자)
    if 'reply_unread' not in cols: db.execute("ALTER TABLE cases ADD COLUMN reply_unread TEXT NOT NULL DEFAULT ''")  # 운영자 2026-11-23: 제보자가 새로 남긴 답글을 관리자가 아직 안 봄 (그때 시각)
    for col in ('article_url','article_title','article_sent_at'):  # 제보가 기사로 나가면 기사 주소·제목 (운영자 2026-11-10: 제보자에게 알림톡으로 기사 보내기)
        if col not in cols: db.execute(f"ALTER TABLE cases ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
    if 'articled_at' not in cols:  # 운영자 2026-11-29: 기사화한 제보를 관리자가 체크하고 목록에서 봄 (기사 주소가 있던 건은 기사화로 채움)
        db.execute("ALTER TABLE cases ADD COLUMN articled_at TEXT NOT NULL DEFAULT ''")
        db.execute("UPDATE cases SET articled_at=CASE WHEN article_sent_at!='' THEN article_sent_at ELSE created END WHERE article_url!=''")
    db.execute('CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY,case_id INTEGER NOT NULL,channel TEXT NOT NULL,event TEXT NOT NULL,target TEXT NOT NULL,status TEXT NOT NULL,detail TEXT NOT NULL DEFAULT \'\',created TEXT NOT NULL)')
    for col in ('reporter_name','phone','region_sido','region_sigungu','region_detail','gender','age_group','ip_hash','industry','pw_hash'):
        if col not in cols: db.execute(f"ALTER TABLE cases ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
    db.execute('CREATE TABLE IF NOT EXISTS site_content(key TEXT PRIMARY KEY,value TEXT NOT NULL,updated TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS site_lists(key TEXT PRIMARY KEY,value TEXT NOT NULL,updated TEXT NOT NULL)')
    # 이용 안내 개편: 예전 기본 구성 그대로 저장돼 있으면 지워서 새 기본 구성(단계 카드·만화 3컷·업종 탭)을 쓰게 함
    row=db.execute("SELECT value FROM site_lists WHERE key='layout_guide'").fetchone()
    if row and [b.get('kind') for b in json.loads(row[0])]==['guide_basics','guide_writing','guide_evidence','guide_topics','guide_bottom'] and not any(b.get(k) for b in json.loads(row[0]) for k in ('title','body','button_label','button_link')):
        db.execute("DELETE FROM site_lists WHERE key='layout_guide'")
    # 검색 노출 문구 개편: 예전 기본 제목·설명이 그대로 저장돼 있으면 지워서 새 기본 문구를 쓰게 함 (직접 고친 문구는 그대로 둠)
    # 진행 단계 이름 '조정 진행' → '기업 답변 도착' (센터는 분쟁을 조정하지 않음)
    # 주소에서 '(역삼동, 정송빌딩)'을 빼고 호수까지 (운영자 2026-11-05)
    db.execute("UPDATE site_content SET value=REPLACE(value,'4층(역삼동, 정송빌딩)','4층 401호') WHERE key='operator.address'")
    db.execute("UPDATE cases SET status='기업 답변 도착' WHERE status='조정 진행'")
    db.execute("DELETE FROM site_content WHERE key='status.n5' AND value='조정 진행'")
    db.execute("DELETE FROM site_content WHERE key='seo.home_title' AND value='소보루(SOBORU)'")
    # 2026-11-16 네이버: '소비자고발제보센터' 검색에 첫 화면이 대표로 나오도록 예전 기본 제목·설명·이용안내 설명을 새 기본값으로
    db.execute("DELETE FROM site_content WHERE (key='jebo.home_title' AND value IN ('소비자고발제보센터 - 소비자 피해 제보·고발','소비자고발제보센터')) OR (key='jebo.description' AND value='환불 거부, 배송 지연, 불량품 같은 소비자 피해를 제보하고 업체 답변과 처리 과정을 확인하세요. 다른 소비자의 피해 사례도 볼 수 있어요.') OR (key IN ('ui:guide.desc','jebo:ui:guide.desc') AND value LIKE '소비자고발제보센터 이용 방법%')")  # 2026-10-28 SEO: 검색 결과 제목에 무엇을 하는 곳인지 함께
    db.execute("DELETE FROM site_content WHERE (key='seo.home_title' AND value='소비자제보센터') OR (key='seo.description' AND value='소비자 피해 제보와 처리 과정 확인, 업체 답변까지 한곳에서. 환불·배송·불량 피해를 제보하세요.')")
    db.execute("CREATE TABLE IF NOT EXISTS takedown_requests(id INTEGER PRIMARY KEY,requester TEXT NOT NULL,contact TEXT NOT NULL,target TEXT NOT NULL,reason TEXT NOT NULL,status TEXT NOT NULL DEFAULT '접수',admin_note TEXT NOT NULL DEFAULT '',created TEXT NOT NULL)")
TAKEDOWN_STATUSES=['접수','검토 중','임시 비공개','비공개 처리','기각','처리 완료']

def load_content():
    # 빈 값으로 저장된 문구는 '지운 문장' (편집 모드의 지우기). 관리자 문구 화면에서 비우면 행이 지워져 기본값으로 돌아감.
    with conn() as db:saved={r['key']:r['value'] for r in db.execute('SELECT key,value FROM site_content')}
    if current_face()=='jebo':saved={k:saved[db_key(k)] for k in site_content.FIELDS if db_key(k) in saved}  # 소비자고발제보센터: 제보센터용으로 고친 문구만
    else:saved={k:v for k,v in saved.items() if not k.startswith(JEBO_PREFIX)}
    if has_request_context():g.deleted={k for k,v in saved.items() if v==''}
    return {k:saved[k] if k in saved else f['default'] for k,f in site_content.FIELDS.items()}
def legacy_list(db,key):
    # 예전에 고정 칸(faq.q1~8, process.step1~4, nav.*)으로 수정해 둔 값이 있으면 그 내용을 첫 목록으로 씀.
    if key=='menu':
        saved={r['key']:r['value'] for r in db.execute("SELECT key,value FROM site_content WHERE key LIKE 'nav.%'")}
        return [{'label':saved.get(k) or label,'page':page,'url':''} for k,page,label in site_content.LEGACY_NAV] if saved else None
    prefix={'faq':'faq.','process_steps':'process.step'}.get(key)
    if not prefix:return None
    # 예전 고정 칸 이름(faq.q1, process.step1_title 등)만 봄. faq.title 같은 다른 문구는 제외.
    pattern=re.compile(r'^faq\.[qa]\d+$' if key=='faq' else r'^process\.step\d+_(title|body)$')
    saved={r['key']:r['value'] for r in db.execute('SELECT key,value FROM site_content WHERE key LIKE ?',(prefix+'%',)) if pattern.match(r['key'])}
    if not saved:return None
    if key=='faq':
        old=dict(zip(['faq.q%d'%i for i in range(1,9)],[q for q,_ in site_content.FAQ_DEFAULTS]+['']*8))|dict(zip(['faq.a%d'%i for i in range(1,9)],[a for _,a in site_content.FAQ_DEFAULTS]+['']*8))
        return [{'q':saved.get('faq.q%d'%i,old['faq.q%d'%i]),'a':saved.get('faq.a%d'%i,old['faq.a%d'%i])} for i in range(1,9) if saved.get('faq.q%d'%i,old['faq.q%d'%i])]
    old={}
    for i,(t,b) in enumerate(site_content.PROCESS_DEFAULTS,1):old['process.step%d_title'%i]=t;old['process.step%d_body'%i]=b
    return [{'title':saved.get('process.step%d_title'%i,old.get('process.step%d_title'%i,'')),'body':saved.get('process.step%d_body'%i,old.get('process.step%d_body'%i,''))} for i in range(1,5) if saved.get('process.step%d_title'%i,old.get('process.step%d_title'%i,''))]
def press_step(rows):
    """운영자 2026-11-03: '기사로 다뤄질 수 있어요'는 답변·중재 칸에서 빼서 따로 '기사화' 단계로 (저장된 목록에도 적용)."""
    if not isinstance(rows,list) or any('기사' in (r.get('title') or '') for r in rows):return rows
    note=re.compile(r'\s*제보와 답변 기록은 \*\*기사로 다뤄질 수 있어요\*\*\.?')
    if not any(note.search(r.get('body') or '') for r in rows):return rows
    rows=[{**r,'body':note.sub('',r.get('body') or '').strip()} for r in rows]
    return rows+[dict(zip(('title','icon','body'),site_content.PRESS_STEP))]
def experts_menu(rows):
    """운영자 2026-11-03 나중: '전문가'·'소비자게시판' 자리를 '둘러보기'(헤이마오 发现처럼: 기업 순위·자문단·소식)로 바꿈. 저장된 메뉴에도 적용."""
    if not isinstance(rows,list):return rows
    out=[];seen=False
    for r in rows:
        if r.get('page') in ('experts','board','explore'):
            if not seen:out.append({**r,'label':'둘러보기' if r.get('page')!='explore' else r.get('label') or '둘러보기','page':'explore','url':''});seen=True
        else:out.append(r)
    return doumi_menu(howto_menu(help_menu(out)))
def doumi_menu(rows):
    """운영자 2026-11-14: 웹은 '둘러보기'를 '해결 도우미' 하나로 합침 (둘러보기 기능이 다 해결 도우미 안으로). 저장된 메뉴에도 적용."""
    out=[];seen=False
    for r in rows:
        if r.get('page') in ('explore','doumi'):
            if not seen:out.append({**r,'label':'해결 도우미','page':'doumi','url':''});seen=True
        else:out.append(r)
    return out
def howto_menu(rows):
    """운영자 2026-11-04: 둘러보기 옆에 '분쟁·대응' 메뉴 (저장된 메뉴에도 넣음)."""
    if any(r.get('page')=='howto' for r in rows):return rows
    i=next((n+1 for n,r in enumerate(rows) if r.get('page')=='explore'),len(rows))
    return rows[:i]+[{'label':'분쟁·대응','page':'howto','url':''}]+rows[i:]
def help_menu(rows):
    """운영자 2026-11-03: 고객센터 = 서비스 이용 안내(자주 묻는 질문). AI 상담은 고객센터가 아니라 둘러보기 안으로 옮김."""
    out=[];seen=False
    for r in rows:
        if r.get('page') in ('ask','faq'):
            if not seen:out.append({**r,'label':'자주 묻는 질문','page':'faq','url':''});seen=True
        else:out.append(r)
    return out
def load_lists():
    out=_load_lists();out['process_steps']=press_step(out.get('process_steps'))
    if current_face()=='jebo':out['menu']=experts_menu(out.get('menu'))
    return out
def _load_lists():
    with conn() as db:
        saved={r['key']:json.loads(r['value']) for r in db.execute('SELECT key,value FROM site_lists')}
        if current_face()=='jebo':return {key:saved.get(db_key(key,True)) or (legacy_list(db,key) if shared_key(key,True) else None) or site_content.LIST_DEFAULTS[key] for key,*_ in site_content.LISTS}
        return {key:saved[key] if key in saved else (legacy_list(db,key) or site_content.LIST_DEFAULTS[key]) for key,*_ in site_content.LISTS}
@app.before_request
def retired_host():
    host=request.host.split(':')[0].lower()
    if letter_host(host):
        # 운영자 2026-11-04: soboru.co.kr(+letter.soboru.co.kr)은 소보루 레터 구독 페이지만. 나머지 주소는 소비자고발제보센터로
        # 운영자 2026-11-05: 매거진 검색 노출 — 첫 화면은 soboru.co.kr/ 주소 그대로(검색 결과 대표 주소), 매거진 사이트맵·RSS도 이 주소에서
        if request.path=='/':return None  # mag_seo.py가 매거진 첫 화면을 그려 줌 (화면 글귀를 읽은 뒤)
        if request.path=='/letter' and not request.query_string:return redirect('/',301)
        if request.path in ('/admin','/admin/'):return redirect('https://consumerjebo.co.kr/admin/magazine',302)  # 매거진 바닥글 '관리자'
        if request.path.startswith(LETTER_PATHS) or request.path in ('/life','/terms','/privacy','/favicon.ico','/robots.txt','/sitemap.xml','/rss.xml'):return None
        return redirect('https://consumerjebo.co.kr'+request.full_path.rstrip('?'),301)
    if host in RETIRED_HOSTS:
        return redirect('https://consumerjebo.co.kr'+request.full_path.rstrip('?'),301)
@app.before_request
def magazine_off_jebo():
    # 운영자 2026-11-05: '소비자고발제보센터엔 매거진 칸 없어야 해' — 제보센터 주소의 매거진 글·목록은 소보루 매거진(soboru.co.kr)으로
    host=request.host.split(':')[0].lower()
    # 운영자 2026-11-05: 매거진 관리자 > 화면 편집 — 관리자 로그인이 있는 이 주소에서 매거진 화면을 편집 모드로 띄움 (mag_admin.py mag_screen)
    if session.get('mag_studio') and request.method=='GET' and (request.path=='/letter' or request.path.startswith(('/letter/','/life'))) and admin_active():
        g.mag_studio=True;g.face='soboru';return None
    if host.endswith('consumerjebo.co.kr') and (request.path=='/life' or request.path.startswith('/life/')):
        return redirect('https://soboru.co.kr'+request.full_path.rstrip('?'),301)
    # 레터 글도 매거진 쪽 (같은 글이 두 주소에 뜨지 않게). 구독 버튼 같은 POST는 그대로 받음
    if host.endswith('consumerjebo.co.kr') and request.method=='GET' and (request.path=='/letter' or request.path.startswith('/letter/')):
        return redirect('https://soboru.co.kr'+request.full_path.rstrip('?'),301)
@app.before_request
def no_www():
    # www가 붙은 주소는 www 없는 주소로 옮긴다: 검색엔진이 같은 글을 두 주소로 따로 모으지 않게
    if request.host.lower().startswith('www.'):
        new=request.url.replace('://'+request.host,'://'+request.host[4:],1)
        if request.host.lower().split(':')[0] in LIVE_HOSTS|JEBO_HOSTS:new='https://'+new.split('://',1)[1]  # 운영 도메인은 https까지 한 번에(두 번 옮기지 않게)
        return redirect(new,301)
@app.before_request
def admin_on_main_host():
    # 관리자는 소보루 주소(soboru.co.kr/admin) 하나. 소비자고발제보센터 주소로 들어온 관리자 화면은 그쪽으로 보냄
    # (제보센터 문구는 그 관리자 안의 '소비자고발제보센터' 칸에서 고침)
    if request.path.startswith('/admin') and request.host.split(':')[0].lower() in JEBO_HOSTS and main_host() not in JEBO_HOSTS:
        return redirect('https://'+main_host()+request.full_path.rstrip('?'),302)
@app.before_request
def content_for_request():
    if request.endpoint!='static':current_face();g.content=load_content();g.lists=load_lists()
# 편집 모드에서 화면에 보이는 목록 칸 (클릭해서 바로 고칠 수 있는 칸)
LIST_DISPLAY_FIELDS={'menu':('label',),'home_blocks':('title','body','button_label'),'faq':('q','a'),'process_steps':('title','body'),
    'guide_basics':('title','body'),'guide_writing':('title','body'),'guide_topics':('name','heading','info','materials'),'guide_steps':('title',),'guide_industries':('name','examples','tip'),'sample_reports':('title','company'),
    'custom_pages':('title',),'report_consents':('title','body','agree'),**{'layout_'+p:('title','body','button_label') for p in site_content.PAGE_SECTIONS}}
def items(key):
    rows=g.lists.get(key,[])
    if not editing() or key not in LIST_DISPLAY_FIELDS:return rows
    return [{k:(ed_wrap('list:%s:%d:%s'%(key,i,k),v) if k in LIST_DISPLAY_FIELDS[key] and v else v) for k,v in row.items()} for i,row in enumerate(rows)]
def report_categories():return [i['name'] for i in items('report_categories')]
def report_industries():return [i['name'] for i in items('report_industries')]
def board_categories():return [i['name'] for i in items('board_categories')]
app.jinja_env.globals['items']=items
SAFE_LINK=re.compile(r'^(https?://[^\s<>"]+|/[^\s<>"]*)$')
# 소비자고발제보센터 화면(consumerjebo.co.kr)의 상단 메뉴
def menu_href(item):
    page=item.get('page','')
    if page=='custom':return item.get('url','') if SAFE_LINK.match(item.get('url','')) else '#'
    if page in ('guide','process','faq','types'):return url_for('info_page',page=page)
    if page in ('terms','privacy'):return url_for('policy_page',page=page)
    if page=='groups' and not GROUPS_ON:return ''  # 공동 대응이 꺼져 있으면 메뉴에서 숨김
    if page=='experts':return url_for('experts_page')
    if page=='explore':return url_for('explore')
    if page=='ask':return url_for('law_ask') if 'law_ask' in app.view_functions else ''  # AI 소비자 상담 (운영자 2026-11-03 제보센터로 옮김)
    if page=='rank':return url_for('companies_rank')
    if page=='doumi':return url_for('singo_home') if 'singo_home' in app.view_functions else ''
    if page=='check':return url_for('check_list')
    if page=='howto':  # 운영자 2026-11-04: 공개한 글이 생기면 메뉴에 보임
        with conn() as db:return url_for('howto_list') if db.execute("SELECT 1 FROM howto_guides WHERE status='published' LIMIT 1").fetchone() else ''
    if page in ('reports','board','report','lookup','home','takedown','groups','companies'):return url_for(page)
    return '#'
def menu_active(href):
    # 현재 페이지가 이 메뉴 주소이거나 그 하위 주소(예: /reports/12, /board/3)면 강조.
    if not href.startswith('/') or href=='#':return False
    if current_face()=='jebo' and 'law_ask' in app.view_functions and request.path==url_for('law_ask') and 'explore' in app.view_functions and href==url_for('explore'):return True  # 운영자 2026-11-03: AI 상담은 둘러보기 안
    return request.path==href or (href!='/' and request.path.startswith(href.rstrip('/')+'/'))
def block_count(item,default,top=30):
    try:return min(top,max(1,int(item.get('count',''))))
    except ValueError:return default
app.jinja_env.globals.update(menu_href=menu_href,menu_active=menu_active,block_count=block_count,blocked_ids=lambda:blocked_ids())
app.jinja_env.tests['image_file']=lambda stored:os.path.splitext(stored or '')[1].lower() in ('.png','.jpg','.jpeg','.webp','.gif')  # 관리자 첨부 사진 바로 보기 (2026-11-15)
EMPHASIS=re.compile(r'\*\*(.+?)\*\*')
@app.template_filter('emph')
def emph(text):
    # 관리자 글의 **강조**만 <strong>으로 바꾸고 나머지는 모두 이스케이프. 줄바꿈은 <br>.
    out=EMPHASIS.sub(lambda m:'\0'+m.group(1)+'\1',(text or '').replace('\0','').replace('\1',''))
    html=str(escape(out)).replace('\0','<strong class="em">').replace('\1','</strong>').replace('\n','<br>')
    return Markup(html)
GUIDE_ICONS={  # 이용 안내 단계 카드 아이콘 (주황 선이 포인트)
    'write':'<rect x="12" y="6" width="22" height="36" rx="4"/><path d="M17 15h12M17 21h12M17 27h7"/><path class="o" d="M30 34l9-9 3 3-9 9h-3z"/>',
    'attach':'<rect x="6" y="12" width="28" height="24" rx="3"/><circle cx="14" cy="20" r="3"/><path d="M6 32l9-8 6 5 5-4 8 7"/><path class="o" d="M38 14v14a5 5 0 0 1-10 0V12a3 3 0 0 1 6 0v14"/>',
    'ticket':'<path d="M6 14h36v6a4 4 0 0 0 0 8v6H6v-6a4 4 0 0 0 0-8z"/><path d="M18 14v20" stroke-dasharray="2 4"/><path class="o" d="M24 21h12M24 27h8"/>',
    'lock':'<rect x="10" y="21" width="28" height="21" rx="4"/><path d="M16 21v-5a8 8 0 0 1 16 0v5"/><path class="o" d="M24 29v6"/>',
    'search':'<circle cx="21" cy="21" r="12"/><path d="M30 30l10 10"/><path class="o" d="M15 21l4 4 8-8"/>',
    'chat':'<path d="M7 9h34v22H20l-9 8v-8H7z"/><path class="o" d="M15 18h18M15 24h11"/>',
    'check':'<circle cx="24" cy="24" r="17"/><path class="o" d="M16 24l6 6 11-12"/>',
    'bell':'<path d="M14 33V22a10 10 0 0 1 20 0v11l3 4H11z"/><path class="o" d="M20 41a4 4 0 0 0 8 0"/><path class="o" d="M24 8v4"/>',
}
app.jinja_env.globals['GROUP_STATUSES']=None  # 아래 공동 대응 부분에서 채움
# 공동 대응(집단 피해 모집)은 기본으로 꺼 둠. 다시 켜려면 서버 설정에 ENABLE_GROUPS=1
GROUPS_ON=os.getenv('ENABLE_GROUPS')=='1'
app.jinja_env.globals['groups_on']=lambda:GROUPS_ON
# 기업 회원(업체 가입·로그인). 운영자 2026-11-13: 답변 링크에서 가입하게 기본으로 켬. 끄려면 ENABLE_BIZ_MEMBERS=0
BIZ_ON=os.getenv('ENABLE_BIZ_MEMBERS','1')!='0'
app.jinja_env.globals['biz_on']=lambda:BIZ_ON
# 대표 주소. soboru.co.kr로 옮길 때 서버 설정에 CANONICAL_HOST=soboru.co.kr (deploy/soboru-main.sh --make-main)
CANONICAL_HOST=(os.getenv('CANONICAL_HOST') or 'consumerjebo.co.kr').strip().lower()
# 운영자 2026-11-04: soboru.co.kr은 운영하지 않음 ('소보루는 이제 없다', '없애버려. 블록걸어').
# 서버 설정에 CANONICAL_HOST=soboru.co.kr이 남아 있어도 대표 주소는 consumerjebo.co.kr. soboru.co.kr로 들어오면 전부 consumerjebo.co.kr로 보냄
# (cs.soboru.co.kr·biz.soboru.co.kr 소보루CS는 다른 서비스라 그대로)
RETIRED_HOSTS={'soboru.co.kr','www.soboru.co.kr'}
LETTER_HOSTS={'soboru.co.kr','www.soboru.co.kr','letter.soboru.co.kr'}  # 레터 구독 페이지만 여는 주소 (운영자 2026-11-04)
LETTER_PATHS=('/letter','/static/','/hero/','/partner/','/life/','/art/')
def letter_host(host):return host in LETTER_HOSTS and (host in RETIRED_HOSTS or host.startswith('letter.'))
def letter_alone():return has_request_context() and (request.path.startswith('/letter') or bool(g.get('mag_studio')) or letter_host(request.host.split(':')[0].lower()))
app.jinja_env.globals['letter_alone']=letter_alone
if CANONICAL_HOST in RETIRED_HOSTS:CANONICAL_HOST='consumerjebo.co.kr'
LIVE_HOSTS={h for d in (CANONICAL_HOST,'consumerjebo.co.kr','soboru.co.kr') for h in (d,'www.'+d)}
# 소비자고발제보센터 화면으로 보여 줄 주소 (soboru.py가 화면을 바꿈). 대표 주소도 그 주소 그대로
def main_host():return CANONICAL_HOST  # 로그인·가입을 받는 대표 주소 (crosslogin.py)
JEBO_HOSTS={x for h in os.getenv('JEBO_HOST','').split(',') if h.strip() for x in (h.strip().lower(),'www.'+h.strip().lower())}
# 관리자는 하나, 문구는 사이트별: 소비자고발제보센터 화면에서 고친 문구·목록은 'jebo:'를 붙여 따로 저장(소보루 문구와 섞이지 않게).
# 사업자 정보·약관(operator, policy), 사이트별 검색 설정(seo, jebo), 제보 분류처럼 두 사이트가 같은 데이터를 쓰는 목록만 같이 씀.
JEBO_PREFIX='jebo:'
SHARED_SECTIONS={'operator','policy','seo','jebo'}
SHARED_LISTS={'menu','home_blocks','sample_reports','report_categories','report_industries','board_categories','report_consents','custom_pages'}
def current_face():
    # 'jebo'(소비자고발제보센터) 또는 'soboru'. 관리자 화면은 주소의 face=jebo로만 정해서, 다른 탭에서 미리보기를 바꿔도 엉뚱한 사이트에 저장되지 않게 함.
    if not has_request_context():return 'soboru'
    if 'face' in g:return g.face
    host=request.host.split(':')[0].lower()
    if session.get('mag_studio') and request.path.startswith('/admin/') and request.values.get('face')=='soboru':face='soboru'  # 매거진 화면 편집에서 고친 문구는 매거진(soboru) 쪽에 저장
    elif host in JEBO_HOSTS:face='jebo'
    elif not admin_active():face='soboru'
    else:
        pick=request.values.get('face')
        if request.path.startswith('/admin'):face=pick if pick in ('jebo','soboru') else app.config.get('ADMIN_FACE','jebo')  # 운영자 2026-11-03: 관리자는 소비자고발제보센터 하나만
        else:
            if pick=='jebo':session['face_preview']='jebo'
            elif pick=='off':session.pop('face_preview',None)
            face='jebo' if session.get('face_preview')=='jebo' else 'soboru'
    g.face=face;return face
def shared_key(key,is_list=False):
    return key in SHARED_LISTS if is_list else site_content.FIELDS.get(key,{}).get('section') in SHARED_SECTIONS
def db_key(key,is_list=False):
    return JEBO_PREFIX+key if current_face()=='jebo' and not shared_key(key,is_list) else key
def saved_keys(table):
    # 지금 고치는 사이트에서 바꾼 칸 이름들 ('수정됨' 표시용)
    with conn() as db:keys=[r['key'] for r in db.execute('SELECT key FROM '+table)]
    lst=table=='site_lists'
    if current_face()!='jebo':return {k for k in keys if not k.startswith(JEBO_PREFIX)}
    return {k[len(JEBO_PREFIX):] for k in keys if k.startswith(JEBO_PREFIX)}|{k for k in keys if shared_key(k,lst)}
def face_url(endpoint,**kw):
    # 관리자 화면 링크: 소비자고발제보센터를 고치는 중이면 face=jebo를 이어 붙임
    if current_face()=='jebo':kw['face']='jebo'
    return url_for(endpoint,**kw)
def jebo_site_url():
    # 관리자 '사이트 보기 > 소비자고발제보센터': 실제 주소가 정해져 있으면 그 주소, 아니면 이 주소에서 제보센터 화면 미리보기
    real=sorted(h for h in JEBO_HOSTS if not h.startswith('www.'))
    return 'https://'+real[0]+'/' if real and request.host.split(':')[0].lower() not in JEBO_HOSTS else url_for('home',face='jebo')
def main_site_url():
    # 관리자 '사이트 보기 > 소보루': 실제 운영 중이면 soboru.co.kr, 아니면 이 주소에서 소보루 화면
    return 'https://'+main_host()+'/' if JEBO_HOSTS and main_host() not in JEBO_HOSTS and request.host.split(':')[0].lower()!=main_host() else url_for('home',face='off')
app.jinja_env.globals.update(main_site_url=main_site_url,jebo_site_url=jebo_site_url,face_url=face_url,current_face=current_face,shared_lists=SHARED_LISTS)
def canonical_url(path=None):
    # 운영 도메인(www 포함)으로 들어오면 주소를 https://대표주소 로 통일. 다른 곳(미리보기·테스트)은 들어온 주소 그대로
    host=request.host.split(':')[0].lower();path=request.path if path is None else path
    if letter_host(host):return 'https://soboru.co.kr'+('/' if path=='/letter' else path)  # 소보루 매거진: 첫 화면 대표 주소는 soboru.co.kr/
    if (host in JEBO_HOSTS or host.endswith('consumerjebo.co.kr')) and (path in ('/life','/letter') or path.startswith(('/life/','/letter/'))):return 'https://soboru.co.kr'+('/' if path=='/letter' else path)  # 운영자 2026-11-05: 매거진·레터는 소보루 매거진이 대표 (제보센터 사이트맵·RSS에서 빠짐)
    if host in JEBO_HOSTS or host in LIVE_HOSTS:
        site=owner_site(path)
        if site:return 'https://'+site+path
    if host in JEBO_HOSTS:base='https://'+host.removeprefix('www.')
    else:base='https://'+CANONICAL_HOST if host in LIVE_HOSTS else request.host_url.rstrip('/')
    return base+path
# 두 사이트에 같이 뜨는 화면은 검색엔진에 한 주소만 대표로 알림: 제보 화면은 소비자고발제보센터, 소보루 화면(생활정보·소보루 픽 등)은 소보루.
# 홈·약관처럼 양쪽에 따로 있는 화면은 각자 자기 주소. 소비자고발제보센터 화면을 켜지 않았으면(JEBO_HOST 없음) 나누지 않음
JEBO_OWN=('/reports','/report','/companies','/guide','/process','/types','/faq','/lookup')
SOBORU_OWN=('/life','/letter','/pick','/ask','/board','/tools','/jobs','/search','/town')
def owner_site(path):
    jebo=sorted(h for h in JEBO_HOSTS if not h.startswith('www.'))
    if not jebo or CANONICAL_HOST in JEBO_HOSTS:return ''
    own=lambda prefixes:any(path==p or path.startswith(p+'/') for p in prefixes)
    if own(JEBO_OWN):return jebo[0]
    if own(SOBORU_OWN):return CANONICAL_HOST
    host=request.host.split(':')[0].lower()
    return jebo[0] if host in JEBO_HOSTS else CANONICAL_HOST
def own_page(url):
    # 사이트맵·RSS에는 이 주소가 대표인 화면만
    path=urllib.parse.urlsplit(url).path or '/'
    return canonical_url(path)==canonical_url('/')[:-1]+path
app.jinja_env.globals['canonical_url']=canonical_url
@app.before_request
def biz_closed():
    if not BIZ_ON and (request.path=='/biz' or request.path.startswith('/biz/')) and not session.get('admin'):abort(404)
# 운영자 2026-11-03: 로고 없는 기업은 첫 글자 대신 업종 그림 (static/img/ind/<키>.svg)
_IND_KEY={n:k for n,k,*_ in site_content.INDUSTRIES}
app.jinja_env.globals['industry_icon']=lambda name:_IND_KEY.get((name or '').strip(),'other')
# 운영자 2026-11-04: 제보 상세 표지 — 업종 색 바탕 + 업종 그림 + 해시태그 (그림 파일 없이 CSS로, 비용 0)
IND_COLOR={'appliance':'#00a6c9','building':'#b5652b','car':'#4e5bf2','commerce':'#3182f6','finance':'#f5a200','food':'#ff8a3d','game':'#8b5cf6','medical':'#f04452','other':'#f06595','telecom':'#15c47e'}
app.jinja_env.globals['industry_color']=lambda name:IND_COLOR.get(_IND_KEY.get((name or '').strip(),'other'),'#f06595')
app.jinja_env.globals['industry_art']={k for k,_ in site_content.INDUSTRY_ART if k}  # static/img/guide-ind-<이름>.svg 가 있는 그림
app.jinja_env.globals['guide_icon']=lambda name:Markup('<svg viewBox="0 0 48 48" width="44" height="44" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">%s</svg>'%GUIDE_ICONS.get(name,GUIDE_ICONS['write']))
STEP_ICON_ORDER=['write','search','chat','scale','check','bell','shield','call']
app.jinja_env.globals['step_icon']=lambda item,i:item.get('icon') or STEP_ICON_ORDER[i%len(STEP_ICON_ORDER)]
# ---- 사이트에서 바로 고치기 (관리자 편집 모드) ----------------------------------
# 편집 모드에서는 문장마다 보이지 않는 표시를 붙여 두었다가, 응답을 내보내기 직전에
# 본문 글자는 <span data-k="키">로 바꾸고 태그 속성·제목 안의 표시는 지움 (edit_mode_markup).
ED_OPEN,ED_SEP,ED_CLOSE='\ue000','\ue001','\ue002'
def editing():
    if 'editing' not in g:
        g.editing=bool((session.get('edit_mode') or g.get('mag_studio')) and request.endpoint not in (None,'static')
                       and not request.path.startswith(('/admin','/reporter','/staff')) and admin_active())
    return g.editing
def ed_register(key,raw):
    marks=g.setdefault('ed_marks',{})
    marks.setdefault(key,raw)
    return list(marks).index(key)
def ed_wrap(key,value,raw=None):
    # value: 화면에 찍힐 값(문자열 또는 Markup), raw: 고칠 때 보여 줄 원문
    if not editing():return value
    if not str(value):
        # 지운 문장은 편집 모드에서만 흐리게 보여 줘서 다시 살릴 수 있게 함
        if key not in g.get('deleted',()):return value
        value=Markup('<span class="ed-ghost">(지운 문장 · 눌러서 되살리기)</span>');raw=''
    idx=ed_register(key,value if raw is None else raw)
    wrapped=ED_OPEN+str(idx)+ED_SEP
    return Markup(wrapped)+value+Markup(ED_CLOSE) if isinstance(value,Markup) else wrapped+value+ED_CLOSE
def ed_attr(key,raw=None):
    # 여러 줄로 나눠 그리는 문장(목록 등)은 감싸는 태그에 data-k를 붙여 통째로 고침
    if not editing():return ''
    ed_register(key,g.content.get(key,'') if raw is None else raw)
    return Markup(' data-k="%s"'%escape(key))
app.jinja_env.globals['ed_attr']=ed_attr
app.jinja_env.globals['editing']=editing
def ed_list(key):
    # 목록 아래에 "항목 추가·순서 바꾸기" 바로가기 (편집 모드에서만)
    if not editing():return ''
    label={'home_blocks':'＋ 메인 화면 섹션 추가·삭제·순서 바꾸기','custom_pages':'＋ 새 페이지 만들기·관리'}.get(key) or ('＋ 이 페이지 섹션 추가·삭제·순서 바꾸기' if key.startswith('layout_') else '＋ 항목 추가·삭제·순서 바꾸기')
    return Markup('<a class="ed-list" href="%s">%s</a>')%(face_url('admin_lists',_anchor='list-'+key),label)
app.jinja_env.globals['ed_list']=ed_list
def ed_remove(key,index):
    # 편집 모드에서 섹션·항목 옆에 붙는 "✕ 빼기" 버튼
    if not editing():return ''
    return Markup('<button type="button" class="ed-remove" data-list="%s" data-i="%d">✕ 빼기</button>')%(key,index)
app.jinja_env.globals['ed_remove']=ed_remove
def txt(key):
    # 관리자가 입력한 문구는 HTML로 해석하지 않고 줄바꿈만 반영함.
    raw=g.content.get(key,'')
    return ed_wrap(key,Markup('<br>').join(escape(line) for line in raw.split('\n')),raw)
app.jinja_env.globals['txt']=txt
def ui_text(key,default):
    # 화면 문구: 관리자가 바꾼 값이 있으면 그 값, 없으면 템플릿에 적힌 기본 문구 (site_content.UI_TEXTS 참고)
    content=g.get('content') or {}
    return content[key] if key in content else default
def ui_fill(html,values):
    # 문구 속 {이름} 자리에 화면 값(건수·날짜 등)을 넣음. 값도 이스케이프해서 넣음
    for name,value in values.items():html=html.replace('{%s}'%name,str(escape(value)))
    return html
def ui(key,default,**values):
    raw=ui_text(key,default)
    return ed_wrap(key,Markup(ui_fill(str(Markup('<br>').join(escape(line) for line in raw.split('\n'))),values)),raw)
app.jinja_env.globals['ui']=ui
app.jinja_env.globals['ui_text']=ui_text
def ui_rich(key,default,**values):
    # **굵게** 표시를 쓸 수 있는 화면 문구
    text=ui_text(key,default).replace('\0','').replace('\1','')
    out=EMPHASIS.sub(lambda m:'\0'+m.group(1)+'\1',text)
    return ed_wrap(key,Markup(ui_fill(str(escape(out)).replace('\0','<strong>').replace('\1','</strong>').replace('\n','<br>'),values)),ui_text(key,default))
app.jinja_env.globals['ui_rich']=ui_rich
def status_name(status):
    # 진행 단계 이름 (저장값은 그대로 두고 화면에 보이는 이름만 바꿈)
    names={'접수':lambda:ui('status.n1','접수'),'검토 중':lambda:ui('status.n2','검토 중'),'추가 확인':lambda:ui('status.n3','추가 확인'),
           '기업 답변 대기':lambda:ui('status.n4','기업 답변 대기'),'기업 답변 도착':lambda:ui('status.n5','기업 답변 도착'),'종결':lambda:ui('status.n6','종결')}
    return names[status]() if status in names else status
app.jinja_env.globals['status_name']=status_name
# 공개 화면 3단계, 제보자 본인 화면 5단계 이름 (jebo.PUB_STAGES·MY_STEPS와 같은 순서, 화면에서 고칠 수 있음)
def pub_names():return [ui('status.p1','접수'),ui('status.p2','처리 중'),ui('status.p3','종결')]
def my_names():return [ui('status.m1','접수'),ui('status.m2','검토'),ui('status.m3','기업 전달'),ui('status.m4','기업 답변·처리'),ui('status.m5','완료·평가')]
def my_descs():return [ui('status.m1_desc2','제보가 들어왔어요'),ui('status.m2_desc2','소보루가 내용을 살펴보고 있어요'),ui('status.m3_desc2','기업에 제보를 전했어요'),ui('status.m4_desc2','기업이 답하고 해결하고 있어요'),ui('status.m5_desc2','결과를 확인하고 평가해 주세요')]
app.jinja_env.globals.update(pub_names=pub_names,my_names=my_names,my_descs=my_descs)
# 관리자·기자실은 6단계로 보고 고름 (제보자 화면 5단계 + '추가자료 요청'). 제보자 화면에서는 '추가 확인'을 검토 단계로 보여 줌
STAGE_STATUS=list(STATUSES)
def stage_names():n=my_names();return [n[0],n[1],ui('status.a3','추가자료 요청'),n[2],n[3],n[4]]
def stage_of(status):return STATUSES.index(status)+1 if status in STATUSES else 1
def stage_count(counts,status):return counts.get(status,0)
app.jinja_env.globals.update(STAGE_STATUS=STAGE_STATUS,stage_of=stage_of,stage_count=stage_count,stage_names=stage_names)
app.jinja_env.globals['STATUSES']=STATUSES
app.jinja_env.globals['status_step']=status_step
DOC_VARS={'운영자':'operator.name','대표자':'operator.ceo','이메일':'operator.email','전화':'operator.phone','주소':'operator.address','보호책임자':'operator.privacy_officer','보호책임자연락처':'operator.privacy_contact','청소년보호책임자':'operator.youth_officer','청소년보호책임자연락처':'operator.youth_contact','시행일':'policy.effective_date'}
DOC_FALLBACK={'operator.youth_officer':'operator.privacy_officer','operator.youth_contact':'operator.privacy_contact'}
def doc_value(src):
    return g.content.get(src) or g.content.get(DOC_FALLBACK.get(src,''),'') or '(운영자 정보 미입력)'
def doc_headings(key):
    # 목차용: "## " 소제목 목록 (본문 h2의 id와 같은 순서)
    return [line.strip()[3:] for line in g.content.get(key,'').split('\n') if line.strip().startswith('## ')]
app.jinja_env.globals['doc_headings']=doc_headings
FOOTER_ROWS=[['operator.name','operator.address'],
             ['operator.biz_no','operator.manager','operator.phone','operator.email']]
def footer_label(key):
    # 푸터 항목 이름도 관리자 '사이트 문구'에서 바꿀 수 있음
    return {'operator.name':ui_text('common.ft_name','상호'),'operator.ceo':ui_text('common.ft_ceo','대표'),'operator.address':ui_text('common.ft_address','소재지'),
            'operator.manager':ui_text('common.ft_manager','관리자'),'operator.phone':ui_text('common.ft_phone','전화'),'operator.fax':ui_text('common.ft_fax','팩스'),'operator.email':ui_text('common.ft_email','이메일'),
            'operator.biz_no':ui_text('common.ft_biz_no','사업자등록번호'),'operator.privacy_officer':ui_text('common.ft_privacy_officer','개인정보 보호책임자'),
            'operator.youth_officer':ui_text('common.ft_youth_officer','청소년보호책임자')}[key]
def footer_rows():
    # 푸터 사업자 정보: 입력된 항목만, 줄 단위로 묶어서 보여 줌 (키, 항목 이름, 값)
    rows=[[(key,footer_label(key),g.content.get(key)) for key in row if g.content.get(key)] for row in FOOTER_ROWS]
    return [row for row in rows if row]
app.jinja_env.globals['footer_rows']=footer_rows
app.jinja_env.globals['css_v']='jebo-129'  # style.css 캐시 갱신용. 디자인을 고치면 숫자를 올림
def asset(filename):
    # 정적 파일이 바뀌면 주소도 바뀌게(수정 시각을 v로) 해서 브라우저가 예전 그림을 캐시에서 보여 주지 않게 함
    try:version=int((BASE/'static'/filename).stat().st_mtime)
    except OSError:version=0
    return url_for('static',filename=filename,v=version)
app.jinja_env.globals['asset']=asset
def doc(key):return doc_text(g.content.get(key,''))
def doc_text(text):
    # 약관류 본문: "## "는 소제목, "- "는 목록, 빈 줄은 문단 구분. {운영자} 등은 운영자 정보로 치환.
    # 긴 이름부터 바꿔야 {청소년보호책임자연락처}가 {보호책임자}로 먼저 잘못 바뀌지 않음
    for name,src in sorted(DOC_VARS.items(),key=lambda kv:-len(kv[0])):text=text.replace('{'+name+'}',doc_value(src))
    out=[];items=[];heads=0
    def flush():
        if items:out.append(Markup('<ul>')+Markup('').join(Markup('<li>%s</li>')%i for i in items)+Markup('</ul>'));items.clear()
    for line in text.split('\n'):
        line=line.strip()
        if line.startswith('- '):items.append(line[2:]);continue
        flush()
        if line.startswith('## '):heads+=1;out.append(Markup('<h2 id="sec-%d">%s</h2>')%(heads,line[3:]))
        elif line:out.append(Markup('<p>%s</p>')%line)
    flush()
    return Markup('\n').join(out)
app.jinja_env.globals['doc']=doc
app.jinja_env.globals['doc_text']=doc_text

def csrf():
    if '_csrf' not in session: session['_csrf']=secrets.token_urlsafe(32)
    return session['_csrf']
app.jinja_env.globals['csrf_token']=csrf
@app.before_request
def protect():
    if request.method=='POST' and request.path!='/auth/apple/callback' and not (request.path.startswith('/api/maker/') and request.headers.get('Authorization','').startswith('Bearer ')) and not hmac.compare_digest(str(request.headers.get('X-CSRFToken') or request.form.get('_csrf','')),str(csrf())): abort(400)  # 애플 로그인 응답(form_post)은 state 값으로 위조를 막음 (members.py). 자동 카드뉴스·릴스 보내기(/api/maker/)는 토큰으로 막음 (mag_made.py)
@app.after_request
def headers(resp):
    resp.headers['X-Content-Type-Options']='nosniff';resp.headers['X-Frame-Options']='SAMEORIGIN' if g.get('mag_studio') or request.endpoint=='mag_screen' else 'DENY';resp.headers['Referrer-Policy']='strict-origin-when-cross-origin'
    if request.path.startswith(('/report','/lookup','/admin','/case','/takedown','/company','/login','/signup','/me','/staff','/reporter','/biz')):resp.headers['Cache-Control']='no-store'
    elif session.get('uid') and 'Cache-Control' not in resp.headers:resp.headers['Cache-Control']='private, no-cache'
    return resp
_ED_TAG=re.compile(r'<[^>]*>')
_ED_RAW=re.compile(r'(<(title|textarea|option|script|style)\b[^>]*>)(.*?)(</\2>)',re.S|re.I)
_ED_MARK=re.compile('\ue000(\\d+)\ue001')
def _ed_strip(text):return _ED_MARK.sub('',text).replace(ED_CLOSE,'')
@app.after_request
def edit_mode_markup(resp):
    if not g.get('editing') or resp.mimetype!='text/html' or resp.direct_passthrough:return resp
    html=resp.get_data(as_text=True)
    html=_ED_RAW.sub(lambda m:m.group(1)+_ed_strip(m.group(3))+m.group(4),html)
    html=_ED_TAG.sub(lambda m:_ed_strip(m.group(0)),html)
    keys=list(g.get('ed_marks',{}))
    html=_ED_MARK.sub(lambda m:'<span class="ed" data-k="%s">'%escape(keys[int(m.group(1))]),html).replace(ED_CLOSE,'</span>')
    data={k:{'v':str(v),'label':ed_label(k),'ml':ed_multiline(k),'del':ed_delete_mode(k)} for k,v in g.get('ed_marks',{}).items()}
    html=html.replace('</body>','<script id="ed-data" type="application/json">%s</script></body>'%json.dumps(data,ensure_ascii=False).replace('<','\\u003c'),1)
    resp.set_data(html);resp.headers['Cache-Control']='no-store'
    return resp
def _list_meta(key):
    for k,title,_,fields,minimum in site_content.LISTS:
        if k==key:return title,fields,minimum
    return None
def ed_label(key):
    if key.startswith('list:'):
        _,lk,i,field=key.split(':');meta=_list_meta(lk)
        return '%s · %s번째 · %s'%(meta[0],int(i)+1,dict((n,l) for n,l,_ in meta[1]).get(field,field)) if meta else key
    f=site_content.FIELDS.get(key);return f['label'] if f else key
def ed_delete_mode(key):
    # 지우기 버튼이 할 일: 'item' 항목째 빼기, 'text' 문장 지우기, '' 지울 수 없음
    if key.startswith('list:'):
        _,lk,_,field=key.split(':');meta=_list_meta(lk)
        return 'item' if meta and field==meta[1][0][0] else 'text'
    return '' if key in UNDELETABLE else 'text'
def ed_multiline(key):
    if key.startswith('list:'):
        _,lk,_,field=key.split(':');meta=_list_meta(lk)
        return bool(meta and dict((n,o) for n,_,o in meta[1]).get(field,{}).get('multiline'))
    f=site_content.FIELDS.get(key,{});return bool(f.get('multiline') or f.get('doc'))

def list_title_shown(r):
    # 목록에는 모든 제보의 제목(개인정보는 가림)과 업체명을 보임. 비밀글·공개 전 제보는 본문만 열람이 막힘.
    # 운영자가 반려(허위·부적절)·중복으로 처리한 제보만 제목을 내림.
    return r['review'] not in jebo.NOT_VALID
def is_pending(r):
    # 공개를 골랐지만 게시되지 않은 제보 (예전 승인 대기 제보이거나 운영자가 게시를 내린 제보)
    return bool(r['public_consent'] and not r['published'])
PUBLIC_VALID="review NOT IN ('rejected','duplicate')"  # 중복·제외 처리한 제보는 공개 목록에서 뺌
HOT_ORDER="(SELECT COUNT(*) FROM board_votes v WHERE v.kind='metoo' AND v.target='case:'||cases.id) DESC,id DESC"  # 공감순: '나도 겪었어요'가 많은 제보 먼저
TALK_ORDER="(SELECT COUNT(*) FROM case_comments k WHERE k.case_id=cases.id AND k.hidden=0) DESC,id DESC"  # 댓글 많은 순 (운영자 2026-11-03)
def report_rows(where='1=1',args=(),limit=20,offset=0,order='id DESC'):
    # 모든 제보를 번호·분류·단계·접수일로 보여 줌. 제목·업체명은 공개 제보(운영자가 내리지 않음)와
    # 비밀글(운영자가 숨기지 않음)에 보이고, 비밀글은 눌러도 본문 대신 비밀번호 창이 열림.
    with conn() as db:
        rows=db.execute('SELECT id,category,industry,company,company_hidden,subject,public_subject,status,created,public_consent,published,title_hidden,review,reviewed_at,forwarded_at,seen_at,confirmed_at FROM cases WHERE ('+where+') AND '+PUBLIC_VALID+not_blocked()+' ORDER BY '+order+' LIMIT ? OFFSET ?',list(args)+[limit,offset]).fetchall()
    today=datetime.date.today().isoformat()
    def when(created):
        # 오늘 들어온 제보는 시각(15:48), 그 전은 날짜(10.08)로 짧게 표시.
        return created[11:16] if created[:10]==today and len(created)>=16 else created[5:10].replace('-','.')
    def shown(r):return list_title_shown(r)
    return [dict(no=r['id'],cat=jebo.cat_label(r['category']),secret=not r['public_consent'],pending=is_pending(r),held=bool(is_pending(r) and (r['reviewed_at'] or r['review'])),title=(r['public_subject'] or mask_personal(r['subject'])) if shown(r) else None,
                 company=pub_company(r) if shown(r) else None,
                 status=r['status'],step=jebo.pub_step(jebo.my_step(r)),created=r['created'][:10],when=when(r['created']),industry=r['industry'] or '') for r in rows]
# 운영자 2026-11-03: 검은고양이처럼 제보 목록을 단계별로 (공개 3단계 + 기업 답변). 값: (탭 이름, SQL 조건)
_DONE="(status='종결' OR COALESCE(confirmed_at,'')<>'')"
_NEW="(status='접수' AND COALESCE(reviewed_at,'')='' AND COALESCE(forwarded_at,'')='' AND COALESCE(seen_at,'')='' AND NOT "+_DONE+")"
REPORT_STAGES={'new':('접수',_NEW),'active':('처리 중','(NOT '+_NEW+' AND NOT '+_DONE+')'),
               'answer':('기업 답변 완료',"(status='기업 답변 도착' OR EXISTS(SELECT 1 FROM messages m WHERE m.case_id=cases.id AND m.author='기업 답변' AND m.public=1))"),'done':('종결',_DONE)}
def notice_lines(text):
    """'제보 전 꼭 읽어 주세요' 줄들. 운영자 2026-11-03: 로그인 제보라 조회 비밀번호·삭제 요청 줄은 뺌 (예전에 저장한 문구에 남아 있어도)."""
    drop=('조회 비밀번호는 꼭 기억','직접 고치거나 지울 수 없어요')
    return '\n'.join(l for l in (text or '').split('\n') if l.strip() and not any(d in l for d in drop))
app.jinja_env.globals['notice_lines']=notice_lines
def reports_url(**kw):
    """지금 고른 조건(검색·유형·업종·단계·정렬)은 두고 일부만 바꾼 제보 목록 주소. 값이 비면 그 조건을 뺌."""
    a={k:v for k,v in request.args.items() if k in ('q','category','sort','st','ind') and v}
    for k,v in kw.items():
        if v:a[k]=v
        else:a.pop(k,None)
    return url_for('reports',**a)
app.jinja_env.globals['reports_url']=reports_url

def report_summary():
    with conn() as db:stats={r['status']:r['n'] for r in db.execute('SELECT status,COUNT(*) AS n FROM cases WHERE '+PUBLIC_VALID+' GROUP BY status')}
    total=sum(stats.values());done=stats.get('종결',0)
    since=(datetime.datetime.now()-datetime.timedelta(days=1)).isoformat(timespec='seconds')
    with conn() as db:
        day=db.execute('SELECT COUNT(*) FROM cases WHERE '+PUBLIC_VALID+' AND created>=?',(since,)).fetchone()[0]
        answered=db.execute('SELECT COUNT(*) FROM cases WHERE '+PUBLIC_VALID+' AND '+REPORT_STAGES['answer'][1]).fetchone()[0]
    return dict(total=total,done=done,active=total-done,day=day,answered=answered)

def home_latest():
    try:return min(20,max(3,int(g.content.get('home.latest_count',''))))
    except ValueError:return HOME_LATEST

def recent_posts(limit):
    nb=not_blocked()
    with conn() as db:return db.execute('SELECT id,category,title,likes,comments,created FROM posts WHERE hidden=0'+nb+' ORDER BY id DESC LIMIT ?',(limit,)).fetchall()
def sample_fill(cases,n):
    # 실제 제보가 n건보다 적으면 남는 자리만 '예시' 카드로 채움 (실제 제보처럼 보이지 않게 템플릿에서 표시).
    return items('sample_reports')[:max(0,n-len(cases))]
app.jinja_env.globals.update(report_rows=report_rows,report_summary=report_summary,recent_posts=recent_posts,home_latest=home_latest,sample_fill=sample_fill)

@app.route('/')
def home():
    return render_template('index.html')  # 소비자고발제보센터 메인. 소보루 주소로 들어오면 soboru.py가 소보루 홈으로 바꿔 끼움

@app.route('/reports/latest')
def latest_reports():
    # 메인 화면이 주기적으로 불러가는 최신 목록 조각 (실시간 갱신용). n은 블록에 정한 개수.
    n=min(30,max(1,request.args.get('n',home_latest(),type=int)))
    template='report_cards.html' if request.args.get('view')=='cards' else 'report_rows.html'
    resp=app.make_response(render_template(template,cases=report_rows(limit=n),summary=report_summary(),live=True,n=n))
    resp.headers['Cache-Control']='no-store'
    return resp

@app.route('/reports')
def reports():
    search_query=request.args.get('q','').strip()[:160]
    selected_category=request.args.get('category','')
    if selected_category not in report_categories():selected_category=''
    page=max(1,request.args.get('page',1,type=int))
    sort=request.args.get('sort') if request.args.get('sort') in ('hot','talk') else ''
    stage=request.args.get('st','') if request.args.get('st','') in REPORT_STAGES else ''
    industry=request.args.get('ind','') if request.args.get('ind','') in report_industries() else ''
    where=[PUBLIC_VALID];args=[]
    if selected_category:names=jebo.cat_names(selected_category);where.append('category IN (%s)'%','.join('?'*len(names)));args+=names
    if stage:where.append(REPORT_STAGES[stage][1])
    if industry:where.append('industry=?');args.append(industry)
    if search_query:
        where.append("((public_consent=1 AND published=1 AND (public_subject LIKE ? ESCAPE '\\' OR (public_subject='' AND subject LIKE ? ESCAPE '\\'))) OR ((public_consent=0 OR published=0) AND review NOT IN ('rejected','duplicate') AND (public_subject LIKE ? ESCAPE '\\' OR subject LIKE ? ESCAPE '\\')))")
        like='%'+search_query.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%';args+=[like,like,like,like]
    cond=' AND '.join(where)
    with conn() as db:total=db.execute('SELECT COUNT(*) FROM cases WHERE '+cond,args).fetchone()[0]
    with conn() as db:open_groups=db.execute("SELECT id,title,company FROM damage_groups WHERE status='open' ORDER BY id DESC LIMIT 3").fetchall() if GROUPS_ON else []
    if page>1 and page>-(-total//REPORTS_PAGE_SIZE):abort(404)  # 없는 쪽 번호는 빈 화면(200) 대신 404
    return render_template('reports.html',open_groups=open_groups,categories=report_categories(),cases=report_rows(cond,args,REPORTS_PAGE_SIZE,(page-1)*REPORTS_PAGE_SIZE,{'hot':HOT_ORDER,'talk':TALK_ORDER}.get(sort,'id DESC')),sort=sort,total=total,page=page,pages=max(1,-(-total//REPORTS_PAGE_SIZE)),summary=report_summary(),search_query=search_query,selected_category=selected_category,stage=stage,stages=REPORT_STAGES,industry=industry,industries=report_industries())

PHONE_RE=re.compile(r'(01[016789]|0\d{1,2})[-.\s]?\d{3,4}[-.\s]?\d{4}')
EMAIL_RE=re.compile(r'[\w.+-]+@[\w-]+(\.[\w-]+)+')
def mask_personal(text):
    # 공개 화면에서만 전화번호·이메일로 보이는 부분을 가림 (원문은 그대로 보관).
    return EMAIL_RE.sub('[이메일 비공개]',PHONE_RE.sub('[전화번호 비공개]',text or ''))

ANON_COMPANY='업체명 비공개'
def company_hidden(r):return bool('company_hidden' in r.keys() and r['company_hidden'])
def pub_company(r):
    # 공개 화면(목록·상세·검색·RSS)에 보일 업체명. 운영자가 '업체명 숨기기'를 켰으면 '업체명 비공개' (운영자 2026-11-10)
    return ANON_COMPANY if company_hidden(r) else mask_personal(r['company'])
@app.route('/reports/<int:case_id>')
def public_case(case_id):
    with conn() as db:case=db.execute('SELECT * FROM cases WHERE id=? AND public_consent=1 AND published=1',(case_id,)).fetchone()
    if not case:abort(404)
    seen=session.get('seen_cases') or []
    if case_id not in seen and not AD_BOT.search(request.headers.get('User-Agent','')):  # 같은 사람이 새로고침해도 한 번만, 검색 로봇은 빼고
        with conn() as db:db.execute('UPDATE cases SET views=views+1 WHERE id=?',(case_id,))
        session['seen_cases']=(seen+[case_id])[-60:]
        case=dict(case);case['views']=(case.get('views') or 0)+1
    with conn() as db:
        grp=group_for_case(db,case_id,case['company'])
        answers=db.execute("SELECT m.body,m.created,m.edited,m.source,co.name AS company_name FROM messages m JOIN cases c ON c.id=m.case_id LEFT JOIN companies co ON co.id=c.company_id WHERE m.case_id=? AND m.author='기업 답변' AND m.public=1 ORDER BY m.id",(case_id,)).fetchall()
        events,step,has_answer=jebo.timeline(db,case,mask_personal)
        co=jebo.visible_company(db,case['company_id']) if case['company_id'] else None
        author=db.execute("SELECT id,nickname FROM users WHERE id=? AND status='active'",(case['user_id'],)).fetchone() if case['user_id'] else None  # 작성자 닉네임 (목록 카드와 같게)
        photos=db.execute('SELECT COUNT(*) FROM attachments WHERE case_id=?',(case_id,)).fetchone()[0]  # 앱 고발 글: 사진은 '가려 둔 사진'으로 장수만
    text=jebo.pub(case,mask_personal)
    if company_hidden(case):co=None
    return render_template('public_case.html',case=case,answers=answers,grp=grp,group_statuses=GROUP_STATUSES,company=ANON_COMPANY if company_hidden(case) else co['name'] if co else mask_personal(case['company']),co=co,
                           subject=text['subject'],description=text['body'],request_text=text['request'],events=events,step=step,has_answer=has_answer,category=jebo.cat_label(case['category']),author=author,photos=photos)

CUSTOM_SLUG=re.compile(r'^[a-z0-9][a-z0-9-]{0,39}$')
def page_layout(page):
    # 페이지 섹션 구성 (관리자 '메뉴·항목' > ○○ 페이지 구성). 순서·삭제·글 상자 추가.
    return items('layout_'+page)
app.jinja_env.globals['page_layout']=page_layout
@app.route('/p/<slug>')
def custom_page(slug):
    for i,row in enumerate(g.lists.get('custom_pages',[])):
        if row.get('slug')==slug:
            return render_template('custom_page.html',page=items('custom_pages')[i],index=i,raw=row)
    abort(404)

@app.route('/guide',defaults={'page':'guide'})
@app.route('/process',defaults={'page':'process'})
@app.route('/types',defaults={'page':'types'})
@app.route('/faq',defaults={'page':'faq'})
def info_page(page):
    return render_template('info.html',page=page,categories=report_categories())

def verification_code(key):
    # 관리자 칸에 코드만 넣어도, 사이트가 준 <meta ...> 태그를 통째로 붙여 넣어도 content 값만 꺼내 씀.
    value=g.content.get(key,'').strip()
    found=re.search(r'content=["\']([^"\']+)',value)
    return (found.group(1) if found else value).strip()
app.jinja_env.globals['verification_code']=verification_code

@app.route('/favicon.ico')
def favicon_ico():
    # 브라우저·검색엔진이 주소 맨 앞에서 바로 찾는 탭 아이콘
    # 소비자고발제보센터 주소에서는 제보센터 아이콘(확성기): 네이버 검색·광고가 이 파일을 아이콘으로 씀
    if letter_host(request.host.split(':')[0].lower()):return app.send_static_file('mag-favicon.ico')  # 소보루 매거진
    return app.send_static_file('jebo-favicon.ico' if request.host.split(':')[0].lower() in JEBO_HOSTS else 'favicon.ico')

@app.route('/<string:name>.txt')
def indexnow_key(name):
    # IndexNow 키 확인 파일 (indexnow.py). 키와 같은 이름일 때만 보여 줌
    k=indexnow.key()
    if not k or name!=k:abort(404)
    return app.response_class(k,mimetype='text/plain')
@app.route('/robots.txt')
def robots_txt():
    # AI 학습용 수집 봇은 막음(운영자 요청, 2026-10-17). 검색 노출용 봇은 그대로
    ai_bots=['GPTBot','ClaudeBot','anthropic-ai','CCBot','Google-Extended','Applebot-Extended','Bytespider','meta-externalagent']
    # AI 검색·답변용 봇(학습 아님)은 검색 봇처럼 허용 (2026-10-26 AI 검색 진단): 답변에 소보루 글이 출처로 나오게
    ai_search=['OAI-SearchBot','ChatGPT-User','PerplexityBot','Perplexity-User','Claude-SearchBot','Claude-User']
    lines=[x for b in ai_bots for x in ('User-agent: '+b,'Disallow: /','')]+['User-agent: '+b for b in ai_search]+['User-agent: Yeti','User-agent: Googlebot','User-agent: *','Allow: /','Disallow: /admin','Disallow: /staff','Disallow: /reporter','Disallow: /biz','Disallow: /case','Disallow: /company/','Disallow: /board/write','Disallow: /me','Disallow: /reports/*/mine','Disallow: /reports/latest','Disallow: /companies/suggest','','Sitemap: '+canonical_url('/sitemap.xml')]
    daum=g.content.get('seo.daum_robots','').strip()
    if daum:lines.insert(0,daum if daum.startswith('#') else '#'+daum)
    return app.response_class('\n'.join(lines)+'\n',mimetype='text/plain')

@app.route('/sitemap.xml')
def sitemap_xml():
    today=datetime.date.today().isoformat()
    pages=[(url_for('home',_external=True),today)]+[(url_for(e,_external=True),None) for e in ('reports','board','companies','report','takedown')]  # 내 제보 조회는 개인 화면이라 검색 제외(noindex)
    pages+=[(url_for('info_page',page=p,_external=True),None) for p in (('process','faq') if current_face()=='jebo' else ('guide','process','faq'))]  # 제보센터 이용 안내는 검색 제외 (2026-11-17)
    if current_face()=='jebo':pages.append((url_for('about_page',_external=True),None))  # 서비스 소개 (AI 브리핑용 정의 문장)  # 피해 유형별 안내는 메뉴에서 빠짐
    # 나중에 붙는 기능(법률 질문·생활정보 검색어 트렌드·쇼핑 인사이트)은 켜져 있을 때만
    if 'law_ask' in app.view_functions and g.content.get('ask.off','').strip() not in ('끔','끄기','off'):pages.append((url_for('law_ask',_external=True),None))
    if os.getenv('NAVER_HUB_CLIENT_ID','').strip():pages+=[(url_for(ep,_external=True),None) for ep in ('life_trend','life_shopping') if ep in app.view_functions]
    pages+=[(url_for('policy_page',page=p,_external=True),None) for p in ('terms','privacy','youth')]
    pages+=[(url_for('custom_page',slug=r['slug'],_external=True),None) for r in g.lists.get('custom_pages',[]) if r.get('slug')]
    with conn() as db:
        pages+=[(url_for('public_case',case_id=r['id'],_external=True),r['created'][:10]) for r in db.execute('SELECT id,created FROM cases WHERE public_consent=1 AND published=1 ORDER BY id DESC LIMIT 5000')]
        pages+=[(url_for('board_post',post_id=r['id'],_external=True),r['created'][:10]) for r in db.execute('SELECT id,created FROM posts WHERE hidden=0 ORDER BY id DESC LIMIT 5000')]
        # 리뷰 캠페인 페이지: 연 적이 있는 것만 (열린 것, 리뷰가 모인 것)
        pages+=[(url_for('campaign_page',slug=r['slug'],_external=True),None) for r in db.execute("SELECT slug FROM review_campaigns c WHERE active=1 OR EXISTS(SELECT 1 FROM posts p WHERE p.campaign_id=c.id AND p.hidden=0) ORDER BY id DESC LIMIT 200")]
        # 기업 페이지는 공개 제보나 공식 입장이 있을 때만 (이름만 있는 빈 페이지는 빼기)
        pages+=[(url_for('company_page',company_id=r['id'],_external=True),None) for r in db.execute("""SELECT id FROM companies co WHERE status IN ('active','listed')
            AND (statement!='' OR EXISTS(SELECT 1 FROM cases c WHERE c.company_id=co.id AND c.public_consent=1 AND c.published=1)) ORDER BY id LIMIT 5000""")]
        # 생활정보 (soboru.py): 게시한 글만
        pages+=[(url_for('life',_external=True),None)]+[(url_for('life_article',article_id=r['id'],_external=True),(r['updated'] or '')[:10] or None) for r in db.execute("SELECT id,updated FROM articles WHERE status='published' ORDER BY id DESC LIMIT 5000")]
        if GROUPS_ON:pages+=[(url_for('groups',_external=True),None)]+[(url_for('group_page',group_id=r['id'],_external=True),r['updated'][:10]) for r in db.execute("SELECT id,updated FROM damage_groups WHERE status IN ('open','active','closed') ORDER BY id DESC LIMIT 500")]
    here=request.host_url.rstrip('/');base=canonical_url('')
    pages=[(base+u[len(here):] if u.startswith(here) else u,d) for u,d in pages if own_page(u)]  # 운영 도메인 주소로 통일, 다른 사이트가 대표인 화면은 빼기
    home=base+'/'  # 운영자 2026-11-17: 네이버가 이용 안내를 대표로 띄워서, 첫 화면을 가장 중요한 페이지로 표시
    body=''.join('<url><loc>%s</loc>%s%s</url>'%(escape(u),'<lastmod>%s</lastmod>'%d if d else '','<changefreq>daily</changefreq><priority>1.0</priority>' if u==home else '<priority>0.5</priority>') for u,d in pages)
    return app.response_class('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'+body+'</urlset>',mimetype='application/xml')

@app.route('/rss.xml')
def rss_xml():
    # 네이버 서치어드바이저 "RSS 제출"용: 공개된 최신 제보와 게시글을 본문까지 담는다.
    def date(ts):
        try:return datetime.datetime.fromisoformat(ts[:19]).strftime('%a, %d %b %Y %H:%M:%S +0900')
        except ValueError:return ''
    items=[]
    with conn() as db:
        for r in db.execute('SELECT * FROM cases WHERE public_consent=1 AND published=1 ORDER BY id DESC LIMIT 30'):
            text=jebo.pub(r,mask_personal)
            co_name='' if company_hidden(r) else mask_personal(r['company']);items.append((r['created'],text['subject']+(f' - {co_name} 소비자 제보' if co_name and co_name not in text['subject'] else ''),url_for('public_case',case_id=r['id'],_external=True),text['body']))
        for r in db.execute('SELECT id,title,body,created FROM posts WHERE hidden=0 ORDER BY id DESC LIMIT 30'):
            items.append((r['created'],r['title'],url_for('board_post',post_id=r['id'],_external=True),r['body']))
        if 'life_article' in app.view_functions:  # 소보루 생활정보 기사도 본문까지
            for r in db.execute("SELECT id,title,summary,body,published_at,created FROM articles WHERE status='published' ORDER BY id DESC LIMIT 30"):
                items.append((r['published_at'] or r['created'],r['title'],url_for('life_article',article_id=r['id'],_external=True),(r['summary']+'\n\n' if r['summary'] else '')+r['body']))
    items.sort(key=lambda x:x[0],reverse=True)
    here=request.host_url.rstrip('/');base=canonical_url('')
    items=[(c,t,base+u[len(here):] if u.startswith(here) else u,d) for c,t,u,d in items if own_page(u)]  # 운영 도메인 주소로 통일, 다른 사이트가 대표인 글은 빼기
    body=''.join('<item><title>%s</title><link>%s</link><guid>%s</guid><description>%s</description>%s</item>'%(escape(t),escape(u),escape(u),escape(d),'<pubDate>%s</pubDate>'%date(c) if date(c) else '') for c,t,u,d in items[:50])
    home=canonical_url('/')
    head='<channel><title>%s</title><link>%s</link><description>%s</description><language>ko</language>'%(escape(g.content.get('site.name','')),escape(home),escape(g.content.get('seo.description','')))
    return app.response_class('<?xml version="1.0" encoding="UTF-8"?><rss version="2.0">'+head+body+'</channel></rss>',mimetype='application/rss+xml')

def channel_links():
    # 관리자 '검색 노출'에 한 줄에 하나씩 넣은 블로그·인스타그램 등 주소 (네이버 채널 정보 마크업)
    return [u.strip() for u in g.content.get('seo.channels','').splitlines() if u.strip().startswith(('http://','https://'))]
app.jinja_env.globals['channel_links']=channel_links

@app.route('/terms',defaults={'page':'terms'})
@app.route('/privacy',defaults={'page':'privacy'})
@app.route('/youth',defaults={'page':'youth'})
@app.route('/biz/terms',defaults={'page':'biz'})
def policy_page(page):
    return render_template('policy.html',page=page)

@app.route('/takedown',methods=['GET','POST'])
def takedown():
    if request.method=='POST':
        data={k:request.form.get(k,'').strip() for k in ('requester','contact','target','reason')}
        if any(not v for v in data.values()) or not request.form.get('consent'):
            flash(ui_text('msg.m01','모든 항목과 개인정보 수집 동의를 확인해 주세요.'));return render_template('takedown.html'),400
        if any(len(data[k])>limit for k,limit in [('requester',120),('contact',150),('target',300),('reason',5000)]):abort(400)
        with conn() as db:db.execute('INSERT INTO takedown_requests(requester,contact,target,reason,created) VALUES(?,?,?,?,?)',(data['requester'],data['contact'],data['target'],data['reason'],datetime.datetime.now().isoformat(timespec='seconds')))
        return render_template('takedown.html',submitted=True)
    return render_template('takedown.html')

CONSENT_FIELDS={'privacy':'consent','share':'share_company','copyright':'use_consent','truth':'truth'}
def required_consents():
    # 제보하기 화면에 남아 있는 동의 항목만 필수 (관리자 '제보하기 동의 항목')
    return [CONSENT_FIELDS.get(r.get('kind'),'consent_custom_%d'%i) for i,r in enumerate(g.lists.get('report_consents',[]))]
from sigungu import SIGUNGU  # 시·도별 시·군·구 목록 (운영자 2026-11-15)
SIDO=['서울','부산','대구','인천','광주','대전','울산','세종','경기','강원','충북','충남','전북','전남','경북','경남','제주']
GENDERS=['남성','여성']
AGE_GROUPS=['10대','20대','30대','40대','50대','60대','70대 이상']
UPLOAD_TYPES={'.pdf':'pdf','.png':'png','.jpg':'jpg','.jpeg':'jpg','.webp':'webp','.mp4':'mp4','.mov':'mov'}
MAX_FILES=10;MAX_UPLOAD_TOTAL=200*1024*1024
PHONE_INPUT=re.compile(r'^[0-9+()\- ]{8,20}$')
def file_ok(suffix,head):
    kind=UPLOAD_TYPES.get(suffix)
    return ((kind=='pdf' and head.startswith(b'%PDF-')) or (kind=='png' and head.startswith(b'\x89PNG')) or (kind=='jpg' and head.startswith(b'\xff\xd8'))
            or (kind=='webp' and head[8:12]==b'WEBP') or (kind in ('mp4','mov') and head[4:8]==b'ftyp'))
def report_form(status=200):
    return render_template('report.html',scan_on=bool(companydesk.ai_key_for('report_talk')),categories=report_categories(),industries=g.lists.get('report_industries',[]),intake_enabled=os.getenv('ENABLE_INTAKE')=='1',sido=SIDO,sigungu=SIGUNGU,genders=GENDERS,ages=AGE_GROUPS,max_files=MAX_FILES,max_total=MAX_UPLOAD_TOTAL,today=datetime.date.today().isoformat()),status
def report_login_needed():
    """운영자 2026-11-04: 로그인 없이도 제보 (11-03 로그인 의무화 뒤 제보가 끊겨 되돌림). REPORT_LOGIN=1이면 다시 로그인해야 제보. 앱에서는 늘 로그인."""
    if g.get('user'):return False
    # 운영자 2026-11-13: 앱(소보루고발)에서는 고발할 때 카카오·네이버·아이디로 로그인 (웹은 그대로 로그인 없이)
    return os.getenv('REPORT_LOGIN','0')=='1' or 'SoboruApp/' in request.headers.get('User-Agent','')
app.jinja_env.globals['report_login_needed']=report_login_needed
@app.route('/report',methods=['GET','POST'])
def report():
    if report_login_needed():
        if request.method=='POST':abort(403)
        return redirect(url_for('login',next=request.full_path.rstrip('?')))
    if request.method=='GET':
        # 운영자 2026-11-03 (밤): 기본은 원래 글쓰기 화면. AI 대화는 '편하게 대화로 제보하기' 칸으로 따로 (AI 비용 절감)
        return report_form()
    if os.getenv('ENABLE_INTAKE')!='1': abort(503, description='제보 접수를 준비하고 있어요.')
    if request.form.get('website'):abort(400)  # 사람에게는 안 보이는 칸: 자동 등록 프로그램 차단
    keys=('industry','category','company','subject','description','request_text','contact','reporter_name','phone','region_sido','region_sigungu','region_detail','gender','age_group','occurred_on')
    data={k:request.form.get(k,'').strip() for k in keys}
    if data['category'] not in report_categories() or data['industry'] not in report_industries() or any(not data[k] for k in ('company','subject','description','request_text','reporter_name','phone')) or not all(request.form.get(k) for k in required_consents()) or request.form.get('visibility') not in ('public','secret'):
        flash(ui_text('msg.report_required','필수 항목과 필수 동의를 모두 확인해 주세요.'));return report_form(400)
    if any(len(data[k])>limit for k,limit in [('company',120),('subject',160),('description',6000),('request_text',3000),('contact',150),('reporter_name',40),('phone',20),('region_sigungu',40),('region_detail',120)]):abort(400)
    if not PHONE_INPUT.match(data['phone']):flash(ui_text('msg.report_phone','전화번호를 확인해 주세요.'));return report_form(400)
    lookup_pw=request.form.get('lookup_pw','')
    # 공개 제보는 조회 비밀번호가 선택: 비워 두면 비밀번호 없이 접수 (비밀글은 꼭 필요)
    pw_optional=(request.form.get('visibility')=='public' or bool(g.get('user'))) and not lookup_pw  # 회원은 내 제보에서 보므로 조회 비밀번호 없어도 됨 (운영자 2026-11-03)
    pw_optional=pw_optional and not request.form.get('lookup_pw2','')
    if not pw_optional and not LOOKUP_PW_MIN<=len(lookup_pw)<=30:flash(ui_text('msg.report_pw','조회 비밀번호를 4~30자로 정해 주세요.'));return report_form(400)
    if lookup_pw!=request.form.get('lookup_pw2',''):flash(ui_text('msg.report_pw2','조회 비밀번호 확인이 맞지 않아요.'));return report_form(400)
    if data['contact'] and not MEMBER_EMAIL_RE.match(data['contact']):flash(ui_text('msg.report_email','이메일 주소를 확인해 주세요.'));return report_form(400)
    data['company']=company_fix.fix(data['company'])  # 큰 기업 이름 오타(큐팡→쿠팡) 바로잡기 (company_fix.py)
    if data['region_sido'] not in SIDO:data['region_sido']=''
    if data['gender'] not in GENDERS:data['gender']=''
    if data['age_group'] not in AGE_GROUPS:data['age_group']=''
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',data['occurred_on']) or data['occurred_on']>datetime.date.today().isoformat():data['occurred_on']=''
    files=[f for f in request.files.getlist('evidence') if f and f.filename]
    if len(files)>MAX_FILES:flash(ui_text('msg.report_files2','첨부파일은 10개까지 올릴 수 있어요.'));return report_form(400)
    total=0;checked=[]
    for f in files:
        suffix=Path(f.filename).suffix.lower()
        head=f.stream.read(12);f.stream.seek(0,2);size=f.stream.tell();f.stream.seek(0);total+=size
        if suffix not in UPLOAD_TYPES:flash(ui_text('msg.m02','사진, PDF, 동영상(mp4·mov) 파일을 올릴 수 있어요.'));return report_form(400)
        if not file_ok(suffix,head):flash(ui_text('msg.m03','첨부파일 형식을 확인해 주세요.'));return report_form(400)
        # 원래 파일 이름은 한글을 살리되 경로·제어 문자는 지움
        original=re.sub(r'[\x00-\x1f/\\]','',Path(f.filename.replace('\\','/')).name)[:180] or 'file'+suffix
        checked.append((f,suffix,original))
    if total>MAX_UPLOAD_TOTAL:flash(ui_text('msg.report_size2','첨부파일은 모두 합쳐 200MB까지 올릴 수 있어요.'));return report_form(400)
    receipt='CJ-'+datetime.datetime.now().strftime('%y%m%d')+'-'+secrets.token_hex(3).upper()
    code=secrets.token_urlsafe(12)  # lookup_hash 칸(NOT NULL)을 채우는 값. 조회는 휴대폰 번호 + 조회 비밀번호로 함
    with conn() as db:
        hour_ago=(datetime.datetime.now()-datetime.timedelta(hours=1)).isoformat(timespec='seconds')
        if db.execute('SELECT COUNT(*) FROM cases WHERE ip_hash=? AND created>=?',(ip_hash(),hour_ago)).fetchone()[0]>=5:
            flash(ui_text('msg.report_rate','잠시 후 다시 제보해 주세요. 한 시간에 5건까지 접수할 수 있어요.'));return report_form(429)
        cur=db.execute('INSERT INTO cases(receipt,lookup_hash,category,company,subject,description,request_text,contact,share_company,created) VALUES(?,?,?,?,?,?,?,?,?,?)',(receipt,hashlib.sha256(code.encode()).hexdigest(),data['category'],data['company'],data['subject'],data['description'],data['request_text'],data['contact'],int(bool(request.form.get('share_company'))),datetime.datetime.now().isoformat(timespec='seconds')))
        public=int(request.form.get('visibility')=='public')
        # 공개를 고른 제보는 접수 즉시 게시 (공개 화면은 전화번호·이메일을 가려 보임). 운영자는 사후 검토로 내릴 수 있음
        db.execute('UPDATE cases SET public_consent=?,published=?,use_consent=?,user_id=?,reporter_name=?,phone=?,region_sido=?,region_sigungu=?,region_detail=?,gender=?,age_group=?,ip_hash=?,industry=?,pw_hash=? WHERE id=?',
                   (public,public,int(bool(request.form.get('use_consent'))),g.user['id'] if g.user else None,data['reporter_name'],data['phone'],data['region_sido'],data['region_sigungu'],data['region_detail'],data['gender'],data['age_group'],ip_hash(),data['industry'],'' if pw_optional else generate_password_hash(lookup_pw),cur.lastrowid))
        db.execute('UPDATE cases SET occurred_on=? WHERE id=?',(data['occurred_on'],cur.lastrowid))
        if public:art_later(cur.lastrowid)
        if g.user:  # 다음 제보 때 자동으로 채우도록 회원 정보의 빈칸에만 기억
            db.execute("UPDATE users SET real_name=CASE WHEN real_name='' THEN ? ELSE real_name END,phone=CASE WHEN phone='' THEN ? ELSE phone END WHERE id=?",(data['reporter_name'],data['phone'],g.user['id']))
        link_company(db,cur.lastrowid,data['company'],request.form.get('company_id',type=int))  # 기업 자동 연결·등록 (운영자 요청 2026-10-29: 관리자가 안 넘겨도 기업별로 모이게)
        for f,suffix,original in checked:
            stored=secrets.token_hex(20)+suffix;f.save(UPLOAD/stored)
            db.execute('INSERT INTO attachments(case_id,stored,original) VALUES(?,?,?)',(cur.lastrowid,stored,original))
    with conn() as db:ops_risk_alert(db.execute('SELECT * FROM cases WHERE id=?',(cur.lastrowid,)).fetchone())
    notify_later(cur.lastrowid,'received')
    desk_after_submit(cur.lastrowid)  # AI 기업 입장 요청서 초안 (키가 있을 때, 접수 뒤에 따로)
    triage_after_submit(cur.lastrowid)  # AI 분류(취재 검토·자동 응답)와 법률 안내 답변
    session['sg_cases']=(session.get('sg_cases') or [])[-4:]+[cur.lastrowid]  # 방금 쓴 고발로 1372·피해구제 신청 글을 채우게 (운영자 2026-11-15: 접수를 도와줌)
    return render_template('success.html',receipt=receipt,case_id=cur.lastrowid,has_pw=not pw_optional,category=data['category'])
LOOKUP_PW_MIN=4
def pick_company(db,company_id,typed):
    # 제보자가 목록에서 고른 기업(이름이 맞을 때만), 아니면 이름·다른 이름이 똑같은 등록 기업 하나
    rows=db.execute("SELECT * FROM companies WHERE status IN ('active','listed')").fetchall()
    t=norm_company(typed)
    if not t:return None
    same=lambda c:any(norm_company(n)==t for n in company_names(c)+[c['brand'],c['biz_name']] if n)
    if company_id:
        hit=next((c for c in rows if c['id']==company_id),None)
        if hit and (same(hit) or company_matches(hit,typed)):return hit
    hits=[c for c in rows if same(c)]
    # 같은 이름이 여럿이면 새로 만들지 않고 가입 기업 → 먼저 만든 기업에 붙임 (운영자 2026-11-13: 중복 저장 금지)
    return sorted(hits,key=lambda c:(c['status']!='active',c['id']))[0] if hits else None
def link_company(db,case_id,typed,company_id=None):
    # 제보를 기업에 연결. 같은 이름(다른 이름 포함)의 기업이 없으면 '등록 기업(listed)'으로 새로 만듦. 기업 페이지는 공개 제보가 생겨야 열림
    match=pick_company(db,company_id,typed)
    if not match:
        name=re.sub(r'\s+',' ',typed or '').strip()[:120]
        if len(norm_company(name))<2:return None
        cid=db.execute("INSERT INTO companies(name,biz_no,status,contact_name,contact_phone,contact_email,created) VALUES(?,?,'listed','','','',?)",(name,'',now())).lastrowid
        match=db.execute('SELECT * FROM companies WHERE id=?',(cid,)).fetchone()
    db.execute('UPDATE cases SET company_id=? WHERE id=?',(match['id'],case_id))
    return match
def link_all_cases():
    # 예전에 들어와 기업에 안 묶인 제보도 한 번에 정리 (배포할 때마다 남은 것만, 소비자고발제보센터 제보 포함)
    try:
        with conn() as db:
            for r in db.execute("SELECT id,company FROM cases WHERE company_id IS NULL AND company!='' ORDER BY id").fetchall():link_company(db,r['id'],r['company'])
    except Exception as e:print('제보 기업 연결을 못 했어요:',e)
STATUS_ALERT=()  # 운영자 2026-11-16: 관리자가 단계를 바꿔도 제보자에게 알리지 않음 ('기업 답변 도착'도). 기업 답변 알림은 기업이 실제로 답할 때 'company' 알림으로만
def notify_later(case_id,event):
    # 저장(커밋)이 끝난 뒤 제보자에게 카카오톡·이메일 알림. 새 제보면 운영자에게도. 설정이 없으면 아무것도 안 함.
    link=url_for('lookup',_external=True)
    admin_link=url_for('admin_report',case_id=case_id,_external=True) if event in ('received','status') else None  # 접수·단계 변경은 운영자에게도 (2026-11-08)
    seen=g.setdefault('notify_seen',set())  # 한 요청에서 같은 알림은 한 번만 (승인→검토→기업 전달이 한꺼번에 일어나도 마지막 단계로 한 통)
    if (case_id,event) in seen:return
    seen.add((case_id,event))
    def send(resp):
        with conn() as db:case=db.execute('SELECT * FROM cases WHERE id=?',(case_id,)).fetchone()
        # 운영자 2026-11-13: 단계 알림은 '기업 답변 도착'·'종결'만 (검토 중·기업 답변 대기 같은 중간 단계는 알리지 않음)
        if case and event=='status' and case['status'] not in STATUS_ALERT:return resp
        if case:notify.dispatch(conn,case,event,link,admin_link);case_alert(case,event)  # 회원 제보면 알림함·푸시에도
        return resp
    after_this_request(send)
def phone_digits(value):return re.sub(r'\D','',value or '')
def case_pw_ok(case,pw):return bool(case['pw_hash']) and check_password_hash(case['pw_hash'],pw)
def open_case(case_id):
    session.pop('lookup_ids',None);session['case_id']=case_id;return redirect(url_for('case_detail'))
@app.route('/lookup',methods=['GET','POST'])
def lookup():
    # 휴대폰 번호 + 조회 비밀번호로 내 제보 찾기
    if request.method=='GET':return render_template('lookup.html')
    if too_many_attempts('case'):
        flash(ui_text('msg.lookup_rate','시도가 너무 많아요. 10분 뒤 다시 시도해 주세요.'));return render_template('lookup.html'),429
    digits=phone_digits(request.form.get('phone'));pw=request.form.get('password','')
    found=[]
    if len(digits)>=8 and pw:
        with conn() as db:
            rows=db.execute("SELECT id,receipt,subject,status,created,phone,pw_hash,reviewed_at,forwarded_at,seen_at,confirmed_at FROM cases WHERE pw_hash!='' ORDER BY id DESC").fetchall()
        found=[r for r in rows if phone_digits(r['phone'])==digits and case_pw_ok(r,pw)]
    if not found:
        note_attempt('case');flash(ui_text('msg.lookup_fail','휴대폰 번호 또는 조회 비밀번호가 맞지 않아요.'));return render_template('lookup.html'),401
    if len(found)==1:return open_case(found[0]['id'])
    session['lookup_ids']=[r['id'] for r in found]
    return render_template('lookup.html',found=found)
@app.route('/lookup/<int:case_id>',methods=['POST'])
def lookup_pick(case_id):
    if case_id not in session.get('lookup_ids',[]):return redirect(url_for('lookup'))
    return open_case(case_id)
@app.route('/reports/<int:case_id>/mine',methods=['GET','POST'])
def case_open(case_id):
    # 목록에서 내 제보를 누르고 조회 비밀번호만 넣으면 진행 상황이 열림
    with conn() as db:
        case=db.execute('SELECT id,receipt,subject,public_subject,company,public_consent,published,title_hidden,review,reviewed_at,pw_hash FROM cases WHERE id=?',(case_id,)).fetchone()
        if not case:abort(404)
        g.case_group=group_for_case(db,case_id,case['company'])
    title=(case['public_subject'] or mask_personal(case['subject'])) if list_title_shown(case) else None
    if request.method=='POST':
        if too_many_attempts('case'):
            flash(ui_text('msg.lookup_rate','시도가 너무 많아요. 10분 뒤 다시 시도해 주세요.'));return render_template('case_open.html',case=case,title=title),429
        if case_pw_ok(case,request.form.get('password','')):return open_case(case['id'])
        note_attempt('case');flash(ui_text('msg.case_pw_fail','조회 비밀번호가 맞지 않아요.'))
        return render_template('case_open.html',case=case,title=title),401
    return render_template('case_open.html',case=case,title=title)
with conn() as db:db.execute('CREATE TABLE IF NOT EXISTS case_edits(id INTEGER PRIMARY KEY,case_id INTEGER NOT NULL,subject TEXT NOT NULL,description TEXT NOT NULL,request_text TEXT NOT NULL,created TEXT NOT NULL)')
@app.route('/case/edit',methods=['POST'])
def case_edit():
    """제보자가 자기 제보 글을 고침 (운영자 2026-11-13: 삭제는 말고 수정은 되게). 고치기 전 글은 case_edits에 남김. 종결된 제보는 못 고침"""
    case_id=session.get('case_id')
    if not case_id:return redirect(url_for('lookup'))
    f={k:request.form.get(k,'').strip() for k in ('subject','description','request_text')}
    if not all(f.values()) or len(f['subject'])>160 or len(f['description'])>6000 or len(f['request_text'])>3000:
        flash('제목, 내용, 요청 사항을 모두 채워 주세요.');return redirect(url_for('case_detail')+'#edit')
    with conn() as db:
        case=db.execute('SELECT * FROM cases WHERE id=?',(case_id,)).fetchone()
        if not case:abort(404)
        if case['status']=='종결':flash('종결된 제보는 고칠 수 없어요. 정정 요청을 남겨 주세요.');return redirect(url_for('case_detail'))
        if (f['subject'],f['description'],f['request_text'])==(case['subject'],case['description'],case['request_text']):flash('바뀐 내용이 없어요.');return redirect(url_for('case_detail'))
        if db.execute("SELECT COUNT(*) FROM case_edits WHERE case_id=? AND created>=?",(case_id,(datetime.datetime.now()-datetime.timedelta(days=1)).isoformat(timespec='seconds'))).fetchone()[0]>=10:
            flash('오늘은 더 고칠 수 없어요. 내일 다시 해 주세요.');return redirect(url_for('case_detail'))
        db.execute('INSERT INTO case_edits(case_id,subject,description,request_text,created) VALUES(?,?,?,?,?)',(case_id,case['subject'],case['description'],case['request_text'],now()))
        db.execute('UPDATE cases SET subject=?,description=?,request_text=? WHERE id=?',(f['subject'],f['description'],f['request_text'],case_id))
        db.execute('INSERT INTO case_log(case_id,actor,action,created) VALUES(?,?,?,?)',(case_id,'제보자','제보 내용 수정 (고치기 전 글은 보관)',now()))
        if case['published']:art_later(case_id)
        if request.form.get('resubmit') and case['review']=='rejected' and case['returned_at']:
            # 반려된 제보를 고쳐서 다시 제출 (운영자 2026-11-16): '승인 전'·'접수'로 돌아가 다시 검토
            db.execute("UPDATE cases SET review='',returned_at='',status=? WHERE id=?",(STATUSES[0],case_id))
            db.execute('INSERT INTO case_log(case_id,actor,action,created) VALUES(?,?,?,?)',(case_id,'제보자','반려된 제보를 고쳐 다시 제출',now()))
            ops_admin_alert(case,'admin_request','반려 뒤 다시 제출',[f"■ 업체: {case['company']}",f"■ 제목: {f['subject'][:80]}"])
            flash('고친 제보를 다시 냈어요. 센터가 다시 검토해요.');return redirect(url_for('case_detail'))
    flash('제보 내용을 고쳤어요.'+(' 기업에도 고친 내용으로 보여요.' if case['forwarded_at'] else ''))
    return redirect(url_for('case_detail'))
@app.route('/case',methods=['GET','POST'])
def case_detail():
    case_id=session.get('case_id')
    if not case_id:return redirect(url_for('lookup'))
    with conn() as db:
        case=db.execute('SELECT * FROM cases WHERE id=?',(case_id,)).fetchone()
        if not case:abort(404)
        if request.method=='POST':
            msg=request.form.get('message','').strip()
            if not msg or len(msg)>3000:abort(400)
            want=int(bool(request.form.get('want_public')) and bool(case['public_consent']))
            db.execute('INSERT INTO messages(case_id,author,body,created,want_public) VALUES(?,?,?,?,?)',(case_id,'제보자',msg,now(),want))
            ops_member_alert(db,case,'company_opinion');reporter_replied(db,case,msg)
            return redirect(url_for('case_detail'))
        msgs=db.execute('SELECT * FROM messages WHERE case_id=? ORDER BY id',(case_id,)).fetchall()
        events,step,has_answer=jebo.timeline(db,case,mask_personal)
        extra=ops_reporter_extras(db,case)
    return render_template('case.html',case=case,msgs=msgs,step=step,has_answer=has_answer,ops=extra)
# 관리자 비밀번호: 관리자 화면에서 바꾸면 DB에 저장되고, 없으면 처음 설치 때 정한 /etc/soboru.env 값을 씀.
with conn() as db:db.execute('CREATE TABLE IF NOT EXISTS admin_settings(key TEXT PRIMARY KEY,value TEXT NOT NULL,updated TEXT NOT NULL)')
def admin_setting(key):
    with conn() as db:row=db.execute('SELECT value FROM admin_settings WHERE key=?',(key,)).fetchone()
    return row['value'] if row else ''
def admin_password_hash():return admin_setting('password_hash') or os.getenv('ADMIN_PASSWORD_HASH','')
def admin_session_ver():return admin_setting('session_ver') or '1'

@app.route('/admin/login',methods=['GET','POST'])
def admin_login():
    if request.method=='GET' and admin_active():return redirect(url_for('admin_choose'))  # 이미 로그인돼 있으면 어디를 관리할지 고르는 화면으로
    if request.method=='POST':
        stored=admin_password_hash()
        if too_many_attempts('admin'):
            flash('로그인을 너무 많이 시도했어요. 10분 뒤 다시 해 주세요.');return render_template('admin_login.html'),429
        if stored and check_password_hash(stored,request.form.get('password','')):
            session.clear();session['admin']=True;session['admin_v']=admin_session_ver();session['admin_at']=time.time();session.permanent=False;return redirect(url_for('admin_choose'))  # 운영자 2026-11-05: 들어오면 먼저 제보센터·매거진 고르기
        note_attempt('admin')
        flash('로그인하지 못했어요. 비밀번호를 다시 확인해 주세요.')
    return render_template('admin_login.html')
ADMIN_IDLE_SECONDS=2*60*60  # 관리자 화면을 2시간 쓰지 않으면 자동 로그아웃
def end_admin():
    for k in ('admin','admin_v','admin_at','edit_mode','mag_studio'):session.pop(k,None)
def admin_active():
    if g.get('mag_editor_pass'):return True  # 매거진 에디터가 자기 기사 화면을 쓰는 동안만 (mag_editors.py)
    # 관리자 로그인이 살아 있는지: 비밀번호를 바꿨거나 오래 쓰지 않았으면 끊음
    if not session.get('admin'):return False
    if session.get('admin_v')!=admin_session_ver() or time.time()-session.get('admin_at',0)>ADMIN_IDLE_SECONDS:
        end_admin();return False
    session['admin_at']=time.time()
    return True
app.jinja_env.globals['admin_active']=admin_active
def new_case_info():
    # 관리자 메뉴의 새 제보 표시: (아직 '접수' 단계인 제보 수, 가장 최근 제보 번호)
    with conn() as db:
        row=db.execute('SELECT (SELECT COUNT(*) FROM cases WHERE status=?),(SELECT COALESCE(MAX(id),0) FROM cases)',(STATUSES[0],)).fetchone()
    return {'count':row[0],'latest':row[1]}
app.jinja_env.globals['new_case_info']=new_case_info
def admin_only(f):
    @functools.wraps(f)
    def wrapped(*a,**kw):
        if not admin_active():
            flash('관리자 로그인이 끝났어요. 다시 로그인해 주세요.') if request.method=='GET' and request.path!='/admin' else None
            return redirect(url_for('admin_login'))
        return f(*a,**kw)
    return wrapped

@app.route('/admin/password',methods=['GET','POST'])
@admin_only
def admin_password():
    if request.method=='POST':
        cur=request.form.get('current','');pw=request.form.get('password','');pw2=request.form.get('password2','')
        if not check_password_hash(admin_password_hash(),cur):flash('지금 비밀번호가 맞지 않아요.')
        elif not 4<=len(pw)<=64:flash('새 비밀번호는 4자 이상으로 정해 주세요.')  # 운영자 결정 2026-10-24: 숫자 4~6자리도 허용 (틀리면 10분 잠금은 그대로)
        elif pw!=pw2:flash('새 비밀번호 확인이 일치하지 않아요.')
        elif check_password_hash(admin_password_hash(),pw):flash('지금 비밀번호와 다른 비밀번호로 정해 주세요.')
        else:
            ver=str(int(admin_session_ver())+1);stamp=datetime.datetime.now().isoformat(timespec='seconds')
            with conn() as db:
                for key,value in (('password_hash',generate_password_hash(pw)),('session_ver',ver)):
                    db.execute('INSERT INTO admin_settings(key,value,updated) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated=excluded.updated',(key,value,stamp))
            session['admin_v']=ver
            flash('관리자 비밀번호를 바꿨어요. 다음 로그인부터 새 비밀번호를 쓰세요.')
            return redirect(url_for('admin'))
    return render_template('admin_password.html')
# 지우면 사이트가 깨지는 문구 (이름·숫자 설정 등)
UNDELETABLE={'site.name','seo.home_title','policy.effective_date','home.hero_button'}
@app.route('/admin/edit-mode',methods=['POST'])
@admin_only
def admin_edit_mode():
    session['edit_mode']=request.form.get('on')=='1'
    nxt=request.form.get('next','')
    if session['edit_mode']:return redirect(nxt if nxt.startswith('/') and not nxt.startswith(('//','/admin')) else url_for('home'))
    return redirect(nxt if nxt.startswith('/') and not nxt.startswith('//') else url_for('admin'))

@app.route('/admin/list-remove',methods=['POST'])
@admin_only
def admin_list_remove():
    # 편집 모드의 "✕ 빼기": 목록(섹션·동의 항목 등)에서 한 줄을 지움
    key=request.form.get('list','');i=request.form.get('index',type=int)
    meta=_list_meta(key)
    if not meta or i is None:abort(400)
    rows=[dict(r) for r in load_lists()[key]]
    if not 0<=i<len(rows):abort(404)
    if len(rows)-1<meta[2]:return {'ok':False,'error':'%s은(는) 최소 %d개가 있어야 해요.'%(meta[0],meta[2])},400
    rows.pop(i)
    with conn() as db:db.execute('INSERT INTO site_lists(key,value,updated) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated=excluded.updated',(db_key(key,True),json.dumps(rows,ensure_ascii=False),datetime.datetime.now().isoformat(timespec='seconds')))
    return {'ok':True}

@app.route('/admin/inline',methods=['POST'])
@admin_only
def admin_inline():
    # 사이트 화면에서 문장 하나를 바로 고칠 때 쓰는 저장 주소. 비우거나 reset이면 기본값으로.
    key=request.form.get('key','');value=request.form.get('value','').replace('\r\n','\n').strip()
    reset=request.form.get('reset')=='1';delete=request.form.get('delete')=='1';stamp=datetime.datetime.now().isoformat(timespec='seconds')
    if delete:value=''
    if key.startswith('list:'):
        try:_,lk,i,field=key.split(':');i=int(i)
        except ValueError:abort(400)
        meta=_list_meta(lk)
        if not meta or field not in dict((n,o) for n,_,o in meta[1]):abort(400)
        title,fields,_=meta;opts=dict((n,o) for n,_,o in fields)[field]
        if opts.get('choices') or field in ('url','button_link','count'):abort(400)
        rows=[dict(r) for r in load_lists()[lk]]
        if not 0<=i<len(rows):abort(404)
        if not opts.get('multiline'):value=' '.join(value.split())
        if len(value)>site_content.MAX_LENGTH:abort(400)
        if not value and field==fields[0][0]:return {'ok':False,'error':'이 칸은 비울 수 없어요. 항목째 빼려면 지우기를 눌러 주세요.'},400
        rows[i][field]=value
        with conn() as db:db.execute('INSERT INTO site_lists(key,value,updated) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated=excluded.updated',(db_key(lk,True),json.dumps(rows,ensure_ascii=False),stamp))
        return {'ok':True}
    field=site_content.FIELDS.get(key)
    if not field:abort(400)
    if not (field.get('multiline') or field.get('doc')):value=' '.join(value.split())
    if len(value)>(site_content.DOC_MAX_LENGTH if field.get('doc') else site_content.MAX_LENGTH):abort(400)
    if delete and key in UNDELETABLE:return {'ok':False,'error':'이 문구는 지울 수 없어요. 내용만 바꿔 주세요.'},400
    dk=db_key(key)
    with conn() as db:
        if delete:db.execute('INSERT INTO site_content(key,value,updated) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated=excluded.updated',(dk,'',stamp))
        elif reset or value==field['default'] or (not value and not field.get('optional')):db.execute('DELETE FROM site_content WHERE key=?',(dk,))
        else:db.execute('INSERT INTO site_content(key,value,updated) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated=excluded.updated',(dk,value,stamp))
    return {'ok':True}

@app.route('/admin/content',methods=['GET','POST'])
@admin_only
def admin_content():
    if request.method=='POST':
        now=datetime.datetime.now().isoformat(timespec='seconds')
        reset=request.form.get('reset_section','')
        with conn() as db:
            for key,field in site_content.FIELDS.items():
                if reset:
                    if field['section']==reset:db.execute('DELETE FROM site_content WHERE key=?',(db_key(key),))
                    continue
                if key not in request.form:continue
                value=request.form[key].replace('\r\n','\n').strip()
                if len(value)>(site_content.DOC_MAX_LENGTH if field.get('doc') else site_content.MAX_LENGTH):abort(400)
                if not field.get('multiline'):value=' '.join(value.split())
                if value==field['default'] or (not value and not field.get('optional')):db.execute('DELETE FROM site_content WHERE key=?',(db_key(key),))
                else:db.execute('INSERT INTO site_content(key,value,updated) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated=excluded.updated',(db_key(key),value,now))
        flash('기본값으로 되돌렸어요.' if reset else '문구를 저장했어요.')
        return redirect(face_url('admin_content',_anchor='section-'+(reset or request.form.get('section',''))))
    # 소비자고발제보센터 칸에서는 소보루 검색 설정을, 소보루 칸에서는 소비자고발제보센터 이름·검색 설정을 빼고 보여 줌
    hide='seo' if current_face()=='jebo' else 'jebo'
    # 소비자고발제보센터에서는 사이트 이름·검색 제목처럼 '소비자고발제보센터 화면' 칸에서 따로 정하는 문구도 뺌 (soboru.JEBO_KEYS)
    skip=set(soboru.JEBO_KEYS) if current_face()=='jebo' else set()
    sections=[(sid,title,[it for it in rows if it[0] not in skip]) for sid,title,rows in site_content.SECTIONS if sid!=hide]
    # 왼쪽 목록: 섹션을 묶음(기본 설정·제보·커뮤니티…)으로 나눔
    by_id={sid.removeprefix('ui_'):(sid,title,items) for sid,title,items in sections if items}
    groups=[(name,[by_id.pop(i) for i in ids if i in by_id]) for name,ids in site_content.SECTION_GROUPS]
    groups=[(name,secs) for name,secs in groups+[('기타',list(by_id.values()))] if secs]
    return render_template('admin_content.html',sections=[s for _,secs in groups for s in secs],sec_groups=groups,changed=saved_keys('site_content'),content=load_content(),policy_hint=site_content.POLICY_HINT)
@app.route('/admin/lists',methods=['GET','POST'])
@admin_only
def admin_lists():
    lists={key:(title,desc,fields,minimum) for key,title,desc,fields,minimum in site_content.LISTS}
    if request.method=='POST':
        key=request.form.get('list','')
        if key not in lists:abort(400)
        title,_,fields,minimum=lists[key]
        now=datetime.datetime.now().isoformat(timespec='seconds')
        if request.form.get('reset'):
            with conn() as db:db.execute('DELETE FROM site_lists WHERE key=?',(db_key(key,True),))
            flash(title+' 항목을 기본값으로 되돌렸어요.');return redirect(face_url('admin_lists',_anchor='list-'+key))
        # 같은 이름의 칸이 항목 순서대로 반복되므로 필드별 getlist를 묶으면 화면 순서 그대로 항목이 됨.
        columns=[request.form.getlist(name) for name,_,_ in fields]
        # 나중에 추가된 칸(예: 자주 묻는 질문의 '분류')이 폼에 없으면 빈 값으로 채움
        size=max((len(c) for c in columns),default=0);columns=[c+['']*(size-len(c)) for c in columns]
        if len({len(c) for c in columns})!=1:abort(400)
        rows=[]
        for values in zip(*columns):
            item={}
            for (name,_,opts),value in zip(fields,values):
                value=value.replace('\r\n','\n').strip()
                if not opts.get('multiline'):value=' '.join(value.split())
                if len(value)>site_content.MAX_LENGTH:abort(400)
                if opts.get('choices') and value and value not in dict(opts['choices']):abort(400)
                item[name]=value
            if any(item.values()):rows.append(item)
        first=fields[0][0];error=None
        if len(rows)>site_content.LIST_MAX_ITEMS:error='항목은 %d개까지 만들 수 있어요.'%site_content.LIST_MAX_ITEMS
        elif any(not r[first] for r in rows):error='"%s" 칸이 비어 있는 항목이 있어요.'%fields[0][1]
        elif len(rows)<minimum:error='%s은(는) 최소 %d개가 있어야 해요.'%(title,minimum)
        elif key.endswith(('categories','industries')) and len({r[first] for r in rows})!=len(rows):error='같은 이름이 두 번 들어갔어요.'
        elif key=='menu' and any(not r['label'] or not r['page'] for r in rows):error='메뉴 이름과 연결할 페이지를 모두 정해 주세요.'
        elif key=='menu' and any(r['page']=='custom' and not SAFE_LINK.match(r['url']) for r in rows):error='직접 입력한 주소는 https:// 또는 / 로 시작해야 해요.'
        elif (key=='home_blocks' or key.startswith('layout_')) and any(r['button_link'] and not SAFE_LINK.match(r['button_link']) for r in rows):error='버튼 주소는 https:// 또는 / 로 시작해야 해요.'
        elif key=='home_blocks' and any(r['count'] and not r['count'].isdigit() for r in rows):error='보여줄 개수에는 숫자만 넣어 주세요.'
        elif key=='custom_pages' and any(not CUSTOM_SLUG.match(r['slug']) for r in rows):error='영문 주소는 영어 소문자·숫자·하이픈(-)으로 40자 이내로 적어 주세요.'
        elif key=='custom_pages' and len({r['slug'] for r in rows})!=len(rows):error='같은 영문 주소가 두 번 들어갔어요.'
        elif key=='custom_pages' and any(not r['title'] for r in rows):error='페이지 제목을 적어 주세요.'
        if error:
            # 입력한 내용을 잃지 않도록 저장하지 않은 상태 그대로 다시 보여 줌.
            flash(title+': '+error);data=load_lists();data[key]=rows
            return render_admin_lists(data,focus=key),400
        with conn() as db:db.execute('INSERT INTO site_lists(key,value,updated) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated=excluded.updated',(db_key(key,True),json.dumps(rows,ensure_ascii=False),now))
        flash(title+' 항목을 저장했어요.')
        return redirect(face_url('admin_lists',_anchor='list-'+key))
    return render_admin_lists(load_lists())
def render_admin_lists(data,focus=None):
    return render_template('admin_lists.html',lists=site_content.LISTS,data=data,changed=saved_keys('site_lists'),max_items=site_content.LIST_MAX_ITEMS,focus=focus)

@app.route('/admin/takedowns',methods=['GET','POST'])
@admin_only
def admin_takedowns():
    with conn() as db:
        if request.method=='POST':
            status=request.form.get('status','')
            if status not in TAKEDOWN_STATUSES:abort(400)
            db.execute('UPDATE takedown_requests SET status=?,admin_note=? WHERE id=?',(status,request.form.get('admin_note','').strip()[:3000],request.form.get('id',type=int)))
            flash('처리 상태를 저장했어요.');return redirect(url_for('admin_takedowns'))
        rows=db.execute('SELECT * FROM takedown_requests ORDER BY id DESC LIMIT 200').fetchall()
    return render_template('admin_takedowns.html',rows=rows,statuses=TAKEDOWN_STATUSES)
@app.route('/admin/logout',methods=['POST'])
@admin_only
def logout():end_admin();return redirect(url_for('admin_login'))

def company_ai_summary(db,case):
    # 운영자 2026-11-06: 기업이 제보자가 대충 쓴 글만 보고 답하지 않게, AI 입장 요청서(companydesk)의 정리 내용을 답변 페이지에 보여 줌.
    # 아직 없으면 뒤에서 만들어 두고(다음에 열 때 보임) 이번에는 원문만 보여 줌.
    row=db.execute("SELECT facts FROM company_requests WHERE case_id=? AND facts!='' ORDER BY version DESC LIMIT 1",(case['id'],)).fetchone()
    if row:
        try:f=json.loads(row['facts'])
        except ValueError:f=None
        if isinstance(f,dict) and f.get('paragraphs'):
            need=lambda v:v if v and v!='확인 필요' else ''
            return {'paragraphs':f['paragraphs'],'product':need(f.get('product')),'damage_date':need(f.get('damage_date')),'demands':need(f.get('demands')),'questions':companydesk.two_questions(f.get('demands'))}  # 운영자 2026-11-23: 질문은 두 가지만
    if case['share_company'] and companydesk.ai_ready() and (case['id'] not in _CO_AI_RUNNING):
        import threading
        _CO_AI_RUNNING.add(case['id'])
        def run(cid=case['id']):
            try:desk_generate(cid,'기업 답변 링크')
            finally:_CO_AI_RUNNING.discard(cid)
        threading.Thread(target=run,daemon=True).start()
    return None
_CO_AI_RUNNING=set()

COMPANY_LINK_MAX=20
@app.route('/company/<int:case_id>/<token>',methods=['GET','POST'])
def company_access(case_id,token):
    if len(token)>150:abort(404)
    with conn() as db:
        invite=db.execute('SELECT * FROM company_invites WHERE case_id=?',(case_id,)).fetchone()
        case=db.execute('SELECT * FROM cases WHERE id=? AND share_company=1',(case_id,)).fetchone()
        if not invite or not case or not hmac.compare_digest(invite['token_hash'],hashlib.sha256(token.encode()).hexdigest()):abort(404)
        if request.method=='POST' and request.form.get('form')=='objection':
            ops_company_objection(db,case,(invite['company_name'] or '기업')+' (답변 링크)')
            return redirect(url_for('company_access',case_id=case_id,token=token)+'#objection')
        if request.method=='POST':
            # 운영자 2026-11-13: 같은 링크로 답변을 여러 번 (추가 답변·정정). 너무 많이는 못 받게 링크당 20번까지
            if db.execute("SELECT COUNT(*) FROM messages WHERE case_id=? AND author='기업 답변' AND source='link'",(case_id,)).fetchone()[0]>=COMPANY_LINK_MAX:
                return redirect(url_for('company_access',case_id=case_id,token=token))
            body=request.form.get('response','').strip()
            if not body or len(body)>5000:abort(400)
            more=bool(invite['used_at'])
            db.execute("INSERT INTO messages(case_id,author,body,created,source) VALUES(?,?,?,?,'link')",(case_id,'기업 답변',body,now()))
            db.execute("UPDATE company_invites SET used_at=? WHERE id=? AND COALESCE(used_at,'')=''",(now(),invite['id']))
            db.execute('INSERT INTO case_log(case_id,actor,action,created) VALUES(?,?,?,?)',(case_id,(invite['company_name'] or '기업')+' (답변 링크)','기업 추가 답변 등록' if more else '기업 답변 등록',now()))
            answer_arrived(db,case)
            notify_later(case_id,'company');ops_answer_alert(case)
            return redirect(url_for('company_access',case_id=case_id,token=token,sent=1)+'#cr-sent')
        responses=db.execute("SELECT author,body,created FROM messages WHERE case_id=? AND author='기업 답변' ORDER BY id",(case_id,)).fetchall()
        if not case['seen_at'] and not admin_active() and not g.get('staff'):jebo.mark(db,case_id,'seen_at');log_case(db,case_id,'기업이 답변 링크를 열어 봄');notify_later(case_id,'seen')
        objections=ops_company_requests(db,case_id)
        ai=company_ai_summary(db,case)
    # 업체에는 제보자의 연락처, 첨부파일, 내부 메모를 공개하지 않음.
    return render_template('company.html',ai=ai,case=case,responses=responses,objections=objections,token=token,used=invite['used_at'],just_sent=request.args.get('sent')=='1',can_more=len(responses)<COMPANY_LINK_MAX,company_name=invite['company_name'] or case['company'],join_url=url_for('biz_signup',case=case_id,t=token))

@app.route('/case/logout',methods=['POST'])
def case_logout():
    session.pop('case_id',None)
    return redirect(url_for('home'))

# ---- 소비자게시판 -----------------------------------------------------------
# 회원가입 없이 닉네임과 삭제용 비밀번호로 글·댓글을 남김. 공감·알리기는 브라우저 세션당 1회.
BOARD_PAGE_SIZE=20
FLAG_HIDE_THRESHOLD=5  # 서로 다른 이용자 알림이 이만큼 쌓이면 자동 숨김 후 운영자 확인
with conn() as db:
    db.execute('''CREATE TABLE IF NOT EXISTS posts(id INTEGER PRIMARY KEY,category TEXT NOT NULL,nickname TEXT NOT NULL,pw_hash TEXT NOT NULL,title TEXT NOT NULL,body TEXT NOT NULL,ip_hash TEXT NOT NULL,created TEXT NOT NULL,hidden INTEGER NOT NULL DEFAULT 0,likes INTEGER NOT NULL DEFAULT 0,comments INTEGER NOT NULL DEFAULT 0,flags INTEGER NOT NULL DEFAULT 0)''')
    db.execute('''CREATE TABLE IF NOT EXISTS comments(id INTEGER PRIMARY KEY,post_id INTEGER NOT NULL,nickname TEXT NOT NULL,pw_hash TEXT NOT NULL,body TEXT NOT NULL,ip_hash TEXT NOT NULL,created TEXT NOT NULL,hidden INTEGER NOT NULL DEFAULT 0,flags INTEGER NOT NULL DEFAULT 0,FOREIGN KEY(post_id) REFERENCES posts(id))''')
    db.execute('CREATE TABLE IF NOT EXISTS board_votes(kind TEXT NOT NULL,target TEXT NOT NULL,voter TEXT NOT NULL,created TEXT NOT NULL,PRIMARY KEY(kind,target,voter))')
    db.execute('CREATE INDEX IF NOT EXISTS comments_post ON comments(post_id)')
    for table in ('posts','comments'):
        if 'user_id' not in {r['name'] for r in db.execute(f'PRAGMA table_info({table})')}:db.execute(f'ALTER TABLE {table} ADD COLUMN user_id INTEGER')
    # 글 종류(리뷰·꿀팁·질문·이야기)와 리뷰 별점·좋았던 점·아쉬운 점, 꿀팁 요약, 질문 해결 여부
    have={r['name'] for r in db.execute('PRAGMA table_info(posts)')}
    for col,ddl in (('kind',"TEXT NOT NULL DEFAULT 'post'"),('target',"TEXT NOT NULL DEFAULT ''"),('company_id','INTEGER'),('rating','INTEGER NOT NULL DEFAULT 0'),('pros',"TEXT NOT NULL DEFAULT ''"),
                    ('cons',"TEXT NOT NULL DEFAULT ''"),('recommend','INTEGER'),('summary',"TEXT NOT NULL DEFAULT ''"),('solved','INTEGER NOT NULL DEFAULT 0'),
                    # 리뷰 주문 메뉴·사진(저장 파일 이름)·리뷰 주제(캠페인)·소보루 에디터 글·혜택 받는 이벤트 참여 리뷰·리뷰 분류
                    ('menu',"TEXT NOT NULL DEFAULT ''"),('photo',"TEXT NOT NULL DEFAULT ''"),('campaign_id','INTEGER'),('editor','INTEGER NOT NULL DEFAULT 0'),('reward','INTEGER NOT NULL DEFAULT 0'),('review_cat',"TEXT NOT NULL DEFAULT ''")):
        if col not in have:db.execute(f'ALTER TABLE posts ADD COLUMN {col} {ddl}')
    if 'kind' not in have:db.execute("UPDATE posts SET kind=CASE category WHEN '질문해요' THEN 'question' WHEN '꿀팁' THEN 'tip' ELSE 'post' END")  # 예전 글은 분류로 종류를 정함
    db.execute('CREATE INDEX IF NOT EXISTS posts_kind ON posts(kind,hidden)')
    db.execute('CREATE INDEX IF NOT EXISTS posts_campaign ON posts(campaign_id)')
    # 이번 주 리뷰 주제(광고 링크로 들어오는 리뷰 모으기). 한 번에 하나만 사이트에 보임
    db.execute('''CREATE TABLE IF NOT EXISTS review_campaigns(id INTEGER PRIMARY KEY,slug TEXT NOT NULL UNIQUE,title TEXT NOT NULL,topic TEXT NOT NULL DEFAULT '',intro TEXT NOT NULL DEFAULT '',fields_hint TEXT NOT NULL DEFAULT '',
        starts TEXT NOT NULL DEFAULT '',ends TEXT NOT NULL DEFAULT '',active INTEGER NOT NULL DEFAULT 0,reward_on INTEGER NOT NULL DEFAULT 0,reward_rules TEXT NOT NULL DEFAULT '',created TEXT NOT NULL)''')
    # 광고 효과: 날짜·유입 경로별 익명 방문자 해시만(IP·개인정보 없음). 90일 지나면 지움
    db.execute('''CREATE TABLE IF NOT EXISTS ad_events(day TEXT NOT NULL,utm_source TEXT NOT NULL DEFAULT '',utm_medium TEXT NOT NULL DEFAULT '',utm_campaign TEXT NOT NULL DEFAULT '',event TEXT NOT NULL,visitor_hash TEXT NOT NULL,
        PRIMARY KEY(day,event,visitor_hash))''')
    db.execute('CREATE INDEX IF NOT EXISTS ad_events_visitor ON ad_events(visitor_hash,event)')
    # 회원 차단: 차단당한 회원(blocked)의 글·댓글은 차단한 회원(blocker)에게만 안 보임 (앱 마켓 UGC 기준)
    db.execute('CREATE TABLE IF NOT EXISTS user_blocks(blocker INTEGER NOT NULL,blocked INTEGER NOT NULL,created TEXT NOT NULL,PRIMARY KEY(blocker,blocked))')

def blocked_ids():
    # 로그인한 회원이 차단한 회원 번호들 (요청마다 한 번만 읽음). 손님은 빈 집합
    if not has_request_context() or not g.get('user'):return set()
    if 'blocked_ids' not in g:
        with conn() as db:g.blocked_ids={r[0] for r in db.execute('SELECT blocked FROM user_blocks WHERE blocker=?',(g.user['id'],))}
    return g.blocked_ids
def not_blocked(col='user_id'):
    # SQL 조건 조각: 차단한 회원의 글·댓글 빼기. 번호는 정수로만 넣음
    ids=blocked_ids()
    return f" AND ({col} IS NULL OR {col} NOT IN ({','.join(str(int(i)) for i in sorted(ids))}))" if ids else ''
def soboru_on():return bool(app.jinja_env.globals.get('is_soboru',lambda:False)())  # soboru.py가 맨 끝에 붙임
def board_enabled():return os.getenv('ENABLE_BOARD')=='1'
BOARD_HOOKS=[]  # 글 올리기 전('prepare')·올린 뒤('post')·댓글('comment')·글 열기('view')에 부르는 함수 (soboru_cm.py가 후기 정보·말머리·조회수를 붙임)
def board_hook(event,db,**kw):
    for h in BOARD_HOOKS:h(event,db,**kw)
# 글 종류: (키, 이름, 쓰기 버튼 설명). 리뷰·꿀팁·질문은 분류가 자동으로 정해지고, 이야기는 분류를 고름.
POST_KINDS=[('review','리뷰','써 본 후기를 솔직하게'),('tip','꿀팁','아는 만큼 아끼는 정보'),('question','질문','궁금한 건 물어보세요'),('post','이야기','겪은 일, 편하게 나눠요')]
POST_KIND_NAMES=dict((k,n) for k,n,_ in POST_KINDS)
KIND_CATEGORY={'review':'경험 공유','tip':'꿀팁','question':'질문해요'}
def kind_category(kind):
    cats=board_categories();c=KIND_CATEGORY.get(kind)
    return c if c in cats else (cats[0] if cats else '자유')
def category_kind(cat):return next((k for k,c in KIND_CATEGORY.items() if c==cat and k!='review'),'post')
def match_company(db,name):
    # 리뷰한 회사·브랜드 이름이 등록된 기업과 같으면 기업 페이지로 이어 줌
    t=norm_company(name)
    if len(t)<2:return None
    for co in db.execute("SELECT * FROM companies WHERE status IN ('active','listed')"):
        if t in [norm_company(n) for n in [co['name'],co['brand'],co['biz_name']]+[a for a in (co['aliases'] or '').split(',')] if n]:return co['id']
    return None
def read_minutes(text):return max(1,round((text if isinstance(text,int) else len(text or ''))/500))  # 글자 수 또는 본문
def review_stats(db,company_id=None,limit=5):
    # 리뷰가 쌓인 곳: 같은 기업(또는 같은 이름)끼리 묶어 평균 별점. 소보루 에디터 리뷰는 소비자 별점에 넣지 않음
    where="kind='review' AND hidden=0 AND editor=0 AND rating BETWEEN 1 AND 5"+(' AND company_id=?' if company_id else '')
    return db.execute(f"SELECT MAX(target) AS target,MAX(company_id) AS company_id,COUNT(*) AS n,ROUND(AVG(rating),1) AS avg FROM posts WHERE {where} GROUP BY COALESCE(company_id,lower(replace(target,' ',''))) ORDER BY n DESC,avg DESC LIMIT ?",((company_id,) if company_id else ())+(limit,)).fetchall()
FEED_COLS='id,kind,category,nickname,user_id,title,substr(body,1,160) AS excerpt,length(body) AS body_len,likes,comments,created,target,company_id,rating,pros,cons,recommend,summary,solved,menu,photo,campaign_id,editor,reward,review_cat,views,head,receipt_state,rv_type,rv_cat,price,again,bought,shop,sido,gu'  # 뒤의 칸들은 soboru_cm.py가 붙임
def community_feed(limit=4):
    # 메인 화면 커뮤니티: 최근 30일 반응 많은 글을 종류별로 하나씩 먼저, 나머지는 반응순 → 모자라면 최신순
    since=(datetime.datetime.now()-datetime.timedelta(days=30)).isoformat(timespec='seconds');nb=not_blocked()
    with conn() as db:
        rows=db.execute(f'SELECT {FEED_COLS} FROM posts WHERE hidden=0{nb} AND created>=? ORDER BY likes*2+comments DESC,id DESC LIMIT 40',(since,)).fetchall()
        if len(rows)<limit:rows+=[r for r in db.execute(f'SELECT {FEED_COLS} FROM posts WHERE hidden=0{nb} ORDER BY id DESC LIMIT ?',(limit*2,)) if r['id'] not in {x['id'] for x in rows}]
    out=[]
    for k,_,_ in POST_KINDS:
        r=next((r for r in rows if r['kind']==k),None)
        if r and len(out)<limit:out.append(r)
    out+=[r for r in rows if r['id'] not in {x['id'] for x in out}][:max(0,limit-len(out))]
    order=[x['id'] for x in rows]
    return sorted(out,key=lambda r:order.index(r['id']))
def company_reviews(company_id,limit=3):
    with conn() as db:
        rows=db.execute(f"SELECT {FEED_COLS} FROM posts WHERE kind='review' AND hidden=0{not_blocked()} AND company_id=? ORDER BY id DESC LIMIT ?",(company_id,limit)).fetchall()
        st=review_stats(db,company_id,1)
    return {'rows':rows,'n':st[0]['n'] if st else 0,'avg':st[0]['avg'] if st else None}
def story_categories():return [c for c in board_categories() if category_kind(c)=='post'] or board_categories()  # '이야기'에서 고를 분류 (꿀팁·질문해요는 종류로 따로)
app.jinja_env.globals.update(story_categories=story_categories,POST_KINDS=POST_KINDS,POST_KIND_NAMES=POST_KIND_NAMES,community_feed=community_feed,company_reviews=company_reviews,read_minutes=read_minutes,mask_personal=mask_personal)
def voter_id():
    if g.get('user'):return hashlib.sha256(('member:%d'%g.user['id']).encode()).hexdigest()  # 회원은 기기가 달라도 공감 1회
    if 'voter' not in session:session['voter']=secrets.token_urlsafe(16)
    return hashlib.sha256(session['voter'].encode()).hexdigest()
def ip_hash():
    # 접속 IP는 원문 대신 서버 비밀키로 만든 해시만 저장 (도배 방지용).
    return hmac.new(app.secret_key.encode(),(request.remote_addr or '').encode(),'sha256').hexdigest()
def recent_count(db,table,minutes):
    since=(datetime.datetime.now()-datetime.timedelta(minutes=minutes)).isoformat(timespec='seconds')
    return db.execute(f'SELECT COUNT(*) FROM {table} WHERE ip_hash=? AND created>=?',(ip_hash(),since)).fetchone()[0]
def board_back(post_id=None):
    nxt=request.form.get('next','')
    if nxt.startswith('/board') and '//' not in nxt:return redirect(nxt)
    return redirect(url_for('board_post',post_id=post_id) if post_id else url_for('board'))
def refresh_comment_count(db,post_id):
    db.execute('UPDATE posts SET comments=(SELECT COUNT(*) FROM comments WHERE post_id=? AND hidden=0) WHERE id=?',(post_id,post_id))

# ---- 리뷰 분류·사진·이번 주 리뷰 주제 -----------------------------------------
REVIEW_CATS=['배달음식','편의점','생활용품','화장품','온라인 쇼핑']
REVIEW_CAT_EMOJI={'배달음식':'🍜','편의점':'🛒','생활용품':'🏠','화장품':'🧴','온라인 쇼핑':'📦'}  # 토스페이스 글꼴에 들어 있는 이모지만
BOARD_PHOTO_DIR=UPLOAD/'board';BOARD_PHOTO_DIR.mkdir(parents=True,exist_ok=True)
BOARD_PHOTO_MAX=8*1024*1024
PHOTO_TYPES={'jpg':'image/jpeg','png':'image/png','webp':'image/webp'}
def photo_kind(data):
    # 확장자 대신 파일 앞부분(매직 바이트)으로 종류 확인
    if data[:3]==b'\xff\xd8\xff':return 'jpg'
    if data[:8]==b'\x89PNG\r\n\x1a\n':return 'png'
    if data[:4]==b'RIFF' and data[8:12]==b'WEBP':return 'webp'
    return None
def strip_jpeg(data):
    # Pillow가 없을 때: APP1(EXIF·XMP, 위치 정보 포함)·APP3~13·APP15·주석 조각을 떼어 냄. APP0(JFIF)·APP2(색 정보)·APP14(Adobe)는 남김
    out=bytearray(data[:2]);i=2
    while i+4<=len(data):
        if data[i]!=0xFF:return None
        marker=data[i+1]
        if marker==0xFF:i+=1;continue
        if marker==0xDA:out+=data[i:];return bytes(out)  # 그림 데이터 시작: 나머지는 그대로
        if 0xD0<=marker<=0xD8 or marker==0x01:out+=data[i:i+2];i+=2;continue
        n=int.from_bytes(data[i+2:i+4],'big')
        if n<2 or i+2+n>len(data):return None
        if not (marker==0xE1 or 0xE3<=marker<=0xED or marker in (0xEF,0xFE)):out+=data[i:i+2+n]
        i+=2+n
    return None
def strip_png(data):
    # Pillow가 없을 때: EXIF·글 조각(eXIf·tEXt·zTXt·iTXt·tIME)을 떼어 냄
    out=bytearray(data[:8]);i=8
    while i+12<=len(data):
        n=int.from_bytes(data[i:i+4],'big');kind=data[i+4:i+8]
        if i+12+n>len(data):return None
        if kind not in (b'eXIf',b'tEXt',b'zTXt',b'iTXt',b'tIME'):out+=data[i:i+12+n]
        i+=12+n
        if kind==b'IEND':return bytes(out)
    return None
def clean_photo(data):
    # 사진 한 장 검사: JPG·PNG·WEBP, 8MB 이하. Pillow가 있으면 새로 저장해 EXIF(위치 등)를 지우고, 없으면 JPG·PNG만 받아 EXIF 조각을 떼어 냄
    kind=photo_kind(data or b'')
    if not kind or len(data)>BOARD_PHOTO_MAX:return None,None
    try:from PIL import Image,ImageOps
    except ImportError:Image=None
    if Image is None:
        out=strip_jpeg(data) if kind=='jpg' else strip_png(data) if kind=='png' else None
        return (out,kind) if out else (None,None)
    try:
        im=Image.open(io.BytesIO(data))
        if {'JPEG':'jpg','PNG':'png','WEBP':'webp'}.get(im.format)!=kind or im.width*im.height>40_000_000:return None,None
        im=ImageOps.exif_transpose(im);im.thumbnail((2400,2400))
        icc=im.info.get('icc_profile');im.info={k:v for k,v in im.info.items() if k=='transparency'}  # EXIF·XMP·글 조각은 버림
        buf=io.BytesIO()
        if kind=='jpg':im.convert('RGB').save(buf,'JPEG',quality=88,optimize=True,**({'icc_profile':icc} if icc else {}))
        elif kind=='png':(im if im.mode in ('RGB','RGBA','L','LA','P') else im.convert('RGBA')).save(buf,'PNG',optimize=True)
        else:im.save(buf,'WEBP',quality=88)
        return buf.getvalue(),kind
    except Exception:return None,None
def save_board_photo(data,kind):
    name=secrets.token_hex(16)+'.'+kind;(BOARD_PHOTO_DIR/name).write_bytes(data);return name
def drop_board_photo(name):
    if name and re.fullmatch(r'[0-9a-f]{32}\.(jpg|png|webp)',name):(BOARD_PHOTO_DIR/name).unlink(missing_ok=True)
def today_str():return datetime.date.today().isoformat()
def campaign_running(c):return bool(c and c['active'] and (not c['starts'] or c['starts']<=today_str()) and (not c['ends'] or c['ends']>=today_str()))
def current_campaign():
    # 지금 진행 중인 리뷰 주제 하나(요청마다 한 번만 읽음)
    if has_request_context() and 'campaign' in g:return g.campaign
    with conn() as db:c=next((c for c in db.execute('SELECT * FROM review_campaigns WHERE active=1 ORDER BY id DESC') if campaign_running(c)),None)
    if has_request_context():g.campaign=c
    return c
def campaign_by_slug(slug):
    with conn() as db:return db.execute('SELECT * FROM review_campaigns WHERE slug=?',(slug or '',)).fetchone()
def campaign_review_count(cid):
    with conn() as db:return db.execute("SELECT COUNT(*) FROM posts WHERE campaign_id=? AND hidden=0 AND kind='review'",(cid,)).fetchone()[0]
def reward_lines(text):
    # 혜택 규칙: '대상: …', '지급 방법: …' 처럼 쓴 줄은 (이름, 내용), 아닌 줄은 ('', 내용)
    out=[]
    for line in (text or '').split('\n'):
        line=line.strip().lstrip('-').strip()
        if not line:continue
        k,sep,v=line.partition(':')
        out.append((k.strip(),v.strip()) if sep and 0<len(k.strip())<=10 else ('',line))
    return out
app.jinja_env.globals.update(REVIEW_CATS=REVIEW_CATS,REVIEW_CAT_EMOJI=REVIEW_CAT_EMOJI,current_campaign=current_campaign,campaign_review_count=campaign_review_count,reward_lines=reward_lines)

@app.template_filter('cat_split')
def cat_split(v):
    """'[광고·표시] 안내받은 것과…' → ('광고·표시', '안내받은 것과…'). 대괄호가 없으면 None."""
    m=re.match(r'\s*\[([^\]]{1,20})\]\s*(.*)',v or '')
    return (m.group(1),m.group(2)) if m else None

CAT_TONES=(('요금','환불','결제','돈'),('배송','교환'),('계약','해지'),('품질','하자','AS','수리'),('광고','표시','과장','허위'),('상담','처리','응대','고객'),('개인정보',),('안전','위해'))
@app.template_filter('cat_tone')
def cat_tone(v):
    """운영자 2026-11-03: 제보 유형마다 다른 색. 낱말로 묶고, 모르는 유형은 이름으로 고정 색, 기타는 회색."""
    v=v or ''
    if not v or v.startswith('기타'):return 0
    for i,words in enumerate(CAT_TONES,1):
        if any(w in v for w in words):return i
    return 1+sum(map(ord,v))%len(CAT_TONES)

@app.template_filter('ago')
def ago(created):
    try:delta=datetime.datetime.now()-datetime.datetime.fromisoformat(created)
    except (TypeError,ValueError):return ''
    s=delta.total_seconds()
    if s<60:return '방금 전'
    if s<3600:return f'{int(s//60)}분 전'
    if s<86400:return f'{int(s//3600)}시간 전'
    if s<86400*7:return f'{int(s//86400)}일 전'
    return created[:10].replace('-','.')

@app.route('/board')
def board():
    q=request.args.get('q','').strip()[:60];cat=request.args.get('category','')
    kind=request.args.get('type','');kind=kind if kind in POST_KIND_NAMES else ''
    sort='top' if request.args.get('sort')=='top' else 'new'
    page=max(1,request.args.get('page',1,type=int))
    rc=request.args.get('rc','');rc=rc if rc in REVIEW_CATS else ''  # 리뷰 분류(배달음식·편의점…)
    if rc:kind='review'
    nb=not_blocked();where=['hidden=0'+nb];args=[]
    if cat in board_categories():where.append('category=?');args.append(cat)
    else:cat=''
    if kind:where.append('kind=?');args.append(kind)
    if rc:where.append('review_cat=?');args.append(rc)
    if q:where.append("(title LIKE ? ESCAPE '\\' OR body LIKE ? ESCAPE '\\' OR target LIKE ? ESCAPE '\\')");like='%'+q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%';args+=[like,like,like]
    order='likes DESC,id DESC' if sort=='top' else 'id DESC'
    with conn() as db:
        total=db.execute('SELECT COUNT(*) FROM posts WHERE '+' AND '.join(where),args).fetchone()[0]
        posts=db.execute(f'SELECT {FEED_COLS} FROM posts WHERE '+' AND '.join(where)+f' ORDER BY {order} LIMIT ? OFFSET ?',args+[BOARD_PAGE_SIZE,(page-1)*BOARD_PAGE_SIZE]).fetchall()
        week_ago=(datetime.datetime.now()-datetime.timedelta(days=7)).isoformat(timespec='seconds')
        hot=db.execute('SELECT id,kind,category,title,likes,comments,target,rating FROM posts WHERE hidden=0'+nb+' AND likes>0 AND created>=? ORDER BY likes DESC,id DESC LIMIT ?',(week_ago,5 if soboru_on() else 3)).fetchall() if not (q or cat or kind or page>1) else []
        liked={r['target'] for r in db.execute("SELECT target FROM board_votes WHERE kind='like' AND voter=?",(voter_id(),))}
        rated=review_stats(db) if not (q or cat or page>1) else []
        counts=dict(db.execute('SELECT kind,COUNT(*) FROM posts WHERE hidden=0 GROUP BY kind').fetchall())
    if page>1 and page>-(-total//BOARD_PAGE_SIZE):abort(404)  # 없는 쪽 번호는 빈 화면(200) 대신 404
    return render_template('board.html',posts=posts,hot=hot,liked=liked,categories=board_categories(),cat=cat,kind=kind,q=q,sort=sort,page=page,pages=max(1,-(-total//BOARD_PAGE_SIZE)),total=total,enabled=board_enabled(),rated=rated,counts=counts,rc=rc)

@app.route('/board/write',methods=['GET','POST'])
def board_write():
    if request.method=='POST':
        if not board_enabled():abort(503,description='게시판 글쓰기를 준비하고 있어요.')
        f={k:request.form.get(k,'').strip() for k in ('category','nickname','password','title','body','kind','target','pros','cons','summary','menu','review_cat')}
        board_hook('prepare',None,form=f)
        if f['kind'] in ('','post') or f['kind'] not in POST_KIND_NAMES:f['kind']=category_kind(f['category'])  # 종류 없이 오면(예전 화면) 분류로 정함
        else:f['category']=kind_category(f['kind'])
        rating=request.form.get('rating',0,type=int) if f['kind']=='review' else 0
        recommend={'1':1,'0':0}.get(request.form.get('recommend','')) if f['kind']=='review' else None
        editor=1 if request.form.get('editor')=='1' and admin_active() else 0  # 소보루 에디터 글은 관리자만
        camp=campaign_by_slug(request.form.get('campaign')) if f['kind']=='review' else None
        camp=camp if campaign_running(camp) else None  # 끝난 주제로는 참여하지 않음
        if f['kind']!='review':f['target']=f['pros']=f['cons']=f['menu']=f['review_cat']=''
        if camp and not f['review_cat'] and camp['topic'] in REVIEW_CATS:f['review_cat']=camp['topic']
        if f['review_cat'] not in REVIEW_CATS:f['review_cat']=''
        if f['kind']!='tip':f['summary']=''
        if g.user:f['nickname']=g.user['nickname'];f['password']='member'  # 회원은 로그인 정보로 쓰고 지움
        elif editor:f['nickname']=f['nickname'] or '소보루 에디터';f['password']=f['password'] or secrets.token_urlsafe(12)  # 관리자는 관리자 화면에서 지움
        upload=request.files.get('photo') if f['kind']=='review' else None
        photo=(None,None)
        errors=[]
        if upload and upload.filename:
            photo=clean_photo(upload.stream.read(BOARD_PHOTO_MAX+1))
            if not photo[0]:errors.append(ui_text('msg.photo','사진은 8MB 이하 JPG·PNG·WEBP 한 장만 올릴 수 있어요.'))
        if len(f['menu'])>40:errors.append(ui_text('msg.rv_menu','주문 메뉴는 40자 안으로 적어 주세요.'))
        if request.form.get('website'):abort(400)  # 사람에게는 보이지 않는 칸. 채워져 있으면 자동 등록 프로그램.
        if f['category'] not in board_categories():errors.append(ui_text('msg.m05','분류를 골라 주세요.'))
        if not 2<=len(f['nickname'])<=20:errors.append(ui_text('msg.m06','닉네임은 2~20자로 적어 주세요.'))
        if not 4<=len(f['password'])<=30:errors.append(ui_text('msg.m07','비밀번호는 4~30자로 정해 주세요.'))
        if not 2<=len(f['title'])<=100:errors.append(ui_text('msg.m08','제목은 2~100자로 적어 주세요.'))
        if f['kind']=='review':
            if not 1<=len(f['target'])<=40:errors.append(ui_text('msg.rv_target','어떤 회사·제품인지 40자 안으로 적어 주세요.'))
            if not 1<=rating<=5:errors.append(ui_text('msg.rv_rating','별점을 골라 주세요.'))
            if len(f['pros'])>500 or len(f['cons'])>500:errors.append(ui_text('msg.rv_long','좋았던 점·아쉬운 점은 500자 안으로 적어 주세요.'))
            if len(f['body']+f['pros']+f['cons'])<10 or len(f['body'])>5000:errors.append(ui_text('msg.rv_body','후기를 10자 이상 적어 주세요.'))
        elif not 10<=len(f['body'])<=(10000 if f['kind']=='tip' else 5000):errors.append(ui_text('msg.m09','내용은 10~5,000자로 적어 주세요.'))
        if len(f['summary'])>120:errors.append(ui_text('msg.tip_sum','한 줄 요약은 120자 안으로 적어 주세요.'))
        if not request.form.get('agree'):errors.append(ui_text('msg.m10','글쓰기 약속에 동의해 주세요.'))
        with conn() as db:
            if not errors and recent_count(db,'posts',10)>=3:errors.append(ui_text('msg.m11','잠시 후 다시 올려 주세요. 10분에 3개까지 쓸 수 있어요.'))
            if errors:
                for e in errors:flash(e)
                if photo[0]:flash(ui_text('msg.photo_again','사진은 다시 골라 주세요.'))
                return render_template('board_write.html',categories=board_categories(),enabled=True,kind=f['kind'],**write_extras(camp)),400
            cur=db.execute('INSERT INTO posts(category,nickname,pw_hash,title,body,ip_hash,created,user_id,kind,target,company_id,rating,pros,cons,recommend,summary,menu,photo,campaign_id,editor,reward,review_cat) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(f['category'],f['nickname'],'' if g.user else generate_password_hash(f['password']),f['title'],f['body'],ip_hash(),datetime.datetime.now().isoformat(timespec='seconds'),g.user['id'] if g.user else None,
                f['kind'],f['target'],match_company(db,f['target']) if f['target'] else None,rating,f['pros'],f['cons'],recommend,f['summary'],f['menu'],save_board_photo(*photo) if photo[0] else '',
                camp['id'] if camp else None,editor,1 if camp and camp['reward_on'] and not editor else 0,f['review_cat']))
            if f['kind']=='review' and not editor:ad_event('review',db)
            board_hook('post',db,post_id=cur.lastrowid,kind=f['kind'],review_cat=f['review_cat'])
        return redirect(url_for('board_post',post_id=cur.lastrowid))
    kind=request.args.get('type','')
    camp=campaign_by_slug(request.args.get('campaign'))
    camp=camp if campaign_running(camp) else None
    return render_template('board_write.html',categories=board_categories(),enabled=board_enabled(),kind='review' if camp else (kind if kind in POST_KIND_NAMES else ''),**write_extras(camp))
def write_extras(camp):
    # 글쓰기 화면: 참여 중인 리뷰 주제와 첫 리뷰 안내(회원이 처음 쓰는 리뷰인지)
    with conn() as db:
        mine=db.execute("SELECT COUNT(*) FROM posts WHERE user_id=? AND kind='review'",(g.user['id'],)).fetchone()[0] if g.user else 0
    return {'campaign':camp,'campaign_n':campaign_review_count(camp['id']) if camp else 0,'first_review':not mine}

@app.route('/board/<int:post_id>')
def board_post(post_id):
    with conn() as db:
        post=db.execute('SELECT * FROM posts WHERE id=?',(post_id,)).fetchone()
        if not post or (post['hidden'] and not admin_active()):abort(404)
        comments=db.execute('SELECT id,nickname,body,created,user_id FROM comments WHERE post_id=? AND hidden=0'+not_blocked()+' ORDER BY id',(post_id,)).fetchall()
        mine={r['kind']+r['target'] for r in db.execute('SELECT kind,target FROM board_votes WHERE voter=?',(voter_id(),))}
        company=db.execute("SELECT id,name FROM companies WHERE id=? AND status IN ('active','listed')",(post['company_id'],)).fetchone() if post['company_id'] else None
        related=db.execute(f'SELECT {FEED_COLS} FROM posts WHERE hidden=0{not_blocked()} AND kind=? AND id!=? ORDER BY likes DESC,id DESC LIMIT 3',(post['kind'],post_id)).fetchall()
        camp=db.execute('SELECT * FROM review_campaigns WHERE id=?',(post['campaign_id'],)).fetchone() if post['campaign_id'] else None
        if not post['hidden']:board_hook('view',db,post_id=post_id)
    blocked=bool(post['user_id'] and post['user_id'] in blocked_ids())  # 차단한 회원의 글: 본문 대신 안내와 차단 풀기
    return render_template('board_post.html',post=post,comments=comments,categories=board_categories(),liked=('likep:%d'%post_id) in mine,flagged=('flagp:%d'%post_id) in mine,enabled=board_enabled(),company=company,related=related,campaign=camp,blocked=blocked)

@app.route('/board/photo/<name>')
def board_photo(name):
    # 리뷰 사진: 글이 숨겨지면 사진도 운영자에게만. 종류는 저장할 때 확인한 그대로 알려 줌
    if not re.fullmatch(r'[0-9a-f]{32}\.(jpg|png|webp)',name):abort(404)
    with conn() as db:post=db.execute('SELECT hidden FROM posts WHERE photo=?',(name,)).fetchone()
    if not post or (post['hidden'] and not admin_active()) or not (BOARD_PHOTO_DIR/name).is_file():abort(404)
    resp=send_file(BOARD_PHOTO_DIR/name,mimetype=PHOTO_TYPES[name.rsplit('.',1)[1]],max_age=3600)
    resp.headers['Content-Security-Policy']="default-src 'none'";resp.headers['Content-Disposition']='inline'
    return resp

@app.route('/board/<int:post_id>/solve',methods=['POST'])
def board_solve(post_id):
    # 질문 글: 글쓴이(회원 또는 글 비밀번호)가 '해결됐어요'를 켜고 끔
    with conn() as db:
        post=db.execute("SELECT * FROM posts WHERE id=? AND hidden=0 AND kind='question'",(post_id,)).fetchone()
        if not post:abort(404)
        own=(g.user and post['user_id']==g.user['id']) or (not post['user_id'] and post['pw_hash'] and check_password_hash(post['pw_hash'],request.form.get('password','')))
        if not own:flash(ui_text('msg.m15','비밀번호가 맞지 않아요.'));return redirect(url_for('board_post',post_id=post_id))
        db.execute('UPDATE posts SET solved=? WHERE id=?',(0 if post['solved'] else 1,post_id))
        if not post['solved']:  # 해결됨으로 바꾸면 답변을 남긴 회원에게 알림 (글쓴이 본인 빼고)
            for r in db.execute('SELECT DISTINCT user_id FROM comments WHERE post_id=? AND hidden=0 AND user_id IS NOT NULL AND user_id IS NOT ?',(post_id,post['user_id'])).fetchall():
                member_alert(db,r['user_id'],'solved',ui_text('alert.solved','답변한 질문이 해결됐어요')+f": {post['title'][:40]}",url_for('board_post',post_id=post_id))
    flash(ui_text('msg.unsolved','해결됨 표시를 껐어요.') if post['solved'] else ui_text('msg.solved','해결됨으로 표시했어요.'))
    return redirect(url_for('board_post',post_id=post_id))

@app.route('/board/<int:post_id>/like',methods=['POST'])
def board_like(post_id):
    if not board_enabled():abort(503)
    with conn() as db:
        if not db.execute('SELECT 1 FROM posts WHERE id=? AND hidden=0',(post_id,)).fetchone():abort(404)
        key=('like','p:%d'%post_id,voter_id())
        if db.execute('DELETE FROM board_votes WHERE kind=? AND target=? AND voter=?',key).rowcount==0:
            db.execute('INSERT INTO board_votes(kind,target,voter,created) VALUES(?,?,?,?)',key+(datetime.datetime.now().isoformat(timespec='seconds'),))
        db.execute("UPDATE posts SET likes=(SELECT COUNT(*) FROM board_votes WHERE kind='like' AND target=?) WHERE id=?",(key[1],post_id))
    return board_back(post_id)

@app.route('/board/<int:post_id>/comment',methods=['POST'])
def board_comment(post_id):
    if not board_enabled():abort(503)
    if request.form.get('website'):abort(400)
    nickname=request.form.get('nickname','').strip();password=request.form.get('password','');body=request.form.get('body','').strip()
    if g.user:nickname=g.user['nickname'];password='member'
    with conn() as db:
        post=db.execute('SELECT id,user_id,kind,title FROM posts WHERE id=? AND hidden=0',(post_id,)).fetchone()
        if not post:abort(404)
        if not (2<=len(nickname)<=20 and 4<=len(password)<=30 and 1<=len(body)<=1000):
            flash(ui_text('msg.m12','닉네임(2~20자), 비밀번호(4~30자), 댓글(1,000자 이내)을 확인해 주세요.'));return redirect(url_for('board_post',post_id=post_id)+'#comment-form')
        if recent_count(db,'comments',2)>=5:
            flash(ui_text('msg.m13','잠시 후 다시 남겨 주세요.'));return redirect(url_for('board_post',post_id=post_id)+'#comment-form')
        cid=db.execute('INSERT INTO comments(post_id,nickname,pw_hash,body,ip_hash,created,user_id) VALUES(?,?,?,?,?,?,?)',(post_id,nickname,'' if g.user else generate_password_hash(password),body,ip_hash(),datetime.datetime.now().isoformat(timespec='seconds'),g.user['id'] if g.user else None)).lastrowid
        refresh_comment_count(db,post_id)
        board_hook('comment',db,post_id=post_id,comment_id=cid)
        # 회원 글에 다른 사람이 댓글을 달면 글쓴이에게 알림 (글쓴이가 차단한 회원의 댓글은 알리지 않음)
        me=g.user['id'] if g.user else None
        if post['user_id'] and post['user_id']!=me and not (me and db.execute('SELECT 1 FROM user_blocks WHERE blocker=? AND blocked=?',(post['user_id'],me)).fetchone()):
            what=ui_text('alert.answer','내 질문에 답변이 달렸어요') if post['kind']=='question' else ui_text('alert.comment','내 글에 댓글이 달렸어요')
            member_alert(db,post['user_id'],'answer' if post['kind']=='question' else 'comment',f"{what}: {post['title'][:40]}",url_for('board_post',post_id=post_id)+f'#c{cid}')
    return redirect(url_for('board_post',post_id=post_id)+'#comments')

@app.route('/board/flag/<kind>/<int:item_id>',methods=['POST'])
def board_flag(kind,item_id):
    if kind not in ('p','c'):abort(404)
    table='posts' if kind=='p' else 'comments'
    with conn() as db:
        item=db.execute(f'SELECT * FROM {table} WHERE id=? AND hidden=0',(item_id,)).fetchone()
        if not item:abort(404)
        target='%s:%d'%(kind,item_id)
        db.execute('INSERT OR IGNORE INTO board_votes(kind,target,voter,created) VALUES(?,?,?,?)',('flag',target,voter_id(),datetime.datetime.now().isoformat(timespec='seconds')))
        flags=db.execute("SELECT COUNT(*) FROM board_votes WHERE kind='flag' AND target=?",(target,)).fetchone()[0]
        db.execute(f'UPDATE {table} SET flags=?,hidden=? WHERE id=?',(flags,int(flags>=FLAG_HIDE_THRESHOLD),item_id))
        post_id=item_id if kind=='p' else item['post_id']
        if kind=='c':refresh_comment_count(db,post_id)
    flash(ui_text('msg.m14','알려 주셔서 고마워요. 운영자가 확인할게요.'))
    if kind=='p' and flags>=FLAG_HIDE_THRESHOLD:return redirect(url_for('board'))
    return redirect(url_for('board_post',post_id=post_id))

@app.route('/board/delete/<kind>/<int:item_id>',methods=['POST'])
def board_delete(kind,item_id):
    if kind not in ('p','c'):abort(404)
    with conn() as db:
        item=db.execute('SELECT * FROM %s WHERE id=?'%('posts' if kind=='p' else 'comments'),(item_id,)).fetchone()
        if not item:abort(404)
        post_id=item_id if kind=='p' else item['post_id']
        own=g.user and item['user_id']==g.user['id']
        if not own and not (item['pw_hash'] and check_password_hash(item['pw_hash'],request.form.get('password',''))):
            flash(ui_text('msg.m15','비밀번호가 맞지 않아요.'));return redirect(url_for('board_post',post_id=post_id))
        delete_board_item(db,kind,item_id)
    flash(ui_text('msg.m16','삭제했어요.'))
    return redirect(url_for('board') if kind=='p' else url_for('board_post',post_id=post_id)+'#comments')

def admin_delete(kind,item_id,label='관리자 삭제'):
    # 운영자는 화면에 올라간 것을 무엇이든 그 자리에서 지울 수 있음 (글·댓글·제보 댓글·생활정보 글). 되돌릴 수 없어 한 번 묻고 지움.
    if not admin_active():return ''
    if kind=='life':action=url_for('admin_life_delete',article_id=item_id)
    elif kind in ('p','c','k'):action=url_for('admin_board')
    else:return ''
    return Markup('<form class="admin-del" method="post" action="%s" onsubmit="return confirm(\'운영자 권한으로 완전히 지울까요? 되돌릴 수 없어요.\')"><input type="hidden" name="_csrf" value="%s"><input type="hidden" name="kind" value="%s"><input type="hidden" name="id" value="%d"><input type="hidden" name="action" value="delete"><input type="hidden" name="next" value="%s"><button class="text-btn admin-del-btn" type="submit">%s</button></form>')%(action,csrf(),kind,item_id,request.full_path.rstrip('?'),label)
app.jinja_env.globals['admin_delete']=admin_delete
def safe_back(default):
    nxt=request.form.get('next','')
    return nxt if nxt.startswith('/') and not nxt.startswith('//') else default
def delete_board_item(db,kind,item_id):
    # 작성자·운영자 삭제 모두 원문을 바로 지움 (개인정보 처리방침: 삭제 시 즉시 파기).
    if kind=='p':
        ids=[r['id'] for r in db.execute('SELECT id FROM comments WHERE post_id=?',(item_id,))]
        db.execute('DELETE FROM board_votes WHERE target=?'+' OR target=?'*len(ids),['p:%d'%item_id]+['c:%d'%i for i in ids])
        db.execute('DELETE FROM comments WHERE post_id=?',(item_id,))
        row=db.execute('SELECT photo FROM posts WHERE id=?',(item_id,)).fetchone()
        db.execute('DELETE FROM posts WHERE id=?',(item_id,))
        if row:drop_board_photo(row['photo'])  # 사진 파일도 바로 지움
    else:
        post_id=db.execute('SELECT post_id FROM comments WHERE id=?',(item_id,)).fetchone()['post_id']
        db.execute('DELETE FROM board_votes WHERE target=?',('c:%d'%item_id,))
        db.execute('DELETE FROM comments WHERE id=?',(item_id,))
        refresh_comment_count(db,post_id)

@app.route('/admin/board',methods=['GET','POST'])
@admin_only
def admin_board():
    with conn() as db:
        if request.method=='POST':
            kind=request.form.get('kind');item_id=request.form.get('id',type=int);action=request.form.get('action')
            if kind not in ('p','c','k') or not item_id or action not in ('hide','show','delete'):abort(400)
            table={'p':'posts','c':'comments','k':'case_comments'}[kind]
            if not db.execute(f'SELECT 1 FROM {table} WHERE id=?',(item_id,)).fetchone():abort(404)
            if action=='delete':delete_case_comment(db,item_id) if kind=='k' else delete_board_item(db,kind,item_id)
            else:
                db.execute(f'UPDATE {table} SET hidden=? WHERE id=?',(int(action=='hide'),item_id))
                if kind=='c':refresh_comment_count(db,db.execute('SELECT post_id FROM comments WHERE id=?',(item_id,)).fetchone()['post_id'])
            flash({'hide':'숨겼어요.','show':'다시 보이게 했어요.','delete':'삭제했어요.'}[action])
            back=safe_back(url_for('admin_board',view=request.args.get('view','')))
            if action=='delete' and kind=='p' and back.startswith(('/board/','/pick/')) and not back.startswith('/board/write'):back=url_for('board')  # 지운 글 화면으로 돌아가지 않게
            return redirect(back)
        flagged=request.args.get('view')!='all'
        cond='WHERE flags>0 OR hidden=1' if flagged else ''
        posts=db.execute(f'SELECT id,kind,category,nickname,title,body,created,hidden,likes,comments,flags,target,rating FROM posts {cond} ORDER BY flags DESC,id DESC LIMIT 200').fetchall()
        comments=db.execute(f'SELECT c.id,c.post_id,c.nickname,c.body,c.created,c.hidden,c.flags,p.title FROM comments c JOIN posts p ON p.id=c.post_id {cond.replace("flags","c.flags").replace("hidden","c.hidden")} ORDER BY c.flags DESC,c.id DESC LIMIT 200').fetchall()
        case_comments=db.execute(f'SELECT k.id,k.case_id,k.nickname,k.body,k.created,k.hidden,k.flags,c.subject,c.public_subject FROM case_comments k JOIN cases c ON c.id=k.case_id {cond.replace("flags","k.flags").replace("hidden","k.hidden")} ORDER BY k.flags DESC,k.id DESC LIMIT 200').fetchall()
    return render_template('admin_board.html',posts=posts,comments=comments,case_comments=case_comments,flagged=flagged,threshold=FLAG_HIDE_THRESHOLD)

# ---- 이번 주 리뷰 주제(캠페인) ----------------------------------------------
# 운영자가 주제를 열면 /pick/<주소>가 광고 링크용 안내 화면이 되고, 소보루 픽·메인 화면 위에 카드가 떠요. 한 번에 하나만.
CAMPAIGN_SLUG_RE=re.compile(r'^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$')
def campaign_picks(db,cid,limit=5):
    # 주제 안 소비자 순위: 에디터 리뷰는 빼고, 업체별 '추천해요'·별점으로
    return db.execute("""SELECT target,COUNT(*) AS n,ROUND(AVG(rating),1) AS avg,SUM(recommend=1) AS rec FROM posts
        WHERE campaign_id=? AND kind='review' AND hidden=0 AND editor=0 AND target!='' GROUP BY lower(replace(target,' ','')) ORDER BY rec DESC,avg DESC,n DESC LIMIT ?""",(cid,limit)).fetchall()

@app.route('/pick/<slug>')
def campaign_page(slug):
    c=campaign_by_slug(slug)
    if not c:abort(404)
    with conn() as db:
        rows=db.execute(f"SELECT {FEED_COLS} FROM posts WHERE campaign_id=? AND kind='review' AND hidden=0{not_blocked()} ORDER BY id DESC LIMIT 30",(c['id'],)).fetchall()
        picks=campaign_picks(db,c['id'])
    running=campaign_running(c)
    if not running and not rows and not admin_active():abort(404)  # 아직 열지 않은 주제는 운영자만 미리 봄
    return render_template('campaign.html',c=c,rows=rows,picks=picks,running=running,n=len(rows))

@app.route('/admin/campaigns',methods=['GET','POST'])
@admin_only
def admin_campaigns():
    with conn() as db:
        if request.method=='POST':
            cid=request.form.get('id',type=int);act=request.form.get('act','save')
            if act=='end' and cid:
                db.execute('UPDATE review_campaigns SET active=0 WHERE id=?',(cid,));flash('주제를 끝냈어요. 이미 모인 리뷰는 그대로 보여요.');return redirect(url_for('admin_campaigns'))
            f={k:request.form.get(k,'').strip() for k in ('slug','title','topic','intro','fields_hint','starts','ends','reward_rules')}
            f['slug']=f['slug'].lower()
            for k in ('starts','ends'):f[k]=f[k] if re.fullmatch(r'\d{4}-\d{2}-\d{2}',f[k]) else ''
            active=1 if request.form.get('active') else 0;reward=1 if request.form.get('reward_on') else 0
            errors=[]
            if not CAMPAIGN_SLUG_RE.match(f['slug']):errors.append('주소는 영문 소문자·숫자·하이픈(-)으로 3~40자로 정해 주세요. 예: delivery-1017')
            elif db.execute('SELECT 1 FROM review_campaigns WHERE slug=? AND id!=?',(f['slug'],cid or 0)).fetchone():errors.append('이미 쓰고 있는 주소예요.')
            if not 2<=len(f['title'])<=80:errors.append('제목은 2~80자로 적어 주세요.')
            if len(f['topic'])>20 or len(f['intro'])>600 or len(f['fields_hint'])>600 or len(f['reward_rules'])>2000:errors.append('글자 수를 줄여 주세요. (분야 20자, 소개·적을 내용 600자, 혜택 규칙 2,000자)')
            if f['starts'] and f['ends'] and f['ends']<f['starts']:errors.append('끝나는 날이 시작하는 날보다 빨라요.')
            if reward and not f['reward_rules']:errors.append('혜택을 켜려면 기간·대상·지급 방법·유의사항을 적어 주세요.')
            if errors:
                for e in errors:flash(e)
                return redirect(url_for('admin_campaigns',id=cid) if cid else url_for('admin_campaigns'))
            if active:db.execute('UPDATE review_campaigns SET active=0 WHERE id!=?',(cid or 0,))  # 사이트에는 한 번에 하나만
            vals=(f['slug'],f['title'],f['topic'],f['intro'],f['fields_hint'],f['starts'],f['ends'],active,reward,f['reward_rules'])
            if cid:db.execute('UPDATE review_campaigns SET slug=?,title=?,topic=?,intro=?,fields_hint=?,starts=?,ends=?,active=?,reward_on=?,reward_rules=? WHERE id=?',vals+(cid,))
            else:cid=db.execute('INSERT INTO review_campaigns(slug,title,topic,intro,fields_hint,starts,ends,active,reward_on,reward_rules,created) VALUES(?,?,?,?,?,?,?,?,?,?,?)',vals+(now(),)).lastrowid
            flash('저장했어요.'+(' 지금 사이트에 보여요.' if active else ''));return redirect(url_for('admin_campaigns',id=cid))
        rows=db.execute("SELECT c.*,(SELECT COUNT(*) FROM posts p WHERE p.campaign_id=c.id AND p.kind='review') AS n FROM review_campaigns c ORDER BY c.id DESC").fetchall()
        edit=db.execute('SELECT * FROM review_campaigns WHERE id=?',(request.args.get('id',type=int),)).fetchone() if request.args.get('id') else None
    return render_template('admin_campaigns.html',rows=rows,c=edit,running=campaign_running,topics=REVIEW_CATS)

# ---- 광고 효과: 처음 들어온 경로(utm)별 방문·가입·리뷰·재방문 ------------------------
# 방문자마다 무작위 쿠키 번호를 주고, 서버 비밀키로 만든 해시만 저장(IP·개인정보 없음). 같은 날 같은 일은 한 번만 세고, 90일 지나면 지움.
AD_COOKIE='sb_vid';AD_KEEP_DAYS=90
AD_SKIP=('/static','/admin','/staff','/reporter','/biz','/board/photo','/robots.txt','/sitemap.xml','/favicon','/rss','/feed/receipt','/api')
AD_BOT=re.compile(r'bot|crawl|spider|slurp|yeti|daum|preview|externalhit|headless|python|curl|wget',re.I)
AD_EVENTS=['visit','signup','review','return']
def ad_clean(v):return re.sub(r'[^0-9A-Za-z가-힣_.\-]','',v or '')[:40]
def ad_visitor():
    vid=g.get('ad_vid') or request.cookies.get(AD_COOKIE,'')
    return hmac.new(app.secret_key.encode(),('ad:'+vid).encode(),'sha256').hexdigest() if re.fullmatch(r'[A-Za-z0-9_-]{16,64}',vid) else None
def ad_event(event,db=None):
    # 처음 들어온 경로(첫 방문 기록, 없으면 이번 세션의 utm)에 붙여 셈
    vh=ad_visitor() if has_request_context() else None
    if not vh:return
    def put(db):
        row=db.execute("SELECT utm_source,utm_medium,utm_campaign FROM ad_events WHERE visitor_hash=? AND event='visit' ORDER BY day LIMIT 1",(vh,)).fetchone()
        u=session.get('utm') or {}
        src=tuple(row) if row else (u.get('s') or '(direct)',u.get('m',''),u.get('c',''))
        db.execute('INSERT OR IGNORE INTO ad_events(day,utm_source,utm_medium,utm_campaign,event,visitor_hash) VALUES(?,?,?,?,?,?)',(today_str(),*src,event,vh))
    if db is not None:return put(db)
    with conn() as db:put(db)
@app.before_request
def ad_track():
    if request.method!='GET' or request.endpoint in (None,'static') or request.path.startswith(AD_SKIP) or session.get('admin') or AD_BOT.search(request.headers.get('User-Agent','')):return
    if request.args.get('utm_source') and 'utm' not in session:  # 첫 방문 경로만 기억(first touch)
        session['utm']={'s':ad_clean(request.args['utm_source']),'m':ad_clean(request.args.get('utm_medium')),'c':ad_clean(request.args.get('utm_campaign'))}
    if not re.fullmatch(r'[A-Za-z0-9_-]{16,64}',request.cookies.get(AD_COOKIE,'')):g.ad_vid=secrets.token_urlsafe(16)
    day=today_str()
    if session.get('ad_day')==day:return  # 이 세션은 오늘 이미 셈
    session['ad_day']=day;vh=ad_visitor()
    with conn() as db:
        first=db.execute("SELECT day FROM ad_events WHERE visitor_hash=? AND event='visit' ORDER BY day LIMIT 1",(vh,)).fetchone()
        if not first:ad_event('visit',db)
        elif first['day']<day:ad_event('return',db)  # 다음 날 이후 다시 옴
        db.execute('DELETE FROM ad_events WHERE day<?',((datetime.date.today()-datetime.timedelta(days=AD_KEEP_DAYS)).isoformat(),))
@app.after_request
def ad_cookie(resp):
    if g.get('ad_vid'):resp.set_cookie(AD_COOKIE,g.ad_vid,max_age=AD_KEEP_DAYS*86400,httponly=True,samesite='Lax',secure=os.getenv('HTTPS_ONLY')=='1')
    return resp

@app.route('/admin/ads')
@admin_only
def admin_ads():
    days=30;since=(datetime.date.today()-datetime.timedelta(days=days-1)).isoformat()
    with conn() as db:
        raw=db.execute('SELECT utm_source,utm_medium,utm_campaign,event,COUNT(DISTINCT visitor_hash) AS n FROM ad_events WHERE day>=? GROUP BY utm_source,utm_medium,utm_campaign,event',(since,)).fetchall()
        daily=db.execute("SELECT day,COUNT(DISTINCT visitor_hash) AS n FROM ad_events WHERE day>=? AND event='visit' GROUP BY day ORDER BY day",(since,)).fetchall()
    per={}
    for r in raw:per.setdefault((r['utm_source'],r['utm_medium'],r['utm_campaign']),dict.fromkeys(AD_EVENTS,0))[r['event']]=r['n']
    rows=sorted(({'source':k[0],'medium':k[1],'campaign':k[2],**v} for k,v in per.items()),key=lambda r:(-r['visit'],r['source']))
    total={e:sum(r[e] for r in rows) for e in AD_EVENTS}
    return render_template('admin_ads.html',rows=rows,total=total,days=days,daily=daily,campaign=current_campaign())

# ---- 회원 ------------------------------------------------------------------
# 아이디·비밀번호 회원가입. 제보와 게시판은 비회원도 그대로 쓸 수 있고, 회원은 내 정보에서 모아 봄.
# 수집은 최소한으로: 아이디, 비밀번호(암호화), 닉네임, 이메일(선택). 탈퇴하면 바로 지움.
TERMS_VERSION='2026-10-09'
LOGIN_LOCK_FAILS=5        # 같은 아이디로 이만큼 틀리면 잠시 잠금
LOGIN_LOCK_MINUTES=10
IP_ATTEMPT_LIMIT=20       # 같은 접속지에서 10분 동안 실패 허용 횟수 (회원·관리자 공통)
app.config['PERMANENT_SESSION_LIFETIME']=datetime.timedelta(days=14)
LOGIN_ID_RE=re.compile(r'^[a-z0-9_]{4,20}$')
MEMBER_EMAIL_RE=re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
def _bulk_split(line):
    # 기업 여러 곳 등록 한 줄 → [이름, 다른 이름, 이메일, 휴대폰, 카톡 채널]. 엑셀 붙여 넣기면 탭, 아니면 '/'. 카톡 주소 안의 '/'는 나누지 않음
    if '\t' in line:return line.split('\t')
    m=re.search(r'(https?://)?(pf|open)\.kakao\.com/\S+',line)
    kakao=m.group(0) if m else ''
    if m:line=line[:m.start()]+line[m.end():]
    parts=[x.strip() for x in line.split('/')]
    while parts and not parts[-1]:parts.pop()
    return (parts+['','','',''])[:4]+[kakao]
def kakao_url_of(raw):
    # 기업 카카오톡 채널 주소: 빈칸이면 '', pf.kakao.com 주소면 https로 맞춤, 아니면 None (운영자 2026-11-16)
    u=(raw or '').strip()
    if not u:return ''
    if not u.startswith('http'):u='https://'+u.lstrip('/')
    u=u.replace('http://','https://',1)
    return u[:300] if re.match(r'^https://(pf\.kakao\.com|open\.kakao\.com)/[\w\-/]+$',u) else None
def notice_phone_in():
    # 관리자 기업 화면의 '안내 받을 휴대폰' 칸: 빈칸이면 '', 휴대폰 번호면 숫자만, 아니면 None (운영자 2026-11-10)
    p=re.sub(r'\D','',request.form.get('notice_phone',''))
    if not p:return ''
    return p if re.fullmatch(r'01[016789]\d{7,8}',p) else None
with conn() as db:
    db.execute('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,login_id TEXT NOT NULL UNIQUE COLLATE NOCASE,pw_hash TEXT NOT NULL,nickname TEXT NOT NULL UNIQUE COLLATE NOCASE,email TEXT NOT NULL DEFAULT '',terms_version TEXT NOT NULL,agreed_at TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'active',session_ver INTEGER NOT NULL DEFAULT 1,failed INTEGER NOT NULL DEFAULT 0,locked_until TEXT NOT NULL DEFAULT '',last_login TEXT NOT NULL DEFAULT '',ip_hash TEXT NOT NULL DEFAULT '',created TEXT NOT NULL)''')
    db.execute('CREATE TABLE IF NOT EXISTS login_attempts(kind TEXT NOT NULL,ip_hash TEXT NOT NULL,created TEXT NOT NULL)')
    db.execute('CREATE INDEX IF NOT EXISTS login_attempts_ip ON login_attempts(ip_hash,created)')

def members_enabled():return bool(os.getenv('SECRET_KEY'))  # 서버 비밀키가 있어야 로그인 쿠키를 안전하게 씀
def now():return datetime.datetime.now().isoformat(timespec='seconds')
def too_many_attempts(kind):
    since=(datetime.datetime.now()-datetime.timedelta(minutes=10)).isoformat(timespec='seconds')
    with conn() as db:
        db.execute('DELETE FROM login_attempts WHERE created<?',(since,))
        return db.execute('SELECT COUNT(*) FROM login_attempts WHERE kind=? AND ip_hash=? AND created>=?',(kind,ip_hash(),since)).fetchone()[0]>=IP_ATTEMPT_LIMIT
def note_attempt(kind):
    with conn() as db:db.execute('INSERT INTO login_attempts(kind,ip_hash,created) VALUES(?,?,?)',(kind,ip_hash(),now()))

@app.before_request
def load_user():
    g.user=None
    uid=session.get('uid')
    if not uid:return
    with conn() as db:user=db.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
    # 탈퇴·정지·비밀번호 변경 뒤에는 예전 로그인 쿠키를 무효로 함.
    if not user or user['status']!='active' or user['session_ver']!=session.get('uv'):
        session.pop('uid',None);session.pop('uv',None);return
    g.user=user
def member_only(f):
    @functools.wraps(f)
    def wrapped(*a,**kw):
        if not g.user:return redirect(url_for('login',next=request.full_path.rstrip('?')))
        return f(*a,**kw)
    return wrapped
def safe_next(default='home'):
    nxt=request.values.get('next','')
    return nxt if nxt.startswith('/') and not nxt.startswith('//') and '\\' not in nxt else url_for(default)
def sign_in(user,remember):
    # 회원 로그인은 관리자 로그인을 이어받지 않음 (로그인 유지 쿠키에 관리자 권한이 남지 않도록)
    keep={k:session[k] for k in ('voter','utm','ad_day') if k in session}  # 광고 효과용 첫 방문 경로는 이어 감
    session.clear();session.update(keep)
    session['uid']=user['id'];session['uv']=user['session_ver'];session.permanent=bool(remember)
    g.signed_in=True  # 다른 사이트(소보루↔소비자고발제보센터)도 같이 로그인 (crosslogin.py)

def nickname_error(db,nick):
    # 닉네임 규칙 (아이디 가입·카카오 가입 공통). 문제가 없으면 ''
    if not 2<=len(nick)<=12 or not re.match(r'^[0-9A-Za-z가-힣_]+$',nick):return ui_text('msg.m22','닉네임은 한글·영문·숫자로 2~12자로 정해 주세요.')
    if nick in ('운영자','관리자','탈퇴한회원') or '운영' in nick or '관리자' in nick:return ui_text('msg.m23','사용할 수 없는 닉네임이에요.')
    if db.execute('SELECT 1 FROM users WHERE nickname=?',(nick,)).fetchone():return ui_text('msg.m26','이미 쓰고 있는 닉네임이에요.')
    return ''
def phone_error(phone):
    return '' if phone else ui_text('msg.phone_bad','휴대폰 번호를 확인해 주세요. (예: 010-1234-5678)')
@app.route('/signup',methods=['GET','POST'])
def signup():
    if g.user:return redirect(url_for('mypage'))
    if request.method=='GET':return render_template('signup.html',enabled=members_enabled())
    if not members_enabled():abort(503,description='회원가입을 준비하고 있어요.')
    if request.form.get('website'):abort(400)
    f={k:request.form.get(k,'').strip() for k in ('login_id','nickname','email')}
    f['login_id']=f['login_id'].lower();pw=request.form.get('password','');pw2=request.form.get('password2','')
    f['phone']=members.kr_phone(request.form.get('phone',''))  # 휴대폰 번호 (필수, 비공개: 본인 확인·연락용)
    errors=[]
    if not all(request.form.get(k) for k in ('agree_terms','agree_privacy','agree_age')):errors.append(ui_text('msg.m17','필수 동의 항목을 모두 확인해 주세요.'))
    if not LOGIN_ID_RE.match(f['login_id']):errors.append(ui_text('msg.m18','아이디는 영문 소문자·숫자·밑줄(_)로 4~20자로 정해 주세요.'))
    if not (8<=len(pw)<=64 and re.search(r'[A-Za-z]',pw) and re.search(r'\d',pw)):errors.append(ui_text('msg.m19','비밀번호는 영문과 숫자를 섞어 8자 이상으로 정해 주세요.'))
    elif 'password2' in request.form and pw!=pw2:errors.append(ui_text('msg.m20','비밀번호 확인이 일치하지 않아요.'))  # 가입 화면은 확인 칸 대신 '보기' 버튼 (운영자 2026-10-29, 토스처럼)
    elif f['login_id'] and f['login_id'] in pw.lower():errors.append(ui_text('msg.m21','비밀번호에 아이디를 넣지 말아 주세요.'))
    if phone_error(f['phone']):errors.append(phone_error(f['phone']))
    if f['email'] and (len(f['email'])>120 or not MEMBER_EMAIL_RE.match(f['email'])):errors.append(ui_text('msg.m24','이메일 주소를 확인해 주세요.'))
    with conn() as db:
        if nickname_error(db,f['nickname']):errors.append(nickname_error(db,f['nickname']))
        if not errors:
            if db.execute('SELECT 1 FROM users WHERE login_id=?',(f['login_id'],)).fetchone():errors.append(ui_text('msg.m25','이미 쓰고 있는 아이디예요.'))
            if f['email'] and db.execute('SELECT 1 FROM users WHERE email=? COLLATE NOCASE',(f['email'],)).fetchone():errors.append(ui_text('msg.email_taken','이미 가입한 이메일이에요. 그 계정으로 로그인해 주세요.'))
        if not errors:
            hour_ago=(datetime.datetime.now()-datetime.timedelta(hours=1)).isoformat(timespec='seconds')
            if db.execute('SELECT COUNT(*) FROM users WHERE ip_hash=? AND created>=?',(ip_hash(),hour_ago)).fetchone()[0]>=3:errors.append(ui_text('msg.m27','잠시 후 다시 가입해 주세요.'))
        if errors:
            for e in errors:flash(e)
            return render_template('signup.html',enabled=True),400
        cur=db.execute('INSERT INTO users(login_id,pw_hash,nickname,email,terms_version,agreed_at,ip_hash,created,phone) VALUES(?,?,?,?,?,?,?,?,?)',(f['login_id'],generate_password_hash(pw),f['nickname'],f['email'],TERMS_VERSION,now(),ip_hash(),now(),f['phone']))
        user=db.execute('SELECT * FROM users WHERE id=?',(cur.lastrowid,)).fetchone()
        ad_event('signup',db)
    sign_in(user,False)
    if request.form.get('agree_letter') and user['email'] and 'soboru_letter' in app.extensions:app.extensions['soboru_letter']['join'](user['email'],False)  # [선택] 레터 받기
    flash(user['nickname']+ui_text('msg.welcome','님, 가입을 환영해요!'))
    return redirect(safe_next('mypage'))

@app.route('/login',methods=['GET','POST'])
def login():
    if g.user:return redirect(safe_next())
    if request.method=='GET':return render_template('login.html',enabled=members_enabled())
    if not members_enabled():abort(503)
    login_id=request.form.get('login_id','').strip().lower()[:120];pw=request.form.get('password','')
    fail=ui_text('msg.m30b','아이디(이메일) 또는 비밀번호가 맞지 않아요.')
    if too_many_attempts('member'):
        flash(ui_text('msg.m28','로그인 시도가 너무 많아요. 10분 뒤 다시 시도해 주세요.'));return render_template('login.html',enabled=True),429
    with conn() as db:
        user=db.execute('SELECT * FROM users WHERE login_id=?',(login_id,)).fetchone()
        if not user and '@' in login_id:
            # 이메일로 로그인: 그 이메일을 쓰는 회원이 딱 한 명일 때만 (예전에 같은 이메일을 넣은 회원이 여럿이면 아이디로)
            same=db.execute("SELECT * FROM users WHERE email=? COLLATE NOCASE AND email!='' LIMIT 2",(login_id,)).fetchall()
            user=same[0] if len(same)==1 else None
        if user and user['locked_until'] and user['locked_until']>now():
            flash(ui_text('msg.locked','비밀번호를 여러 번 틀려 잠시 잠겼어요. 10분 뒤 다시 시도해 주세요.'));return render_template('login.html',enabled=True),429
        if not user or not user['pw_hash'] or not check_password_hash(user['pw_hash'],pw):
            if user and user['pw_hash']:
                failed=user['failed']+1
                lock=(datetime.datetime.now()+datetime.timedelta(minutes=LOGIN_LOCK_MINUTES)).isoformat(timespec='seconds') if failed>=LOGIN_LOCK_FAILS else ''
                db.execute('UPDATE users SET failed=?,locked_until=? WHERE id=?',(0 if lock else failed,lock,user['id']))
            failed_login=True
        else:failed_login=False
        if not failed_login and user['status']!='active':
            flash(ui_text('msg.m29','이용이 제한된 계정이에요. 운영자에게 문의해 주세요.'));return render_template('login.html',enabled=True),403
        if not failed_login:db.execute("UPDATE users SET failed=0,locked_until='',last_login=? WHERE id=?",(now(),user['id']))
    if failed_login:
        note_attempt('member');flash(fail);return render_template('login.html',enabled=True),401
    sign_in(user,request.form.get('remember'))
    return redirect(safe_next())

@app.route('/account/help')
def account_help():return render_template('account_help.html')

@app.route('/logout',methods=['POST'])
def member_logout():
    session.pop('uid',None);session.pop('uv',None);session.pop('case_id',None);g.signed_out=True
    pass  # 운영자 2026-11-03: 로그아웃 안내는 띄우지 않음
    return redirect(url_for('home'))

@app.route('/me')
@member_only
def mypage():
    with conn() as db:
        cases=db.execute('SELECT id,receipt,category,company,subject,status,created,public_consent,published,reviewed_at,forwarded_at,seen_at,confirmed_at FROM cases WHERE user_id=? ORDER BY id DESC LIMIT 100',(g.user['id'],)).fetchall()
        posts=db.execute('SELECT id,category,title,likes,comments,created,hidden FROM posts WHERE user_id=? ORDER BY id DESC LIMIT 50',(g.user['id'],)).fetchall()
        comment_count=db.execute('SELECT COUNT(*) FROM comments WHERE user_id=?',(g.user['id'],)).fetchone()[0]
        membership=membership_of(db,g.user['id'])
        blocks=db.execute('SELECT b.blocked,b.created,u.nickname FROM user_blocks b LEFT JOIN users u ON u.id=b.blocked WHERE b.blocker=? ORDER BY b.created DESC',(g.user['id'],)).fetchall()
    return render_template('mypage.html',cases=cases,posts=posts,comment_count=comment_count,methods=login_methods(g.user),membership=membership,blocks=blocks)

@app.route('/me/case/<int:case_id>')
@member_only
def my_case(case_id):
    with conn() as db:
        if not db.execute('SELECT 1 FROM cases WHERE id=? AND user_id=?',(case_id,g.user['id'])).fetchone():abort(404)
    session['case_id']=case_id
    return redirect(url_for('case_detail'))

@app.route('/me/edit',methods=['POST'])
@member_only
def mypage_edit():
    action=request.form.get('action')
    with conn() as db:
        if action=='email':
            email=request.form.get('email','').strip()
            if email and (len(email)>120 or not MEMBER_EMAIL_RE.match(email)):flash(ui_text('msg.m32','이메일 주소를 확인해 주세요.'))
            elif email and db.execute('SELECT 1 FROM users WHERE email=? COLLATE NOCASE AND id!=?',(email,g.user['id'])).fetchone():flash(ui_text('msg.email_taken2','다른 회원이 쓰고 있는 이메일이에요.'))
            else:db.execute("UPDATE users SET email=?,email_verified_at=CASE WHEN email=? COLLATE NOCASE THEN email_verified_at ELSE '' END WHERE id=?",(email,email,g.user['id']));flash(ui_text('msg.m37','이메일을 저장했어요.') if email else ui_text('msg.m38','이메일을 지웠어요.'))
        elif action=='profile':  # 제보자 정보 (실명·휴대전화). 공개되지 않고 제보 양식 자동 입력에만 씀
            real=request.form.get('real_name','').strip();phone=request.form.get('phone','').strip()
            if len(real)>40 or (phone and not PHONE_INPUT.match(phone)):flash(ui_text('msg.report_phone','전화번호를 확인해 주세요.'))
            else:db.execute('UPDATE users SET real_name=?,phone=? WHERE id=?',(real,phone,g.user['id']));flash(ui_text('msg.profile_saved','제보자 정보를 저장했어요.'))
        elif action=='nickname':
            nick=request.form.get('nickname','').strip()
            if not 2<=len(nick)<=12 or not re.match(r'^[0-9A-Za-z가-힣_]+$',nick):flash(ui_text('msg.m22','닉네임은 한글·영문·숫자로 2~12자로 정해 주세요.'))
            elif nick in ('운영자','관리자','탈퇴한회원') or '운영' in nick or '관리자' in nick:flash(ui_text('msg.m23','사용할 수 없는 닉네임이에요.'))
            elif db.execute('SELECT 1 FROM users WHERE nickname=? AND id!=?',(nick,g.user['id'])).fetchone():flash(ui_text('msg.m26','이미 쓰고 있는 닉네임이에요.'))
            else:db.execute('UPDATE users SET nickname=? WHERE id=?',(nick,g.user['id']));flash(ui_text('msg.nick_saved','닉네임을 바꿨어요. 앞으로 쓰는 글부터 적용돼요.'))
        elif action=='password':
            cur_pw=request.form.get('current','');pw=request.form.get('password','');pw2=request.form.get('password2','')
            if g.user['pw_hash'] and not check_password_hash(g.user['pw_hash'],cur_pw):flash(ui_text('msg.m33','지금 비밀번호가 맞지 않아요.'))
            elif not (8<=len(pw)<=64 and re.search(r'[A-Za-z]',pw) and re.search(r'\d',pw)):flash(ui_text('msg.m34','새 비밀번호는 영문과 숫자를 섞어 8자 이상으로 정해 주세요.'))
            elif pw!=pw2:flash(ui_text('msg.m35','새 비밀번호 확인이 일치하지 않아요.'))
            else:
                # 다른 기기에 남은 로그인은 끊고, 지금 화면은 그대로 로그인 유지.
                db.execute('UPDATE users SET pw_hash=?,session_ver=session_ver+1 WHERE id=?',(generate_password_hash(pw),g.user['id']))
                session['uv']=g.user['session_ver']+1;flash(ui_text('msg.m36','비밀번호를 바꿨어요. 다른 기기에서는 다시 로그인해야 해요.'))
        else:abort(400)
    return redirect(url_for('mypage')+'#settings')

@app.route('/me/withdraw',methods=['POST'])
@member_only
def withdraw():
    if (g.user['pw_hash'] and not check_password_hash(g.user['pw_hash'],request.form.get('password',''))) or not request.form.get('confirm'):
        flash(ui_text('msg.m39','비밀번호와 탈퇴 확인을 다시 확인해 주세요.'));return redirect(url_for('mypage')+'#withdraw')
    with conn() as db:delete_member(db,g.user['id'],bool(request.form.get('delete_posts')))
    session.pop('uid',None);session.pop('uv',None);session.pop('case_id',None)
    flash(ui_text('msg.m40','탈퇴를 마쳤어요. 그동안 함께해 주셔서 고마워요.'))
    return redirect(url_for('home'))

MEMBER_DELETE_HOOKS=[]
def delete_member(db,uid,delete_posts):
    # 회원 정보는 바로 지움. 제보는 휴대폰 번호·조회 비밀번호로 계속 확인할 수 있도록 회원 연결만 끊음.
    if delete_posts:
        for r in db.execute('SELECT id FROM comments WHERE user_id=?',(uid,)).fetchall():delete_board_item(db,'c',r['id'])
        for r in db.execute('SELECT id FROM posts WHERE user_id=?',(uid,)).fetchall():delete_board_item(db,'p',r['id'])
    else:
        for table in ('posts','comments'):db.execute(f"UPDATE {table} SET user_id=NULL,nickname='탈퇴한 회원' WHERE user_id=?",(uid,))
    db.execute('DELETE FROM board_votes WHERE voter=?',(hashlib.sha256(('member:%d'%uid).encode()).hexdigest(),))
    db.execute('UPDATE cases SET user_id=NULL WHERE user_id=?',(uid,))
    db.execute('DELETE FROM user_blocks WHERE blocker=? OR blocked=?',(uid,uid))
    delete_member_extras(db,uid);delete_app_extras(db,uid)  # 소셜 연결·기업 소속 신청 / 알림·푸시 구독
    for hook in MEMBER_DELETE_HOOKS:hook(db,uid)  # 소보루 이웃 프로필·구독·담아 둔 글 (soboru_people.py)
    db.execute('DELETE FROM users WHERE id=?',(uid,))

# ---- 회원 차단 (게시판 글·댓글의 '이 사용자 차단') ----------------------------------
@app.route('/board/block/<kind>/<int:item_id>',methods=['POST'])
@member_only
def board_block(kind,item_id):
    # 글·댓글을 쓴 회원을 차단: 그 회원의 글·댓글이 나에게만 안 보임. 손님 글은 회원이 아니라 차단할 수 없음
    if kind not in ('p','c'):abort(404)
    with conn() as db:
        item=db.execute('SELECT * FROM %s WHERE id=?'%('posts' if kind=='p' else 'comments'),(item_id,)).fetchone()
        if not item or not item['user_id']:abort(404)
        post_id=item_id if kind=='p' else item['post_id']
        if item['user_id']==g.user['id']:flash(ui_text('msg.block_self','내 글은 차단할 수 없어요.'));return redirect(url_for('board_post',post_id=post_id))
        db.execute('INSERT OR IGNORE INTO user_blocks(blocker,blocked,created) VALUES(?,?,?)',(g.user['id'],item['user_id'],now()))
    flash(ui_text('msg.blocked','차단했어요. 이제 이 사용자의 글과 댓글이 보이지 않아요. 내 정보에서 풀 수 있어요.'))
    return redirect(url_for('board') if kind=='p' else url_for('board_post',post_id=post_id)+'#comments')

@app.route('/me/blocks/<int:uid>/remove',methods=['POST'])
@member_only
def unblock_user(uid):
    with conn() as db:db.execute('DELETE FROM user_blocks WHERE blocker=? AND blocked=?',(g.user['id'],uid))
    flash(ui_text('msg.unblocked','차단을 풀었어요.'))
    nxt=request.form.get('next','')
    return redirect(nxt if nxt.startswith('/board/') and '//' not in nxt else url_for('mypage')+'#blocked')

@app.route('/admin/members',methods=['GET','POST'])
@admin_only
def admin_members():
    with conn() as db:
        if request.method=='POST':
            if request.form.get('action') in ('m_approve','m_reject'):
                flash(admin_membership_action(db,request.form));return redirect(url_for('admin_members')+'#memberships')
            uid=request.form.get('id',type=int);action=request.form.get('action')
            if not uid or action not in ('suspend','restore','delete'):abort(400)
            if not db.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone():abort(404)
            if action=='delete':delete_member(db,uid,bool(request.form.get('delete_posts')))
            else:db.execute('UPDATE users SET status=?,session_ver=session_ver+1 WHERE id=?',('suspended' if action=='suspend' else 'active',uid))
            flash({'suspend':'이용을 정지했어요.','restore':'정지를 풀었어요.','delete':'회원을 삭제했어요.'}[action])
            return redirect(url_for('admin_members',q=request.args.get('q','')))
        q=request.args.get('q','').strip()[:40]
        like='%'+q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%'
        members=db.execute("""SELECT u.id,u.login_id,u.nickname,u.real_name,u.email,u.status,u.created,u.last_login,u.kind,u.pw_hash!='' AS has_pw,
            (SELECT group_concat(provider) FROM user_identities WHERE user_id=u.id) AS providers,
            (SELECT COUNT(*) FROM cases WHERE user_id=u.id) AS n_cases,(SELECT COUNT(*) FROM posts WHERE user_id=u.id) AS n_posts
            FROM users u WHERE u.login_id LIKE ? ESCAPE '\\' OR u.nickname LIKE ? ESCAPE '\\' ORDER BY u.id DESC LIMIT 300""",(like,like)).fetchall()
        total=db.execute('SELECT COUNT(*) FROM users').fetchone()[0]
        memberships=admin_memberships(db)
    return render_template('admin_members.html',members=members,q=q,total=total,memberships=memberships)

# ---- 직원 제보 관리 / 관리자 홈 --------------------------------------------
# 관리자(대표): 사이트 문구·항목·회원·게시판·직원 계정을 관리하고, 제보 관리 화면도 볼 수 있음.
# 직원: 관리자가 만든 개인 계정으로 /staff 에 로그인해 제보만 확인·처리. 사이트 설정은 볼 수 없음.
STAFF_PAGE_SIZE=30
with conn() as db:
    db.execute('''CREATE TABLE IF NOT EXISTS staff(id INTEGER PRIMARY KEY,login_id TEXT NOT NULL UNIQUE COLLATE NOCASE,name TEXT NOT NULL,pw_hash TEXT NOT NULL,active INTEGER NOT NULL DEFAULT 1,session_ver INTEGER NOT NULL DEFAULT 1,failed INTEGER NOT NULL DEFAULT 0,locked_until TEXT NOT NULL DEFAULT '',last_login TEXT NOT NULL DEFAULT '',created TEXT NOT NULL)''')
    db.execute('CREATE TABLE IF NOT EXISTS case_log(id INTEGER PRIMARY KEY,case_id INTEGER NOT NULL,actor TEXT NOT NULL,action TEXT NOT NULL,created TEXT NOT NULL)')
    db.execute('CREATE INDEX IF NOT EXISTS case_log_case ON case_log(case_id)')
    if 'author' not in {r['name'] for r in db.execute('PRAGMA table_info(internal_notes)')}:db.execute("ALTER TABLE internal_notes ADD COLUMN author TEXT NOT NULL DEFAULT ''")

@app.before_request
def load_staff():
    g.staff=None
    sid=session.get('staff_id')
    if not sid:return
    with conn() as db:member=db.execute('SELECT * FROM staff WHERE id=?',(sid,)).fetchone()
    if not member or not member['active'] or member['session_ver']!=session.get('staff_v'):
        session.pop('staff_id',None);session.pop('staff_v',None);return
    g.staff=member

# 제보 처리 화면은 두 곳에 따로 있음. 같은 기능이지만 주소·화면 틀·로그인이 완전히 분리됨.
#  - 기자실 /reporter : 소보루 기자 계정 전용. 관리자 로그인으로는 못 들어오고, 관리자 메뉴도 없음.
#  - 관리자 /admin/reports : 대표 전용. 관리자 화면 안의 한 메뉴.
AREAS={
    'reporter':{'layout':'reporter_base.html','list':'reporter_home','case':'reporter_case','file':'reporter_file','invite':'reporter_invite'},
    'admin':{'layout':'console.html','list':'admin_reports','case':'admin_report','file':'admin_file','invite':'admin_invite'},
}
def actor_name():
    if not has_request_context():return '자동'  # 접수 뒤 따로 도는 AI 작업 (요청 밖이라 g를 쓸 수 없음)
    return g.staff['name'] if g.get('area')=='reporter' and g.get('staff') else '대표'
def staff_sender():return g.staff['name'] if g.get('area')=='reporter' and g.get('staff') else ''  # 제보자에게 보이는 보낸 담당자
def reporter_only(f):
    @functools.wraps(f)
    def wrapped(*a,**kw):
        if not g.get('staff'):return redirect(url_for('reporter_login',next=request.full_path.rstrip('?')))
        g.area='reporter'
        return f(*a,**kw)
    return wrapped
def admin_area(f):
    @functools.wraps(f)
    def wrapped(*a,**kw):
        g.area='admin'
        return f(*a,**kw)
    return admin_only(wrapped)
def log_case(db,case_id,action):
    db.execute('INSERT INTO case_log(case_id,actor,action,created) VALUES(?,?,?,?)',(case_id,actor_name(),action,now()))
def strong_password(pw):return 8<=len(pw)<=64 and re.search(r'[A-Za-z]',pw) and re.search(r'\d',pw)

def set_review(db,case,review,note=''):
    """검토 결과 저장 (제보 화면 한 건·목록 일괄 처리 같이 씀). 사유는 중복·제외일 때만 받음 (관리자 내부 기록용). 정상·미검토로 바꿔도 예전 사유는 지우지 않음"""
    case_id=case['id']
    if review in jebo.NOT_VALID:db.execute('UPDATE cases SET review=?,review_note=? WHERE id=?',(review,(note or '').strip()[:500],case_id))
    else:db.execute('UPDATE cases SET review=? WHERE id=?',(review,case_id))
    if review in jebo.NOT_VALID and case['published']:db.execute('UPDATE cases SET published=0 WHERE id=?',(case_id,));log_case(db,case_id,'비공개로 전환')
    if review!=case['review']:log_case(db,case_id,f"검토 결과: {jebo.REVIEWS[case['review']]} → {jebo.REVIEWS[review]}")
    if review=='ok' and case['status']=='접수':set_status(db,case,'검토 중')  # 정상으로 승인하면 '접수'에서 '검토'로 (운영자 2026-11-13)
def reporter_replied(db,case,body,title='제보자 메시지'):
    # 운영자 2026-11-23: 제보자가 답글을 남기면 관리자 목록에 '새 답글' 표시 + 운영 알림(메일·텔레그램)
    db.execute('UPDATE cases SET reply_unread=? WHERE id=?',(now(),case['id']))
    ops_admin_alert(case,'admin_reply',title,[f"■ 업체: {case['company']}",f"■ 제목: {case['subject'][:80]}",f"■ 내용: {notify.short(body,200)}"])
WAIT_STATUS='기업 답변 대기'
def set_status(db,case,status):
    """진행 단계 바꾸기 (제보 화면 저장·목록 일괄 처리·줄마다 고르기). 제보자 화면 단계가 바뀔 때만 알림. 관리자에게 보일 문구를 돌려줌.
    운영자 2026-11-23: 단계만 바꿈. 기업에 자동으로 보내지 않음 (관리자가 '기업 안내'에서 승인해야 나감. 기자가 직접 전화로 전할 수도 있음)"""
    if status==case['status']:return ''
    if case['review']=='' and stage_of(status)>=stage_of(WAIT_STATUS):set_review(db,case,'ok')  # 운영자 2026-11-23: 기업 전달 뒤 단계로 바꾸면 검토도 끝난 것으로 ('검토해 주세요'가 다시 뜨지 않게)
    db.execute('UPDATE cases SET status=? WHERE id=?',(status,case['id']))
    log_case(db,case['id'],f"진행 단계 변경: {stage_names()[stage_of(case['status'])-1]} → {stage_names()[stage_of(status)-1]}")
    if status!='접수':jebo.mark(db,case['id'],'reviewed_at')  # 운영자 2026-11-23: 손으로 단계를 바꿀 땐 제보자에게 알리지 않음
    if status=='종결':jebo.mark(db,case['id'],'closed_at')
    if status==WAIT_STATUS and not case['forwarded_at']:return "단계를 '기업 전달'로 바꿨어요. 기업에 안내를 보내려면 '기업 안내'에서 승인해 주세요."
    return ''
BULK_ACTS={'ok':'승인','forward':'기업에 안내 보내기','duplicate':'중복으로 처리','rejected':'제외로 처리'}

def reports_list():
    ep=AREAS[g.area]
    status=request.args.get('status','');q=request.args.get('q','').strip()[:60];mine=request.args.get('mine')=='1' and g.area=='reporter'
    review=request.args.get('review','');review=review if review in jebo.REVIEW_KEYS else ''
    sort='new_first' if request.args.get('sort')=='new_first' else ''
    page=max(1,request.args.get('page',1,type=int))
    where=['1=1'];args=[]
    if review:where.append('review=?');args.append(jebo.REVIEW_KEYS[review])
    if status in STAGE_STATUS:
        where.append('status=?');args.append(status)
    else:status=''
    if q:
        like='%'+q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%'
        where.append("(receipt LIKE ? ESCAPE '\\' OR subject LIKE ? ESCAPE '\\' OR company LIKE ? ESCAPE '\\')");args+=[like,like,like]
    if mine:where.append('assignee=?');args.append(g.staff['name'])
    track=request.args.get('track','');track=track if track in ('story','auto','none') else ''
    if track=='none':where.append("id NOT IN (SELECT case_id FROM case_triage WHERE track!='')")
    elif track:where.append('id IN (SELECT case_id FROM case_triage WHERE track=?)');args.append(track)
    assignee=request.args.get('assignee','').strip()[:80]  # 담당자별 몰아 보기 ('-'는 미배정)
    if assignee=='-':where.append("COALESCE(assignee,'')=''")
    elif assignee:where.append('assignee=?');args.append(assignee)
    due='over' if request.args.get('due')=='over' and g.area=='admin' else ''
    reply='1' if request.args.get('reply')=='1' else ''
    if reply:where.append("COALESCE(reply_unread,'')!=''")
    answered='1' if request.args.get('answered')=='1' else ''  # 운영자 2026-11-23: 대시보드 '기업 답변 받음'을 누르면 그 제보들
    if answered:where.append("id IN (SELECT case_id FROM messages WHERE author='기업 답변')")
    articled='1' if request.args.get('articled')=='1' else ''  # 운영자 2026-11-29: 기사화한 제보만
    if articled:where.append("COALESCE(articled_at,'')!=''")
    if due:
        with conn() as db:over=ops_overdue_ids(db)
        where.append('id IN (%s)'%(','.join(str(int(i)) for i in over) or '0'))
    cond=' AND '.join(where)
    view='contact' if request.args.get('view')=='contact' and g.area=='admin' else ''
    with conn() as db:
        need=ops_contact_needed(db) if g.area=='admin' else []
        staff_names=[r['name'] for r in db.execute('SELECT name FROM staff WHERE active=1 ORDER BY name')] if g.area=='admin' else []
        counts={}
        for r in db.execute('SELECT status,COUNT(*) AS n FROM cases GROUP BY status'):counts[STAGE_STATUS[stage_of(r['status'])-1]]=counts.get(STAGE_STATUS[stage_of(r['status'])-1],0)+r['n']  # 모르는 값은 접수로 셈
        total=db.execute('SELECT COUNT(*) FROM cases WHERE '+cond,args).fetchone()[0]
        # 검토 결과별 개수는 단계·검색 조건을 뺀 전체 기준
        review_counts={r['review']:r['n'] for r in db.execute('SELECT review,COUNT(*) AS n FROM cases GROUP BY review')}
        legacy_pending=db.execute('SELECT COUNT(*) FROM cases WHERE '+LEGACY_PENDING).fetchone()[0] if g.area=='admin' else 0
        order="CASE WHEN review='' THEN 0 ELSE 1 END,id DESC" if sort else 'id DESC'
        cases=db.execute('SELECT id,receipt,industry,category,company,subject,status,created,assignee,public_consent,published,share_company,review,reply_unread,articled_at FROM cases WHERE '+cond+' ORDER BY '+order+' LIMIT ? OFFSET ?',args+[STAFF_PAGE_SIZE,(page-1)*STAFF_PAGE_SIZE]).fetchall()
        track_counts=triage_counts(db);track_of=triage_rows(db,[c['id'] for c in cases])
        assignee_counts=db.execute("SELECT COALESCE(assignee,'') AS name,COUNT(*) AS n FROM cases GROUP BY 1 ORDER BY name=''").fetchall()
        clocks=ops_answer_clocks(db,[c['id'] for c in cases]) if g.area=='admin' else {}
        n_over=len(ops_overdue_ids(db)) if g.area=='admin' else 0
        n_reply=db.execute("SELECT COUNT(*) FROM cases WHERE COALESCE(reply_unread,'')!=''").fetchone()[0]
        n_articled=db.execute("SELECT COUNT(*) FROM cases WHERE COALESCE(articled_at,'')!=''").fetchone()[0]
    return render_template('reports_list.html',articled=articled,n_articled=n_articled,answered=answered,reply=reply,n_reply=n_reply,due=due,clocks=clocks,n_over=n_over,layout=ep['layout'],ep=ep,cases=cases,counts=counts,all_count=sum(counts.values()),status=status,q=q,mine=bool(mine),page=page,pages=max(1,-(-total//STAFF_PAGE_SIZE)),total=total,
                           review=review,sort=sort,review_counts={k:review_counts.get(v,0) for k,v in jebo.REVIEW_KEYS.items()},reviews=jebo.REVIEWS,review_keys=jebo.REVIEW_KEYS,legacy_pending=legacy_pending,
                           track=track,track_counts=track_counts,track_of=track_of,assignee=assignee,assignee_counts=assignee_counts,view=view,need=need,need_cases=sum(len(c) for _,c in need),staff_names=staff_names,statuses=STATUSES)

def report_detail(case_id):
    ep=AREAS[g.area]
    with conn() as db:
        case=db.execute('SELECT * FROM cases WHERE id=?',(case_id,)).fetchone()
        if not case:abort(404)
        if request.method=='GET' and case['reply_unread']:db.execute("UPDATE cases SET reply_unread='' WHERE id=?",(case_id,))  # 열어 보면 '새 답글' 표시를 뗌
        if request.method=='POST':
            form=request.form.get('form','settings')
            if form=='delete':
                # 대표(관리자)만: 제보와 딸린 기록·첨부파일을 모두 지움. 되돌릴 수 없음.
                if g.area!='admin' or request.form.get('confirm')!='1':abort(400)
                delete_case_rows(db,case_id);db.commit()
                flash(f"제보 {case['receipt']}를 삭제했어요.");return redirect(url_for(ep['list']))
            if form=='settings':
                status=request.form.get('status','')
                dup_msg=''
                if status=='dup':
                    # 운영자 2026-11-17: 진행 단계에서 바로 '중복 반려' (검토 결과 중복 + 비공개 + 종결로 정리. 제보자 알림 없음)
                    if case['review']!='duplicate':set_review(db,case,'duplicate','진행 단계에서 중복 반려');dup_msg='중복으로 반려했어요. 공개 목록과 처리 단계에서 빠져요.'
                    case=db.execute('SELECT * FROM cases WHERE id=?',(case_id,)).fetchone();status=STATUSES[-1]
                elif case['review']=='duplicate' and status in STATUSES:
                    set_review(db,case,'');dup_msg="중복 반려를 풀었어요. 검토 결과는 '승인 전'이에요."
                    case=db.execute('SELECT * FROM cases WHERE id=?',(case_id,)).fetchone()
                if status not in STATUSES:abort(400)
                assignee=request.form.get('assignee',case['assignee'] or '').strip()[:80]
                published=int(bool(request.form.get('published'))) if case['public_consent'] and case['review'] not in jebo.NOT_VALID else 0
                title_hidden=0  # 목록 제목·업체명은 늘 보임 (예전 '숨김' 설정은 쓰지 않음)
                db.execute('UPDATE cases SET assignee=?,published=?,title_hidden=? WHERE id=?',(assignee,published,title_hidden,case_id))
                co_hidden=int(bool(request.form.get('company_hidden')))
                if co_hidden!=case['company_hidden']:db.execute('UPDATE cases SET company_hidden=? WHERE id=?',(co_hidden,case_id));log_case(db,case_id,'공개 화면에서 업체명 숨김' if co_hidden else '공개 화면에 업체명 표시')
                if published:art_later(case_id)
                if not published and title_hidden!=case['title_hidden']:log_case(db,case_id,'목록에서 제목·업체명 숨김' if title_hidden else '목록에 제목·업체명 표시')
                st_msg=set_status(db,case,status)  # '기업 전달'이면 기업에 자동으로 보냄
                if assignee!=(case['assignee'] or ''):log_case(db,case_id,f"담당 기자: {assignee or '미배정'}")
                if case['public_consent'] and published!=case['published']:log_case(db,case_id,'공개로 전환' if published else '비공개로 전환')
                flash(dup_msg or '저장했어요.'+(' '+st_msg if st_msg else ''))
            elif form=='publish_review':
                # 공개 심사: 공개용 글을 다듬고(개인정보·비방 표현 정리) 승인하거나 비공개로 둠. 원문은 그대로 보관.
                fields={k:request.form.get(k,'').strip() for k in ('public_subject','public_body','public_request')}
                if any(len(fields[k])>n for k,n in (('public_subject',160),('public_body',6000),('public_request',3000))):abort(400)
                decision=request.form.get('decision','save')
                if decision not in ('save','approve','hold'):abort(400)
                if decision=='approve' and not case['public_consent']:abort(400)
                db.execute('UPDATE cases SET public_subject=?,public_body=?,public_request=? WHERE id=?',(fields['public_subject'],fields['public_body'],fields['public_request'],case_id))
                if (fields['public_subject'],fields['public_body'],fields['public_request'])!=(case['public_subject'],case['public_body'],case['public_request']):log_case(db,case_id,'공개용 글 수정')
                if decision=='approve':
                    if case['review'] in jebo.NOT_VALID:flash('중복·제외로 처리한 제보는 게시할 수 없어요. 검토 결과를 먼저 바꿔 주세요.');return redirect(url_for(ep['case'],case_id=case_id)+'#publish_review')
                    db.execute('UPDATE cases SET published=1 WHERE id=?',(case_id,));art_later(case_id)
                    if not case['published']:log_case(db,case_id,'다시 게시')
                    flash('저장했어요. 목록과 기업 페이지에 보여요.' if case['published'] else '다시 게시했어요. 목록과 기업 페이지에 보여요.')
                elif decision=='hold':
                    db.execute('UPDATE cases SET published=0 WHERE id=?',(case_id,));jebo.mark(db,case_id,'reviewed_at')
                    if case['published']:log_case(db,case_id,'게시 중단 (비공개로 전환)')
                    flash('게시를 내렸어요. 외부에는 내용이 보이지 않아요.')
                else:flash('공개용 글을 저장했어요.')
            elif form=='review':
                review=request.form.get('review','')
                if review not in jebo.REVIEWS:abort(400)
                set_review(db,case,review,request.form.get('review_note',''))
                flash(f"검토 결과를 '{jebo.REVIEWS[review]}'(으)로 저장했어요."+(' 공개 목록에서 빠져요.' if review in jebo.NOT_VALID else ''))
            elif form=='company_new':
                # 제보에 적힌 이름으로 기업을 등록 (가입하지 않은 기업). 이름이 같은 기업이 있으면 그 기업에 연결.
                name=(request.form.get('name','') or case['company']).strip()[:120]
                if not norm_company(name):abort(400)
                found=pick_company(db,None,name)
                if not found:
                    cid=db.execute("INSERT INTO companies(name,biz_no,status,contact_name,contact_phone,contact_email,created) VALUES(?,?,'listed','','','',?)",(name,'',now())).lastrowid
                    found=db.execute('SELECT * FROM companies WHERE id=?',(cid,)).fetchone()
                db.execute('UPDATE cases SET company_id=? WHERE id=?',(found['id'],case_id));log_case(db,case_id,f"기업 연결: {found['name']}")
                flash(f"{found['name']}에 연결했어요.")
            elif form=='company_rename':
                # 운영자 2026-11-15: 자동 저장된 기업 이름 고치기. 같은 이름 기업이 따로 있으면 그쪽으로 연결(중복 저장 금지)
                name=re.sub(r'\s+',' ',request.form.get('name','')).strip()[:120]
                linked=db.execute("SELECT * FROM companies WHERE id=? AND status IN ('active','listed')",(case['company_id'],)).fetchone() if case['company_id'] else None
                if not linked or len(norm_company(name))<2:abort(400)
                other=pick_company(db,None,name)
                if other and other['id']!=linked['id']:
                    db.execute('UPDATE cases SET company=?,company_id=? WHERE id=?',(name,other['id'],case_id));log_case(db,case_id,f"기업 연결: {other['name']} (이름 고침)")
                    flash(f"같은 이름의 기업이 있어서 {other['name']}에 연결했어요.")
                elif name!=linked['name']:
                    old=linked['name'];names=[a.strip() for a in (linked['aliases'] or '').split(',') if a.strip() and norm_company(a)!=norm_company(name)]
                    if norm_company(old)!=norm_company(name) and old not in names:names.append(old)
                    db.execute('UPDATE companies SET name=?,aliases=? WHERE id=?',(name,', '.join(names)[:300],linked['id']))
                    db.execute('UPDATE cases SET company=? WHERE id=?',(name,case_id));log_case(db,case_id,f"기업 이름 고침: {old} → {name}")
                    flash(f"기업 이름을 {name}(으)로 고쳤어요.")
            elif form=='forward':
                # 가입한 기업 담당자 화면에 보내기 (기업 전달 동의가 있는 제보만)
                linked=db.execute("SELECT * FROM companies WHERE id=? AND status='active'",(case['company_id'],)).fetchone() if case['company_id'] else None
                if not linked or not case['share_company']:abort(400)
                jebo.mark(db,case_id,'forwarded_at');log_case(db,case_id,f"기업 담당자 화면에 전달: {linked['name']}")
                ops_member_alert(db,db.execute('SELECT * FROM cases WHERE id=?',(case_id,)).fetchone(),'company_new')
                flash(f"{linked['name']} 담당자 화면에 보냈어요.")
            elif form=='note':
                note=request.form.get('internal_note','').strip()
                if not note or len(note)>3000:abort(400)
                db.execute('INSERT INTO internal_notes(case_id,note,created,author) VALUES(?,?,?,?)',(case_id,note,now(),actor_name()))
            elif form=='company':
                cid=request.form.get('company_id',type=int)
                if cid:
                    linked=db.execute("SELECT * FROM companies WHERE id=? AND status IN ('active','listed')",(cid,)).fetchone()
                    if not linked:abort(400)
                    db.execute('UPDATE cases SET company_id=? WHERE id=?',(cid,case_id));log_case(db,case_id,f"기업 연결: {linked['name']}")
                    if linked['status']=='active' and case['share_company']:
                        jebo.mark(db,case_id,'forwarded_at');flash(f"{linked['name']}에 연결했어요. 기업 담당자 화면에 바로 보여요.")
                    else:flash(f"{linked['name']}에 연결했어요. 기업 페이지에 모여요.")
                else:
                    db.execute('UPDATE cases SET company_id=0 WHERE id=?',(case_id,));log_case(db,case_id,'기업 연결 해제')  # 0 = 운영자가 일부러 뗌 (자동 연결이 다시 붙이지 않음);flash('기업 연결을 해제했어요.')
            elif form=='answer_public':
                mid=request.form.get('message_id',type=int);public=int(request.form.get('public')=='1')
                msg=db.execute("SELECT id,author FROM messages WHERE id=? AND case_id=? AND author IN ('기업 답변','제보자')",(mid,case_id)).fetchone()
                if not msg or (public and not case['public_consent']):abort(400)
                who='기업 답변' if msg['author']=='기업 답변' else '제보자 추가 의견'
                db.execute('UPDATE messages SET public=? WHERE id=?',(public,mid));log_case(db,case_id,f'{who} 사이트 공개' if public else f'{who} 공개 취소')
            elif form=='email_answer':
                # 가입하지 않은 기업이 이메일로 보낸 답변: 받은 글을 고치지 않고 그대로 붙여 넣어 등록
                body=request.form.get('body','').strip();sender=request.form.get('sender','').strip()[:150];got=request.form.get('received','').strip()[:10]
                if not body or len(body)>8000 or not MEMBER_EMAIL_RE.match(sender) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}',got):
                    flash('보낸 사람 이메일, 받은 날짜, 답변 원문을 모두 넣어 주세요.');return redirect(url_for(ep['case'],case_id=case_id)+'#email_answer')
                db.execute("INSERT INTO messages(case_id,author,body,created,source) VALUES(?,?,?,?,'email')",(case_id,'기업 답변',body,got+'T00:00:00' if got<now()[:10] else now()))
                log_case(db,case_id,f'이메일로 받은 기업 답변 등록 (보낸 사람 {sender}, 받은 날 {got})')
                answer_arrived(db,case);notify_later(case_id,'company')
                flash('이메일 답변을 등록했어요. 제보자에게 보여요. 사이트 공개는 아래에서 따로 정해요.')
            elif form=='article':
                # 운영자 2026-11-10: 제보가 기사로 나가면 기사 주소를 넣고 제보자에게 알림톡(없으면 문자)·메일로 기사 링크를 보냄
                url=request.form.get('article_url','').strip()[:500];title=' '.join(request.form.get('article_title','').split())[:120]
                if not re.fullmatch(r'https?://[^\s<>"]+\.[^\s<>"]+',url):
                    flash('기사 주소를 https:// 로 시작하게 넣어 주세요.');return redirect(url_for(ep['case'],case_id=case_id)+'#article')
                db.execute("UPDATE cases SET article_url=?,article_title=?,articled_at=CASE WHEN articled_at='' THEN ? ELSE articled_at END WHERE id=?",(url,title,now(),case_id))
                log_case(db,case_id,f"기사 주소 등록: {title or url}")
                if request.form.get('send')=='1':
                    db.execute('UPDATE cases SET article_sent_at=? WHERE id=?',(now(),case_id));notify_later(case_id,'article')
                    log_case(db,case_id,'제보자에게 기사 알림 보냄');flash('기사 주소를 저장하고 제보자에게 알렸어요. 아래 알림 기록에서 결과를 볼 수 있어요.')
                else:flash('기사 주소를 저장했어요. 제보자 화면에 기사 링크가 보여요.')
            elif form=='articled':
                # 운영자 2026-11-29: 기사화한 제보 체크 (기사 주소 없이도). 제보자에게 알림은 안 감 (기사 주소를 넣고 보낼 때만)
                on=request.form.get('on')=='1'
                db.execute('UPDATE cases SET articled_at=? WHERE id=?',(now() if on else '',case_id))
                log_case(db,case_id,'기사화로 표시' if on else '기사화 표시 뺌')
                flash('기사화한 제보로 표시했어요. 목록 \'기사화\'에서 모아 볼 수 있어요.' if on else '기사화 표시를 뺐어요.')
                return redirect(url_for(ep['case'],case_id=case_id))
            elif form=='lookup_pw':
                pw=request.form.get('lookup_pw','')
                if not LOOKUP_PW_MIN<=len(pw)<=30:flash('조회 비밀번호는 4~30자로 정해 주세요.');return redirect(url_for(ep['case'],case_id=case_id))
                db.execute('UPDATE cases SET pw_hash=? WHERE id=?',(generate_password_hash(pw),case_id))
                log_case(db,case_id,'조회 비밀번호 새로 설정');flash('조회 비밀번호를 새로 정했어요. 제보자에게 알려 주세요.')
            elif form=='message':
                msg=request.form.get('message','').strip()
                if not msg or len(msg)>3000:abort(400)
                db.execute('INSERT INTO messages(case_id,author,body,created,sender) VALUES(?,?,?,?,?)',(case_id,'센터',msg,now(),staff_sender()))
                log_case(db,case_id,'제보자에게 메시지 보냄');notify_later(case_id,'message')
            elif form in DESK_FORMS:desk_handle_form(db,case,form)
            elif form in TRIAGE_FORMS:triage_handle_form(db,case,form)
            elif form in OPS_FORMS:ops_handle_form(db,case,form)
            else:abort(400)
            return redirect(url_for(ep['case'],case_id=case_id)+('#'+form if form!='settings' else ''))
        msgs=db.execute('SELECT * FROM messages WHERE case_id=? ORDER BY id',(case_id,)).fetchall()
        revisions=revisions_for(db,[m['id'] for m in msgs if m['author']=='기업 답변'])
        files=db.execute('SELECT * FROM attachments WHERE case_id=?',(case_id,)).fetchall()
        notes=db.execute('SELECT * FROM internal_notes WHERE case_id=? ORDER BY id DESC',(case_id,)).fetchall()
        logs=db.execute('SELECT * FROM case_log WHERE case_id=? ORDER BY id DESC LIMIT 50',(case_id,)).fetchall()
        sent=db.execute('SELECT * FROM notifications WHERE case_id=? ORDER BY id DESC LIMIT 30',(case_id,)).fetchall()
        active_companies=db.execute("SELECT * FROM companies WHERE status IN ('active','listed') ORDER BY status,name").fetchall()
        linked=db.execute('SELECT * FROM companies WHERE id=?',(case['company_id'],)).fetchone() if case['company_id'] else None
        ops_ctx=ops_context(db,case)
        desk=desk_context(db,case)
        tri=triage_context(db,case)
    suggested=[c for c in active_companies if company_matches(c,case['company'])]
    with conn() as db:
        invite=db.execute('SELECT * FROM company_invites WHERE case_id=?',(case_id,)).fetchone()
        staff_names=[r['name'] for r in db.execute('SELECT name FROM staff WHERE active=1 ORDER BY name')]
        neighbors=(db.execute('SELECT id FROM cases WHERE id<? ORDER BY id DESC LIMIT 1',(case_id,)).fetchone(),db.execute('SELECT id FROM cases WHERE id>? ORDER BY id LIMIT 1',(case_id,)).fetchone())
    return render_template('report_detail.html',layout=ep['layout'],ep=ep,case=case,msgs=msgs,files=files,statuses=STATUSES,notes=notes,logs=logs,invite=invite,staff_names=staff_names,older=neighbors[0],newer=neighbors[1],sent=sent,events=notify.EVENTS,companies=suggested+[c for c in active_companies if c['id'] not in {x['id'] for x in suggested}],suggested_ids={c['id'] for c in suggested},linked=linked,notify_on={'kakao':notify.kakao_ready(),'email':notify.email_ready()},reviews=jebo.REVIEWS,review_hints=jebo.REVIEW_HINTS,pub_text=jebo.pub(case,mask_personal),revisions=revisions,ops=ops_ctx,desk=desk,tri=tri)

def download_file(file_id):
    with conn() as db:f=db.execute('SELECT * FROM attachments WHERE id=?',(file_id,)).fetchone()
    if not f:abort(404)
    return send_file(UPLOAD/f['stored'],as_attachment=True,download_name=f['original'])

def answer_link(db,case,new=False):
    """기업 답변 링크 (이 제보 하나만, 로그인 없이). 있으면 그대로 쓰고(메일·요청서가 같은 링크), 없으면 만듦. new=True면 새로 발급.
    예전에 만든 링크(주소를 저장하지 않은 것)는 이미 보낸 메일이 살아 있게 그대로 두고 ''를 돌려줌"""
    inv=db.execute('SELECT * FROM company_invites WHERE case_id=?',(case['id'],)).fetchone()
    if inv and not new:return inv['link']
    token=secrets.token_urlsafe(32);link=url_for('company_access',case_id=case['id'],token=token,_external=True)
    db.execute('INSERT OR REPLACE INTO company_invites(case_id,token_hash,company_name,created,link) VALUES(?,?,?,?,?)',(case['id'],hashlib.sha256(token.encode()).hexdigest(),case['company'],now(),link))
    return link
def make_invite(case_id):
    ep=AREAS[g.area]
    with conn() as db:
        case=db.execute('SELECT * FROM cases WHERE id=?',(case_id,)).fetchone()
        if not case:abort(404)
        if not case['share_company']:
            flash('기업 전달에 동의하지 않은 제보예요.');return redirect(url_for(ep['case'],case_id=case_id))
        invite_url=answer_link(db,case,new=True)
        log_case(db,case_id,'기업 답변 링크 발급');jebo.mark(db,case_id,'forwarded_at')
        company_ai_summary(db,case)  # AI 정리가 아직 없으면 지금 뒤에서 만들어 둠 (기업이 열 때 보이게)
    return render_template('invite_created.html',layout=ep['layout'],ep=ep,case=case,invite_url=invite_url)

# ---- 소보루 기자실 (/reporter) ----
@app.route('/reporter/login',methods=['GET','POST'])
def reporter_login():
    if g.staff:return redirect(url_for('reporter_home'))
    if request.method=='GET':return render_template('reporter_login.html')
    login_id=request.form.get('login_id','').strip().lower()[:40];pw=request.form.get('password','')
    if too_many_attempts('staff'):
        flash('로그인 시도가 너무 많아요. 10분 뒤 다시 시도해 주세요.');return render_template('reporter_login.html'),429
    with conn() as db:
        member=db.execute('SELECT * FROM staff WHERE login_id=?',(login_id,)).fetchone()
        if member and member['locked_until'] and member['locked_until']>now():
            flash(f'비밀번호를 여러 번 틀려 잠시 잠겼어요. {LOGIN_LOCK_MINUTES}분 뒤 다시 시도해 주세요.');return render_template('reporter_login.html'),429
        ok=bool(member) and check_password_hash(member['pw_hash'],pw)
        if member and not ok:
            failed=member['failed']+1
            lock=(datetime.datetime.now()+datetime.timedelta(minutes=LOGIN_LOCK_MINUTES)).isoformat(timespec='seconds') if failed>=LOGIN_LOCK_FAILS else ''
            db.execute('UPDATE staff SET failed=?,locked_until=? WHERE id=?',(0 if lock else failed,lock,member['id']))
        if ok and not member['active']:
            flash('사용이 중지된 계정이에요. 대표에게 문의해 주세요.');return render_template('reporter_login.html'),403
        if ok:db.execute("UPDATE staff SET failed=0,locked_until='',last_login=? WHERE id=?",(now(),member['id']))
    if not ok:
        note_attempt('staff');flash('아이디 또는 비밀번호가 맞지 않아요.');return render_template('reporter_login.html'),401
    session['staff_id']=member['id'];session['staff_v']=member['session_ver']
    nxt=request.values.get('next','')
    return redirect(nxt if nxt.startswith('/reporter') and '//' not in nxt else url_for('reporter_home'))

@app.route('/reporter/logout',methods=['POST'])
def reporter_logout():
    session.pop('staff_id',None);session.pop('staff_v',None)
    return redirect(url_for('reporter_login'))

@app.route('/reporter/password',methods=['GET','POST'])
@reporter_only
def reporter_password():
    if request.method=='POST':
        cur=request.form.get('current','');pw=request.form.get('password','');pw2=request.form.get('password2','')
        if not check_password_hash(g.staff['pw_hash'],cur):flash('지금 비밀번호가 맞지 않아요.')
        elif not strong_password(pw):flash('새 비밀번호는 영문과 숫자를 섞어 8자 이상으로 정해 주세요.')
        elif pw!=pw2:flash('새 비밀번호 확인이 일치하지 않아요.')
        else:
            with conn() as db:db.execute('UPDATE staff SET pw_hash=?,session_ver=session_ver+1 WHERE id=?',(generate_password_hash(pw),g.staff['id']))
            session['staff_v']=g.staff['session_ver']+1;flash('비밀번호를 바꿨어요.');return redirect(url_for('reporter_home'))
    return render_template('reporter_password.html')

@app.route('/reporter')
@reporter_only
def reporter_home():return reports_list()
@app.route('/reporter/case/<int:case_id>',methods=['GET','POST'])
@reporter_only
def reporter_case(case_id):return report_detail(case_id)
@app.route('/reporter/file/<int:file_id>')
@reporter_only
def reporter_file(file_id):return download_file(file_id)
@app.route('/reporter/invite/<int:case_id>',methods=['POST'])
@reporter_only
def reporter_invite(case_id):return make_invite(case_id)

# ---- 관리자 화면 안의 제보 처리 (/admin/reports) ----
@app.route('/admin/reports')
@admin_area
def admin_reports():return reports_list()
# 자동 게시로 바꾸기 전에 들어와 승인을 기다리던 공개 제보 (운영자가 게시를 내린 기록이 있거나 중복·제외면 뺌)
def art_later(case_id):
    # 제보가 게시되면 응답을 보낸 뒤 AI 일러스트를 자동으로 그림 (soboru_art.py, 그림이 없을 때만)
    # 운영자 2026-11-16: 게시될 때마다(접수 즉시 공개·다시 게시·글 수정) 네이버·빙에 IndexNow로 바로 알림
    try:indexnow.ping([canonical_url(url_for('public_case',case_id=case_id))])
    except Exception:pass
    ext=app.extensions.get('soboru_art')
    if ext:
        @after_this_request
        def _draw(resp):ext['auto']('report',case_id);return resp
LEGACY_PENDING="""public_consent=1 AND published=0 AND review NOT IN ('rejected','duplicate')
    AND NOT EXISTS(SELECT 1 FROM case_log l WHERE l.case_id=cases.id AND (l.action LIKE '%비공개로 전환%' OR l.action LIKE '게시 중단%'))"""
@app.route('/admin/reports/publish-pending',methods=['POST'])
@admin_area
def admin_publish_pending():
    with conn() as db:
        ids=[r['id'] for r in db.execute('SELECT id FROM cases WHERE '+LEGACY_PENDING)]
        for i in ids:
            db.execute('UPDATE cases SET published=1 WHERE id=?',(i,));log_case(db,i,'게시 (예전 승인 대기 공개 제보 한 번에 게시)');art_later(i)
    flash(f'승인을 기다리던 공개 제보 {len(ids)}건을 게시했어요.')
    return redirect(url_for('admin_reports'))
def delete_case_rows(db,case_id):
    """제보와 딸린 기록·첨부파일을 모두 지움 (되돌릴 수 없음). 제보 화면 '제보 삭제'와 목록 일괄 삭제(운영자 2026-12-30)가 같이 씀"""
    stored=[r['stored'] for r in db.execute('SELECT stored FROM attachments WHERE case_id=? UNION ALL SELECT stored FROM answer_files WHERE case_id=?',(case_id,case_id))]
    db.execute('DELETE FROM answer_revisions WHERE message_id IN (SELECT id FROM messages WHERE case_id=?)',(case_id,))
    for table in ('attachments','messages','internal_notes','case_log','notifications','company_invites','company_notices','case_requests','company_requests','answer_files','case_triage','hero_photos','case_shots'):db.execute(f'DELETE FROM {table} WHERE case_id=?',(case_id,))
    # 공개 제보의 공감·댓글 (casetalk.py)
    db.execute("DELETE FROM board_votes WHERE target=? OR target IN (SELECT 'k:'||id FROM case_comments WHERE case_id=?)",('case:%d'%case_id,case_id))
    db.execute('DELETE FROM case_comments WHERE case_id=?',(case_id,))
    db.execute('DELETE FROM cases WHERE id=?',(case_id,))
    for name in stored:(UPLOAD/name).unlink(missing_ok=True)

@app.route('/admin/reports/bulk',methods=['POST'])
@admin_area
def admin_reports_bulk():
    """목록에서 여러 제보를 골라 한 번에 검토·기업 전달 (운영자 요청 2026-11-13: 하나하나 들어가지 않게).
    정상 승인은 제보 화면과 똑같이 기업 자동 전달까지 하고, '기업에 전달'은 이미 정상인 제보 중 아직 안 보낸 것만 보냄."""
    act=request.form.get('act','');ids=list(dict.fromkeys(request.form.getlist('id',type=int)))[:100]
    back=request.form.get('next','')
    back=back if back.startswith('/admin/reports') and '//' not in back else url_for('admin_reports')
    kind,_,val=act.partition(':')
    if act=='delete':  # 운영자 2026-12-30: 목록에서 고른 제보를 한 번에 삭제 (대표 관리자만, 확인 체크 필수)
        if request.form.get('confirm')!='1':abort(400)
        if not ids:flash('제보를 먼저 골라 주세요.');return redirect(back)
        with conn() as db:
            gone=[r['receipt'] for cid in ids for r in [db.execute('SELECT receipt FROM cases WHERE id=?',(cid,)).fetchone()] if r]
            for cid in ids:delete_case_rows(db,cid)
        flash(f'{len(gone)}건을 삭제했어요.' if gone else '지울 제보가 없어요.');return redirect(back)
    if kind not in ('st','as') and act not in BULK_ACTS:abort(400)
    if kind=='st' and val not in STATUSES:abort(400)
    if not ids:flash('제보를 먼저 골라 주세요.');return redirect(back)
    if kind in ('st','as'):
        # 단계·담당 기자를 한 번에 (운영자 2026-11-13: 쌓이면 하나하나 들어가기 힘듦)
        with conn() as db:
            if kind=='as' and val and not db.execute('SELECT 1 FROM staff WHERE name=? AND active=1',(val,)).fetchone():abort(400)
            n=0;msgs=[];now_st=''
            for cid in ids:
                case=db.execute('SELECT * FROM cases WHERE id=?',(cid,)).fetchone()
                if not case:continue
                if kind=='st':
                    m=set_status(db,case,val);now_st=db.execute('SELECT status FROM cases WHERE id=?',(cid,)).fetchone()['status']
                    if now_st==val:n+=1
                    if m and ('못' in m or '않았' in m):msgs.append(f"{case['receipt']}: {m}")
                    continue
                elif val!=(case['assignee'] or ''):db.execute('UPDATE cases SET assignee=? WHERE id=?',(val,cid));log_case(db,cid,f"담당 기자: {val or '미배정'}")
                n+=1
        if request.headers.get('X-Inline')=='1':  # 목록 줄마다 고르기: 화면을 새로 고치지 않음
            return {'status':now_st,'stage':stage_of(now_st) if now_st else 0,'msg':' '.join(msgs)}
        text=f"{n}건의 단계를 '{stage_names()[stage_of(val)-1]}'(으)로 바꿨어요." if kind=='st' else f"{n}건의 담당 기자를 '{val or '미배정'}'(으)로 정했어요."
        if kind=='st' and val==WAIT_STATUS:text+=' 바꾼 제보는 기업에 자동으로 보냈어요.'
        if msgs:text+=f" 자동으로 못 보낸 {len(msgs)}건 (단계는 바꿈): "+' / '.join(msgs[:3])+(' 외' if len(msgs)>3 else '')
        flash(text)
        return redirect(back)
    done=sent=0;skipped=[]
    with conn() as db:
        for cid in ids:
            case=db.execute('SELECT * FROM cases WHERE id=?',(cid,)).fetchone()
            if not case:continue
            if act in ('ok','duplicate','rejected'):
                set_review(db,case,act,'목록에서 일괄 처리' if act!='ok' else '');done+=1
                if act!='ok':continue
            elif case['review']!='ok':skipped.append(case['receipt']);continue
            if act=='forward':  # 운영자 2026-11-23: 기업에는 '기업에 안내 보내기'를 골랐을 때만 보냄
                before=db.execute('SELECT forwarded_at FROM cases WHERE id=?',(cid,)).fetchone()['forwarded_at']
                msg=ops_auto_forward(db,cid)
                if msg and not msg.startswith('기업 자동 전달은 못') and not msg.startswith('기업 안내 메일을 보내지 못'):sent+=1
                elif msg:skipped.append(case['receipt'])
                elif act=='forward' and not before:skipped.append(case['receipt'])
    parts=[]
    if act!='forward':parts.append(f"{done}건을 '{jebo.REVIEWS[act]}'(으)로 바꿨어요."+(' 공개 목록에서 빠져요.' if act in jebo.NOT_VALID else ''))
    if act=='forward':parts.append(f'기업에 {sent}건 보냈어요.')
    if skipped:parts.append(f"못 보낸 {len(skipped)}건은 제보를 열어 확인해 주세요 ({', '.join(skipped[:5])}{' 외' if len(skipped)>5 else ''}).")
    with conn() as db:need=ops_contact_needed(db)
    if need and act=='forward':parts.append(f"연락처가 없는 기업 {len(need)}곳은 위 연락처 필요 칸에서 연락처를 넣고 다시 보내 주세요.")
    flash(' '.join(parts));return redirect(back)
@app.route('/admin/reports/contact',methods=['POST'])
@admin_area
def admin_reports_contact():
    """'연락처 필요' 칸에서 기업 이메일·휴대폰을 넣고, 그 기업의 못 보낸 정상 제보를 바로 보냄 (운영자 2026-11-13)"""
    company_id=request.form.get('company_id',type=int)
    email=request.form.get('official_email','').strip()[:150];phone=notice_phone_in()
    back=url_for('admin_reports',view='contact')
    if email and not EMAIL_RE.fullmatch(email):flash('이메일 주소를 다시 확인해 주세요.');return redirect(back)
    if phone is None:flash('휴대폰 번호는 010으로 시작하는 번호만 넣을 수 있어요.');return redirect(back)
    if not email and not phone:flash('이메일이나 휴대폰 번호 중 하나는 넣어 주세요.');return redirect(back)
    with conn() as db:
        co=db.execute('SELECT * FROM companies WHERE id=?',(company_id,)).fetchone()
        if not co:abort(404)
        if email:db.execute("UPDATE companies SET official_email=?,email_source='운영자 입력' WHERE id=?",(email,co['id']))
        if phone:db.execute('UPDATE companies SET notice_phone=? WHERE id=?',(phone,co['id']))
        sent=ops_send_pending(db,co['id'])
        left=db.execute("SELECT COUNT(*) FROM cases WHERE company_id=? AND review='ok' AND COALESCE(forwarded_at,'')='' AND share_company=1",(co['id'],)).fetchone()[0]
    flash(f"{co['name']} 연락처를 저장했어요."+(f" 보낼 제보 {left}건은 제보 화면 '기업 안내'에서 승인해 보내 주세요." if left else ''))
    return redirect(back)
@app.route('/admin/reports/<int:case_id>',methods=['GET','POST'])
@admin_area
def admin_report(case_id):return report_detail(case_id)
@app.route('/admin/file/<int:file_id>')
@admin_area
def admin_file(file_id):
    # 운영자 2026-11-15: 관리자 화면에서는 사진을 바로 보이게 (?view=1이면 사진만 화면에 띄움, 나머지는 내려받기)
    if request.args.get('view'):
        with conn() as db:f=db.execute('SELECT * FROM attachments WHERE id=?',(file_id,)).fetchone()
        mime=f and {'.png':'image/png','.jpg':'image/jpeg','.jpeg':'image/jpeg','.webp':'image/webp','.gif':'image/gif'}.get(os.path.splitext(f['stored'])[1].lower())
        if mime:
            r=send_file(UPLOAD/f['stored'],mimetype=mime,max_age=3600);r.headers['X-Content-Type-Options']='nosniff';r.headers['Content-Security-Policy']="default-src 'none'";return r
    return download_file(file_id)
@app.route('/admin/invite/<int:case_id>',methods=['POST'])
@admin_area
def admin_invite(case_id):return make_invite(case_id)

# 예전 주소로 들어와도 새 화면으로 보냄
@app.route('/staff')
@app.route('/staff/<path:rest>')
def staff_moved(rest=''):
    target={'login':'reporter_login','password':'reporter_password'}.get(rest)
    if target:return redirect(url_for(target))
    m=re.fullmatch(r'case/(\d+)',rest)
    return redirect(url_for('reporter_case',case_id=int(m[1])) if m else url_for('reporter_home'))
@app.route('/admin/case/<int:case_id>')
def admin_case_redirect(case_id):return redirect(url_for('admin_report',case_id=case_id))

@app.route('/admin/new-cases')
def admin_new_cases():
    # 관리자 화면이 30초마다 묻는 새 제보 확인. 이 요청은 자동 로그아웃 시간을 늘리지 않음(창을 켜 두기만 해도 계속 로그인되지 않게)
    if not session.get('admin') or session.get('admin_v')!=admin_session_ver() or time.time()-session.get('admin_at',0)>ADMIN_IDLE_SECONDS:
        return {'error':'login'},401
    info=new_case_info()
    with conn() as db:
        last=db.execute('SELECT id,subject FROM cases ORDER BY id DESC LIMIT 1').fetchone()
    info['subject']=last['subject'] if last else ''
    info['url']=url_for('admin_report',case_id=last['id']) if last else url_for('admin_reports')
    aa=app.extensions['aialert']['load']() if 'aialert' in app.extensions else None
    info['ai']=aa['kind']+':'+aa['since'] if aa else ''  # OpenAI 충전금·키 알림 (aialert.py)
    return info
@app.route('/admin')
@admin_only
def admin():
    with conn() as db:
        counts={r['status']:r['n'] for r in db.execute('SELECT status,COUNT(*) AS n FROM cases GROUP BY status')}
        week_ago=(datetime.datetime.now()-datetime.timedelta(days=7)).isoformat(timespec='seconds')
        stats={
            'new_cases':db.execute('SELECT COUNT(*) FROM cases WHERE created>=?',(week_ago,)).fetchone()[0],
            'open_cases':db.execute('SELECT COUNT(*) FROM cases WHERE status!=?',(STATUSES[-1],)).fetchone()[0],
            'members':db.execute('SELECT COUNT(*) FROM users').fetchone()[0],
            'new_members':db.execute('SELECT COUNT(*) FROM users WHERE created>=?',(week_ago,)).fetchone()[0],
            'flagged':db.execute('SELECT (SELECT COUNT(*) FROM posts WHERE flags>0 OR hidden=1)+(SELECT COUNT(*) FROM comments WHERE flags>0 OR hidden=1)').fetchone()[0],
            'takedowns':db.execute("SELECT COUNT(*) FROM takedown_requests WHERE status IN ('접수','검토 중')").fetchone()[0],
            'staff':db.execute('SELECT COUNT(*) FROM staff WHERE active=1').fetchone()[0],
        }
        extra=ops_home_extras(db)
        home=admin_home_overview(db)
    return render_template('admin_home.html',counts=counts,stats=stats,ops=extra,home=home)

def admin_home_overview(db):
    """운영자 2026-11-03 (밤): 관리자 홈 = 토스플레이스처럼 사이트 전체 현황. 오늘 숫자, 7일 막대, 영역별 숫자, 최근 소식. 표가 없으면 0."""
    today=datetime.date.today();d=lambda i:(today-datetime.timedelta(days=i)).isoformat()
    def one(sql,args=()):
        try:return db.execute(sql,args).fetchone()[0] or 0
        except sqlite3.Error:return 0
    week=[d(i) for i in range(6,-1,-1)]
    cases_by={r[0]:r[1] for r in db.execute('SELECT substr(created,1,10),COUNT(*) FROM cases WHERE created>=? GROUP BY 1',(week[0],))}
    try:visits_by={r[0]:r[1] for r in db.execute("SELECT day,COUNT(DISTINCT visitor_hash) FROM site_visits WHERE day>=? AND site='jebo' GROUP BY day",(week[0],))}
    except sqlite3.Error:visits_by={}
    days=[{'day':x,'label':'오늘' if x==week[-1] else f'{int(x[5:7])}.{int(x[8:])}','cases':cases_by.get(x,0),'visits':visits_by.get(x,0)} for x in week]
    peak=max([x['visits'] for x in days]+[1])
    month=today.replace(day=1).isoformat();ai_usd=0.0
    try:
        import aiusage
        for r in db.execute('SELECT model,SUM(prompt),SUM(cached),SUM(completion),SUM(audio_sec) FROM ai_usage WHERE day>=? GROUP BY model',(month,)):
            ai_usd+=aiusage.cost_usd(r[0],r[1],r[2],r[3],r[4]) or 0
        rate=aiusage.usd_krw()
    except Exception:rate=1400
    # 운영자 2026-11-23: 종결 ≠ 답변 받음. 기업 답변이 실제로 등록된 제보만 세고, 종결은 따로
    answered=one("SELECT COUNT(DISTINCT case_id) FROM messages WHERE author='기업 답변'");closed=one("SELECT COUNT(*) FROM cases WHERE status=?",(STATUSES[-1],))
    feed=[]
    try:
        for r in db.execute('SELECT id,subject,company,created FROM cases ORDER BY id DESC LIMIT 4'):feed.append({'at':r['created'],'kind':'제보','text':r['subject'],'sub':r['company'],'href':url_for('admin_report',case_id=r['id'])})
    except sqlite3.Error:pass
    try:
        for r in db.execute('SELECT nickname,created FROM users ORDER BY id DESC LIMIT 3'):feed.append({'at':r['created'],'kind':'회원','text':f"{r['nickname'] or '새 회원'} 님이 가입했어요",'sub':'','href':url_for('admin_members')})
    except sqlite3.Error:pass
    try:
        for r in db.execute("SELECT name,field,status,created FROM experts WHERE status IN ('pending','approved') ORDER BY id DESC LIMIT 3"):feed.append({'at':r['created'],'kind':'자문단','text':f"{r['name']} {r['field']}"+(' 신청 (승인 대기)' if r['status']=='pending' else ' 합류'),'sub':'','href':url_for('admin_experts')})
    except sqlite3.Error:pass
    for x in feed:x['at']=str(x['at'] or '').replace(' ','T')
    feed.sort(key=lambda x:x['at'],reverse=True)
    return {'today':today,'days':days,'peak':peak,
        'visits_today':visits_by.get(week[-1],0),'cases_today':cases_by.get(week[-1],0),
        'cases_total':one('SELECT COUNT(*) FROM cases'),'answered':answered,'closed':closed,
        'experts':one("SELECT COUNT(*) FROM experts WHERE status='approved'"),'experts_wait':one("SELECT COUNT(*) FROM experts WHERE status='pending'"),
        'letter':one("SELECT COUNT(*) FROM letter_subscribers WHERE status='active'"),
        'companies':one('SELECT COUNT(*) FROM companies'),
        'ai_krw':round(ai_usd*rate),'feed':feed[:6]}

@app.route('/admin/site')
@admin_only
def admin_site():
    # 사이트 편집 안내: 화면에서 바로 고치기, 메뉴·구성, 문구 고치기으로 가는 첫 화면
    changed=len(saved_keys('site_content'))+len(saved_keys('site_lists'))
    return render_template('admin_site.html',changed=changed,custom_pages=g.lists.get('custom_pages',[]))

@app.route('/admin/staff',methods=['GET','POST'])
@admin_only
def admin_staff():
    with conn() as db:
        if request.method=='POST':
            action=request.form.get('action')
            if action=='add':
                login_id=request.form.get('login_id','').strip().lower();name=request.form.get('name','').strip();pw=request.form.get('password','')
                if not LOGIN_ID_RE.match(login_id):flash('아이디는 영문 소문자·숫자·밑줄로 4~20자로 정해 주세요.')
                elif not 1<=len(name)<=20:flash('이름을 20자 이내로 적어 주세요.')
                elif not strong_password(pw):flash('비밀번호는 영문과 숫자를 섞어 8자 이상으로 정해 주세요.')
                elif db.execute('SELECT 1 FROM staff WHERE login_id=?',(login_id,)).fetchone():flash('이미 있는 아이디예요.')
                else:
                    db.execute('INSERT INTO staff(login_id,name,pw_hash,created) VALUES(?,?,?,?)',(login_id,name,generate_password_hash(pw),now()))
                    flash(f'{name} 기자 계정을 만들었어요. 아이디와 비밀번호를 직접 전달해 주세요.')
                return redirect(url_for('admin_staff'))
            sid=request.form.get('id',type=int)
            member=db.execute('SELECT * FROM staff WHERE id=?',(sid,)).fetchone() if sid else None
            if not member:abort(404)
            if action=='reset':
                pw=request.form.get('password','')
                if not strong_password(pw):flash('새 비밀번호는 영문과 숫자를 섞어 8자 이상으로 정해 주세요.')
                else:
                    db.execute("UPDATE staff SET pw_hash=?,session_ver=session_ver+1,failed=0,locked_until='' WHERE id=?",(generate_password_hash(pw),sid))
                    flash(f"{member['name']} 비밀번호를 바꿨어요.")
            elif action in ('stop','start'):
                db.execute('UPDATE staff SET active=?,session_ver=session_ver+1 WHERE id=?',(int(action=='start'),sid))
                flash(f"{member['name']} 계정을 {'다시 사용하게 했어요' if action=='start' else '사용 중지했어요. 바로 로그아웃돼요'}.")
            elif action=='delete':
                db.execute('DELETE FROM staff WHERE id=?',(sid,));flash(f"{member['name']} 계정을 삭제했어요.")
            else:abort(400)
            return redirect(url_for('admin_staff'))
        members=db.execute('SELECT * FROM staff ORDER BY active DESC,id').fetchall()
    return render_template('admin_staff.html',members=members)

# ---- 기업 회원 (/biz) -------------------------------------------------------
# 기업이 사업자번호로 가입 → 운영자 승인 → 관리자가 제보에 기업을 연결하면, 그 기업 담당자가
# '기업 전달'에 동의한 제보만 보고 답변함. 제보자 이름·연락처·첨부파일·내부 메모는 기업에 보이지 않음.
# 공개 제보의 기업 답변은 운영자가 확인한 뒤에만 사이트에 공개.
COMPANY_STATUSES={'pending':'승인 대기','active':'승인','rejected':'반려','stopped':'중지'}
ANSWER_STATUS='기업 답변 도착'  # 기업이 처음 답하면 이 단계로 (이미 이후 단계면 그대로)
def answer_arrived(db,case):
    if STATUSES.index(case['status'])<STATUSES.index(ANSWER_STATUS):
        db.execute('UPDATE cases SET status=? WHERE id=?',(ANSWER_STATUS,case['id']))
        db.execute('INSERT INTO case_log(case_id,actor,action,created) VALUES(?,?,?,?)',(case['id'],'자동',f"진행 단계 변경: {case['status']} → {ANSWER_STATUS}",now()))
def revisions_for(db,ids):
    out={}
    if ids:
        for r in db.execute(f"SELECT * FROM answer_revisions WHERE message_id IN ({','.join('?'*len(ids))}) ORDER BY id",list(ids)):out.setdefault(r['message_id'],[]).append(r)
    return out
with conn() as db:
    db.execute('''CREATE TABLE IF NOT EXISTS companies(id INTEGER PRIMARY KEY,name TEXT NOT NULL,biz_no TEXT NOT NULL,aliases TEXT NOT NULL DEFAULT '',status TEXT NOT NULL DEFAULT 'pending',contact_name TEXT NOT NULL,contact_phone TEXT NOT NULL,contact_email TEXT NOT NULL,created TEXT NOT NULL,approved TEXT NOT NULL DEFAULT '')''')
    db.execute('''CREATE TABLE IF NOT EXISTS company_users(id INTEGER PRIMARY KEY,company_id INTEGER NOT NULL,login_id TEXT NOT NULL UNIQUE COLLATE NOCASE,pw_hash TEXT NOT NULL,name TEXT NOT NULL,session_ver INTEGER NOT NULL DEFAULT 1,failed INTEGER NOT NULL DEFAULT 0,locked_until TEXT NOT NULL DEFAULT '',last_login TEXT NOT NULL DEFAULT '',created TEXT NOT NULL,FOREIGN KEY(company_id) REFERENCES companies(id))''')
    if 'company_id' not in {r['name'] for r in db.execute('PRAGMA table_info(cases)')}:db.execute('ALTER TABLE cases ADD COLUMN company_id INTEGER')
    if 'public' not in {r['name'] for r in db.execute('PRAGMA table_info(messages)')}:db.execute('ALTER TABLE messages ADD COLUMN public INTEGER NOT NULL DEFAULT 0')

def biz_no_ok(digits):
    # 사업자등록번호 10자리 검증번호 확인 (국세청 규칙)
    if not re.fullmatch(r'\d{10}',digits):return False
    d=[int(c) for c in digits];w=[1,3,7,1,3,7,1,3,5]
    total=sum(a*b for a,b in zip(d,w))+d[8]*5//10
    return (10-total%10)%10==d[9]
def fmt_biz_no(digits):return f'{digits[:3]}-{digits[3:5]}-{digits[5:]}' if len(digits or '')==10 else digits
app.jinja_env.filters['biz_no']=fmt_biz_no
def norm_company(name):
    name=re.sub(r'\(주\)|㈜|주식회사|\(유\)|유한회사','',name or '')
    return re.sub(r'[\s\-_.·,()]','',name).lower()
def company_names(company):return [company['name']]+[a.strip() for a in (company['aliases'] or '').split(',') if a.strip()]
def company_matches(company,case_company):
    target=norm_company(case_company)
    return bool(target) and any(n and (n in target or target in n) for n in map(norm_company,company_names(company)))

@app.before_request
def load_biz():
    g.biz_user=None;g.company=None;g.biz_preview=False;g.biz_master=False;g.biz_social=False
    if request.path.startswith('/biz') and session.get('biz_master') and session['biz_master']==admin_setting('biz_master_ver'):
        # 대표 전용 마스터 계정: 모든 기업 화면을 골라 보기 (보기 전용)
        g.biz_master=True;g.biz_preview=True;g.biz_user={'id':0,'name':'마스터','session_ver':0,'pw_hash':''}
        if session.get('biz_master_company'):
            with conn() as db:g.company=db.execute('SELECT * FROM companies WHERE id=?',(session['biz_master_company'],)).fetchone()
        return
    if session.get('biz_preview') and request.path.startswith('/biz') and admin_active():
        # 대표(관리자)가 그 기업이 보는 화면을 그대로 확인. 답변·비밀번호 변경은 막음.
        with conn() as db:company=db.execute('SELECT * FROM companies WHERE id=?',(session['biz_preview'],)).fetchone()
        if company:
            g.company=company;g.biz_preview=True
            g.biz_user={'id':0,'name':'대표 미리보기','session_ver':0,'pw_hash':''};return
    uid=session.get('biz_uid')
    if not uid:
        # 카카오·네이버로 로그인한 회원 중 기업 소속이 승인된 담당자 (아이디·비밀번호 없이 기업 화면)
        if not g.get('user') or not request.path.startswith('/biz'):return
        with conn() as db:
            user=db.execute('SELECT * FROM company_users WHERE user_id=?',(g.user['id'],)).fetchone()
            company=db.execute('SELECT * FROM companies WHERE id=?',(user['company_id'],)).fetchone() if user else None
        if user and company and company['status'] not in ('rejected','stopped'):g.biz_user=user;g.company=company;g.biz_social=True
        return
    with conn() as db:
        user=db.execute('SELECT * FROM company_users WHERE id=?',(uid,)).fetchone()
        company=db.execute('SELECT * FROM companies WHERE id=?',(user['company_id'],)).fetchone() if user else None
    if not user or not company or user['session_ver']!=session.get('biz_v') or company['status'] in ('rejected','stopped'):
        session.pop('biz_uid',None);session.pop('biz_v',None);return
    g.biz_user=user;g.company=company
def biz_only(f):
    @functools.wraps(f)
    def wrapped(*a,**kw):
        if not g.get('biz_user'):return redirect(url_for('biz_login',next=request.full_path.rstrip('?')))
        return f(*a,**kw)
    return wrapped
def biz_active(f):
    @functools.wraps(f)
    @biz_only
    def wrapped(*a,**kw):
        if g.company['status']!='active':return redirect(url_for('biz_home'))
        return f(*a,**kw)
    return wrapped

def signup_invite(db):
    """답변 링크에서 온 가입이면 (제보, 기업 이름). 링크 토큰이 맞을 때만"""
    cid=request.values.get('case',type=int);tok=request.values.get('t','')
    if not cid or not tok or len(tok)>150:return None
    inv=db.execute('SELECT * FROM company_invites WHERE case_id=?',(cid,)).fetchone()
    case=db.execute('SELECT * FROM cases WHERE id=? AND share_company=1',(cid,)).fetchone()
    if not inv or not case or not hmac.compare_digest(inv['token_hash'],hashlib.sha256(tok.encode()).hexdigest()):return None
    return case,(inv['company_name'] or case['company'])

def biz_signup_invite(db,case,name):
    """답변 링크로 가입 (운영자 2026-11-13: 그 주소로 받은 링크라 사업자번호 없이, 이메일이나 공식 연락처만). 바로 열림"""
    f={k:request.form.get(k,'').strip() for k in ('contact_email','contact_phone','login_id')};f['login_id']=f['login_id'].lower();pw=request.form.get('password','')
    errors=[]
    if not f['contact_email'] and not f['contact_phone']:errors.append('이메일이나 공식 연락처 중 하나는 적어 주세요.')
    if f['contact_email'] and (len(f['contact_email'])>120 or not MEMBER_EMAIL_RE.match(f['contact_email'])):errors.append('이메일을 확인해 주세요.')
    if f['contact_phone'] and not PHONE_INPUT.match(f['contact_phone']):errors.append('연락처를 확인해 주세요.')
    if not LOGIN_ID_RE.match(f['login_id']):errors.append('아이디는 영문 소문자·숫자·밑줄로 4~20자로 정해 주세요.')
    if not strong_password(pw):errors.append('비밀번호는 영문과 숫자를 섞어 8자 이상으로 정해 주세요.')
    elif pw!=request.form.get('password2',''):errors.append('비밀번호 확인이 일치하지 않아요.')
    if not request.form.get('agree'):errors.append('기업 회원 이용약관에 동의해 주세요.')
    co=db.execute('SELECT * FROM companies WHERE id=?',(case['company_id'],)).fetchone() if case['company_id'] else None
    if co and co['status']=='active' and db.execute('SELECT 1 FROM company_users WHERE company_id=?',(co['id'],)).fetchone():errors.append('이미 가입한 기업이에요. 로그인해 주세요. 담당자를 더 넣으려면 센터로 문의해 주세요.')
    if not errors and (db.execute('SELECT 1 FROM company_users WHERE login_id=?',(f['login_id'],)).fetchone() or f['login_id']==admin_setting('biz_master_id')):errors.append('이미 있는 아이디예요.')
    if errors:
        for e in errors:flash(e)
        return render_template('biz_signup.html',invite_name=name),400
    if co:
        db.execute("UPDATE companies SET status='active',contact_name=CASE WHEN contact_name='' THEN '담당자' ELSE contact_name END,contact_phone=?,contact_email=? WHERE id=?",(f['contact_phone'] or co['contact_phone'] or '',f['contact_email'] or co['contact_email'] or '',co['id']))
        co_id=co['id']
    else:
        co_id=db.execute("INSERT INTO companies(name,biz_no,contact_name,contact_phone,contact_email,status,created) VALUES(?,'','담당자',?,?,'active',?)",(name,f['contact_phone'],f['contact_email'],now())).lastrowid
        db.execute('UPDATE cases SET company_id=? WHERE id=?',(co_id,case['id']))
    uid=db.execute('INSERT INTO company_users(company_id,login_id,pw_hash,name,created) VALUES(?,?,?,?,?)',(co_id,f['login_id'],generate_password_hash(pw),'담당자',now())).lastrowid
    log_case(db,case['id'],f"기업 회원 가입 (답변 링크): {name}")
    session['biz_uid']=uid;session['biz_v']=1
    flash('가입했어요. 새 제보가 오면 바로 알려 드릴게요.')
    return redirect(url_for('biz_home'))

@app.route('/biz/signup',methods=['GET','POST'])
def biz_signup():
    if g.biz_user:return redirect(url_for('biz_home'))
    with conn() as db:
        inv=signup_invite(db)
        if inv and request.method=='POST':return biz_signup_invite(db,*inv)
    if request.method=='GET':return render_template('biz_signup.html',invite_name=inv[1] if inv else '')
    f={k:request.form.get(k,'').strip() for k in ('company_name','biz_no','contact_name','contact_phone','contact_email','login_id')}
    f['login_id']=f['login_id'].lower();biz=re.sub(r'\D','',f['biz_no']);pw=request.form.get('password','')
    errors=[]
    if not 2<=len(f['company_name'])<=60:errors.append('회사 이름을 확인해 주세요.')
    if not biz_no_ok(biz):errors.append('사업자등록번호 10자리를 확인해 주세요.')
    if not 1<=len(f['contact_name'])<=30:errors.append('담당자 이름을 적어 주세요.')
    if not PHONE_INPUT.match(f['contact_phone']):errors.append('담당자 연락처를 확인해 주세요.')
    if len(f['contact_email'])>120 or not MEMBER_EMAIL_RE.match(f['contact_email']):errors.append('담당자 이메일을 확인해 주세요.')
    if not LOGIN_ID_RE.match(f['login_id']):errors.append('아이디는 영문 소문자·숫자·밑줄로 4~20자로 정해 주세요.')
    if not strong_password(pw):errors.append('비밀번호는 영문과 숫자를 섞어 8자 이상으로 정해 주세요.')
    elif pw!=request.form.get('password2',''):errors.append('비밀번호 확인이 일치하지 않아요.')
    if not request.form.get('agree'):errors.append('기업 회원 이용약관에 동의해 주세요.')
    with conn() as db:
        if not errors and db.execute("SELECT 1 FROM companies WHERE biz_no=? AND status NOT IN ('rejected','listed')",(biz,)).fetchone():
            errors.append('이미 가입 신청된 사업자등록번호예요. 담당자를 추가하려면 센터로 문의해 주세요.')
        if not errors and (db.execute('SELECT 1 FROM company_users WHERE login_id=?',(f['login_id'],)).fetchone() or f['login_id']==admin_setting('biz_master_id')):errors.append('이미 있는 아이디예요.')
        if errors:
            for e in errors:flash(e)
            return render_template('biz_signup.html'),400
        cur=db.execute('INSERT INTO companies(name,biz_no,contact_name,contact_phone,contact_email,created) VALUES(?,?,?,?,?,?)',(f['company_name'],biz,f['contact_name'],f['contact_phone'],f['contact_email'],now()))
        uid=db.execute('INSERT INTO company_users(company_id,login_id,pw_hash,name,created) VALUES(?,?,?,?,?)',(cur.lastrowid,f['login_id'],generate_password_hash(pw),f['contact_name'],now())).lastrowid
        # 센터가 미리 등록해 둔 기업(미가입)과 사업자번호나 이름이 같으면, 승인할 때 그 기업 페이지로 합칠 수 있게 표시
        claim=db.execute("SELECT id FROM companies WHERE status='listed' AND biz_no=? AND biz_no!=''",(biz,)).fetchone() or pick_company(db,None,f['company_name'])
        if claim and claim['id']!=cur.lastrowid and db.execute("SELECT status FROM companies WHERE id=?",(claim['id'],)).fetchone()['status']=='listed':
            db.execute('UPDATE companies SET claim_id=? WHERE id=?',(str(claim['id']),cur.lastrowid))
        sent=send_company_verify(db,db.execute('SELECT * FROM companies WHERE id=?',(cur.lastrowid,)).fetchone())
    flash('담당자 이메일로 확인 링크를 보냈어요. 메일의 링크를 눌러 주세요.' if sent else '가입 신청을 받았어요. 센터가 담당자 이메일과 사업자 정보를 확인한 뒤 연락드려요.')
    session['biz_uid']=uid;session['biz_v']=1
    return redirect(url_for('biz_home'))

@app.route('/biz/login',methods=['GET','POST'])
def biz_login():
    if g.biz_user:return redirect(url_for('biz_home'))
    if request.method=='GET':
        # 카카오·네이버로 로그인했지만 기업 소속 승인 전이면 소속 인증 안내를 같이 보여 줌
        with conn() as db:membership=membership_of(db,g.user['id']) if g.user else None
        return render_template('biz_login.html',membership=membership)
    login_id=request.form.get('login_id','').strip().lower()[:40];pw=request.form.get('password','')
    if too_many_attempts('biz'):
        flash('로그인 시도가 너무 많아요. 10분 뒤 다시 시도해 주세요.');return render_template('biz_login.html'),429
    master_id=admin_setting('biz_master_id')
    if master_id and login_id==master_id:
        if not check_password_hash(admin_setting('biz_master_hash'),pw):
            note_attempt('biz');flash('아이디 또는 비밀번호가 맞지 않아요.');return render_template('biz_login.html'),401
        session.pop('biz_uid',None);session.pop('biz_master_company',None);session['biz_master']=admin_setting('biz_master_ver')
        return redirect(url_for('biz_home'))
    with conn() as db:
        user=db.execute('SELECT * FROM company_users WHERE login_id=?',(login_id,)).fetchone()
        if user and user['locked_until'] and user['locked_until']>now():
            flash(f'비밀번호를 여러 번 틀려 잠시 잠겼어요. {LOGIN_LOCK_MINUTES}분 뒤 다시 시도해 주세요.');return render_template('biz_login.html'),429
        ok=bool(user) and bool(user['pw_hash']) and check_password_hash(user['pw_hash'],pw)
        if user and not ok:
            failed=user['failed']+1
            lock=(datetime.datetime.now()+datetime.timedelta(minutes=LOGIN_LOCK_MINUTES)).isoformat(timespec='seconds') if failed>=LOGIN_LOCK_FAILS else ''
            db.execute('UPDATE company_users SET failed=?,locked_until=? WHERE id=?',(0 if lock else failed,lock,user['id']))
        company=db.execute('SELECT * FROM companies WHERE id=?',(user['company_id'],)).fetchone() if ok else None
        if ok and company['status'] in ('rejected','stopped'):
            flash('이용할 수 없는 기업 계정이에요. 센터로 문의해 주세요.');return render_template('biz_login.html'),403
        if ok:db.execute("UPDATE company_users SET failed=0,locked_until='',last_login=? WHERE id=?",(now(),user['id']))
    if not ok:
        note_attempt('biz');flash('아이디 또는 비밀번호가 맞지 않아요.');return render_template('biz_login.html'),401
    session['biz_uid']=user['id'];session['biz_v']=user['session_ver']
    nxt=request.values.get('next','')
    return redirect(nxt if nxt.startswith('/biz') and '//' not in nxt else url_for('biz_home'))

@app.route('/biz/logout',methods=['POST'])
def biz_logout():
    keys=('biz_uid','biz_v','biz_master','biz_master_company')+(('uid','uv') if g.biz_social else ())
    for key in keys:session.pop(key,None)
    return redirect(url_for('biz_login'))

@app.route('/biz')
@biz_only
def biz_home():
    if g.biz_master and not g.company:
        with conn() as db:
            companies=db.execute("""SELECT co.*,(SELECT COUNT(*) FROM cases c WHERE c.company_id=co.id AND c.share_company=1) AS n_cases,
                (SELECT COUNT(*) FROM cases c WHERE c.company_id=co.id AND c.share_company=1 AND NOT EXISTS(SELECT 1 FROM messages m WHERE m.case_id=c.id AND m.author='기업 답변')) AS n_todo
                FROM companies co ORDER BY CASE co.status WHEN 'active' THEN 0 WHEN 'pending' THEN 1 ELSE 2 END,co.name""").fetchall()
        return render_template('biz_master.html',companies=companies,statuses=COMPANY_STATUSES)
    if g.company['status']!='active':return render_template('biz_home.html',cases=[],tab='',counts={})
    tab='done' if request.args.get('tab')=='done' else 'todo'
    with conn() as db:
        rows=db.execute("""SELECT c.id,c.receipt,c.industry,c.category,c.subject,c.status,c.created,
            (SELECT COUNT(*) FROM messages m WHERE m.case_id=c.id AND m.author='기업 답변') AS answers
            FROM cases c WHERE c.company_id=? AND c.share_company=1 AND c.forwarded_at!='' ORDER BY c.id DESC LIMIT 300""",(g.company['id'],)).fetchall()
    counts={'todo':sum(1 for r in rows if not r['answers']),'done':sum(1 for r in rows if r['answers'])}
    cases=[r for r in rows if bool(r['answers'])==(tab=='done')]
    return render_template('biz_home.html',cases=cases,tab=tab,counts=counts)

@app.route('/biz/case/<int:case_id>',methods=['GET','POST'])
@biz_active
def biz_case(case_id):
    with conn() as db:
        case=db.execute("SELECT id,receipt,industry,category,company,subject,description,request_text,status,created,public_consent,published,seen_at FROM cases WHERE id=? AND company_id=? AND share_company=1 AND forwarded_at!=''",(case_id,g.company['id'])).fetchone()
        if not case:abort(404)
        if request.method=='GET' and not g.biz_preview and not case['seen_at']:jebo.mark(db,case_id,'seen_at');notify_later(case_id,'seen')
        if request.method=='POST':
            if g.biz_preview:flash('미리보기에서는 답변할 수 없어요. 기업 담당자 계정으로 답변해요.');return redirect(url_for('biz_case',case_id=case_id))
            body=request.form.get('response','').strip()
            if not body or len(body)>5000:flash('답변을 5,000자 이내로 적어 주세요.');return redirect(url_for('biz_case',case_id=case_id))
            db.execute("INSERT INTO messages(case_id,author,body,created,source) VALUES(?,?,?,?,'biz')",(case_id,'기업 답변',body,now()))
            db.execute('INSERT INTO case_log(case_id,actor,action,created) VALUES(?,?,?,?)',(case_id,g.company['name']+' '+g.biz_user['name'],'기업 답변 등록',now()))
            answer_arrived(db,case)
            notify_later(case_id,'company');ops_answer_alert(case)
            flash('답변을 등록했어요. 제보자에게 바로 보여요.');return redirect(url_for('biz_case',case_id=case_id))
        answers=db.execute("SELECT id,body,created,public,edited,source FROM messages WHERE case_id=? AND author='기업 답변' ORDER BY id",(case_id,)).fetchall()
        revisions=revisions_for(db,[a['id'] for a in answers])
        outcome=db.execute('SELECT outcome,confirmed_at FROM cases WHERE id=?',(case_id,)).fetchone()
        objections=ops_company_requests(db,case_id)
    return render_template('biz_case.html',case=case,answers=answers,revisions=revisions,outcome=outcome,objections=objections)

@app.route('/biz/password',methods=['GET','POST'])
@biz_only
def biz_password():
    if g.biz_preview or g.biz_social:return redirect(url_for('biz_home'))
    if request.method=='POST':
        cur=request.form.get('current','');pw=request.form.get('password','');pw2=request.form.get('password2','')
        if not check_password_hash(g.biz_user['pw_hash'],cur):flash('지금 비밀번호가 맞지 않아요.')
        elif not strong_password(pw):flash('새 비밀번호는 영문과 숫자를 섞어 8자 이상으로 정해 주세요.')
        elif pw!=pw2:flash('새 비밀번호 확인이 일치하지 않아요.')
        else:
            with conn() as db:db.execute('UPDATE company_users SET pw_hash=?,session_ver=session_ver+1 WHERE id=?',(generate_password_hash(pw),g.biz_user['id']))
            session['biz_v']=g.biz_user['session_ver']+1;flash('비밀번호를 바꿨어요.');return redirect(url_for('biz_home'))
    return render_template('biz_password.html')

@app.route('/admin/companies/<int:company_id>/preview',methods=['POST'])
@admin_only
def admin_company_preview(company_id):
    with conn() as db:
        if not db.execute('SELECT 1 FROM companies WHERE id=?',(company_id,)).fetchone():abort(404)
    session['biz_preview']=company_id
    return redirect(url_for('biz_home'))
@app.route('/biz/master/company',methods=['POST'])
def biz_master_company():
    if not g.biz_master:return redirect(url_for('biz_login'))
    cid=request.form.get('company_id',type=int)
    if cid:session['biz_master_company']=cid
    else:session.pop('biz_master_company',None)
    return redirect(url_for('biz_home'))
@app.route('/biz/preview/end',methods=['POST'])
def biz_preview_end():
    session.pop('biz_preview',None)
    return redirect(url_for('admin_companies'))

@app.route('/admin/companies',methods=['GET','POST'])
@admin_only
def admin_companies():
    with conn() as db:
        if request.method=='POST':
            cid=request.form.get('id',type=int);action=request.form.get('action')
            if action in ('master','master_off'):
                if action=='master_off':
                    db.execute("DELETE FROM admin_settings WHERE key IN ('biz_master_id','biz_master_hash','biz_master_ver')");flash('마스터 계정을 껐어요.')
                else:
                    mid=request.form.get('master_id','').strip().lower();pw=request.form.get('password','')
                    if not LOGIN_ID_RE.match(mid):flash('아이디는 영문 소문자·숫자·밑줄로 4~20자로 정해 주세요.')
                    elif db.execute('SELECT 1 FROM company_users WHERE login_id=?',(mid,)).fetchone():flash('기업 담당자가 이미 쓰는 아이디예요.')
                    elif not strong_password(pw):flash('비밀번호는 영문과 숫자를 섞어 8자 이상으로 정해 주세요.')
                    elif pw!=request.form.get('password2',''):flash('비밀번호 확인이 일치하지 않아요.')
                    else:
                        for key,value in (('biz_master_id',mid),('biz_master_hash',generate_password_hash(pw)),('biz_master_ver',secrets.token_hex(8))):
                            db.execute('INSERT INTO admin_settings(key,value,updated) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated=excluded.updated',(key,value,now()))
                        flash(f'마스터 계정을 저장했어요. 기업 로그인 화면에서 {mid} 로 들어가요.')
                return redirect(url_for('admin_companies'))
            if action=='bulk':
                # 운영자 2026-11-16: 기업 간편 등록. 한 줄에 한 기업 '이름 / 다른 이름(쉼표) / 이메일 / 휴대폰' (엑셀에서 붙여 넣으면 탭으로 나뉨)
                added=updated=0;bad=[]
                for line in request.form.get('rows','').splitlines()[:300]:
                    if not line.strip():continue
                    parts=[x.strip() for x in _bulk_split(line)]+['','','','','']
                    name,aliases,email,phone,kakao=parts[0][:120],parts[1],parts[2][:150],re.sub(r'\D','',parts[3]),kakao_url_of(parts[4])
                    if kakao is None:bad.append(name);kakao=''
                    if not norm_company(name):continue
                    if email and not MEMBER_EMAIL_RE.match(email):bad.append(name);email=''
                    if phone and not re.fullmatch(r'01[016789]\d{7,8}',phone):bad.append(name);phone=''
                    aliases=', '.join(x.strip() for x in aliases.split(',') if x.strip())[:300]
                    co=pick_company(db,None,name)
                    if co:
                        # 이미 있으면 빈 칸만 채움 (적어 둔 값은 그대로)
                        new_alias=', '.join(dict.fromkeys([x for x in (co['aliases'] or '').split(', ') if x]+[x for x in aliases.split(', ') if x]))[:300]
                        db.execute("UPDATE companies SET aliases=?,official_email=CASE WHEN official_email='' THEN ? ELSE official_email END,notice_phone=CASE WHEN COALESCE(notice_phone,'')='' THEN ? ELSE notice_phone END,kakao_url=CASE WHEN COALESCE(kakao_url,'')='' THEN ? ELSE kakao_url END WHERE id=?",(new_alias,email,phone,kakao,co['id']))
                        updated+=1;cid2=co['id']
                    else:
                        cid2=db.execute("INSERT INTO companies(name,biz_no,aliases,status,contact_name,contact_phone,contact_email,created,brand,biz_name,official_email,notice_phone,kakao_url) VALUES(?,'',?,'listed','','','',?,'','',?,?,?)",(name,aliases,now(),email,phone,kakao)).lastrowid
                        added+=1
                    if email or phone:ops_send_pending(db,cid2)
                msg=f'새로 {added}곳 등록, {updated}곳 정보를 채웠어요.'
                if bad:msg+=' 이메일·휴대폰·카톡 채널 형식이 맞지 않아 뺀 곳: '+', '.join(dict.fromkeys(bad))[:200]
                flash(msg);return redirect(url_for('admin_companies'))
            if action=='create':
                name=request.form.get('name','').strip()[:120]
                if not norm_company(name):flash('기업 이름을 적어 주세요.');return redirect(url_for('admin_companies'))
                if pick_company(db,None,name):flash('같은 이름의 기업이 이미 있어요.');return redirect(url_for('admin_companies'))
                digits=re.sub(r'\D','',request.form.get('biz_no',''))
                if digits and not biz_no_ok(digits):flash('사업자등록번호를 확인해 주세요.');return redirect(url_for('admin_companies'))
                email=request.form.get('official_email','').strip()[:150]
                if email and not MEMBER_EMAIL_RE.match(email):flash('이메일 주소를 확인해 주세요.');return redirect(url_for('admin_companies'))
                phone=notice_phone_in()
                if phone is None:flash('휴대폰 번호를 확인해 주세요. 010으로 시작하는 번호만 카카오톡으로 받을 수 있어요.');return redirect(url_for('admin_companies'))
                kakao=kakao_url_of(request.form.get('kakao_url',''))
                if kakao is None:flash('카카오톡 채널 주소는 pf.kakao.com/... 처럼 넣어 주세요.');return redirect(url_for('admin_companies'))
                aliases=', '.join(x.strip() for x in request.form.get('aliases','').split(',') if x.strip())[:300]
                db.execute("INSERT INTO companies(name,biz_no,aliases,status,contact_name,contact_phone,contact_email,created,brand,biz_name,official_email,notice_phone,kakao_url) VALUES(?,?,?,'listed','','','',?,?,?,?,?,?)",
                           (name,digits,aliases,now(),request.form.get('brand','').strip()[:120],request.form.get('biz_name','').strip()[:120],email,phone,kakao))
                flash(f'{name}을(를) 등록했어요. 공개 제보가 생기면 기업 페이지가 열려요.');return redirect(url_for('admin_companies'))
            company=db.execute('SELECT * FROM companies WHERE id=?',(cid,)).fetchone() if cid else None
            if not company:abort(404)
            if action=='profile':
                email=request.form.get('official_email','').strip()[:150]
                if email and not MEMBER_EMAIL_RE.match(email):flash('이메일 주소를 확인해 주세요.');return redirect(url_for('admin_companies'))
                name=request.form.get('name','').strip()[:120] or company['name']
                phone=notice_phone_in()
                if phone is None:flash('휴대폰 번호를 확인해 주세요. 010으로 시작하는 번호만 카카오톡으로 받을 수 있어요.');return redirect(url_for('admin_companies'))
                db.execute('UPDATE companies SET name=?,brand=?,biz_name=?,official_email=? WHERE id=?',(name,request.form.get('brand','').strip()[:120],request.form.get('biz_name','').strip()[:120],email,cid))
                if 'notice_phone' in request.form:db.execute('UPDATE companies SET notice_phone=? WHERE id=?',(phone,cid))
                if 'kakao_url' in request.form:
                    kakao=kakao_url_of(request.form.get('kakao_url',''))
                    if kakao is None:flash('카카오톡 채널 주소는 pf.kakao.com/... 처럼 넣어 주세요.')
                    else:db.execute('UPDATE companies SET kakao_url=? WHERE id=?',(kakao,cid))
                if email!=company['official_email']:db.execute("UPDATE companies SET email_source='' WHERE id=?",(cid,))
                if 'domain' in request.form:company_set_domain(db,cid,request.form.get('domain',''))  # 홈페이지 주소 → 로고 자동  # 직접 고친 메일은 '자동 찾음' 표시를 뗌
                n=ops_send_pending(db,cid) if (email or phone) else 0  # 연락처가 생기면 기다리던 정상 제보를 바로 보냄 (운영자 2026-11-13)
                flash(f'{name} 정보를 저장했어요.'+(f' 기다리던 제보 {n}건을 기업에 보냈어요.' if n else ''));return redirect(url_for('admin_companies'))
            if action=='approve' and company['status']=='pending':
                # 공식 이메일 확인 + 운영자 승인. 메일을 못 보낸 경우엔 운영자가 직접 확인했다고 표시해야 승인돼요.
                if not company['email_verified_at']:
                    if request.form.get('manual')!='1':flash(f"{company['name']}: 담당자 이메일 확인이 아직이에요. 직접 확인했다면 '직접 확인 후 승인'을 눌러 주세요.");return redirect(url_for('admin_companies'))
                    db.execute('UPDATE companies SET email_verified_at=? WHERE id=?',(now()+' 운영자 확인',cid))
                target=db.execute("SELECT * FROM companies WHERE id=? AND status='listed'",(int(company['claim_id']),)).fetchone() if company['claim_id'] and request.form.get('merge','1')=='1' else None
                if target:
                    # 미리 등록된 기업 페이지에 합침: 담당자 계정을 옮기고, 신청서 줄은 지움 (제보는 그대로)
                    db.execute("UPDATE companies SET status='active',approved=?,biz_no=?,contact_name=?,contact_phone=?,contact_email=?,email_verified_at=? WHERE id=?",
                               (now(),company['biz_no'],company['contact_name'],company['contact_phone'],company['contact_email'],company['email_verified_at'] or now()+' 운영자 확인',target['id']))
                    db.execute('UPDATE company_users SET company_id=?,session_ver=session_ver+1 WHERE company_id=?',(target['id'],cid))
                    db.execute('UPDATE cases SET company_id=? WHERE company_id=?',(target['id'],cid))
                    db.execute('DELETE FROM companies WHERE id=?',(cid,))
                    flash(f"{company['name']} 가입을 승인하고 등록돼 있던 '{target['name']}' 기업 페이지에 합쳤어요.")
                    return redirect(url_for('admin_companies'))
            if action in ('statement_ok','statement_no'):
                if not company['statement_draft']:abort(400)
                if action=='statement_ok':
                    db.execute("UPDATE companies SET statement=statement_draft,statement_at=?,statement_draft='',statement_draft_at='' WHERE id=?",(now(),cid));flash(f"{company['name']} 공식 입장을 기업 페이지에 공개했어요.")
                else:
                    db.execute("UPDATE companies SET statement_draft='',statement_draft_at='' WHERE id=?",(cid,));flash(f"{company['name']} 공식 입장을 공개하지 않았어요.")
                return redirect(url_for('admin_companies'))
            if action=='statement_off':
                db.execute("UPDATE companies SET statement='',statement_at='' WHERE id=?",(cid,));flash(f"{company['name']} 공식 입장을 내렸어요.");return redirect(url_for('admin_companies'))
            if action in ('approve','reject','stop','start'):
                status={'approve':'active','start':'active','reject':'rejected','stop':'stopped'}[action]
                if action=='start' and company['status']=='stopped' and not db.execute('SELECT 1 FROM company_users WHERE company_id=?',(cid,)).fetchone():status='listed'
                db.execute('UPDATE companies SET status=?,approved=? WHERE id=?',(status,now() if status=='active' and not company['approved'] else company['approved'],cid))
                if status!='active':db.execute('UPDATE company_users SET session_ver=session_ver+1 WHERE company_id=?',(cid,))
                flash(f"{company['name']}: {COMPANY_STATUSES[status]}(으)로 바꿨어요.")
            elif action=='optin':
                db.execute("UPDATE companies SET notice_optout='' WHERE id=?",(cid,));flash(f"{company['name']}에 다시 안내 메일을 보낼 수 있어요.")
            elif action=='aliases':
                aliases=', '.join(a.strip() for a in request.form.get('aliases','').split(',') if a.strip())[:300]
                db.execute('UPDATE companies SET aliases=? WHERE id=?',(aliases,cid));flash(f"{company['name']} 다른 이름을 저장했어요.")
            elif action=='reset':
                pw=request.form.get('password','')
                if not strong_password(pw):flash('새 비밀번호는 영문과 숫자를 섞어 8자 이상으로 정해 주세요.')
                else:
                    db.execute("UPDATE company_users SET pw_hash=?,session_ver=session_ver+1,failed=0,locked_until='' WHERE company_id=? AND user_id IS NULL",(generate_password_hash(pw),cid))
                    flash(f"{company['name']} 담당자 비밀번호를 바꿨어요. 직접 알려 주세요.")
            else:abort(400)
            return redirect(url_for('admin_companies'))
        companies=db.execute("""SELECT co.*,(SELECT login_id FROM company_users WHERE company_id=co.id AND user_id IS NULL ORDER BY id LIMIT 1) AS login_id,
            (SELECT group_concat(name,', ') FROM company_users WHERE company_id=co.id AND user_id IS NOT NULL) AS social_staff,
            (SELECT COUNT(*) FROM cases WHERE company_id=co.id) AS n_cases
            FROM companies co ORDER BY CASE co.status WHEN 'pending' THEN 0 WHEN 'active' THEN 1 WHEN 'listed' THEN 2 ELSE 3 END,co.id DESC""").fetchall()
        # 운영자 2026-12-30: 기업이 수백 곳이라 찾기·상태별로 보기 (목록은 화면에서만 거름)
        st_counts={}
        for r in companies:st_counts[r['status']]=st_counts.get(r['status'],0)+1
    claims={r['id']:r['name'] for r in companies if r['status']=='listed'}
    q=' '.join(request.args.get('q','').split())[:60];st=request.args.get('st','')
    shown=[r for r in companies if (not st or r['status']==st) and (not q or any(q.lower() in (r[k] or '').lower() for k in ('name','brand','aliases','biz_name','official_email','contact_email')))]
    return render_template('admin_companies.html',companies=shown,all_count=len(companies),st_counts=st_counts,q=q,st=st,statuses=dict(COMPANY_STATUSES,listed='등록만'),claims=claims,master_id=admin_setting('biz_master_id'))

# ---- 집단 피해 공동 대응 (/groups) -------------------------------------------
# 같은 업체·같은 피해가 쌓이면 운영자가 공동 대응을 열고 피해자 참여 신청을 받음.
# 센터는 피해자를 모으고 공식 절차를 안내할 뿐, 변호사를 소개하거나 수수료를 받지 않음(변호사법).
# 참여자 연락처는 관리자만 보고, 공동 대응을 맡은 변호사·기관 제공은 참여자가 따로 동의한 경우만.
GROUP_STATUSES={'review':'검토 중','open':'참여 모집 중','active':'공동 대응 진행 중','closed':'종료','rejected':'반려'}
GROUP_PUBLIC=('open','active','closed')  # 사이트에 보이는 상태 (검토 중·반려는 관리자와 제안자만)
GROUP_TARGET=50  # 기본 목표 인원 (한국소비자원 집단분쟁조정 신청 기준)
app.jinja_env.globals['GROUP_STATUSES']=GROUP_STATUSES
with conn() as db:
    db.execute('''CREATE TABLE IF NOT EXISTS damage_groups(id INTEGER PRIMARY KEY,title TEXT NOT NULL,company TEXT NOT NULL,summary TEXT NOT NULL DEFAULT '',guide TEXT NOT NULL DEFAULT '',status TEXT NOT NULL DEFAULT 'open',created TEXT NOT NULL,updated TEXT NOT NULL)''')
    db.execute('''CREATE TABLE IF NOT EXISTS group_members(id INTEGER PRIMARY KEY,group_id INTEGER NOT NULL,name TEXT NOT NULL,phone TEXT NOT NULL,email TEXT NOT NULL DEFAULT '',detail TEXT NOT NULL,amount TEXT NOT NULL DEFAULT '',share_consent INTEGER NOT NULL DEFAULT 0,ip_hash TEXT NOT NULL DEFAULT '',created TEXT NOT NULL,FOREIGN KEY(group_id) REFERENCES damage_groups(id))''')
    if 'group_id' not in {r['name'] for r in db.execute('PRAGMA table_info(cases)')}:db.execute('ALTER TABLE cases ADD COLUMN group_id INTEGER')
    if 'views' not in {r['name'] for r in db.execute('PRAGMA table_info(cases)')}:db.execute('ALTER TABLE cases ADD COLUMN views INTEGER NOT NULL DEFAULT 0')  # 운영자 2026-11-03: 제보 조회수
    gcols={r['name'] for r in db.execute('PRAGMA table_info(damage_groups)')}
    if 'target' not in gcols:db.execute(f'ALTER TABLE damage_groups ADD COLUMN target INTEGER NOT NULL DEFAULT {GROUP_TARGET}')
    if 'proposed' not in gcols:db.execute('ALTER TABLE damage_groups ADD COLUMN proposed INTEGER NOT NULL DEFAULT 0')  # 소비자가 제안한 것

def home_groups(limit):
    # 메인 화면: 참여 모집·진행 중인 공동 대응 (참여 인원 많은 순)
    if not GROUPS_ON:return []
    with conn() as db:
        return db.execute("""SELECT g.*,(SELECT COUNT(*) FROM group_members m WHERE m.group_id=g.id) AS n_members FROM damage_groups g
            WHERE g.status IN ('open','active') ORDER BY CASE g.status WHEN 'open' THEN 0 ELSE 1 END,n_members DESC,g.id DESC LIMIT ?""",(limit,)).fetchall()
app.jinja_env.globals['home_groups']=home_groups

def group_for_case(db,case_id,company):
    # 그 제보가 연결된 공동 대응, 없으면 같은 업체 이름의 공개 공동 대응(모집·진행 중)
    if not GROUPS_ON:return None
    grp=db.execute("SELECT g.* FROM damage_groups g JOIN cases c ON c.group_id=g.id WHERE c.id=? AND g.status IN ('open','active','closed')",(case_id,)).fetchone()
    if grp:return grp
    target=norm_company(company)
    for g_ in db.execute("SELECT * FROM damage_groups WHERE status IN ('open','active') ORDER BY id DESC").fetchall():
        name=norm_company(g_['company'])
        if target and name and (name in target or target in name):return g_
    return None

@app.route('/groups')
def groups():
    if not GROUPS_ON:abort(404)
    with conn() as db:
        rows=db.execute("""SELECT g.*,(SELECT COUNT(*) FROM group_members m WHERE m.group_id=g.id) AS n_members,
            (SELECT COUNT(*) FROM cases c WHERE c.group_id=g.id) AS n_cases FROM damage_groups g
            WHERE g.status IN ('open','active','closed') ORDER BY CASE g.status WHEN 'open' THEN 0 WHEN 'active' THEN 1 ELSE 2 END,g.id DESC""").fetchall()
    return render_template('groups.html',groups=rows,statuses=GROUP_STATUSES)

def group_join_fields():
    # 참여 신청(제안 포함) 입력 확인. 문제가 있으면 (None, 안내 문구)
    f={k:request.form.get(k,'').strip() for k in ('name','phone','email','detail','amount')}
    if not (1<=len(f['name'])<=40 and PHONE_INPUT.match(f['phone']) and 5<=len(f['detail'])<=2000 and len(f['amount'])<=60) or not request.form.get('consent'):
        return None,ui_text('msg.group_required','이름, 연락처, 피해 내용과 개인정보 수집·이용 동의를 확인해 주세요.')
    if f['email'] and (len(f['email'])>120 or not MEMBER_EMAIL_RE.match(f['email'])):return None,ui_text('msg.report_email','이메일 주소를 확인해 주세요.')
    f['share_consent']=int(bool(request.form.get('share_consent')))
    return f,''
def add_group_member(db,group_id,f):
    db.execute('INSERT INTO group_members(group_id,name,phone,email,detail,amount,share_consent,ip_hash,created) VALUES(?,?,?,?,?,?,?,?,?)',
               (group_id,f['name'],f['phone'],f['email'],f['detail'],f['amount'],f['share_consent'],ip_hash(),now()))
def too_many_group_posts(db,hours=1,limit=5,table='group_members'):
    since=(datetime.datetime.now()-datetime.timedelta(hours=hours)).isoformat(timespec='seconds')
    return db.execute(f'SELECT COUNT(*) FROM {table} WHERE ip_hash=? AND created>=?',(ip_hash(),since)).fetchone()[0]>=limit

@app.route('/groups/new',methods=['GET','POST'])
def group_new():
    # 소비자가 공동 대응을 제안. 운영자 확인 뒤 공개되고, 제안자가 첫 참여자가 됨.
    if not GROUPS_ON:abort(404)
    if request.method=='GET':return render_template('group_new.html')
    if request.form.get('website'):abort(400)
    title=request.form.get('title','').strip();company=request.form.get('company','').strip()
    f,error=group_join_fields()
    if not error and not (5<=len(title)<=80 and 1<=len(company)<=60):error=ui_text('msg.group_new_required','업체 이름과 제목을 확인해 주세요.')
    with conn() as db:
        if not error and db.execute("SELECT COUNT(*) FROM group_members m JOIN damage_groups g ON g.id=m.group_id WHERE g.proposed=1 AND m.ip_hash=? AND m.created>=?",(ip_hash(),(datetime.datetime.now()-datetime.timedelta(days=1)).isoformat(timespec='seconds'))).fetchone()[0]>=3:
            error=ui_text('msg.group_rate','잠시 후 다시 신청해 주세요.')
        if error:
            flash(error);return render_template('group_new.html'),400
        gid=db.execute("INSERT INTO damage_groups(title,company,summary,status,proposed,created,updated) VALUES(?,?,?,'review',1,?,?)",(title,company,f['detail'],now(),now())).lastrowid
        add_group_member(db,gid,f)
    session['proposed_groups']=(session.get('proposed_groups') or [])[-9:]+[gid]
    flash(ui_text('msg.group_proposed','공동 대응 제안을 받았어요. 센터가 내용을 확인한 뒤 공개하면 다른 소비자들이 참여할 수 있어요.'))
    return redirect(url_for('group_page',group_id=gid))

@app.route('/groups/<int:group_id>',methods=['GET','POST'])
def group_page(group_id):
    if not GROUPS_ON:abort(404)
    with conn() as db:
        grp=db.execute('SELECT * FROM damage_groups WHERE id=?',(group_id,)).fetchone()
        if not grp or (grp['status'] not in GROUP_PUBLIC and not admin_active() and group_id not in (session.get('proposed_groups') or [])):abort(404)
        if request.method=='POST':
            if grp['status']!='open':abort(400)
            if request.form.get('website'):abort(400)
            f,error=group_join_fields()
            if error:flash(error)
            elif too_many_group_posts(db):flash(ui_text('msg.group_rate','잠시 후 다시 신청해 주세요.'))
            else:
                add_group_member(db,group_id,f)
                flash(ui_text('msg.group_done','참여 신청을 받았어요. 진행 상황이 생기면 남겨 주신 연락처로 안내드릴게요.'))
                return redirect(url_for('group_page',group_id=group_id)+'#join')
            return render_template('group.html',grp=grp,statuses=GROUP_STATUSES,n_members=db.execute('SELECT COUNT(*) FROM group_members WHERE group_id=?',(group_id,)).fetchone()[0],cases=report_rows('group_id=?',(group_id,),50)),400
        n_members=db.execute('SELECT COUNT(*) FROM group_members WHERE group_id=?',(group_id,)).fetchone()[0]
    return render_template('group.html',grp=grp,statuses=GROUP_STATUSES,n_members=n_members,cases=report_rows('group_id=?',(group_id,),50))

@app.route('/admin/groups',methods=['GET','POST'])
@admin_only
def admin_groups():
    with conn() as db:
        if request.method=='POST':
            f={k:request.form.get(k,'').strip() for k in ('title','company','summary')}
            if not (2<=len(f['title'])<=120 and 1<=len(f['company'])<=120 and len(f['summary'])<=3000):flash('제목과 업체를 적어 주세요.');return redirect(url_for('admin_groups'))
            gid=db.execute("INSERT INTO damage_groups(title,company,summary,status,created,updated) VALUES(?,?,?,'open',?,?)",(f['title'],f['company'],f['summary'],now(),now())).lastrowid
            flash('공동 대응을 열었어요. 관련 제보를 연결하고 안내 문구를 다듬어 주세요.');return redirect(url_for('admin_group',group_id=gid))
        rows=db.execute("""SELECT g.*,(SELECT COUNT(*) FROM group_members m WHERE m.group_id=g.id) AS n_members,
            (SELECT COUNT(*) FROM cases c WHERE c.group_id=g.id) AS n_cases FROM damage_groups g ORDER BY CASE g.status WHEN 'review' THEN 0 ELSE 1 END,g.id DESC""").fetchall()
    return render_template('admin_groups.html',group_rows=rows,statuses=GROUP_STATUSES)

@app.route('/admin/groups/<int:group_id>',methods=['GET','POST'])
@admin_only
def admin_group(group_id):
    with conn() as db:
        grp=db.execute('SELECT * FROM damage_groups WHERE id=?',(group_id,)).fetchone()
        if not grp:abort(404)
        if request.method=='POST':
            action=request.form.get('action')
            if action=='save':
                f={k:request.form.get(k,'').strip() for k in ('title','company','summary','guide','status')}
                target=request.form.get('target',GROUP_TARGET,type=int)
                if f['status'] not in GROUP_STATUSES or not (2<=len(f['title'])<=120 and 1<=len(f['company'])<=120 and len(f['summary'])<=3000 and len(f['guide'])<=3000) or not 2<=(target or 0)<=100000:abort(400)
                db.execute('UPDATE damage_groups SET title=?,company=?,summary=?,guide=?,status=?,target=?,updated=? WHERE id=?',(f['title'],f['company'],f['summary'],f['guide'],f['status'],target,now(),group_id));flash('저장했어요.')
            elif action in ('approve','reject'):
                db.execute('UPDATE damage_groups SET status=?,updated=? WHERE id=?',('open' if action=='approve' else 'rejected',now(),group_id))
                flash('공개했어요. 이제 사이트에서 참여 신청을 받아요.' if action=='approve' else '반려했어요. 사이트에 보이지 않아요.')
            elif action=='link':
                ids=[int(x) for x in re.findall(r'\d+',request.form.get('case_ids',''))][:50]
                n=0
                for cid in ids:
                    if db.execute('UPDATE cases SET group_id=? WHERE id=?',(group_id,cid)).rowcount:
                        n+=1;db.execute('INSERT INTO case_log(case_id,actor,action,created) VALUES(?,?,?,?)',(cid,'대표',f"공동 대응 연결: {grp['title']}",now()))
                flash(f'제보 {n}건을 연결했어요.')
            elif action=='unlink':
                cid=request.form.get('case_id',type=int)
                db.execute('UPDATE cases SET group_id=NULL WHERE id=? AND group_id=?',(cid,group_id));flash('연결을 해제했어요.')
            elif action=='remove_member':
                db.execute('DELETE FROM group_members WHERE id=? AND group_id=?',(request.form.get('member_id',type=int),group_id));flash('참여 신청을 지웠어요.')
            else:abort(400)
            return redirect(url_for('admin_group',group_id=group_id))
        cases=db.execute('SELECT id,receipt,subject,company,status,public_consent FROM cases WHERE group_id=? ORDER BY id DESC',(group_id,)).fetchall()
        members=db.execute('SELECT * FROM group_members WHERE group_id=? ORDER BY id DESC',(group_id,)).fetchall()
    return render_template('admin_group.html',grp=grp,cases=cases,members=members,statuses=GROUP_STATUSES)

@app.route('/admin/groups/<int:group_id>/members.csv')
@admin_only
def admin_group_csv(group_id):
    import csv,io
    with conn() as db:
        grp=db.execute('SELECT * FROM damage_groups WHERE id=?',(group_id,)).fetchone()
        if not grp:abort(404)
        members=db.execute('SELECT * FROM group_members WHERE group_id=? ORDER BY id',(group_id,)).fetchall()
    out=io.StringIO();w=csv.writer(out)
    w.writerow(['신청일','이름','연락처','이메일','피해 금액','피해 내용','변호사·기관 연락처 제공 동의'])
    for m in members:w.writerow([m['created'][:16].replace('T',' '),m['name'],m['phone'],m['email'],m['amount'],m['detail'],'동의' if m['share_consent'] else '미동의'])
    resp=app.response_class('﻿'+out.getvalue(),mimetype='text/csv')
    resp.headers['Content-Disposition']=f"attachment; filename=group-{group_id}-members.csv";resp.headers['Cache-Control']='no-store'
    return resp

# 기업별 공개 페이지·기업 검색 (jebo.py)
_jebo=types.SimpleNamespace(**globals());jebo.install(_jebo)
send_company_verify=_jebo.send_company_verify
# 3차 운영 자동화: 심사 보조·기업 통지·알림·정정·삭제·이의·운영 통계 (ops.py)
_ops=types.SimpleNamespace(**globals());ops.install(_ops)
for _k in ('ops_handle_form','OPS_FORMS','ops_context','ops_member_alert','ops_admin_alert','ops_answer_alert','ops_risk_alert','ops_reporter_extras','ops_company_objection','ops_company_requests','ops_home_extras','ops_auto_forward','ops_contact_needed','ops_send_pending','ops_contact_saved','ops_answer_clocks','ops_overdue_ids'):globals()[_k]=getattr(_ops,_k)
# 기업 대응 관리: AI 기업 입장 요청서, 기업 연락처, 전달 기록, 기업 답변 등록 (companydesk.py)
_desk=types.SimpleNamespace(**globals());companydesk.install(_desk)
for _k in ('desk_context','desk_handle_form','DESK_FORMS','desk_after_submit','desk_generate'):globals()[_k]=getattr(_desk,_k)
# AI 제보 분류(취재 검토·자동 응답)와 법률 안내 답변 (triage.py)
_tri=types.SimpleNamespace(**globals());triage.install(_tri)
for _k in ('triage_context','triage_handle_form','TRIAGE_FORMS','triage_after_submit','triage_run','triage_counts','triage_rows'):globals()[_k]=getattr(_tri,_k)
# 회원 확장: 카카오·네이버 로그인, 예전 제보 연결, 기업 소속 인증 신청 (members.py)
_members=types.SimpleNamespace(**globals());members.install(_members)
for _k in ('login_methods','membership_of','admin_memberships','admin_membership_action','delete_member_extras'):globals()[_k]=getattr(_members,_k)
# 앱 포장 준비: 서비스 워커·오프라인 화면·앱 링크 확인 파일·회원 알림함·웹 푸시 (appready.py)
_appr=types.SimpleNamespace(**globals());appready.install(_appr)
for _k in ('member_alert','case_alert','delete_app_extras'):globals()[_k]=getattr(_appr,_k)
# 소보루 브랜드 바꾸기·생활정보·이달의 기업 답변 순위 (soboru.py)
_soboru=types.SimpleNamespace(**globals());soboru.install(_soboru)
# 공개 제보 공감('나도 겪었어요')·댓글 (casetalk.py)
_talk=types.SimpleNamespace(**globals());casetalk.install(_talk)
delete_case_comment=_talk.delete_case_comment
# AI 일러스트: 관리자가 그리고 게시한 그림을 카드에 (soboru_art.py)
_art=types.SimpleNamespace(**globals());soboru_art.install(_art)
# 네이버 API HUB: 생활정보 통합 검색·검색 추이·쇼핑 관심도 (naverhub.py)
_naver=types.SimpleNamespace(**globals());naverhub.install(_naver)
# 소비자 법률 질문창(/ask)과 관리자 > 법령 학습: 법령 PDF를 올려 조문 모음에 더함 (lawask.py)
_ask=types.SimpleNamespace(**globals());lawask.install(_ask)
# AI 분석 기사: 네이버·법제처·소보루 공개 통계로 초안을 쓰고 운영자가 게시 (soboru_writer.py)
_writer=types.SimpleNamespace(**globals());soboru_writer.install(_writer)
# AI 소비자 상담 새 버전: 유형 분류·키워드+임베딩 검색·근거 확인·상담 기록·관리자 대시보드 (lawrag.py, 관리자 설정으로 켤 때만 손님에게 보임)
_rag=types.SimpleNamespace(**globals());lawrag.install(_rag)
import soboru_letter;soboru_letter.install(types.SimpleNamespace(**globals()))  # 소보루 레터: 주간 뉴스레터·구독·발송 (soboru_letter.py)
import report_talk;report_talk.install(types.SimpleNamespace(**globals()))  # 대화로 제보하기: AI가 묻고 초안을 채움 (report_talk.py)
import hero_photos;hero_photos.install(types.SimpleNamespace(**globals()))  # 첫 화면 배경 사진: 실제 제보 사진을 가린 사본으로 (hero_photos.py)
import howto;howto.install(types.SimpleNamespace(**globals()))  # 분쟁·대응: 상황별 대응 글 (howto.py)
import case_shots;_cs=types.SimpleNamespace(**globals());case_shots.install(_cs);case_shots_fill=_cs.case_shots_fill  # 첫 화면 아래 '사진으로 보는 제보': 이름·번호만 가린 사본 (case_shots.py)
import experts;experts.install(types.SimpleNamespace(**globals()))  # 전문가 등록: 관리자 초대 링크·직접 신청, 승인되면 댓글에 전문가 표시 (experts.py)
import expert_mail;expert_mail.install(types.SimpleNamespace(**globals()))  # 자문단 섭외 메일: 로펌 이름 넣고 하이웍스용 HTML 복사 (expert_mail.py)
import partners;partners.install(types.SimpleNamespace(**globals()))  # 협력 기관 로고 띠·배너 (partners.py)
import buycheck;buycheck.install(types.SimpleNamespace(**globals()))  # 사기 전에 확인: 업종별 피해 주의 글 (buycheck.py)
import crosslogin;crosslogin.install(types.SimpleNamespace(**globals()))  # 소비자고발제보센터·소보루 로그인 하나로 (crosslogin.py)

import scamwatch;scamwatch.install(types.SimpleNamespace(**globals()))  # 사기 주의: 사기 사이트·번호 신고·검색·지역 지도 (scamwatch.py)
import aialert;aialert.install(types.SimpleNamespace(**globals()))  # OpenAI 충전금이 바닥나면 관리자 화면에 알림 (aialert.py)
import aiusage;aiusage.install(types.SimpleNamespace(**globals()))  # 기능별 AI 호출 횟수·토큰 기록 (aiusage.py)
import public_data;public_data.install(types.SimpleNamespace(**globals()))
import article_drafts;article_drafts.install(types.SimpleNamespace(**globals()))
import article_data;article_data.install(types.SimpleNamespace(**globals()))  # 기사용 제보 자료: 집계·답변 받은 제보 목록 복사 (article_data.py, 운영자 2027-01-01)
import ai_writer;ai_writer.install(types.SimpleNamespace(**globals()))  # AI 기사 쓰기: 보도자료·원문 → 오민주 기자 문체 기사 초안 (운영자 2026-11-17)  # 기사 초안함: 기사 스레드 초안을 관리자에서 고치고 복사 (운영자 2026-11-15)  # 공공데이터: 서버가 매일 받아 두고 관리자에서 봄 (public_data.py)
import phoneauth;phoneauth.install(types.SimpleNamespace(**globals()))  # 휴대폰 번호로 시작하기 (phoneauth.py)
import soboru_cm;soboru_cm.install(types.SimpleNamespace(**globals()))  # 소보루 커뮤니티: 내돈내산 후기 피드·골라주세요·수다방·사장님 소식 (soboru_cm.py)
import storeqr;storeqr.install(types.SimpleNamespace(**globals()))  # 매장 QR: 스티커 QR을 찍으면 /q/<번호>에서 별점·칩으로 사장님께 후기 (storeqr.py)
import soboru_people;soboru_people.install(types.SimpleNamespace(**globals()))  # 소보루 이웃: 프로필·이웃 페이지·구독 (soboru_people.py)
import soboru_tools;soboru_tools.install(types.SimpleNamespace(**globals()))  # 소비자 상담소: 계산기·사전·법령 찾기 (soboru_tools.py)
import soboru_jobs;soboru_jobs.install(types.SimpleNamespace(**globals()))  # 동네일자리: 무료 구인·구직 + 공공 채용정보 (soboru_jobs.py)
import soboru_town;soboru_town.install(types.SimpleNamespace(**globals()))  # 우리 동네 정보: 이웃이 추천하는 동네 장소 (soboru_town.py)
import soboru_search;soboru_search.install(types.SimpleNamespace(**globals()))  # 통합 검색: 머리글 검색창 + /search (soboru_search.py)
import seo_ai;seo_ai.install(types.SimpleNamespace(**globals()))  # AI·검색 최적화: 서비스 소개(/about)·제보센터용 llms.txt (seo_ai.py)
import site_visits;site_visits.install(types.SimpleNamespace(**globals()))  # 방문 통계: 사이트별 방문자·들어온 곳·많이 본 화면 (site_visits.py)
import soboru_examples;soboru_examples.auto(types.SimpleNamespace(**globals()))
import company_logo;_cl=types.SimpleNamespace(**globals());company_logo.install(_cl);company_set_domain=_cl.company_set_domain  # 기업 로고: 도메인에서 자동으로 (company_logo.py)
import company_mail;company_mail.auto(types.SimpleNamespace(**globals()))
import company_web_email;company_web_email.install(types.SimpleNamespace(**globals()))  # 기업 홈페이지에서 고객센터·홍보 메일 찾기 (company_web_email.py)
import mag_admin;mag_admin.install(types.SimpleNamespace(**globals()))  # 소보루 매거진 관리자: 전환 버튼·기사 CMS·첫 화면 편집·얼굴 모자이크 (mag_admin.py)
import mag_seo;mag_seo.install(types.SimpleNamespace(**globals()))
import mag_feed;mag_feed.install(types.SimpleNamespace(**globals()))  # 소보루 매거진에 소비자를위한신문 기사 자동 연동 (mag_feed.py, 운영자 2026-11-15)  # 소보루 매거진 검색 노출: soboru.co.kr 첫 화면·사이트맵·RSS·소유확인 (mag_seo.py)
import mag_assist;mag_assist.install(types.SimpleNamespace(**globals()))  # 매거진 기사 쓰기 AI 도움: 초안·다듬기·맞춤법·제목·요약 (mag_assist.py)
import mag_manage;mag_manage.install(types.SimpleNamespace(**globals()))  # 매거진 관리: 광고·환경설정·접수글 (mag_manage.py)
import mag_made;mag_made.install(types.SimpleNamespace(**globals()))  # 만든 카드뉴스·릴스 보관함 (mag_made.py)
import mag_maker;mag_maker.install(types.SimpleNamespace(**globals()))  # 카드뉴스·릴스 만들기 (mag_maker.py)
import auto_content;auto_content.install(types.SimpleNamespace(**globals()))  # 자동 카드뉴스·릴스 (auto_content.py, 2026-11-06)
import mag_editors;mag_editors.install(types.SimpleNamespace(**globals()))  # 소보루 매거진 에디터 계정·승인·통계 (mag_editors.py)
import singo;singo.install(types.SimpleNamespace(**globals()))  # 해결 도우미: 유형별 신고 기관·준비물·신고서·내용증명·해결까지 할 일 (singo.py, 운영자 2026-11-13)
import app_screens;app_screens.install(types.SimpleNamespace(**globals()))  # 소보루고발 앱 전용 홈·기업 순위·공동 대응 (app_screens.py, 운영자 2026-11-11)
company_fix.fix_old_cases(conn,link_company)  # 예전 제보의 큰 기업 이름 오타도 고침 (company_fix.py)
link_all_cases()  # 큰 기업 미리 등록: 처음 배포할 때 한 번만 (company_mail.py, data/companies_seed.csv)  # 소보루 커뮤니티 예시 글: 처음 배포할 때 한 번만 (soboru_examples.py)

if __name__=='__main__':app.run(debug=False)
import moabap;app.wsgi_app=moabap.mount(app.wsgi_app)  # 모아밥: MOABAP_HOST 주소로 오면 모아배달 앱, 따로 DB (moabap/, 운영자 2026-11-11)
import mitgo;app.wsgi_app=mitgo.mount(app.wsgi_app)  # 믿고가게: MITGO_HOST 주소로 오면 진짜 후기 가게 평판, 따로 DB (mitgo/, 운영자 2026-11-15)
import daepyeong;app.wsgi_app=daepyeong.mount(app.wsgi_app)  # 대중평: DAEPYEONG_HOST 주소로 오면 맛집 별점 리뷰, 따로 DB (daepyeong/, 운영자 2026-12-20)
