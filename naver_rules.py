"""네이버 뉴스 제휴 심사 및 운영 평가 규정(2026.11.27 개정)을 서버가 쓰는 모든 기사에 (운영자 2027-01-01: "모든 기사는 이 평가 규정에 부합하는 기사가 됐으면 해").
아침 데스크(news_desk), 관리자 기사 쓰기(ai_writer), 기획 컷(soboru_writer)이 같은 규칙을 쓴다."""
import difflib
import re

AI_LINE = '이 기사는 AI의 도움을 받아 자료를 정리하고 초안을 작성했으며, 기자가 취재·확인 후 작성했습니다.'

RULES = ('[네이버 뉴스 제휴 규정]\n'
         '- 자체 기사: 원문·먼저 나온 기사의 문장을 옮기지 않는다. 문장 구조와 전개부터 새로 쓴다(원문과 90% 넘게 닮은 문장이 60%를 넘으면 자체 기사가 아니다).\n'
         '- 출처: 숫자·사실마다 그것을 낸 기관·기업을 밝힌다. 다른 언론이 단독으로 취재한 내용을 쓸 때는 매체 이름을 밝힌다("○○일보 보도에 따르면"). 출처 없이 다른 기사를 옮기지 않는다.\n'
         '- 사실과 의견을 나눈다. 정당한 이유 없이 취재원을 익명으로 쓰지 않는다.\n'
         '- 인터뷰·멘트·사례 인물·체험 수치는 지어내지 않는다. 취재로 채울 자리는 [ ]로 비워 둔다(예: [소비자 사례: 누구에게 무엇을 들을지], [업체 반론: ○○ 측에 물을 것]).\n'
         '- 기업·기관을 비판하거나 문제를 짚는 기사는 반드시 당사자 반론 자리 [업체 반론: …]를 둔다.\n'
         '- 제목은 본문 내용 그대로 쓴다. 낚시성·자극적 표현, 본문에 없는 따옴표 인용, 물음표로 단정을 피하는 제목을 쓰지 않는다.\n'
         '- 특정 상품 구매를 권하거나 가격·구매처를 광고처럼 늘어놓지 않는다. 협찬·광고 내용은 기사로 쓰지 않는다.\n'
         '- 기자 이름은 실제 기자가 단다. 부서명·"온라인뉴스팀" 같은 통합 바이라인을 쓰지 않는다.\n'
         '- 본문 맨 끝 줄에 AI 활용 표시를 단다.\n')

SPLIT = re.compile(r'(?<=[.?!다])\s+')


def similar(body, sources, cut=.9):
    """원문과 90% 넘게 닮은 내 문장 목록과 전체 문장 수. [ ] 자리와 AI 표시 줄은 빼고 센다"""
    src = [s for t in sources for s in SPLIT.split(t or '') if len(s) > 15]
    mine = [s for s in SPLIT.split(body or '') if len(s) > 15 and not s.lstrip().startswith(('[', '*', '【', '이 기사는'))]
    hit = [s for s in mine if src and max(difflib.SequenceMatcher(None, s, x).ratio() for x in src) >= cut]
    return hit, len(mine)


def check(title, body, cut=''):
    """관리자 기사 초안 화면에 보여 줄 규정 점검 [(ok, 말)]. 기획 컷은 1,500자 이상"""
    text = re.sub(r'\[[^\]]*\]', '', body or '')
    n = len(re.sub(r'\s+', ' ', text).strip())
    holes = re.findall(r'\[[^\]]{0,40}', body or '')
    out = []
    if cut: out.append((n >= 1500, f'분량 {n:,}자 (기획 컷은 1,500자 이상)'))
    else: out.append((n >= 800, f'분량 {n:,}자'))
    out.append((not holes, '취재로 채울 [ ] 자리 ' + (f'{len(holes)}곳 남음' if holes else '없음')))
    out.append(('반론' in (body or '') or '관계자' in (body or '') or '측은' in (body or ''), '당사자 반론이 들어갔는지'))
    out.append(('AI' in (body or '').strip()[-200:], '본문 끝 AI 활용 표시'))
    out.append((not re.search(r'[!?]{2,}|충격|경악|결국 터졌|알고 보니', title or ''), '제목에 자극적 표현 없음'))
    return out
