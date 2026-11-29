"""소비자고발제보센터 3차: 운영 자동화.
- 운영자 제보 검토: 중복 제보 후보, 개인정보 노출 의심, 보완 요청
- 기업 통지와 이력: 기업 공식 이메일로 안내(답변 링크), 발송·직접 연락 기록, 빈도 제한, 수신 거부
  운영자 결정 2026-10-21: 검토 '정상'으로 승인하면 기업에 자동 전달, 답이 없으면 제보자가 '답변 독촉'을 누를 수 있음
- 이메일 알림: 소비자(보완 요청·전달 확인), 가입 기업(새 제보·추가 의견·추가 자료), 운영자(기업 답변·정정·삭제·이의, 개인정보 위험)
- 정정·삭제 요청(제보자)과 이의 신청(기업): 접수 → 운영자 처리 → 결과 안내
- 운영 통계: 실제 DB로 계산하고 집계 기간과 산식을 함께 보여 줌
app.py 끝에서 install(S)로 붙임 (jebo.py와 같은 방식).
"""
import datetime, hashlib, json, os, re, secrets
import company_mail
from pathlib import Path
from flask import request, redirect, url_for, flash, abort, render_template, session, g, has_request_context, after_this_request

REQUEST_KINDS = {'correct': '정정 요청', 'delete': '삭제 요청', 'objection': '기업 이의 신청'}
REQUEST_STATUSES = ('접수', '처리 완료', '반려')
FOLLOWUP_LINE = '제보자가 귀사 답변을 보고 추가 의견을 남겼습니다. 아래 링크에서 확인하고 다시 답변해 주시기 바랍니다.'
NOTICE_KINDS = {'first': '첫 안내', 'remind': '재안내', 'manual': '직접 연락 기록'}
NOTICE_GAP_HOURS = 72          # 같은 제보로 기업에 다시 메일을 보내려면 이만큼 지나야 함
NOTICE_MAX_PER_CASE = 3        # 제보 하나로 기업에 보내는 안내 메일 최대 횟수
NOTICE_MAX_PER_COMPANY_DAY = 20  # 기업 한 곳에 하루에 보내는 안내 메일 최대 횟수
ALERT_GAP_MINUTES = 30         # 가입 기업 알림(추가 의견·자료)은 같은 제보로 이 간격 안에 한 번만
DELAY_DAYS = 7                 # 이만큼 아무 처리 기록이 없으면 '처리 지연'
MAX_CASE_FILES = 10            # 제보 하나에 붙일 수 있는 첨부 파일 (처음 + 추가 자료)
NUDGE_AFTER_DAYS = 3           # 기업에 전달된 뒤 이만큼 답이 없으면 제보자가 독촉할 수 있음
NUDGE_MAX = 2                  # 제보 하나에 독촉 횟수
STAT_PERIODS = {'30': '최근 30일', '90': '최근 90일', '365': '최근 1년', 'all': '전체 기간'}

RISK = [('전화번호', re.compile(r'01[016789][-\s.]?\d{3,4}[-\s.]?\d{4}')),
        ('이메일', re.compile(r'[\w.+-]+@[\w-]+\.[\w.-]+')),
        ('주민등록번호', re.compile(r'\d{6}\s?-\s?[1-4]\d{6}')),
        ('계좌번호', re.compile(r'\d{2,6}-\d{2,6}-\d{2,8}')),
        ('상세 주소', re.compile(r'\d+\s?동\s?\d+\s?호'))]


def risks(*texts):
    """개인정보로 보이는 내용 종류. 공개 전 운영자가 꼭 가리도록 표시만 하고, 자동으로 고치지는 않음."""
    return [name for name, rx in RISK if any(rx.search(t or '') for t in texts)]


def migrate(db):
    db.execute('''CREATE TABLE IF NOT EXISTS company_notices(id INTEGER PRIMARY KEY,case_id INTEGER NOT NULL,company_id INTEGER,kind TEXT NOT NULL,
        target TEXT NOT NULL DEFAULT '',status TEXT NOT NULL,memo TEXT NOT NULL DEFAULT '',actor TEXT NOT NULL DEFAULT '',created TEXT NOT NULL)''')
    db.execute('''CREATE TABLE IF NOT EXISTS case_requests(id INTEGER PRIMARY KEY,case_id INTEGER NOT NULL,who TEXT NOT NULL,kind TEXT NOT NULL,body TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT '접수',result TEXT NOT NULL DEFAULT '',created TEXT NOT NULL,handled_at TEXT NOT NULL DEFAULT '',actor TEXT NOT NULL DEFAULT '')''')
    db.execute('CREATE INDEX IF NOT EXISTS company_notices_case ON company_notices(case_id)')
    db.execute('CREATE INDEX IF NOT EXISTS case_requests_case ON case_requests(case_id)')
    cols = {r['name'] for r in db.execute('PRAGMA table_info(companies)')}
    for c in ('notice_optout', 'optout_token', 'email_source', 'notice_phone', 'kakao_url'):  # kakao_url: 기업 카카오톡 채널 (운영자 2026-11-16: 소보루 카톡 계정으로 직접 보냄)  # notice_phone: 안내를 카카오톡(알림톡·문자)으로 받을 휴대폰 (운영자 2026-11-10)
        if c not in cols: db.execute(f"ALTER TABLE companies ADD COLUMN {c} TEXT NOT NULL DEFAULT ''")
    cols = {r['name'] for r in db.execute('PRAGMA table_info(cases)')}
    for c in ('supplement_at', 'returned_at', 'followup_at'):  # returned_at: 반려 사유를 보내 돌려보낸 때, followup_at: 제보자가 추가 불만을 낸 때 (운영자 2026-11-16)
        if c not in cols: db.execute(f"ALTER TABLE cases ADD COLUMN {c} TEXT NOT NULL DEFAULT ''")
    # 센터 메시지를 보낸 담당자 이름 (제보자 화면에 보여 줌). 대표 계정이 보내면 빈칸 → '센터'로만 표시
    if 'sender' not in {r['name'] for r in db.execute('PRAGMA table_info(messages)')}: db.execute("ALTER TABLE messages ADD COLUMN sender TEXT NOT NULL DEFAULT ''")


def later(fn):
    """요청이 끝나 DB 저장(커밋)이 된 뒤에 보냄. 보내기 기록을 쓰다가 DB가 잠기지 않게."""
    if not has_request_context(): return fn()
    @after_this_request
    def run(resp):
        fn(); return resp


def ago(**kw):
    return (datetime.datetime.now() - datetime.timedelta(**kw)).isoformat(timespec='seconds')


def hours_between(a, b):
    try:
        return (datetime.datetime.fromisoformat(b[:19]) - datetime.datetime.fromisoformat(a[:19])).total_seconds() / 3600
    except ValueError:
        return None


AUTO_SEND = False  # 운영자 2026-11-23: 기업 전달 자동 발송 X. 관리자가 승인해야만 이메일·알림톡이 나감
IGNORE_LINE = '※ 열어 보신 기록이 남습니다. 확인하시고도 답변이 없으면 기사로 다룹니다.'  # 운영자 2026-11-22: 읽고 무시하면 기사화 (짧게)
NOTICE_ANSWER_HOURS = int(os.getenv('NOTICE_ANSWER_HOURS', '24'))  # 운영자 2026-11-17: 기업 답변 기한은 하루

def install(S):
    app = S.app; conn = S.conn; notify = S.notify; now = S.now; jebo = S.jebo
    STATUSES = S.STATUSES
    with conn() as db: migrate(db)
    app.jinja_env.globals.update(OPS_REQUEST_KINDS=REQUEST_KINDS, OPS_NOTICE_KINDS=NOTICE_KINDS, NOTIFY_EVENTS=notify.EVENTS)

    def case_link(case_id):
        return url_for('admin_report', case_id=case_id, _external=True)

    # ---- 알림 -----------------------------------------------------------------
    def admin_alert(case, event, title, lines):
        link = case_link(case['id'])
        body = '\n'.join(lines + ['', '관리자 화면에서 확인해 주세요.', link])
        subject = f"[{notify.site_name()}] {title}: {case['receipt']}"
        kakao = None
        if event == 'admin_reply':  # 운영자 2026-11-23: 제보자 새 답글은 관리자 휴대폰 알림톡으로 (템플릿 KAKAO_TPL_ADMIN_REPLY, 심사 전엔 문자)
            vals = {'#{구분}': title.replace('제보자 ', ''), '#{접수번호}': case['receipt'], '#{업체}': notify.short(case['company'], 20), '#{제목}': notify.short(case['subject'], 30)}  # 버튼은 템플릿에 고정 주소 (관리자 > 새 답글)
            kakao = ('KAKAO_TPL_ADMIN_REPLY', vals, f"[{notify.site_name()}] {title}\n{case['receipt']} · {notify.short(case['company'], 15)}\n{notify.short(case['subject'], 30)}\n{link}")
        later(lambda: notify.admin_alert(conn, case, event, subject, body, kakao))

    def optout_url(db, company):
        token = company['optout_token']
        if not token:
            token = secrets.token_urlsafe(18)
            db.execute('UPDATE companies SET optout_token=? WHERE id=?', (token, company['id']))
        return url_for('company_optout', token=token, _external=True)

    def member_alert(db, case, event):
        """가입한 기업 담당자에게 알림 메일. 수신 거부했거나 같은 알림을 방금 보냈으면 건너뜀."""
        if not case['company_id'] or not case['share_company'] or not case['forwarded_at']: return
        co = db.execute("SELECT * FROM companies WHERE id=? AND status='active'", (case['company_id'],)).fetchone()
        if not co or co['notice_optout']: return
        # 새 제보는 담당자 휴대폰(010)으로도 카카오톡(템플릿 심사 전이면 문자) (운영자 2026-11-13: 가입하면 바로 알림)
        mobile = next((p for p in (notify.digits(co['contact_phone'] or ''), notice_phone(co)) if re.fullmatch(r'01[016789]\d{7,8}', p or '')), '')
        if event == 'company_new' and mobile and (notify.kakao_ready('company_notice') or notify.sms_ready()):
            link, optout = url_for('biz_case', case_id=case['id'], _external=True), optout_url(db, co)
            vals = {'#{업체}': co['name'], '#{접수번호}': case['receipt'], '#{분야}': case['category'], '#{링크}': link, '#{수신거부}': optout}
            text = (f"[{notify.CENTER}] {co['name']} 담당자님, 새 제보가 전달됐습니다.\n\n■ 접수번호: {case['receipt']}\n■ 분야: {case['category']}\n\n"
                    f"기업 회원 화면에서 바로 확인하고 답변할 수 있습니다.\n{link}\n\n알림을 그만 받으려면: {optout}")
            def send_phone():
                try:
                    if notify.kakao_ready('company_notice'): notify.bizmsg.alimtalk(mobile, notify.bizmsg.template(notify.KAKAO_TEMPLATE_ENV['company_notice']), vals, fallback=True)
                    else: notify.send_sms(mobile, text)
                except Exception: app.logger.exception('member phone alert failed')
            later(send_phone)
        if not co['contact_email'] or not notify.email_ready(): return
        if db.execute("SELECT 1 FROM notifications WHERE case_id=? AND event=? AND channel='company_email' AND created>=?", (case['id'], event, ago(minutes=ALERT_GAP_MINUTES))).fetchone(): return
        what = {'company_new': '새 제보가 전달됐습니다', 'company_opinion': '제보자가 추가 의견을 남겼습니다', 'company_files': '제보자가 추가 자료를 냈습니다',
                'company_nudge': '제보자가 답변을 기다리고 있습니다'}[event]
        body = (f"{co['name']} 담당자님, {notify.site_name()}에서 알려 드립니다.\n\n{what}.\n■ 접수번호: {case['receipt']}\n■ 분야: {case['category']}\n\n"
                f"기업 회원 화면에서 확인해 주세요.\n{url_for('biz_case', case_id=case['id'], _external=True)}\n\n"
                f"{notify.site_name()}는 공공기관이 아닌 민간 플랫폼이며, 답변 등록은 무료입니다.\n이런 메일을 그만 받으려면: {optout_url(db, co)}")
        to = co['contact_email']
        later(lambda: notify.company_email(conn, case, event, to, f"[{notify.site_name()}] {what}", body))
    S.ops_member_alert = member_alert
    S.ops_admin_alert = admin_alert

    def answer_alert(case):
        admin_alert(case, 'admin_answer', '기업 답변 등록', [f"■ 업체: {case['company']}", f"■ 제목: {notify.short(case['subject'], 60)}",
                                                         '', '공개 제보라면 답변을 확인한 뒤 사이트 공개 여부를 정해 주세요.' if case['public_consent'] else ''])
    S.ops_answer_alert = answer_alert

    def risk_alert(case):
        found = risks(case['subject'], case['description'])
        if found:
            admin_alert(case, 'admin_risk', '개인정보 노출 의심 제보', [f"■ 의심 항목: {', '.join(found)}", '', '공개를 고른 제보라면 공개용 글에서 꼭 가려 주세요.' if case['public_consent'] else '비밀글이라 공개되지는 않아요.'])
    S.ops_risk_alert = risk_alert

    # ---- 운영자 제보 화면에 보일 정보 ----------------------------------------------
    def context(db, case):
        digits = re.sub(r'\D', '', case['phone'] or '')
        since = ago(days=90)
        rows = db.execute('SELECT id,receipt,subject,company,status,created,phone,company_id FROM cases WHERE id!=? AND created>=? ORDER BY id DESC LIMIT 500', (case['id'], since)).fetchall()
        norm = S.norm_company(case['company'])
        dups = []
        for r in rows:
            why = []
            if digits and re.sub(r'\D', '', r['phone'] or '') == digits: why.append('같은 휴대폰 번호')
            if (case['company_id'] and r['company_id'] == case['company_id']) or (norm and S.norm_company(r['company']) == norm):
                if S.norm_company(r['subject']) == S.norm_company(case['subject']): why.append('같은 업체·같은 제목')
                elif why: why.append('같은 업체')
            if why: dups.append((r, why))
        company = from_contacts(db, db.execute('SELECT * FROM companies WHERE id=?', (case['company_id'],)).fetchone() if case['company_id'] else None, case['company'])
        notices = db.execute('SELECT * FROM company_notices WHERE case_id=? ORDER BY id DESC', (case['id'],)).fetchall()
        reqs = db.execute('SELECT * FROM case_requests WHERE case_id=? ORDER BY id DESC', (case['id'],)).fetchall()
        kakao = kakao_way(db, case, company)
        return dict(kakao=kakao, direct=request_copy(db, case, company), risks=risks(case['subject'], case['description'], case['request_text']),
                    public_risks=risks(case['public_subject'], case['public_body'], case['public_request']) if case['public_consent'] else [],
                    dups=dups[:8], company=company, notices=notices, requests=reqs, notice_block=notice_block(db, case, company),
                    clock=answer_clocks(db, [case['id']]).get(case['id']), notice_to=notice_target(company), notice_phone=notify.mask(notice_phone(company)) if notice_phone(company) else '', files=db.execute('SELECT COUNT(*) FROM attachments WHERE case_id=?', (case['id'],)).fetchone()[0])
    S.ops_context = context

    # ---- 기업 답변 기한 (운영자 2026-11-17: 언제 보냈는지, 기한이 얼마나 남았는지 관리자 화면에서 바로. 지나면 기사로) ----------
    def answer_clocks(db, ids):
        """{제보 id: {'sent': 마지막으로 보낸 때, 'due': 기한(ISO), 'due_ms': 기한(ms), 'answered': 기업 답한 때 또는 ''}}. 보낸 적 없으면 빠짐.
        보낸 때 = 안내 메일·카톡을 보낸 때, 직접 연락 기록, 입장 요청서 전달 기록, 가입 기업 화면 전달 중 가장 늦은 것 (다시 보내면 기한도 다시)"""
        ids = [int(i) for i in ids]
        if not ids: return {}
        q = ','.join('?' * len(ids))
        sent = {}
        for r in db.execute(f"SELECT case_id, MAX(created) t FROM company_notices WHERE case_id IN ({q}) AND (status='보냄' OR kind IN ('manual','request')) GROUP BY case_id", ids):
            sent[r['case_id']] = r['t']
        for r in db.execute(f"SELECT id, forwarded_at FROM cases WHERE id IN ({q}) AND COALESCE(forwarded_at,'')!=''", ids):
            if r['forwarded_at'] > sent.get(r['id'], ''): sent[r['id']] = r['forwarded_at']
        answered = {r['case_id']: r['t'] for r in db.execute(f"SELECT case_id, MIN(created) t FROM messages WHERE case_id IN ({q}) AND author='기업 답변' GROUP BY case_id", ids)}
        out = {}
        for cid, t in sent.items():
            try: due = datetime.datetime.fromisoformat(t[:19]) + datetime.timedelta(hours=NOTICE_ANSWER_HOURS)
            except ValueError: continue
            a = answered.get(cid, '')
            out[cid] = dict(sent=t[:16].replace('T', ' '), due=due.isoformat(timespec='minutes').replace('T', ' '), due_ms=int(due.timestamp() * 1000),
                            answered=a[:16].replace('T', ' ') if a and a >= t[:19] else '', over=not (a and a >= t[:19]) and due < datetime.datetime.now())
        return out
    S.ops_answer_clocks = answer_clocks

    def overdue_ids(db):
        """기업 답변 기한(보낸 뒤 NOTICE_ANSWER_HOURS)이 지났는데 답이 없는 제보 id (운영자 2026-11-17: 홈 '오늘 할 일'·목록 '기한 지남')"""
        ids = [r['id'] for r in db.execute("SELECT id FROM cases WHERE status='기업 답변 대기' AND review NOT IN ('rejected','duplicate')")]
        return [cid for cid, c in answer_clocks(db, ids).items() if c['over']]
    S.ops_overdue_ids = overdue_ids
    S.app.jinja_env.globals['NOTICE_ANSWER_HOURS'] = NOTICE_ANSWER_HOURS

    def article_draft(db, case):
        """기한 안에 답이 없는 제보로 기사 초안을 만들어 관리자 > 기사 초안에 넣음 (이미 있으면 그 초안). 초안 id"""
        key = f"case-{case['id']}"
        old = db.execute('SELECT id FROM article_drafts WHERE key=?', (key,)).fetchone()
        if old: return old['id']
        clock = answer_clocks(db, [case['id']]).get(case['id'])
        company = case['company'] or '해당 업체'
        title = f"{company}, " + (case['public_subject'] or S.mask_personal(case['subject']))
        when = clock['sent'][5:10].replace('-', '월 ') + '일' if clock else '[날짜]'
        desc = S.mask_personal(case['public_body'] or case['description'] or '')
        req = S.mask_personal(case['public_request'] or case['request_text'] or '')
        body = (f"[취재 필요] {company}에서 {case['category']} 피해를 입었다는 소비자 고발이 나왔다.\n\n"
                f"소비자 A씨는 \"{desc[:600]}\"고 주장했다.\n\n"
                + (f"A씨는 \"{req[:300]}\"고 요구하고 있다.\n\n" if req else '')
                + "[취재 필요] 관련 법·기관 설명, 비슷한 피해 사례\n\n"
                f"본지는 {when} {company} 측에 연락을 취했으나 답변하지 않았다.")
        did = db.execute('INSERT INTO article_drafts(key,section,cut,title,body,source,note,origin,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?)',
                         (key, '소비자의 소리', '', title[:300], body, S.canonical_url(url_for('public_case', case_id=case['id'])) if case['published'] else '',
                          f"제보 {case['receipt']} · 기업 답변 기한 지남", f"제보 {case['receipt']}", now(), now())).lastrowid
        S.log_case(db, case['id'], '기사 초안 만듦 (기업 답변 기한 지남)')
        return did

    def kakao_way(db, case, company):
        """소보루 카톡 계정으로 기업 채널 1:1 채팅에 직접 보내기 (운영자 2026-11-16). 채널 주소가 있을 때만 {'chat': 채팅 주소, 'text': 보낼 글}"""
        if not company or not case['share_company'] or case['review'] in jebo.NOT_VALID: return None
        url = (company['kakao_url'] if 'kakao_url' in company.keys() else '') or ''
        if not url:
            row = db.execute("SELECT kakao_url FROM company_contacts WHERE company_id=? AND kakao_url!='' ORDER BY updated DESC LIMIT 1", (company['id'],)).fetchone()
            url = row[0] if row else ''
        if not url: return None
        chat = url.rstrip('/') + ('' if url.rstrip('/').endswith('/chat') or 'pf.kakao.com' not in url else '/chat')
        cp = request_copy(db, case, company)
        return dict(chat=chat, text=cp['text'] if cp else '', has_link=bool(cp))

    def cut(t, n):
        t = re.sub(r'\s+', ' ', t or '').strip()
        if len(t) <= n: return t
        t = t[:n]; k = max(t.rfind('. '), t.rfind('요 '), t.rfind('다 '))
        return (t[:k + 1] if k > n * 0.5 else t.rstrip()) + '…'

    def notice_gist(db, case):
        """기업 메일에 보일 핵심 내용 (운영자 2026-11-17: 뭐로 고발했는지 보여 줘야). AI 정리가 있으면 그 첫 문단, 없으면 공개용 글·원문 앞부분. 개인정보 가림"""
        facts = None
        try:
            row = db.execute("SELECT facts FROM company_requests WHERE case_id=? AND facts!='' ORDER BY version DESC LIMIT 1", (case['id'],)).fetchone()
            facts = json.loads(row['facts']) if row else None
        except Exception: facts = None
        paras = facts.get('paragraphs') if isinstance(facts, dict) else None
        first = paras[0] if paras and isinstance(paras[0], str) else ''
        demand = facts.get('demands') if isinstance(facts, dict) and facts.get('demands') not in (None, '', '확인 필요') else ''
        gist = cut(S.mask_personal(first or case['public_body'] or case['description'] or ''), 160)
        demand = cut(S.mask_personal(demand if isinstance(demand, str) and demand else (case['public_request'] or case['request_text'] or '')), 80)
        return gist, demand

    def request_copy(db, case, company):
        """메일이 안 되는 기업에 직접 보낼 답변 요청 글 (운영자 2026-11-17: 링크를 복사해 문자·카톡·게시판으로). {'text', 'link', 'deadline'}"""
        if not case['share_company'] or case['review'] in jebo.NOT_VALID: return None
        link = S.answer_link(db, case)
        if not link: return None
        due = datetime.datetime.now() + datetime.timedelta(hours=NOTICE_ANSWER_HOURS)
        deadline = f"{due.month}월 {due.day}일({'월화수목금토일'[due.weekday()]}) {'오전' if due.hour < 12 else '오후'} {due.hour % 12 or 12}시"
        reporter = (case['assignee'] or '').strip()
        name = (company['name'] if company else '') or case['company']
        title = case['public_subject'] or S.mask_personal(case['subject'])
        gist, demand = notice_gist(db, case)
        text = (f"[소보루고발] {name} 관련 고발 답변 요청\n\n안녕하세요. 소비자를위한신문(소보루){' ' + reporter + ' 기자' if reporter else ''}입니다.\n"
                f"소비자가 {name} 관련 피해를 고발해 답변을 요청드립니다.\n기한 안에 답변이 없으시면 제보된 고발 내용을 인정하시고 따로 밝히실 입장이 없는 것으로 보고 기사를 작성할 예정입니다. 답변을 주시면 귀사 입장도 함께 싣겠습니다.\n\n■ 제목: {title}\n" + (f"■ 무슨 일이 있었나요: {gist}\n" if gist else '') + (f"■ 소비자가 원하는 것: {demand}\n" if demand else '') + f"■ 답변 기한: {deadline}\n\n"
                f"아래 링크에서 고발 내용을 보고 답변해 주세요. 가입·로그인 없이 열립니다.\n{link}\n\n" + IGNORE_LINE)
        return dict(text=text, link=link, deadline=deadline)

    def notice_target(company):
        if not company: return ''
        return company['official_email'] or (company['contact_email'] if company['status'] == 'active' else '')

    def from_contacts(db, company, case_company=''):
        """'기업 연락처'에 넣어 둔 메일을 기업 안내 메일 주소로 씀 (운영자 2026-11-13: 연락처에 넣었는데 안내가 안 됨).
        기업 공식 이메일이 비어 있을 때만 채움. 바뀐 기업 줄을 돌려줌."""
        if not company or company['official_email'] or company['notice_optout']: return company
        try: rows = db.execute('SELECT * FROM company_contacts ORDER BY updated DESC').fetchall()
        except Exception: return company
        names = {S.norm_company(n) for n in [company['name'], case_company] + [a.strip() for a in (company['aliases'] or '').split(',')] if n and S.norm_company(n)}
        hit = next((r for r in rows if r['company_id'] == company['id'] and (r['cs_email'] or r['main_email'])), None) or next(
            (r for r in rows if (r['cs_email'] or r['main_email']) and names & {S.norm_company(n) for n in [r['name']] + (r['aliases'] or '').split(',') if n.strip()}), None)
        if not hit: return company
        db.execute("UPDATE companies SET official_email=?,email_source='기업 연락처' WHERE id=?", (hit['cs_email'] or hit['main_email'], company['id']))
        return db.execute('SELECT * FROM companies WHERE id=?', (company['id'],)).fetchone()

    def notice_phone(company):
        # 기업 안내를 카카오톡 채널(알림톡, 안 되면 문자)로 받을 휴대폰. 010 같은 휴대폰 번호만
        p = notify.digits(company['notice_phone'] if company and 'notice_phone' in company.keys() else '')
        return p if re.fullmatch(r'01[016789]\d{7,8}', p) else ''

    def notice_ways(company):
        # 지금 보낼 수 있는 길: (이메일, 휴대폰). 발송 설정이 없는 길은 빈칸
        email = notice_target(company) if notify.email_ready() else ''
        phone = notice_phone(company) if notify.sms_ready() or notify.kakao_ready('company_notice') else ''
        return email, phone

    def notice_block(db, case, company):
        """기업 안내 메일을 지금 보낼 수 없는 이유. 보낼 수 있으면 ''."""
        if not case['share_company']: return '제보자가 기업 전달에 동의하지 않았어요.'
        if case['review'] in jebo.NOT_VALID: return '반려·중복 처리된 제보예요.'
        if not company: return '먼저 이 제보를 기업에 연결해 주세요.'
        if company['notice_optout']: return f"{company['name']}이(가) 안내 메일 수신을 거부했어요 ({company['notice_optout'][:10]})."
        if not notice_target(company) and not notice_phone(company): return '기업 이메일이나 휴대폰 번호가 없어요. 아래 \u2018기업 연락처\u2019에 메일을 넣으면 바로 보내져요.'
        sent = db.execute("SELECT created FROM company_notices WHERE case_id=? AND kind IN ('first','remind') AND status='보냄' ORDER BY id DESC", (case['id'],)).fetchall()
        if len(sent) >= NOTICE_MAX_PER_CASE: return f'이 제보로는 안내 메일을 {NOTICE_MAX_PER_CASE}번까지 보낼 수 있어요.'
        if sent and sent[0]['created'] > ago(hours=NOTICE_GAP_HOURS): return f'마지막 안내 메일 뒤 {NOTICE_GAP_HOURS}시간이 지나야 다시 보낼 수 있어요.'
        if db.execute("SELECT COUNT(*) FROM company_notices WHERE company_id=? AND kind IN ('first','remind') AND status='보냄' AND created>=?", (company['id'], ago(days=1))).fetchone()[0] >= NOTICE_MAX_PER_COMPANY_DAY:
            return f'이 기업에는 하루에 {NOTICE_MAX_PER_COMPANY_DAY}통까지만 보내요.'
        if not any(notice_ways(company)): return '메일·문자 발송 설정이 없어 보낼 수 없어요. 직접 연락했다면 아래에 기록해 주세요.'
        return ''

    # ---- 운영자 제보 화면의 양식 (report_detail에서 부름) ------------------------------
    def handle_form(db, case, form):
        cid = case['id']
        if form == 'supplement':
            body = request.form.get('body', '').strip()
            if not body or len(body) > 3000: flash('보완 요청 내용을 적어 주세요.'); return
            db.execute('INSERT INTO messages(case_id,author,body,created,sender) VALUES(?,?,?,?,?)', (cid, '센터', '[보완 요청] ' + body, now(), S.staff_sender()))
            db.execute('UPDATE cases SET supplement_at=? WHERE id=?', (now(), cid))
            if STATUSES.index(case['status']) < 2:
                db.execute('UPDATE cases SET status=? WHERE id=?', (STATUSES[2], cid)); S.log_case(db, cid, f"진행 단계 변경: {case['status']} → {STATUSES[2]}")
            S.log_case(db, cid, '제보자에게 보완 요청'); S.notify_later(cid, 'supplement')
            flash('보완 요청을 보냈어요. 제보자 조회 화면에 보이고, 연락처가 있으면 알림이 가요.')
        elif form == 'return':
            # 반려하고 돌려보내기 (운영자 2026-11-16, 검은고양이 '승인되지 않음'): 사유가 제보자 화면에 보이고, 고쳐서 다시 내면 '승인 전'으로 돌아옴
            body = request.form.get('body', '').strip()
            if not body or len(body) > 1000: flash('반려 사유를 적어 주세요.'); return
            S.set_review(db, case, 'rejected', body)
            db.execute('INSERT INTO messages(case_id,author,body,created,sender) VALUES(?,?,?,?,?)', (cid, '센터', '[반려] ' + body, now(), S.staff_sender()))
            db.execute('UPDATE cases SET returned_at=? WHERE id=?', (now(), cid))
            S.log_case(db, cid, '반려 사유를 보내 돌려보냄'); S.notify_later(cid, 'message')
            flash('반려 사유를 보냈어요. 제보자가 고쳐서 다시 내면 \'승인 전\'으로 돌아와요.')
        elif form == 'notice':
            company = from_contacts(db, db.execute('SELECT * FROM companies WHERE id=?', (case['company_id'],)).fetchone() if case['company_id'] else None, case['company'])
            block = notice_block(db, case, company)
            if block: flash(block); return
            send_notice(db, case, company)
        elif form == 'notice_manual':
            memo = request.form.get('memo', '').strip()[:300]
            if not memo: flash('어떻게 연락했는지 적어 주세요.'); return
            db.execute('INSERT INTO company_notices(case_id,company_id,kind,status,memo,actor,created) VALUES(?,?,?,?,?,?,?)', (cid, case['company_id'], 'manual', '기록', memo, S.actor_name(), now()))
            S.log_case(db, cid, '기업 연락 기록: ' + memo[:60]); flash('연락 기록을 남겼어요.')
        elif form == 'request_done':
            handle_request(db, request.form.get('request_id', type=int), cid)
        elif form == 'article_draft':
            did = article_draft(db, case); db.commit()
            flash('기사 초안을 만들었어요. [취재 필요] 자리를 채워 주세요.')
            return redirect(url_for('admin_draft', did=did))
    S.ops_handle_form = handle_form
    S.OPS_FORMS = ('supplement', 'return', 'notice', 'notice_manual', 'request_done', 'article_draft')

    def send_notice(db, case, company, quiet=False, actor=None, nudge=False):
        """기업 공식 이메일로 답변 링크를 보냄 (운영자 버튼, 승인 시 자동 전달, 제보자 독촉). 보냈으면 True.
        메일을 보냈다고 '기업이 확인했다'고 표시하지 않음(열어 봐야 확인)."""
        cid = case['id']; to, phone = notice_ways(company)
        link = S.answer_link(db, case) or S.answer_link(db, case, new=True)  # 입장 요청서에 넣은 링크와 같은 링크 (운영자 2026-11-13)
        optout = optout_url(db, company)
        kind = 'remind' if db.execute("SELECT 1 FROM company_notices WHERE case_id=? AND kind IN ('first','remind') AND status='보냄'", (cid,)).fetchone() else 'first'
        # 운영자 2026-11-17: 플랫폼답게 '소보루고발' 이름으로, 기자 소개 + 하루 기한 + 기사화 예정 + 기업 회원 무료 가입
        brand = '소보루고발'
        due = datetime.datetime.now() + datetime.timedelta(hours=NOTICE_ANSWER_HOURS)
        deadline = f"{due.month}월 {due.day}일({'월화수목금토일'[due.weekday()]}) {'오전' if due.hour < 12 else '오후'} {due.hour % 12 or 12}시"
        title = case['public_subject'] or S.mask_personal(case['subject'])
        reporter = (case['assignee'] or '').strip()
        gist, demand = notice_gist(db, case)
        token = link.rstrip('/').rsplit('/', 1)[-1]
        signup = S.canonical_url(url_for('biz_signup', case=cid, t=token)) if token else S.canonical_url(url_for('biz_signup'))
        subject = f"[{brand}] {company['name']} 관련 고발 입장 요청 ({deadline}까지)" + (' - 재요청' if kind == 'remind' else '')
        hello = f"안녕하세요. 소비자를위한신문(소보루){' ' + reporter + ' 기자' if reporter else ''}입니다."
        why = (FOLLOWUP_LINE if nudge == 'followup' else '제보자가 아직 답변을 기다리고 있습니다.' if nudge else f"소비자가 {company['name']} 관련 피해를 고발했습니다.")
        body = (f"{company['name']} 담당자님께,\n\n{hello}\n{why}\n\n"
                "기한 안에 답변이 없으시면 제보된 고발 내용을 인정하시고 따로 밝히실 입장이 없는 것으로 보고 기사를 작성할 예정입니다. 답변을 주시면 귀사 입장도 함께 싣겠습니다.\n\n"
                f"■ 제목: {title}\n" + (f"■ 무슨 일이 있었나요: {gist}\n" if gist else '') + (f"■ 소비자가 원하는 것: {demand}\n" if demand else '') + f"■ 답변 기한: {deadline}\n\n"
                f"아래 링크에서 고발 내용을 보고 답변해 주세요. 가입·로그인 없이 열리고, 이 고발 하나만 볼 수 있습니다.\n{link}\n\n" + IGNORE_LINE + "\n\n"
                f"소보루고발 기업 등록은 무료예요. 홍보·고객센터 담당자가 사업자번호 없이 바로 등록할 수 있어요. 새 고발을 바로 알려 드리고, 한 화면에서 모아 답할 수 있어요.\n{signup}\n\n"
                "이 메일에 회신하시면 담당 기자가 받습니다.")
        html = render_template('company_notice_email.html', subject=subject, company=company['name'], title=title, reporter=reporter, deadline=deadline, signup=signup, gist=gist, demand=demand,
                               category=case['category'], created=case['created'][:10], link=link, optout=optout, nudge=nudge, remind=kind == 'remind')
        sent, fails = [], []
        if to:
            try:
                # 운영 메일함(OPS_EMAIL, 하이웍스)에 사본을 남겨 보낸 기록을 볼 수 있게 (운영자 2026-11-10)
                notify.send_email(to, subject, body, html=html, from_name=brand, bcc=[os.getenv('OPS_EMAIL', '').strip()]); sent.append(notify.mask(to))
            except Exception as e:
                fails.append('메일: ' + str(e)[:150])
        if phone:  # 휴대폰을 넣어 두면 카카오톡 채널로도 (알림톡 템플릿 심사 전이면 문자) (운영자 2026-11-10)
            text = (f"[{brand}] {company['name']} 관련 고발 답변 요청\n\n{hello}\n{why}\n\n■ 제목: {title}\n■ 답변 기한: {deadline}\n\n"
                    f"아래 링크에서 고발 내용을 보고 답변해 주세요. 기한 안에 답변이 없으시면 제보된 고발 내용을 인정하시고 따로 밝히실 입장이 없는 것으로 보고 기사를 작성할 예정입니다.\n{link}\n" + IGNORE_LINE)
            try:
                if notify.kakao_ready('company_notice'):
                    notify.bizmsg.alimtalk(phone, notify.bizmsg.template(notify.KAKAO_TEMPLATE_ENV['company_notice']),
                                           {'#{업체}': company['name'], '#{접수번호}': case['receipt'], '#{분야}': case['category'], '#{링크}': link, '#{수신거부}': optout}, fallback=True)
                else:
                    notify.send_sms(phone, text)
                sent.append(notify.mask(phone))
            except Exception as e:
                fails.append('카카오톡·문자: ' + str(e)[:150])
        status, memo = ('보냄' if sent else '실패'), ' / '.join(fails)
        to = ', '.join(sent) or notify.mask(to or phone)
        db.execute('INSERT INTO company_notices(case_id,company_id,kind,target,status,memo,actor,created) VALUES(?,?,?,?,?,?,?,?)',
                   (cid, company['id'], kind, to, status, memo, actor or S.actor_name(), now()))
        if status == '보냄':
            jebo.mark(db, cid, 'forwarded_at')
            S.log_case(db, cid, f"기업 {NOTICE_KINDS[kind]} 보냄 ({to})")
            if not quiet: flash(f"{company['name']}에 {NOTICE_KINDS[kind]}을 보냈어요. 기업이 링크를 열어야 '기업 전달 확인'으로 바뀌어요.")
            to_wait(db, cid)
            return True
        S.log_case(db, cid, f'기업 안내 실패: {memo[:60]}')
        if not quiet: flash('기업 안내를 보내지 못했어요: ' + memo)
        return False

    def to_wait(db, cid):
        """기업에 전달되면 진행 단계를 '기업 답변 대기'로 올리고 제보자에게 알림 (이미 그 뒤 단계면 그대로)"""
        case = db.execute('SELECT status FROM cases WHERE id=?', (cid,)).fetchone()
        if jebo.STATUS_MY.get(case['status'], 0) >= jebo.STATUS_MY['기업 답변 대기']: return
        db.execute("UPDATE cases SET status='기업 답변 대기' WHERE id=?", (cid,)); jebo.mark(db, cid, 'reviewed_at')
        S.log_case(db, cid, f"진행 단계 변경: {case['status']} → 기업 답변 대기"); S.notify_later(cid, 'status')

    def auto_forward(db, cid):
        """검토 '정상'으로 승인된 제보를 기업에 자동 전달 (운영자 결정 2026-10-21). 관리자에게 보일 문구('' 이면 할 일 없음).
        가입 기업은 담당자 화면으로, 아니면 공식 이메일로 답변 링크. 제보자 동의·수신 거부·횟수 제한은 버튼으로 보낼 때와 같음."""
        case = db.execute('SELECT * FROM cases WHERE id=?', (cid,)).fetchone()
        if case['review'] != 'ok' or case['forwarded_at'] or not case['share_company']: return ''
        if case['company_id'] == 0: return ''  # 운영자가 일부러 연결을 뗀 제보
        if not case['company_id']:  # 기업 연결 전이면 제보에 적힌 이름으로 연결 (같은 이름이 없으면 새로 등록)
            if not S.link_company(db, cid, case['company']): return ''
            S.log_case(db, cid, '기업 자동 연결'); case = db.execute('SELECT * FROM cases WHERE id=?', (cid,)).fetchone()
        company = from_contacts(db, db.execute('SELECT * FROM companies WHERE id=?', (case['company_id'],)).fetchone(), case['company'])
        if company['status'] != 'active' and not notice_target(company) and not company['notice_optout']:
            # 유명 기업은 메일을 일일이 넣지 않아도: 공정위 통신판매 신고 정보에서 찾아 채움 (운영자 요청 2026-10-29)
            email, src = company_mail.find([company['name'], company['brand'], company['biz_name']] + [a for a in (company['aliases'] or '').split(',')], company['biz_no'])
            if email:
                db.execute('UPDATE companies SET official_email=?,email_source=? WHERE id=?', (email, src, company['id']))
                S.log_case(db, cid, f"기업 메일 자동 찾음: {notify.mask(email)} ({src})")
                company = db.execute('SELECT * FROM companies WHERE id=?', (company['id'],)).fetchone()
        if company['status'] == 'active':
            jebo.mark(db, cid, 'forwarded_at'); S.log_case(db, cid, f"기업 담당자 화면에 자동 전달: {company['name']}")
            member_alert(db, db.execute('SELECT * FROM cases WHERE id=?', (cid,)).fetchone(), 'company_new'); to_wait(db, cid)
            return f"{company['name']} 담당자 화면에 자동으로 보냈어요."
        block = notice_block(db, case, company)
        if block:
            S.log_case(db, cid, '기업 자동 전달 못 함: ' + block)
            return '기업 자동 전달은 못 했어요. ' + block
        if send_notice(db, case, company, quiet=True, actor='자동 전달'): return f"{company['name']}에 안내를 자동으로 보냈어요."
        return '기업 안내 메일을 보내지 못했어요. 처리 기록을 확인해 주세요.'
    S.ops_auto_forward = auto_forward

    def contact_needed(db):
        """정상으로 승인됐는데 기업 이메일·휴대폰이 없어 못 보낸 제보를 기업별로 (운영자 요청 2026-11-13: 따로 모아 하나씩 채우게).
        [(기업, [제보...])], 제보 많은 기업부터. 수신 거부한 기업과 가입 기업은 뺌."""
        rows = db.execute("SELECT c.id,c.receipt,c.subject,c.created,c.company_id,c.company FROM cases c JOIN companies co ON co.id=c.company_id "
                          "WHERE c.review='ok' AND COALESCE(c.forwarded_at,'')='' AND c.share_company=1 AND co.status!='active' AND COALESCE(co.notice_optout,'')='' ORDER BY c.id DESC").fetchall()
        by = {}
        for r in rows: by.setdefault(r['company_id'], []).append(r)
        out = []
        for co_id, cases in by.items():
            co = from_contacts(db, db.execute('SELECT * FROM companies WHERE id=?', (co_id,)).fetchone(), cases[0]['company'])
            if not notice_target(co) and not notice_phone(co): out.append((co, cases))
        return sorted(out, key=lambda x: (-len(x[1]), x[0]['name']))
    S.ops_contact_needed = contact_needed

    def drop_contact_status():
        # 운영자 2026-11-23: '연락 시도 중' 단계를 뺌 → 그 단계에 있던 제보는 '기업 답변 대기'(기업 전달)로
        with S.conn() as db:
            for r in db.execute("SELECT id FROM cases WHERE status='연락 시도 중'").fetchall():
                db.execute("UPDATE cases SET status='기업 답변 대기' WHERE id=?", (r['id'],))
                S.log_case(db, r['id'], "진행 단계 변경: 연락 시도 중 → 기업 전달 (단계 정리)")
    try: drop_contact_status()
    except Exception as e: print('연락 시도 중 단계 정리를 못 했어요:', e)

    def send_pending(db, company_id):
        """기업 연락처가 새로 들어오면, 그 기업의 정상 승인됐지만 못 보낸 제보를 바로 보냄 (운영자 2026-11-13: 어디서 넣든 서로 이어지게).
        보낸 건수를 돌려줌. 운영자 2026-11-23: 자동 발송 끔 → 연락처를 넣어도 보내지 않음 (관리자가 '기업 안내'에서 승인)"""
        if not AUTO_SEND: return 0
        sent = 0
        for r in db.execute("SELECT id,company FROM cases WHERE company_id=? AND review='ok' AND COALESCE(forwarded_at,'')='' AND share_company=1 ORDER BY id", (company_id,)).fetchall():
            if db.execute('SELECT forwarded_at FROM cases WHERE id=?', (r['id'],)).fetchone()['forwarded_at']: continue
            msg = auto_forward(db, r['id'])
            if msg and not msg.startswith('기업 자동 전달은 못') and not msg.startswith('기업 안내 메일을 보내지 못'): sent += 1
        return sent

    def contact_saved(db, contact_id):
        """'기업 연락처'(제보 화면·기업 연락처 메뉴)를 저장하면: 같은 기업의 안내 메일 주소를 채우고(비었거나 연락처에서 온 주소일 때) 못 보낸 제보를 보냄."""
        c = db.execute('SELECT * FROM company_contacts WHERE id=?', (contact_id,)).fetchone()
        email = c and (c['cs_email'] or c['main_email'])
        if not email: return 0
        names = {S.norm_company(n) for n in [c['name']] + (c['aliases'] or '').split(',') if n.strip() and S.norm_company(n)}
        sent = 0
        for co in db.execute('SELECT * FROM companies').fetchall():
            hit = co['id'] == c['company_id'] or names & {S.norm_company(n) for n in [co['name']] + (co['aliases'] or '').split(',') if n.strip()}
            if not hit or co['notice_optout']: continue
            if not co['official_email'] or (co['email_source'] == '기업 연락처' and co['official_email'] != email):
                db.execute("UPDATE companies SET official_email=?,email_source='기업 연락처' WHERE id=?", (email, co['id']))
            sent += send_pending(db, co['id'])
        return sent
    S.ops_send_pending = send_pending
    S.ops_contact_saved = contact_saved

    # ---- 제보자: 기업 답변 독촉 -------------------------------------------------------
    def nudges(db, cid):
        return db.execute("SELECT created FROM case_log WHERE case_id=? AND action LIKE '제보자 답변 독촉%' ORDER BY id DESC", (cid,)).fetchall()

    def nudge_state(db, case):
        """제보자 화면의 '답변 독촉' 칸. 보일 때가 아니면 None, 아니면 {'why': 지금 못 누르는 이유('' 이면 누를 수 있음), 'count': 누른 횟수}"""
        if not case['forwarded_at'] or jebo.STATUS_MY.get(case['status'], 0) != jebo.STATUS_MY['기업 답변 대기']: return None
        done = nudges(db, case['id']); why = ''
        if len(done) >= NUDGE_MAX: why = f'독촉은 {NUDGE_MAX}번까지 보낼 수 있어요. 센터가 계속 확인할게요.'
        elif case['forwarded_at'] > ago(days=NUDGE_AFTER_DAYS): why = f'기업에 전달된 지 {NUDGE_AFTER_DAYS}일이 지나면 누를 수 있어요.'
        elif done and done[0]['created'] > ago(hours=NOTICE_GAP_HOURS): why = f'마지막 독촉 뒤 {NOTICE_GAP_HOURS // 24}일이 지나면 다시 누를 수 있어요.'
        return dict(why=why, count=len(done))

    @app.route('/case/nudge', methods=['POST'])
    def case_nudge():
        with conn() as db:
            case = reporter_case(db)
            if not case: return redirect(url_for('lookup'))
            st = nudge_state(db, case)
            if not st: flash('지금은 독촉할 수 없는 단계예요.'); return redirect(url_for('case_detail'))
            if st['why']: flash(st['why']); return redirect(url_for('case_detail') + '#nudge')
            company = db.execute('SELECT * FROM companies WHERE id=?', (case['company_id'],)).fetchone() if case['company_id'] else None
            how = '센터에 알림'
            if company and company['status'] == 'active' and company['contact_email']:
                member_alert(db, case, 'company_nudge'); how = '기업 담당자에게 알림 메일'
            elif company and not notice_block(db, case, company) and send_notice(db, case, company, quiet=True, actor='제보자', nudge=True):
                how = '기업 공식 이메일로 재안내'
            db.execute('INSERT INTO case_log(case_id,actor,action,created) VALUES(?,?,?,?)', (case['id'], '제보자', f'제보자 답변 독촉 ({how})', now()))
            if how == '센터에 알림':  # 메일로 못 보내면 운영자가 직접 연락하도록
                admin_alert(case, 'admin_request', '제보자 답변 독촉', [f"■ 업체: {case['company']}", '기업에 메일로 보낼 수 없어 운영자 연락이 필요해요.'])
        flash('기업에 답변을 독촉했어요. 답변이 오면 바로 알려 드릴게요.')
        return redirect(url_for('case_detail') + '#nudge')

    def followup_state(db, case):
        """제보자 화면의 '추가 불만' 칸 (운영자 2026-11-16, 검은고양이 '추가 불만'). 기업 답변이 온 뒤에만. None이면 안 보임"""
        if not db.execute("SELECT 1 FROM messages WHERE case_id=? AND author='기업 답변'", (case['id'],)).fetchone(): return None
        if case['outcome'] == 'resolved': return None
        return dict(at=case['followup_at'], wait=bool(case['followup_at']) and case['followup_at'] > ago(hours=24))

    @app.route('/case/followup', methods=['POST'])
    def case_followup():
        body = request.form.get('body', '').strip()
        with conn() as db:
            case = reporter_case(db)
            if not case: return redirect(url_for('lookup'))
            st = followup_state(db, case)
            if not st: flash('기업 답변이 온 뒤에 추가 불만을 남길 수 있어요.'); return redirect(url_for('case_detail'))
            if st['wait']: flash('추가 불만은 하루에 한 번 남길 수 있어요. 기업이 다시 답하면 알려 드릴게요.'); return redirect(url_for('case_detail') + '#followup')
            if not body or len(body) > 3000: flash('기업 답변에서 무엇이 부족한지 3,000자 이내로 적어 주세요.'); return redirect(url_for('case_detail') + '#followup')
            db.execute('INSERT INTO messages(case_id,author,body,created) VALUES(?,?,?,?)', (case['id'], '제보자', '[추가 불만] ' + body, now()))
            db.execute("UPDATE cases SET followup_at=?,outcome='unresolved' WHERE id=?", (now(), case['id']))  # 추가 요청 = 아직 해결 안 됨
            if case['status'] in ('기업 답변 도착', '종결'):  # 기업 답변 도착·종결 → 다시 기업 답변 대기
                db.execute("UPDATE cases SET status='기업 답변 대기' WHERE id=?", (case['id'],))
                db.execute('INSERT INTO case_log(case_id,actor,action,created) VALUES(?,?,?,?)', (case['id'], '제보자', f"진행 단계 변경: {case['status']} → 기업 답변 대기 (추가 불만)", now()))
            company = db.execute('SELECT * FROM companies WHERE id=?', (case['company_id'],)).fetchone() if case['company_id'] else None
            how = '센터에 알림'
            if company and company['status'] == 'active' and company['contact_email']:
                member_alert(db, case, 'company_opinion'); how = '기업 담당자에게 알림'
            elif case['share_company'] and company and not notice_block(db, case, company) and send_notice(db, case, company, quiet=True, actor='제보자', nudge='followup'):
                how = '기업 공식 연락처로 재안내'
            db.execute('INSERT INTO case_log(case_id,actor,action,created) VALUES(?,?,?,?)', (case['id'], '제보자', f'추가 불만 ({how})', now()))
            db.execute('UPDATE cases SET reply_unread=? WHERE id=?', (now(), case['id']))  # 관리자 목록 '새 답글'
            admin_alert(case, 'admin_reply', '제보자 추가 불만', [f"■ 업체: {case['company']}", f"■ 내용: {notify.short(body, 200)}"] + ([] if how != '센터에 알림' else ['기업에 자동으로 보낼 수 없어 운영자 연락이 필요해요.']))
        flash('추가 불만을 남겼어요. 기업에 다시 답변을 요청했어요. 답변이 오면 알려 드릴게요.')
        return redirect(url_for('case_detail') + '#followup')

    # ---- 기업 수신 거부 ----------------------------------------------------------
    @app.route('/company/optout/<token>', methods=['GET', 'POST'])
    def company_optout(token):
        if len(token) > 60: abort(404)
        with conn() as db:
            co = db.execute("SELECT * FROM companies WHERE optout_token=? AND optout_token!=''", (token,)).fetchone()
            if not co: abort(404)
            if request.method == 'POST':
                if not co['notice_optout']: db.execute('UPDATE companies SET notice_optout=? WHERE id=?', (now(), co['id']))
                co = db.execute('SELECT * FROM companies WHERE id=?', (co['id'],)).fetchone()
        return render_template('company_optout.html', company=co)

    # ---- 제보자: 추가 자료, 정정·삭제 요청 ------------------------------------------
    def reporter_case(db):
        case_id = session.get('case_id')
        if not case_id: return None
        return db.execute('SELECT * FROM cases WHERE id=?', (case_id,)).fetchone()

    @app.route('/case/files', methods=['POST'])
    def case_files():
        with conn() as db:
            case = reporter_case(db)
            if not case: return redirect(url_for('lookup'))
            have = db.execute('SELECT COUNT(*) FROM attachments WHERE case_id=?', (case['id'],)).fetchone()[0]
            files = [f for f in request.files.getlist('evidence') if f and f.filename]
            if not files: flash('올릴 파일을 골라 주세요.'); return redirect(url_for('case_detail') + '#more-files')
            if len(files) > S.MAX_FILES or have + len(files) > MAX_CASE_FILES:
                flash(f'첨부파일은 한 번에 {S.MAX_FILES}개, 제보 하나에 모두 {MAX_CASE_FILES}개까지 올릴 수 있어요.'); return redirect(url_for('case_detail') + '#more-files')
            total = 0; checked = []
            for f in files:
                suffix = Path(f.filename).suffix.lower()
                head = f.stream.read(12); f.stream.seek(0, 2); size = f.stream.tell(); f.stream.seek(0); total += size
                if suffix not in S.UPLOAD_TYPES or not S.file_ok(suffix, head):
                    flash('첨부는 사진, PDF, 동영상(mp4·mov) 파일만 가능해요.'); return redirect(url_for('case_detail') + '#more-files')
                checked.append((f, suffix, re.sub(r'[\x00-\x1f/\\]', '', Path(f.filename.replace('\\', '/')).name)[:180] or 'file' + suffix))
            if total > S.MAX_UPLOAD_TOTAL: flash('첨부파일은 한 번에 모두 합쳐 20MB까지 올릴 수 있어요.'); return redirect(url_for('case_detail') + '#more-files')
            for f, suffix, original in checked:
                stored = secrets.token_hex(20) + suffix; f.save(S.UPLOAD / stored)
                db.execute('INSERT INTO attachments(case_id,stored,original) VALUES(?,?,?)', (case['id'], stored, original))
            db.execute('INSERT INTO case_log(case_id,actor,action,created) VALUES(?,?,?,?)', (case['id'], '제보자', f'추가 자료 {len(checked)}개 제출', now()))
            member_alert(db, case, 'company_files'); S.reporter_replied(db, case, f'추가 자료 {len(checked)}개를 올렸어요.', '제보자 추가 자료')
        flash('추가 자료를 올렸어요. 센터가 확인해요. 자료는 공개되지 않아요.')
        return redirect(url_for('case_detail') + '#more-files')

    @app.route('/case/request', methods=['POST'])
    def case_request():
        kind = request.form.get('kind', ''); body = request.form.get('body', '').strip()
        if kind not in ('correct', 'delete'): abort(400)
        with conn() as db:
            case = reporter_case(db)
            if not case: return redirect(url_for('lookup'))
            if not body or len(body) > 2000: flash('요청 내용을 2,000자 이내로 적어 주세요.'); return redirect(url_for('case_detail') + '#requests')
            if db.execute("SELECT 1 FROM case_requests WHERE case_id=? AND who='reporter' AND status='접수'", (case['id'],)).fetchone():
                flash('처리 중인 요청이 있어요. 센터가 처리한 뒤 다시 요청해 주세요.'); return redirect(url_for('case_detail') + '#requests')
            add_request(db, case, 'reporter', kind, body, '제보자')
        flash(f'{REQUEST_KINDS[kind]}을 받았어요. 센터가 확인한 뒤 이 화면의 메시지로 결과를 알려 드려요.')
        return redirect(url_for('case_detail') + '#requests')

    def add_request(db, case, who, kind, body, actor):
        db.execute('INSERT INTO case_requests(case_id,who,kind,body,created) VALUES(?,?,?,?,?)', (case['id'], who, kind, body, now()))
        db.execute('INSERT INTO case_log(case_id,actor,action,created) VALUES(?,?,?,?)', (case['id'], actor, f'{REQUEST_KINDS[kind]} 접수', now()))
        admin_alert(case, 'admin_request', REQUEST_KINDS[kind], [f"■ 업체: {case['company']}", f"■ 요청: {notify.short(body, 200)}"])

    def reporter_extras(db, case):
        return dict(requests=db.execute("SELECT * FROM case_requests WHERE case_id=? AND who='reporter' ORDER BY id DESC", (case['id'],)).fetchall(),
                    alerts=db.execute("SELECT event,channel,status,created FROM notifications WHERE case_id=? AND channel IN ('kakao','email') ORDER BY id DESC LIMIT 20", (case['id'],)).fetchall(),
                    files=db.execute('SELECT COUNT(*) FROM attachments WHERE case_id=?', (case['id'],)).fetchone()[0], max_files=MAX_CASE_FILES,
                    supplement=case['supplement_at'] and case['status'] == STATUSES[2], nudge=nudge_state(db, case), followup=followup_state(db, case),
                    returned=(case['review_note'] or ' ') if case['review'] == 'rejected' and case['returned_at'] else '')
    S.ops_reporter_extras = reporter_extras

    # ---- 기업: 이의 신청 (가입 기업 화면, 답변 링크 화면) -----------------------------
    def company_objection(db, case, actor):
        body = request.form.get('body', '').strip()
        if not body or len(body) > 3000: flash('이의 신청 내용을 3,000자 이내로 적어 주세요.'); return
        if db.execute("SELECT 1 FROM case_requests WHERE case_id=? AND who='company' AND status='접수'", (case['id'],)).fetchone():
            flash('처리 중인 이의 신청이 있어요. 센터가 처리한 뒤 다시 신청해 주세요.'); return
        add_request(db, case, 'company', 'objection', body, actor)
        flash('이의 신청을 받았어요. 센터가 제보 내용과 함께 검토한 뒤 이 화면에 결과를 남겨요.')
    S.ops_company_objection = company_objection

    def company_requests(db, case_id):
        return db.execute("SELECT * FROM case_requests WHERE case_id=? AND who='company' ORDER BY id DESC", (case_id,)).fetchall()
    S.ops_company_requests = company_requests

    @app.route('/biz/case/<int:case_id>/objection', methods=['POST'])
    def biz_objection(case_id):
        if g.get('biz_preview'): flash('미리보기에서는 보낼 수 없어요.'); return redirect(url_for('biz_case', case_id=case_id))
        with conn() as db:
            case = db.execute("SELECT * FROM cases WHERE id=? AND company_id=? AND share_company=1 AND forwarded_at!=''", (case_id, g.company['id'])).fetchone()
            if not case: abort(404)
            company_objection(db, case, g.company['name'] + ' (기업 회원)')
        return redirect(url_for('biz_case', case_id=case_id) + '#objection')

    # ---- 운영자: 정정·삭제·이의 처리 ---------------------------------------------
    def handle_request(db, req_id, case_id=None):
        req = db.execute('SELECT * FROM case_requests WHERE id=?', (req_id,)).fetchone()
        if not req or (case_id and req['case_id'] != case_id) or req['status'] != '접수': abort(400)
        status = '처리 완료' if request.form.get('decision') == 'done' else '반려'
        result = request.form.get('result', '').strip()[:1000]
        if not result: flash('처리 결과를 적어 주세요. 요청한 쪽에 그대로 보여요.'); return
        db.execute('UPDATE case_requests SET status=?,result=?,handled_at=?,actor=? WHERE id=?', (status, result, now(), S.actor_name(), req['id']))
        S.log_case(db, req['case_id'], f"{REQUEST_KINDS[req['kind']]} {status}")
        if req['who'] == 'reporter':
            db.execute('INSERT INTO messages(case_id,author,body,created,sender) VALUES(?,?,?,?,?)', (req['case_id'], '센터', f"[{REQUEST_KINDS[req['kind']]} {status}] {result}", now(), S.staff_sender()))
            S.notify_later(req['case_id'], 'message')
        flash(f"{REQUEST_KINDS[req['kind']]}을 {status}로 처리했어요.")

    @app.route('/admin/requests', methods=['GET', 'POST'])
    @S.admin_only
    def admin_requests():
        g.area = 'admin'
        show = request.args.get('status', '접수')
        if show not in REQUEST_STATUSES + ('all',): show = '접수'
        with conn() as db:
            if request.method == 'POST':
                handle_request(db, request.form.get('request_id', type=int))
                return redirect(url_for('admin_requests', status=show))
            counts = {r['status']: r['n'] for r in db.execute('SELECT status,COUNT(*) AS n FROM case_requests GROUP BY status')}
            rows = db.execute('SELECT r.*,c.receipt,c.subject,c.company FROM case_requests r JOIN cases c ON c.id=r.case_id' + ('' if show == 'all' else ' WHERE r.status=?') + ' ORDER BY r.id DESC LIMIT 300',
                              () if show == 'all' else (show,)).fetchall()
        return render_template('admin_requests.html', rows=rows, counts=counts, show=show, statuses=REQUEST_STATUSES)

    # ---- 운영자 홈: 처리 지연 -------------------------------------------------------
    def delayed(db, limit=8):
        """종결 전인데 DELAY_DAYS일 넘게 아무 처리 기록(로그·메시지)이 없는 제보."""
        cut = ago(days=DELAY_DAYS)
        rows = db.execute(f"""SELECT c.id,c.receipt,c.subject,c.company,c.status,c.created,
            MAX(c.created,COALESCE((SELECT MAX(created) FROM case_log WHERE case_id=c.id),''),COALESCE((SELECT MAX(created) FROM messages WHERE case_id=c.id),'')) AS last
            FROM cases c WHERE c.status!=? AND c.review NOT IN ('rejected','duplicate')""", (STATUSES[-1],)).fetchall()
        late = sorted([r for r in rows if r['last'] < cut], key=lambda r: r['last'])
        return len(late), late[:limit]

    def home_extras(db):
        n_late, late = delayed(db)
        return dict(late=late, n_late=n_late, delay_days=DELAY_DAYS,
                    n_requests=db.execute("SELECT COUNT(*) FROM case_requests WHERE status='접수'").fetchone()[0],
                    n_unreviewed=db.execute("SELECT COUNT(*) FROM cases WHERE review=''").fetchone()[0],
                    n_overdue=len(overdue_ids(db)), n_contact=sum(len(c) for _, c in contact_needed(db)))
    S.ops_home_extras = home_extras

    # ---- 운영 통계 ----------------------------------------------------------------
    @app.route('/admin/stats')
    @S.admin_only
    def admin_stats():
        period = request.args.get('period', '90')
        if period not in STAT_PERIODS: period = '90'
        since = '' if period == 'all' else ago(days=int(period))
        with conn() as db:
            stats = compute_stats(db, since)
            first = db.execute('SELECT MIN(created) FROM cases').fetchone()[0] or ''
        return render_template('admin_stats.html', s=stats, period=period, periods=STAT_PERIODS, since=max(since, first) if since and first else (since or first), until=now(), statuses=STATUSES)  # 운영자 2026-11-03: 첫 제보보다 앞선 날짜는 보여 주지 않음

    def compute_stats(db, since):
        rows = db.execute("SELECT * FROM cases WHERE created>=? AND review NOT IN ('rejected','duplicate')", (since,)).fetchall()
        all_n = db.execute('SELECT COUNT(*) FROM cases WHERE created>=?', (since,)).fetchone()[0]
        ids = [r['id'] for r in rows]
        first_answer = {}
        if ids:
            q = ','.join('?' * len(ids))
            for m in db.execute(f"SELECT case_id,MIN(created) AS t FROM messages WHERE author='기업 답변' AND case_id IN ({q}) GROUP BY case_id", ids): first_answer[m['case_id']] = m['t']
        names = {c['id']: c['name'] for c in db.execute('SELECT id,name FROM companies')}
        def count(f): return sum(1 for r in rows if f(r))
        def pct(a, b): return round(100 * a / b, 1) if b else None
        def avg(vals):
            vals = [v for v in vals if v is not None and v >= 0]
            return (round(sum(vals) / len(vals) / 24, 1), len(vals)) if vals else (None, 0)
        by_cat, by_co, by_status = {}, {}, {}
        for r in rows:
            by_cat[jebo.cat_label(r['category'])] = by_cat.get(jebo.cat_label(r['category']), 0) + 1
            key = names.get(r['company_id']) or (r['company'] or '').strip() or '(업체명 없음)'
            by_co[key] = by_co.get(key, 0) + 1
            by_status[r['status']] = by_status.get(r['status'], 0) + 1
        shared = [r for r in rows if r['share_company']]
        forwarded = [r for r in shared if r['forwarded_at']]
        answered = [r for r in forwarded if r['id'] in first_answer]
        valid = len(rows)
        return dict(
            valid=valid, excluded=all_n - valid,
            by_cat=sorted(by_cat.items(), key=lambda x: -x[1]), by_co=sorted(by_co.items(), key=lambda x: -x[1])[:10], by_status=by_status,
            shared=len(shared), forwarded=len(forwarded), forwarded_pct=pct(len(forwarded), len(shared)),
            seen=count(lambda r: r['share_company'] and r['forwarded_at'] and r['seen_at']), seen_pct=pct(count(lambda r: r['share_company'] and r['forwarded_at'] and r['seen_at']), len(forwarded)),
            answered=len(answered), answered_pct=pct(len(answered), len(forwarded)),
            confirmed=count(lambda r: r['confirmed_at']), resolved=count(lambda r: r['outcome'] == 'resolved'), unresolved=count(lambda r: r['outcome'] == 'unresolved'),
            confirmed_pct=pct(count(lambda r: r['confirmed_at']), len(answered)),
            closed=count(lambda r: r['status'] == STATUSES[-1]),
            avg_close=avg([hours_between(r['created'], r['closed_at']) for r in rows if r['status'] == STATUSES[-1] and r['closed_at']]),
            avg_answer=avg([hours_between(r['forwarded_at'], first_answer[r['id']]) for r in answered]),
            public=count(lambda r: r['public_consent']), public_pct=pct(count(lambda r: r['public_consent']), valid),
            published=count(lambda r: r['public_consent'] and r['published']), published_pct=pct(count(lambda r: r['public_consent'] and r['published']), count(lambda r: r['public_consent'])),
            requests={r['kind']: r['n'] for r in db.execute('SELECT kind,COUNT(*) AS n FROM case_requests WHERE created>=? GROUP BY kind', (since,))},
            notices=db.execute("SELECT COUNT(*) FROM company_notices WHERE kind IN ('first','remind') AND status='보냄' AND created>=?", (since,)).fetchone()[0])
