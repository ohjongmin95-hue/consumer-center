"""소비자를위한신문 아침 데스크 (운영자 요청 2026-11-10): 매일 아침 경제·소비자 이슈를 골라 기사 초안까지 메일로 보낸다.

python -m news_desk            오늘 이슈 정리(뉴스레터 모양, 원문 링크·더할 방향)를 메일로 보냄 (soboru-newsdesk.timer가 오전 9시·오후 2시에 부름)
python -m news_desk --dry      AI·메일 없이 모은 뉴스 제목만 보여 줌 (연결 확인용)
python -m news_desk --n 2      초안 수를 바꿈

- 뉴스: 네이버 API HUB 뉴스 검색(키가 있으면) → 없거나 모자라면 구글 뉴스 RSS. 최근 하루치 제목·요약.
- 한국소비자원 보도자료(kca.go.kr 보도자료 목록): 새 글이면 여러 언론 규칙 없이 넣고, 메일 위에 따로 모아 알려 줌 (2026-11-15).
- 고르기: AI가 기사로 다시 쓸 만한 이슈 10개를 고름 (소비자 피해·물가·금융·통신·유통·공정위·소비자원 등).
- 초안(운영자 2026-11-29: 고른 이슈 전부, --n 0이면 끔): 고른 이슈마다 '전담 기사작성 데스크' 지침대로 본문 1,000~1,200자 새로 씀.
  같은 이슈 다른 언론 기사까지 본문을 읽어 사실을 모두 합침(우라까이). 지어낸 멘트·숫자 없음. 출력: 제목 3개·부제·본문·추가 취재·출처·자체 평가.
- 원문과 문장이 너무 비슷하면(네이버 자체기사 기준: 90% 비슷한 문장) 메일에 표시.
- 받는 사람: 서버 설정 NEWS_DESK_TO (쉼표로 여럿), 없으면 OPS_EMAIL.
- AI 비용: GPT-6 Luna 하루 다섯 번쯤 부름 (관리자 > AI 사용량 '기사 데스크'에서 확인).
"""
import datetime
import difflib
import html as htmlmod
import json
import os
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

MODEL = 'gpt-6-luna'
PICKS = 10
DRAFTS = PICKS  # 운영자 2026-11-29: 고른 이슈 전부 기사로도 ('전담 기사작성 데스크' 지침) (이슈 바로 밑에, 복사하기 편하게). --n 0이면 이슈 정리만
QUERIES = ['소비자 피해', '소비자원', '공정위', '리콜', '환불', '가격 인상', '물가', '소비자물가', '금리', '대출',
           '카드사', '보험료', '통신요금', '배달앱', '쿠팡', '플랫폼 수수료', '프랜차이즈', '식품 이물', '전세 사기',
           '보이스피싱', '구독 해지', '항공권 환불', '중고거래', '국정감사 소비자']
CATS = ['소비자의 소리', '산업', '경제', '머니', '생활', '테크', '트렌드', '이슈']
KO_WEEK = '월화수목금토일'


def env(k, d=''): return (os.getenv(k) or d).strip()


def clean(s):
    s = htmlmod.unescape(re.sub(r'<[^>]+>', '', s or ''))
    return ' '.join(s.split())


# ---- 뉴스 모으기 --------------------------------------------------------------
def naver_news(q, display=20):
    cid, sec = env('NAVER_HUB_CLIENT_ID'), env('NAVER_HUB_CLIENT_SECRET')
    if not (cid and sec): return []
    import naverhub
    url = naverhub.BASE + '/search/v1/news?' + urllib.parse.urlencode({'query': q, 'display': display, 'sort': 'date'})
    req = urllib.request.Request(url, headers={'X-NCP-APIGW-API-KEY-ID': cid, 'X-NCP-APIGW-API-KEY': sec})
    try:
        with urllib.request.urlopen(req, timeout=10) as r: res = json.loads(r.read().decode() or '{}')
    except Exception: return []
    out = []
    for it in res.get('items') or []:
        try: when = datetime.datetime.strptime(it.get('pubDate', ''), '%a, %d %b %Y %H:%M:%S %z')
        except ValueError: continue
        link = it.get('originallink') or it.get('link') or ''
        nl = it.get('link') or ''
        out.append({'title': clean(it.get('title')), 'summary': clean(it.get('description')), 'url': link,
                    'read': nl if 'news.naver.com' in nl else link, 'source': urllib.parse.urlparse(link).hostname or '', 'when': when})
    return out


def google_news(q):
    url = 'https://news.google.com/rss/search?' + urllib.parse.urlencode({'q': q + ' when:1d', 'hl': 'ko', 'gl': 'KR', 'ceid': 'KR:ko'})
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (compatible; soboru-newsdesk)'})
    try:
        with urllib.request.urlopen(req, timeout=10) as r: root = ET.fromstring(r.read())
    except Exception: return []
    out = []
    for it in root.iter('item'):
        try: when = datetime.datetime.strptime(it.findtext('pubDate', ''), '%a, %d %b %Y %H:%M:%S %Z').replace(tzinfo=datetime.timezone.utc)
        except ValueError: continue
        title = clean(it.findtext('title'))
        src = clean(it.findtext('source')) or ''
        if src and title.endswith(' - ' + src): title = title[:-len(src) - 3]
        out.append({'title': title, 'summary': clean(it.findtext('description'))[:300], 'url': it.findtext('link') or '',
                    'read': it.findtext('link') or '', 'source': src, 'when': when})
    return out


# ---- 한국소비자원 보도자료 (운영자 2026-11-15: 새로 뜨면 데스크 메일에 꼭 알려 줌) ---------------------
KCA_LIST = 'https://www.kca.go.kr/home/sub.do?menukey=4002'
KCA_SOURCE = '한국소비자원 보도자료'


def kca_parse(raw, base=KCA_LIST):
    """보도자료 목록 화면에서 (제목, 날짜, 링크). 화면 구조가 바뀌어도 되게: 글 보기 링크(no=숫자) 옆 날짜를 찾음"""
    out, seen = [], set()
    for m in re.finditer(r'<a\b([^>]*)>(.*?)</a>', raw, re.S | re.I):
        attrs, label = m.group(1), clean(m.group(2))
        href = re.search(r'href\s*=\s*["\']([^"\']+)', attrs)
        href = htmlmod.unescape(href.group(1)) if href else ''
        no = re.search(r'(?:[?&;]|^)(?:no|seq|bbsNo|idx)=(\d+)', href) or re.search(r"\(\s*['\"]?(\d{4,})['\"]?", attrs)
        if not no or len(label) < 8 or label in seen: continue
        tail = raw[m.end():m.end() + 600]
        d = re.search(r'(20\d{2})[-.](\d{1,2})[-.](\d{1,2})', tail)
        if not d: continue
        if not href or href.startswith(('javascript', '#')):
            href = base + '&mode=view&no=' + no.group(1)
        seen.add(label)
        out.append({'title': label, 'date': datetime.date(int(d[1]), int(d[2]), int(d[3])), 'url': urllib.parse.urljoin(base, href)})
    return out


def kca_releases(since_date):
    req = urllib.request.Request(KCA_LIST, headers={'User-Agent': 'Mozilla/5.0 (compatible; soboru-newsdesk)'})
    try:
        with urllib.request.urlopen(req, timeout=15) as r: raw = r.read().decode('utf-8', 'replace')
    except Exception as ex:
        print('소비자원 보도자료를 못 읽었어요:', ex); return []
    out = []
    for it in kca_parse(raw):
        if it['date'] < since_date: continue
        when = datetime.datetime.combine(it['date'], datetime.time(9), datetime.timezone(datetime.timedelta(hours=9)))
        out.append({'title': it['title'], 'summary': '', 'url': it['url'], 'read': it['url'], 'source': KCA_SOURCE, 'when': when,
                    'outlets': 0, 'also': [], 'wire': False, 'kca': True})
    return out


WIRES = ('yna.co.kr', 'news1.kr', 'newsis.com', '연합뉴스', '뉴스1', '뉴시스')  # 통신사 기사는 한 곳만 써도 받음


def is_wire(it): return any(w in (it.get('source') or '') or w in (it.get('url') or '') for w in WIRES)


def gather(hours=30):
    """최근 뉴스를 같은 일끼리 묶음. 운영자 2026-11-10: 한 언론만 낸 기사(단독·자체 취재)는 받지 않음 →
    두 곳 넘는 언론이 같이 썼거나 연합뉴스·뉴스1·뉴시스가 쓴 것만 남김."""
    since = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours)
    groups = []
    use_naver = bool(env('NAVER_HUB_CLIENT_ID'))
    for q in QUERIES:
        got = naver_news(q) if use_naver else []
        if len(got) < 3: got += google_news(q)
        for it in got:
            if it['when'] < since or not it['title']: continue
            key = re.sub(r'\W', '', it['title'])
            g = next((g for g in groups if difflib.SequenceMatcher(None, key, g['key']).ratio() > .55
                      or len(set(it['title'].split()) & set(g['first']['title'].split())) >= 4), None)
            if g is None: groups.append({'key': key, 'first': it, 'all': [it]})
            elif it['url'] not in {x['url'] for x in g['all']}: g['all'].append(it)
    items = []
    for g in groups:
        outlets = {x['source'] for x in g['all'] if x['source']}
        wires = [x for x in g['all'] if is_wire(x)]
        if len(outlets) < 2 and not wires: continue
        lead = (wires or g['all'])[0]
        items.append(dict(lead, outlets=len(outlets), also=[x for x in g['all'] if x is not lead][:4], wire=bool(wires)))
    items.sort(key=lambda i: (i['outlets'], i['when']), reverse=True)
    return items[:120]


def page_text(url, limit=3500):
    """기사 본문 앞부분 (초안 쓸 때 사실 확인용). 못 읽으면 ''."""
    try:
        from soboru_writer import fetch_page
        raw = fetch_page(url)
    except Exception: raw = ''
    if not raw: return ''
    m = re.search(r'<article[^>]*id="dic_area"[^>]*>(.*?)</article>', raw, re.S) or re.search(r'<article[^>]*>(.*?)</article>', raw, re.S)
    body = m.group(1) if m else raw
    body = re.sub(r'<(script|style|figure|figcaption|table)[^>]*>.*?</\1>', ' ', body, flags=re.S | re.I)
    body = re.sub(r'<br\s*/?>|</p>', '\n', body, flags=re.I)
    lines = [clean(x) for x in body.split('\n')]
    lines = [x for x in lines if len(x) > 30 and not re.search(r'무단|저작권|기자\s*\S+@|Copyright', x)]
    return '\n'.join(lines)[:limit]


# ---- AI ----------------------------------------------------------------------
def chat(system, user, max_tokens):
    key = env('OPENAI_API_KEY_NEWS_DESK') or env('OPENAI_API_KEY')
    if not key: raise RuntimeError('OpenAI API 키가 없어요')
    model = env('NEWS_DESK_MODEL') or MODEL
    opts = {'max_completion_tokens': max_tokens + 1500, 'reasoning_effort': 'low'} if re.match(r'(gpt-([5-9]|\d\d)|o\d)', model) else {'max_tokens': max_tokens, 'temperature': 0.5}
    body = {'model': model, 'response_format': {'type': 'json_object'}, **opts,
            'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}]}
    import companydesk  # 관리자 'AI 사용량'에 '기사 데스크'로 쌓임
    st, res = companydesk.post_json('https://api.openai.com/v1/chat/completions', {'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'}, body, 180)
    if st != 200: raise RuntimeError(f'AI 응답 오류 ({st}) ' + str((res.get('error') or {}).get('message', ''))[:120].replace(key, '***'))
    return json.loads(res['choices'][0]['message']['content'])


PICK_SYSTEM = ('너는 소비자 전문 일간지 「소비자를위한신문」의 편집국장이다. 지난 하루 뉴스 목록에서 우리 신문이 오늘 받아 쓸(우라까이) 만한 '
               '경제·소비자 이슈를 ' + str(PICKS) + '개 고른다.\n'
               '- 기준: 소비자 지갑·피해·권리에 직접 닿는 것, 숫자(통계·금액·건수)가 있는 것, 공정위·소비자원·금융당국 등 행정 비판거리, 기업 실명이 나오는 것.\n'
               '- 연예·정치 공방·사건사고 단신·주가 시황·해외 단순 소식은 뺀다. 같은 일을 다룬 뉴스는 하나로 묶는다.\n'
               "- '소비자원 보도자료'로 표시된 것은 한국소비자원이 직접 낸 자료다. 소비자에게 쓸모 있으면 우선 고르고, more에 '한국소비자원 보도자료 원문'을 적는다.\n"
               '- 분야가 한쪽에 몰리지 않게 한다. category는 ' + ', '.join(CATS) + ' 가운데 하나. 가장 중요한 것부터.\n'
               '- ids: 그 이슈를 다룬 뉴스 번호들(1~4개). title: 뉴스레터 제목처럼 짧고 구체적으로(숫자 있으면 넣기).\n'
               '- fact: 목록에 있는 내용만으로 핵심 사실 2~3문장(~다 체). 목록에 없는 숫자는 쓰지 않는다.\n'
               '- angle: 받아 쓰는 기사에 우리가 더할 수 있는 방향 한 문장 (소비자 입장, 직접 비교·계산, 국내 영향, 행정 허점 등).\n'
               '- more: 더 찾아볼 공개 자료 한 줄 (국감 자료, 통계, 공시, 보도자료). people: 인터뷰할 사람 한 줄.\n'
               'JSON으로만: {"issues": [{"ids": [..], "title": "..", "category": "..", "fact": "..", "angle": "..", "more": "..", "people": ".."}]}')

# 운영자 2026-11-29: '소비자를위한신문 전담 기사작성 데스크' 지침 그대로 (우라까이 = 사실 중심 독립 기사, 지어낸 멘트 금지)
WRITE_SYSTEM = ('너는 대한민국 인터넷신문 「소비자를위한신문」의 경력 15년 이상 사회·경제부 기자이자 편집 데스크다. '
                '아래 [원문]들(여러 언론 기사·보도자료)을 분석해 우리 신문의 독자적인 기사로 다시 쓴다. 오늘은 {today}이다.\n'
                '[재작성 원칙]\n'
                '- 원문들에서 핵심 사실·수치·배경을 빠짐없이 뽑아 한 기사로 합친다. 원문 하나만 줄이지 말고 여러 원문의 사실을 모두 살린다.\n'
                '- 원문 제목·리드문을 그대로 쓰지 않는다. 원문의 문단 순서와 전개를 따르지 않는다. 단어를 유사어로 바꾸는 수준의 재작성은 금지.\n'
                '- 핵심 사실로 새 기사 방향(야마)을 세운다. 기업 입장보다 소비자 권익과 실생활 영향을 먼저 본다 (비용 증가, 선택권·알 권리, 기업 설명과 실제 운영의 차이, 법·제도 허점, 정부 관리·감독, 소비자가 쓸 수 있는 대응 방법).\n'
                '- 근거 없이 기업을 비판하거나 모든 기사를 부정적으로 쓰지 않는다. 이해관계자 입장을 균형 있게 담는다.\n'
                '- 원문에 없는 사실·숫자·전문가 발언·관계자 멘트를 지어내지 않는다. 인용은 원문에 있는 것만, 말한 사람을 밝혀 쓴다.\n'
                '- 정부기관·기업·의원실 등 1차 출처를 주어로 쓴다. 단독 취재나 다른 언론사의 독자 보도 내용은 "○○일보 보도에 따르면"처럼 출처를 밝힌다.\n'
                '[문체]\n'
                '- 주요 종합일간지·통신사 스트레이트 기사체. 간결하고 명확하게, 불필요한 수식어·반복 제거. 역피라미드: 리드문에 핵심 사실과 문제의식을 압축.\n'
                '- 소제목 쓰지 않는다. AI 설명문·블로그·보고서 문체 금지. 해요체 금지.\n'
                '- "~인 것으로 나타났다", "~로 파악됐다", "~라는 지적이 나온다" 등을 맥락에 맞게 쓰되 같은 종결어미·표현을 반복하지 않는다.\n'
                '- 금액은 1억2천만원, 250만원처럼. 날짜는 오늘 기준으로 지난달, 지난 25일, 오는 30일처럼 정확히.\n'
                '[분량] body는 본문 1,000~1,200자(공백 포함), 문단 7~10개, 문단마다 1~3문장, 문단 사이 줄바꿈. 같은 사실을 되풀이해 늘리지 않는다. '
                '사실이 모자라면 짧게 쓰고 needs에 적는다. 맨 끝 줄: *이 기사는 공개 자료 조사와 통계 정리에 AI를 활용했습니다.*\n'
                '[제목] titles 3개: ① 핵심 사실 스트레이트형 ② 소비자 피해·문제제기형 ③ 포털 검색·클릭 유도형. 기업명·핵심 수치·피해·정책 변화를 넣되 확인 안 된 의혹을 단정하지 않는다. 각 40자 이내.\n'
                '[부제] deck 2~3개, 핵심 내용 한 줄씩.\n'
                '[추가 취재] needs 3~6개: 확보할 통계·공식 자료, 기업·관계기관에 확인할 질문, 독자 기사로 키울 취재 방향. 독자 취재·새 정보가 부족하면 그 사실도 적는다.\n'
                '[자체 평가] score: 100점 만점 편집 품질 자체 평가(정수), review: 보완할 점 한 줄 (독창성·사실 정확성·균형·완결성·출처 기준). 실제 제휴 심사나 유사도 검사 결과로 쓰지 않는다.\n'
                'JSON으로만: {"titles": ["..", "..", ".."], "deck": ["..", ".."], "category": "..", "body": "..", "needs": [".."], "score": 0, "review": ".."}')


def overlap(body, sources):
    """원문과 90% 이상 비슷한 문장 비율 (네이버 자체기사 기준 참고용)."""
    src = [s for t in sources for s in re.split(r'(?<=[.?!다])\s+', t) if len(s) > 15]
    mine = [s for s in re.split(r'(?<=[.?!다])\s+', body) if len(s) > 15 and '【가안】' not in s]
    if not mine or not src: return 0.0
    hit = sum(1 for s in mine if max(difflib.SequenceMatcher(None, s, x).ratio() for x in src) >= .9)
    return hit / len(mine)


def write_draft(issue, items, today):
    # 운영자 2026-11-29: "원문이 너무 짧다, 참고한 기사들을 우라까이" → 고른 원문과 같은 이슈 다른 언론 기사까지 본문을 읽어 같이 넘김
    picked = [items[i - 1] for i in issue.get('ids', []) if isinstance(i, int) and 0 < i <= len(items)][:3]
    if not picked: return None
    pool, seen = [], set()
    for it in picked + [a for it in picked for a in it.get('also', [])]:
        if it['url'] in seen or it['title'] in seen: continue
        seen.update([it['url'], it['title']]); pool.append(it)
    used, texts, total = [], [], 0
    for it in pool[:6]:
        body = page_text(it.get('read') or it['url'], 4000)
        t = body if len(body) > len(it.get('summary') or '') else (it.get('summary') or '')
        if not t and it not in picked: continue
        used.append(it); texts.append(t); total += len(t)
        if total > 12000: break
    ko = f'{today.year}년 {today.month}월 {today.day}일({KO_WEEK[today.weekday()]})'
    user = (f'[이슈] {issue.get("title") or issue.get("issue", "")}\n[요점] {issue.get("fact", "")}\n[우리 각도] {issue.get("angle", "")}\n[분야] {issue.get("category", "")}\n'
            + '\n\n'.join(f'[원문 {n}] {it.get("source") or ""} · {it["title"]}\n{t}' for n, (it, t) in enumerate(zip(used, texts), 1)))
    out = chat(WRITE_SYSTEM.replace('{today}', ko), user, 3500)
    titles = [t for t in out.get('titles') or [] if t] or ([out['title']] if out.get('title') else [])
    out['titles'] = titles[:3]; out['title'] = titles[0] if titles else ''
    body = (out.get('body') or '').strip()
    out['chars'] = len(re.sub(r'\*이 기사는.*', '', body).strip())
    out['similar'] = overlap(body, [it['title'] + '. ' + t for it, t in zip(used, texts)])
    out['sources'] = used
    return out


# ---- 메일 --------------------------------------------------------------------
def e(s): return htmlmod.escape(str(s or ''))


def today_yamas(day):
    """운영자 2026-11-15: 서버가 네이버 뉴스로 자동으로 잡은 소비자 취재 야마(soboru_writer 'yama') 오늘 것 [(제목, 요약 첫 줄, 관리자 주소)]"""
    import sqlite3
    path = env('DATABASE_PATH', str(Path(__file__).resolve().parent / 'cases.sqlite3'))
    host = env('JEBO_HOST', 'consumerjebo.co.kr')
    try:
        with sqlite3.connect(path) as db:
            rows = db.execute("SELECT a.id,a.title,a.summary FROM articles a JOIN ai_articles x ON x.article_id=a.id WHERE x.kind='yama' AND substr(x.created,1,10)=? ORDER BY a.id",
                              (day.isoformat(),)).fetchall()
    except Exception: return []
    return [(t, (sm or '').split('\n')[0], f'https://{host}/admin/life/{i}') for i, t, sm in rows]


def draft_text(dr):
    # 운영자 2026-11-29 출력 형식: [제목] 3개 · [부제] · [본문] · [추가 취재 사항] · [출처] · [자체 평가]
    t = ['[제목]'] + [f'{n}. {x}' for n, x in enumerate(dr.get('titles') or [dr.get('title') or ''], 1)]
    t += ['', '[부제]'] + ['- ' + x for x in dr.get('deck') or []]
    t += ['', '[본문]'] + [p for p in (dr.get('body') or '').split('\n') if p.strip()]
    if dr.get('needs'): t += ['', '[추가 취재 사항]'] + ['- ' + x for x in dr['needs']]
    if dr.get('sources'): t += ['', '[출처]'] + [f'- {a.get("source") or "원문"} · {a["title"]} {a["url"]}' for a in dr['sources']]
    if dr.get('score') or dr.get('review'): t += ['', '[자체 평가]', f'{dr.get("score", "")}점 · {dr.get("review", "")}']
    return '\n'.join(t)


def render(today, issues, items, drafts, kca=(), alerts=(), yamas=()):
    d = f'{today.month}월 {today.day}일({KO_WEEK[today.weekday()]})'
    wrap = 'font-family:Pretendard,Apple SD Gothic Neo,Malgun Gothic,sans-serif;color:#191f28;line-height:1.7;word-break:keep-all;max-width:680px;margin:0 auto;padding:24px 16px;background:#F6F2EC'
    card = 'background:#fff;border-radius:16px;padding:20px;margin:0 0 14px'
    h = [f'<div style="{wrap}"><div style="border-bottom:3px solid #191f28;padding-bottom:12px">'
         f'<div style="color:#EF920E;font-weight:800;font-size:13px">소비자를위한신문 · 아침 데스크</div>'
         f'<div style="font-size:26px;font-weight:800;margin:4px 0 2px">{d} 경제·소비자 이슈 {len(issues)}</div>'
         '<div style="color:#4e5968">어제와 오늘 나온 뉴스 가운데 우리가 받아 쓸 만한 것만 골랐어요.' + (' 이슈마다 밑에 기사로 쓴 글이 있어요. 흰 상자 안을 그대로 복사하세요.' if any(drafts) else '') + '</div></div>',
         f'<div style="{card};margin-top:18px"><b>오늘 목차</b><ol style="margin:6px 0 0;padding-left:20px;color:#4e5968">'
         + ''.join(f'<li>{e(i.get("title") or i.get("issue"))}</li>' for i in issues) + '</ol></div>']
    if kca:  # 운영자 2026-11-15: 소비자원 새 보도자료는 AI가 안 골라도 전부 알려 줌
        h.append(f'<div style="{card};border:2px solid #EF920E"><b>한국소비자원 새 보도자료 {len(kca)}건</b><ul style="margin:6px 0 0;padding-left:20px">'
                 + ''.join(f'<li><a href="{e(k["url"])}" style="color:#191f28">{e(k["title"])}</a> <span style="color:#8b95a1;font-size:13px">{k["when"].month}.{k["when"].day}</span></li>' for k in kca)
                 + '</ul></div>')
    for name, lines, src in alerts:  # 운영자 2026-11-15: 서버가 받아 둔 공공데이터에서 새로 나온 회수·부적합 (public_data.py)
        h.append(f'<div style="{card};border:2px solid #EF920E"><b>새 {e(name)} {len(lines)}건</b> <a href="{e(src)}" style="color:#8b95a1;font-size:13px">출처</a><ul style="margin:6px 0 0;padding-left:20px">'
                 + ''.join(f'<li>{e(x)}</li>' for x in lines) + '</ul></div>')
    if yamas:
        h.append(f'<div style="{card};border:2px solid #191f28"><b>소비자 취재 야마 {len(yamas)}건</b> <span style="color:#8b95a1;font-size:13px">관리자 기사 목록에 취재 메모로 있어요</span><ul style="margin:6px 0 0;padding-left:20px">'
                 + ''.join(f'<li><a href="{e(u)}" style="color:#191f28;font-weight:700">{e(t)}</a><br><span style="color:#4e5968">{e(x)}</span></li>' for t, x, u in yamas) + '</ul></div>')
    def draft_html(dr):
        # 운영자 2026-11-29: 복사하기 편하게 — 본문 상자는 꾸밈 없이 드래그 한 번으로 복사, 제목 후보·추가 취재·출처·자체 평가는 상자 밑에
        lab = 'color:#CE6719;font-weight:700;font-size:13px;margin:14px 0 4px'
        body = ''.join(f'<p style="margin:0 0 14px">{e(p)}</p>' for p in (dr.get('body') or '').split('\n') if p.strip())
        warn = f' · <span style="color:#F04452">원문과 비슷한 문장 {round(dr["similar"] * 100)}% (다시 고쳐 쓰세요)</span>' if dr.get('similar', 0) >= .1 else ''
        titles = dr.get('titles') or [dr.get('title') or '']
        kinds = ['스트레이트', '문제제기', '검색·클릭']
        li = lambda xs: '<ul style="margin:0;padding-left:18px">' + ''.join(f'<li>{x}</li>' for x in xs) + '</ul>'
        extra = ''
        if titles[1:]: extra += f'<div style="{lab}">다른 제목</div>' + li(f'<span style="color:#8b95a1">{kinds[n] if n < 3 else ""}</span> {e(x)}' for n, x in enumerate(titles[1:], 1))
        if dr.get('needs'): extra += f'<div style="{lab}">추가 취재 사항</div>' + li(e(x) for x in dr['needs'])
        if dr.get('sources'): extra += f'<div style="{lab}">출처</div>' + li(f'<a href="{e(a["url"])}" style="color:#4e5968">{e(a.get("source") or "원문")} · {e(a["title"])}</a>' for a in dr['sources'])
        if dr.get('score') or dr.get('review'): extra += f'<div style="{lab}">자체 평가</div><div>{e(dr.get("score"))}점 · {e(dr.get("review"))} <span style="color:#8b95a1">(실제 심사·유사도 검사 결과 아님)</span></div>'
        return (f'<div style="margin:12px 0 0;border:1px solid #E5E8EB;border-radius:12px;padding:18px;background:#fff">'
                f'<div style="color:#8b95a1;font-size:13px;margin:0 0 10px">기사로 쓰면 · 본문 {dr.get("chars", 0):,}자 · 원문 {len(dr.get("sources") or [])}편 참고{warn}</div>'
                f'<div style="font-size:15px;line-height:1.8;color:#191f28"><p style="margin:0 0 6px;font-size:18px;font-weight:800">{e(titles[0])}</p>'
                + ''.join(f'<p style="margin:0;font-weight:600;color:#4e5968">- {e(x)}</p>' for x in dr.get('deck') or []) + f'<p style="margin:0 0 14px"></p>{body}</div>'
                + (f'<div style="border-top:1px solid #F2F4F6;margin-top:6px;padding-top:2px;color:#4e5968;font-size:14px;line-height:1.7">{extra}</div>' if extra else '')
                + '</div>')
    for n, i in enumerate(issues, 1):
        arts = [a for k in i.get('ids', []) if isinstance(k, int) and 0 < k <= len(items) for a in [items[k - 1]] + items[k - 1].get('also', [])][:5]
        links = ''.join(f'<a href="{e(a["url"])}" style="color:#8b95a1;margin-right:12px">{e(a["source"] or "원문")}</a>' for a in arts)
        row = lambda lab, v: f'<tr><td style="color:#CE6719;font-weight:700;white-space:nowrap;width:1%;vertical-align:top;padding:3px 14px 3px 0">{lab}</td><td style="color:#4e5968;padding:3px 0">{e(v)}</td></tr>' if v else ''
        h.append(f'<div style="{card}"><div style="font-size:13px"><b style="color:#EF920E">{n:02d}</b> '
                 f'<span style="background:#FFF4E6;color:#CE6719;font-weight:700;padding:2px 9px;border-radius:999px">{e(i.get("category"))}</span></div>'
                 f'<div style="font-size:19px;font-weight:800;line-height:1.4;margin:8px 0">{e(i.get("title") or i.get("issue"))}</div>'
                 f'<div style="margin:0 0 10px">{e(i.get("fact") or i.get("why"))}</div>'
                 '<table style="border-top:1px solid #E8E1D7;width:100%;font-size:15px;padding-top:6px;border-collapse:collapse">'
                 + row('더할 방향', i.get('angle')) + row('더 찾을 것', i.get('more')) + row('인터뷰', i.get('people')) +
                 f'</table><div style="font-size:13px;margin-top:10px">{links}</div>'
                 + (draft_html(drafts[n - 1]) if n <= len(drafts) and drafts[n - 1] else '') + '</div>')
    h.append('<div style="color:#8b95a1;font-size:13px;margin-top:20px">매일 아침 6시 30분에 와요. 고른 기준: 소비자 지갑·피해에 닿고 숫자나 기업 실명이 있는 것.</div></div>')
    text = f'{d} 경제·소비자 이슈\n\n' + (('한국소비자원 새 보도자료\n' + '\n'.join(f'- {k["title"]} {k["url"]}' for k in kca) + '\n\n') if kca else '') + ''.join(
        f'새 {name}\n' + '\n'.join(f'- {x}' for x in lines) + '\n\n' for name, lines, src in alerts) + (('소비자 취재 야마\n' + '\n'.join(f'- {t} {u}' for t, x, u in yamas) + '\n\n') if yamas else '') + '\n\n'.join(
        f'{n}. [{i.get("category")}] {i.get("title") or i.get("issue")}\n{i.get("fact", "")}\n- 더할 방향: {i.get("angle", "")}\n- 더 찾을 것: {i.get("more", "")}\n- 인터뷰: {i.get("people", "")}\n'
        + '\n'.join('  ' + items[k - 1]['url'] for k in i.get('ids', []) if isinstance(k, int) and 0 < k <= len(items))
        + (('\n\n[기사로 쓰면]\n' + draft_text(drafts[n - 1])) if n <= len(drafts) and drafts[n - 1] else '') for n, i in enumerate(issues, 1))
    return f'[아침 데스크] {d} 경제·소비자 이슈 {len(issues)}' + (f' · 소비자원 보도자료 {len(kca)}' if kca else ''), text, ''.join(h)


def run(n_drafts=DRAFTS, dry=False, today=None, send=None):
    today = today or datetime.date.today()
    # 운영자 2026-11-10: 오전 9시·오후 2시 두 번. 오전엔 어제 오후 2시 뒤 뉴스, 오후엔 오늘 오전 뉴스
    items = gather(20 if datetime.datetime.now().hour < 12 else 6)
    # 소비자원 보도자료: 오전엔 어제·오늘, 오후엔 오늘 것. 여러 언론 규칙과 상관없이 넣음
    kca = kca_releases(today - datetime.timedelta(days=1 if datetime.datetime.now().hour < 12 else 0))
    items = kca + [it for it in items if not any(k['title'][:15] in it['title'] for k in kca)]
    if dry:
        for n, it in enumerate(items, 1): print(n, it['when'].strftime('%m-%d %H:%M'), it['source'], it['title'])
        return {'items': len(items)}
    if len(items) < 5: raise RuntimeError(f'모은 뉴스가 {len(items)}개뿐이에요')
    listing = '\n'.join(f'{n}. {it["title"]} (' + ('소비자원 보도자료' if it.get('kca') else f'{it["outlets"]}개 언론{", 통신사" if it.get("wire") else ""}') + f') — {it["summary"][:120]}' for n, it in enumerate(items, 1))
    issues = [i for i in (chat(PICK_SYSTEM, '[지난 하루 뉴스]\n' + listing, 3000).get('issues') or []) if isinstance(i, dict)][:PICKS]
    def one(i):
        try: return write_draft(i, items, today)
        except Exception as ex: print('초안 실패:', i.get('issue'), ex); return None
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(4) as pool: drafts = list(pool.map(one, issues[:n_drafts]))  # 운영자 2026-11-29: 10편이라 4개씩 같이 씀
    try:
        import public_data
        alerts = public_data.fresh_alerts()
    except Exception as ex: print('공공데이터 못 읽음:', ex); alerts = []
    subject, text, html = render(today, issues, items, drafts, kca, alerts, today_yamas(today))
    to = [x.strip() for x in (env('NEWS_DESK_TO') or env('OPS_EMAIL')).split(',') if x.strip()]
    if not to: raise RuntimeError('받는 사람(NEWS_DESK_TO 또는 OPS_EMAIL)이 없어요')
    if send is None:
        import notify
        send = notify.send_email
    for addr in to: send(addr, subject, text, html=html, from_name='소비자를위한신문 데스크')
    return {'items': len(items), 'issues': len(issues), 'drafts': len([d for d in drafts if d]), 'to': len(to)}


def main(argv):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    try: import app  # noqa: F401  AI 사용량 기록 연결 (관리자 > AI 사용량 '기사 데스크')
    except Exception as ex: print('사이트 설정을 못 읽었어요 (AI 사용량 기록 없이 진행):', ex)
    n = int(argv[argv.index('--n') + 1]) if '--n' in argv else DRAFTS
    print(json.dumps(run(n, dry='--dry' in argv), ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
