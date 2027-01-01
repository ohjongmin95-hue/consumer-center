"""기사용 제보 자료 (운영자 2027-01-01: 기획 컷 '소보루 데이터'·'제보 그 후'를 제보센터 실제 자료로).
관리자 > 기사용 자료 화면에서 집계와 제보 목록을 보고 '복사하기'로 기사 스레드에 붙여 넣는다 (내려받기·올리기 없이).
서버의 AI 기획 컷(soboru_writer c_data·c_after)도 같은 집계를 쓴다.
- 제보자 이름·연락처·지역·나이 같은 개인정보는 넣지 않는다. 제목·요약은 공개용으로 고친 글(public_subject·public_body)을 먼저 쓰고,
  없으면 원문에서 연락처·이메일·계좌처럼 보이는 것을 지운다(companydesk.scrub).
- 요약은 기사 활용에 동의한 제보(use_consent)나 공개 동의 제보만 넣는다. 그 밖은 제목·업종·기업·단계만.
"""
import datetime
import json
import statistics

from flask import render_template, request

DROP = ('rejected', 'duplicate')  # 반려·중복은 세지 않음


def _day(s): return (s or '')[:10]


def _days(a, b):
    try: return (datetime.datetime.fromisoformat(b[:19]) - datetime.datetime.fromisoformat(a[:19])).total_seconds() / 86400
    except (TypeError, ValueError): return None


def build(db, jebo, scrub, days=180, min_n=3):
    since = (datetime.datetime.now() - datetime.timedelta(days=days)).isoformat(timespec='seconds')
    rows = db.execute(f"""SELECT c.id,c.receipt,c.category,c.industry,c.company,c.company_id,c.subject,c.description,c.public_subject,c.public_body,c.status,c.review,
            c.created,c.forwarded_at,c.closed_at,c.public_consent,c.use_consent,c.articled_at,c.reporter_name,co.name AS co_name
        FROM cases c LEFT JOIN companies co ON co.id=c.company_id
        WHERE c.created>=? AND c.review NOT IN ({','.join('?' * len(DROP))}) ORDER BY c.id""", (since, *DROP)).fetchall()
    first = jebo.first_answers(db, [r['id'] for r in rows])
    co_of = lambda r: r['co_name'] or (r['company'] or '').strip() or '기업 모름'
    ind_of = lambda r: r['industry'] or jebo.cat_label(r['category']) or '기타'

    def group(key):
        g = {}
        for r in rows:
            x = g.setdefault(key(r), {'n': 0, 'fwd': 0, 'ans': 0, 'days': []})
            x['n'] += 1
            if r['forwarded_at']:
                x['fwd'] += 1
                if r['id'] in first:
                    x['ans'] += 1; d = _days(r['forwarded_at'], first[r['id']])
                    if d is not None and d >= 0: x['days'].append(d)
        out = []
        for k, x in sorted(g.items(), key=lambda kv: -kv[1]['n']):
            out.append({'이름': k, '접수(건)': x['n'], '기업 전달(건)': x['fwd'], '답변(건)': x['ans'],
                        '답변 비율(%)': round(100 * x['ans'] / x['fwd']) if x['fwd'] >= min_n else None,  # 표본이 적으면 비율을 내지 않음
                        '평균 답변 일수': round(statistics.mean(x['days']), 1) if len(x['days']) >= min_n else None})
        return out

    months = {}
    for r in rows:
        m = months.setdefault(r['created'][:7], {'접수(건)': 0, '기업 전달(건)': 0, '답변(건)': 0, '종결(건)': 0})
        m['접수(건)'] += 1
        if r['forwarded_at']: m['기업 전달(건)'] += 1
        if r['id'] in first: m['답변(건)'] += 1
        if r['status'] == '종결': m['종결(건)'] += 1
    cases = []
    for r in reversed(rows):
        if r['id'] not in first and r['status'] != '종결': continue
        ok = bool(r['use_consent'] or r['public_consent'])
        summ = (r['public_body'] or scrub(r['description'] or '')) if ok else ''
        name = (r['reporter_name'] or '').strip()
        if len(name) >= 2: summ = summ.replace(name, '제보자')  # 본문에 적은 제보자 이름도 지움
        cases.append({'접수번호': r['receipt'], '업종': ind_of(r), '기업': co_of(r), '제목': (r['public_subject'] or scrub(r['subject'] or '')).replace(name, '제보자') if len(name) >= 2 else (r['public_subject'] or scrub(r['subject'] or '')),
                      '요약': ' '.join(summ.split())[:220] if ok else '(기사 활용 동의 없음: 요약 안 넣음)', '단계': r['status'],
                      '접수일': _day(r['created']), '기업 답변일': _day(first.get(r['id'])), '종결일': _day(r['closed_at']),
                      '기사 활용 동의': '예' if r['use_consent'] else '아니요', '공개 동의': '예' if r['public_consent'] else '아니요',
                      '기사화': '예' if r['articled_at'] else ''})
    return {'기준': f'최근 {days}일({since[:10]} ~ {datetime.date.today()}) 접수 제보, 반려·중복 제외. 답변 비율·평균 답변 일수는 표본 {min_n}건 이상만. 제보자 개인정보 없음.',
            '전체': {'접수(건)': len(rows), '기업 전달(건)': sum(1 for r in rows if r['forwarded_at']), '답변(건)': sum(1 for r in rows if r['id'] in first),
                   '종결(건)': sum(1 for r in rows if r['status'] == '종결')},
            '업종별': group(ind_of), '기업별': [x for x in group(co_of) if x['이름'] != '기업 모름'][:40],
            '월별': [dict(달=k, **v) for k, v in sorted(months.items())], '답변·종결 제보': cases[:80]}


def as_text(d):
    """기사 스레드에 붙여 넣기 좋은 글"""
    t = ['[소비자고발제보센터 기사용 자료]', d['기준'], '전체: ' + ', '.join(f'{k} {v}' for k, v in d['전체'].items()), '']
    fmt = lambda x: ', '.join(f'{k} {"–" if v is None else v}' for k, v in x.items() if k != '이름')
    t += ['[업종별]'] + [f"- {x['이름']}: {fmt(x)}" for x in d['업종별']] + ['']
    t += ['[기업별 (접수 많은 순)]'] + [f"- {x['이름']}: {fmt(x)}" for x in d['기업별']] + ['']
    t += ['[월별]'] + [f"- {m['달']}: " + ', '.join(f'{k} {v}' for k, v in m.items() if k != '달') for m in d['월별']] + ['']
    t += ['[기업 답변을 받았거나 종결된 제보]'] + [' | '.join(f'{k}: {v}' for k, v in c.items() if v) for c in d['답변·종결 제보']]
    return '\n'.join(t)


def install(S):
    app = S.app

    def data(days=180):
        with S.conn() as db: return build(db, S.jebo, S.companydesk.scrub, days)
    app.extensions['article_data'] = data

    @app.route('/admin/article-data')
    @S.admin_only
    def admin_article_data():
        days = request.args.get('days', type=int) or 180
        days = days if days in (30, 90, 180, 365) else 180
        d = data(days)
        return render_template('admin_article_data.html', d=d, days=days, text=as_text(d), raw=json.dumps(d, ensure_ascii=False, indent=1))
