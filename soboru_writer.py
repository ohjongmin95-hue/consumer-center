"""소보루 AI 분석 기사: 이미 연결된 데이터로 AI가 뉴닉 말투 분석 기사 초안을 쓰고, 운영자가 '게시하기'를 눌러야만 올라간다.

app.py 맨 끝에서 install(사이트 모듈의 이름공간)을 불러 붙인다 (naverhub·lawask 다음).
- 글 종류(KINDS)마다 '자료 모으기(collector) + 프롬프트'. 자료 모으기는 {facts, sources, ...}를 돌려주고, AI에는 facts만 넘긴다.
  검색 추이(네이버 데이터랩 검색어트렌드) · 쇼핑 관심도(쇼핑인사이트) · 소비자 뉴스 해설(뉴스 검색 + 법령 모음 조문) ·
  소보루 제보 동향(공개·게시된 제보 집계만) · 법 바뀐 것(법제처 Open API, LAW_OC가 있을 때만).
- 숫자 지키기: AI 글의 모든 숫자는 facts 안에 있어야 한다(1,234=1234, 12.0=12, 3만=30000, 반올림 정도만 같은 숫자로 봄).
  없는 숫자가 있으면 초안은 '검토 필요'로 남기고 그 줄을 보여 준다. 기업을 평가·비난하는 말(BANNED)도 같이 잡는다.
  검토 필요 초안은 '숫자를 직접 확인했어요'에 체크해야 게시된다. 운영자가 고쳐 저장하면 같은 facts로 다시 검사한다.
- 저장: articles에 status='draft', origin='ai', ext_key='ai:종류:날짜'(같은 날 같은 종류는 한 번). 자료·출처·검사 결과는 ai_articles에.
  게시는 관리자 > 생활정보 글에서 운영자만. 이 모듈은 어떤 경우에도 published로 바꾸지 않는다.
- 하루 세 번(아침 7시·오후 1시·저녁 7시, SLOTS): deploy/soboru-writer.timer가 `python -m soboru_writer`를 부르면 그때마다 몇 편(기본 5개, 하루 15개)을
  종류·주제를 돌아가며 만든다. 남는 몫은 '소보루 기획 기사'(feature)가 채운다: 최근 소비자 뉴스 제목에서 AI가 기획 주제(야마)를 고르고,
  그 주제의 뉴스·검색 추이 통계·법 조문을 엮어 잡지 기사 한 편으로 쓴다. 같은 주제는 30일, 같은 제목은 30일 안에 다시 쓰지 않는다.
  데이터가 연결되지 않은 종류(키 없음)는 건너뛴다. 관리자 > AI 기사 만들기에서 자동 쓰기를 끌 수 있다.
- 공공데이터(data.go.kr 리콜 등)는 아직 키가 없다. 키가 생기면 SOURCES에 준비 확인을, KINDS에 collector 하나를 더하면 된다
  (plans/소보루_매일콘텐츠_공공데이터.md). 리콜처럼 사실만 옮기는 글도 처음에는 초안으로 쌓는다.
"""
import concurrent.futures, datetime, html, ipaddress, json, os, re, socket, statistics, sys, threading, urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
import naver_rules
from flask import abort, flash, g, redirect, render_template, request, url_for

SITE = 'https://consumerjebo.co.kr'  # 운영자 2026-11-04: soboru.co.kr은 운영 안 함
TREND_WORDS = ['환불', '위약금', '리콜', '택배 분실', '구독 해지']  # 네이버 검색어트렌드는 한 번에 5묶음까지
NEWS_QUERIES = ['소비자 피해', '환불 분쟁', '리콜']
NEWS_DAYS = 7
# 법제처 목록에서 소비자와 닿는 법만 고름 (법령 이름에 이 말이 있으면)
LAW_WORDS = ('소비자', '전자상거래', '약관', '표시', '광고', '할부', '방문판매', '식품', '화장품', '제조물', '개인정보', '전기통신', '통신', '여객',
             '택배', '화물', '의료기기', '약사', '위생', '제품안전', '자동차', '금융소비자', '전자금융', '여신전문', '주택임대차', '공정거래', '가맹', '대리점',
             '건강기능', '어린이', '전기용품', '생활용품', '관광', '체육시설', '학원')
# 기업에 대한 평가·비난으로 읽힐 말 (숫자만 전하는 원칙)
BANNED = ('악덕', '최악', '사기꾼', '먹튀', '갑질', '양심 없', '양심없', '블랙기업', '불매', '무책임한 기업', '나쁜 기업', '믿을 수 없는 기업')
CONST = {'소비자상담센터 전화번호': '1372'}  # 글 끝 안내에 늘 쓰는 번호는 자료에 같이 넣음
AI_TIMEOUT = 90
WRITER_MODEL = 'gpt-6-luna'  # 매거진 글 쓰는 모델 (소보루CS와 같은 Luna)
# 소제목에 붙이는 이모지: 사이트의 토스페이스 글꼴(static/fonts/tossface-soboru.woff2)에 들어 있는 것만
EMOJI = '📊📈📉🔍💡📌📦🛒💳💰💸🧾📱🚗✈🏠🍔🩺💊⚖📢📣📰🔔⚠🚨✅📝📋🤝🙋💬👀🔥✨⏰📅🛡🔒🧸🧴🎁'
SLOTS = (7, 13, 19)  # 하루 세 번 쓰는 때 (한국 시각, 아침·오후·저녁). deploy/soboru-writer.timer와 같게 둠
PER_RUN = (1, 2, 3, 4, 5, 6, 8, 10)
DEFAULT_PER_RUN = 5  # 운영자 요청 2026-10-20: 아침·오후·저녁 5개씩, 하루 15개
FEATURE_FRESH = 30   # 기획 기사는 같은 주제를 이 기간 안에 다시 쓰지 않음 (다른 종류가 쓴 주제도)
# 기획 주제(야마)를 고를 때 훑어보는 소비자 뉴스 검색어
FEATURE_QUERIES = ['소비자 피해', '한국소비자원', '공정위 과징금', '환불 분쟁', '리콜', '요금 인상', '가격 인상', '구독료', '수수료 인상', '불공정 약관',
                   '개인정보 유출', '소비자 주의보', '피해구제', '집단분쟁조정', '과대광고']
# 기획 주제 후보 (분야별). 뉴스로 고른 주제가 모자라면 여기서, 최근 글이 적은 분야부터 고름 (운영자 요청 2026-10-20: 분야를 고르게)
CATS = ('쇼핑', '통신', '여행', '음식', '뷰티', '금융', '자동차', '생활', '리콜')
FEATURE_TOPICS = {
    '쇼핑': ['배달앱 수수료', '해외직구 가품', '명품 리셀', '라이브커머스 환불', '공동구매 사기', '중고거래 사기', '새벽배송 포장', '명절 선물세트 포장', '무인점포 결제'],
    '통신': ['알뜰폰 요금제', 'OTT 요금', '구독료 인상', '인터넷 결합상품 해지', '휴대폰 할부 수수료', '스마트폰 수리비', '앱 자동결제', '게임 아이템 환불'],
    '여행': ['항공권 유류할증료', '숙박앱 취소 수수료', '여행사 패키지 취소', '해외여행자 보험', '항공 지연 보상', '렌터카 사고 수리비', '캠핑장 예약 취소'],
    '음식': ['음식점 원산지 표시', '식품 소비기한', '편의점 도시락', '건강기능식품 과대광고', '다이어트 식품', '배달 음식 이물질', '반려동물 사료'],
    '금융': ['보험 해지 환급금', '카드 포인트 소멸', '간편결제 사기', '상조 해약', '주택 임대차 보증금', '대출 중도상환 수수료', '예금자 보호'],
    '자동차': ['중고차 허위매물', '전기차 충전 요금', '자동차 보험료', '자동차 정비 과잉수리', '전동킥보드 사고', '차량 무상수리'],
    '생활': ['전기요금', '가스요금', '관리비', '이사 파손', '택배 분실', '헬스장 폐업', '필라테스 환불', '학원 교습비', '산후조리원 계약', '동물병원 진료비',
           '장례 서비스 계약', '결혼준비 대행', '정수기 렌탈 위약금', '온라인 강의 환불', '키오스크 이용'],
    '뷰티': ['화장품 과대광고', '피부과 시술 환불', '미용실 시술 피해', '네일샵 회원권 환불', '화장품 전성분', '화장품 가격 인상', '뷰티 디바이스 효과', '향수 가품'],
    '리콜': ['어린이 제품 리콜', '자동차 리콜', '가전 리콜', '화장품 회수', '식품 회수', '캠핑용품 안전', '키즈카페 안전'],
}
FRESH_DAYS = 14      # 주제별 글(EXTRA)은 같은 주제를 이 기간 안에 다시 쓰지 않음
# 주제별 깊이 보기 글의 주제 후보
RIGHTS_TOPICS = ['온라인 쇼핑 청약철회', '반품 배송비 부담', '환불 지연 배상', '제품 하자 교환 환불', '불공정 약관 조항', '방문판매 청약철회',
                 '숙박 예약 취소 환불', '택배 분실 배상', '식품 이물질', '식품 소비기한 표시', '화장품 표시 사항', '건강기능식품 광고', '과장 광고',
                 '해외직구 반품', '개인정보 유출', '학원비 환불', '소비자분쟁조정 신청', '소비자 피해구제 신청', '통신판매업자 신원 정보']
# 피해 해결 글 (운영자 요청 2026-10-30: 검색 노출): 피해를 겪은 사람이 검색창에 그대로 치는 말 → 법령 모음에서 찾을 말
FIX_TOPICS = {'온라인 쇼핑몰 환불 거부': '청약철회', '단순 변심 반품 거부': '청약철회', '헬스장 환불 거부': '체육시설업 환급', '필라테스 중도 해지 환불': '체육시설업 해지',
              '학원비 환불 거부': '학원 교습비 반환', '택배 분실 보상 거부': '택배 분실 배상', '택배 파손 보상': '택배 훼손 배상', '항공권 취소 수수료 과다': '항공 취소 수수료',
              '숙소 예약 취소 환불 거부': '숙박 예약 취소', '정기결제 해지 안 됨': '계속거래 해지', '인터넷 해지 위약금': '인터넷 위약금', '휴대폰 위약금 분쟁': '이동통신 위약금',
              '렌탈 중도 해지 위약금': '렌탈 해지 위약금', '가전제품 AS 거부': '품질보증기간 수리', '무상 수리 거부': '품질보증기간 무상수리', '배달 음식 이물질': '식품 이물',
              '세탁소 옷 손상 배상': '세탁업 배상', '이사 파손 배상': '이사화물 배상', '웨딩 계약 해지 위약금': '결혼준비대행 위약금', '산후조리원 계약 해지': '산후조리 계약 해제',
              '상조 해약 환급금': '선불식 할부거래 해약환급금', '중고차 허위 매물': '중고자동차 성능', '자동차 수리비 과다 청구': '자동차 정비 수리', '해외직구 반품 거부': '국제거래 반품',
              '카드 할부 항변권': '할부 항변권', '쇼핑몰 배송 지연': '배송 지연 환급', '가품 의심 환불': '허위 표시 환급', '방문판매 계약 취소': '방문판매 청약철회',
              '온라인 강의 환불 거부': '온라인 강의 환급', '보증금 안 돌려줌': '임대차 보증금 반환'}
WORD_TOPICS = {'택배 분실': ['택배 파손', '택배 지연', '택배 보상'], '구독 해지': ['정기결제 해지', '자동결제 해지', '구독 환불'],
               '중고거래 사기': ['직거래 사기', '안전거래', '사기 조회'], '항공권 환불': ['항공권 취소 수수료', '항공 지연 보상', '수하물 분실'],
               '헬스장 환불': ['헬스장 양도', 'PT 환불', '필라테스 환불'], '위약금': ['인터넷 위약금', '휴대폰 위약금', '렌탈 위약금'],
               '리콜': ['자동차 리콜', '제품 리콜', '무상수리'], '해외직구': ['해외직구 관세', '해외직구 반품', '해외직구 사기'],
               '숙소 환불': ['호텔 취소', '펜션 환불', '숙박 예약 취소'], '개인정보 유출': ['유출 조회', '스미싱', '보이스피싱'],
               '식품 이물질': ['음식 이물질', '배달 음식 이물질', '식중독'], '허위광고': ['과대광고', '뒷광고', '광고 신고'],
               '소비기한': ['유통기한', '소비기한 지난', '유통기한 지난'], '보증기간': ['무상 AS', '유상 수리', 'AS 거부'],
               '웨딩홀 위약금': ['스드메 환불', '웨딩 계약 해지', '예식장 계약']}

# 소보루 기획 컷 (운영자 2026-11-15): 글 종류마다 어느 컷으로 나가는지 정함. 더 라벨(인터뷰)은 사람이 만나야 해서 AI 틀이 없음
# 운영자 2027-01-01: 겹치는 컷 정리 — 취향수집은 넥스트 카트에 합치고, 함정·책임 소재는 소비의 뒷면, 비용은 영수증 너머로 모음.
# 새 컷 '제보 그 후'·'제도의 빈틈'. '취재 야마 잡기'는 컷이 아니라 모든 컷에 쓰는 발제 도구(TOOL_KINDS)
CUTS = {'소비의 뒷면': '가격·광고·새 쇼핑 방식 뒤에 숨은 피해와 구조, 함정과 책임 소재를 파헤친다',
        '영수증 너머': '값과 요금, 숨은 비용이 왜 이렇게 매겨졌는지 영수증 너머를 따져 본다',
        '체크아웃': '결제하기 전에 알아야 할 권리와 조건을 확인한다',
        '더 라벨': '브랜드와 사람을 직접 만나 이야기를 듣는다',
        '넥스트 카트': '요즘 소비가 어디로 가는지, 새 쇼핑 방식과 돈이 몰리는 곳을 본다',
        '제보 그 후': '소비자고발제보센터에 들어온 제보 하나를 기업 답변과 해결까지 끝까지 추적한다',
        '제도의 빈틈': '소비자원·공정위·지자체의 소비자 제도가 실제로 작동하는지 점검한다'}
CUT_OF = {'trend': '넥스트 카트', 'shopping': '넥스트 카트', 'news': '소비의 뒷면', 'reports': '제보 그 후', 'law': '체크아웃', 'issue': '영수증 너머',
          'rights': '체크아웃', 'word': '넥스트 카트', 'shopcat': '넥스트 카트', 'fix': '체크아웃', 'stat': '영수증 너머', 'feature': '소비의 뒷면',
          'c_back': '소비의 뒷면', 'c_receipt': '영수증 너머', 'c_checkout': '체크아웃', 'c_label': '더 라벨', 'c_taste': '넥스트 카트', 'c_cart': '넥스트 카트',
          'c_after': '제보 그 후', 'c_gap': '제도의 빈틈'}
YAMA_PER_DAY = 3
CUT_KINDS = ['c_back', 'c_receipt', 'c_checkout', 'c_label', 'c_cart', 'c_after', 'c_gap']
TOOL_KINDS = ['yama']  # 발제 도구: 컷 목록과 따로 보여 줌
CUT_LEN = '1500~1800'  # 운영자 2027-01-01: 기획 컷은 1,500자 이상 (네이버 심층·기획 기사)
# 컷마다 분량 (기사 스레드 2027-01-01 매주 발행표: 탐사 컷이 짧으면 심층보도로 내기 어려움)
CUT_LENS = {'c_receipt': '1800~2200', 'c_after': '2000~2500', 'c_checkout': '1500~1800', 'c_back': '2500~3000', 'c_cart': '1800~2200',
            'c_label': '1800~2200', 'c_gap': '1800~2200'}
# 네이버 뉴스제휴 '자체기사' (운영자 2026-11-15): 보도자료·통계를 옮기기만 한 글이 아니라 기자가 직접 취재한 흔적이 본문에 있어야 함.
# AI는 사람 말·사례를 지어내지 않고, 기자가 채울 자리를 [취재 필요]로 본문에 넣어 둔다. 이 표시가 남아 있으면 게시하지 않는다
TODO = '[취재 필요'
SELF = ('[자체기사 취재 자리] 이 초안은 기자가 직접 취재해 완성하는 자체기사다. 사람의 말·사례·답변은 지어내지 않고, 기자가 채울 자리를 "reporting"에 적는다. '
        '각 항목은 기자에게 하는 짧은 지시 한 문장이다(숫자는 쓰지 않는다).\n'
        '"reporting": {"case": 도입 뒤에 넣을 소비자 사례(소보루 제보자나 독자 한 명을 만나 무엇을 들을지), '
        '"answer": 기사에 나온 기업·기관 이름과 그쪽에 물을 질문 1~2개(반론·해명. 기업이 없으면 담당 기관), '
        '"expert": 어떤 분야 전문가(교수·변호사·소비자단체)에게 무엇을 물을지, '
        '"data": 소보루 제보·자체 조사로 덧붙일 숫자(예: 같은 피해 제보 건수, 기자가 직접 비교한 가격), '
        '"photo": 기자가 직접 찍을 사진(현장·화면 갈무리)}\n')

# 글 종류: 이름, 필요한 자료(SOURCES), 기본 분야·그림·바탕색, AI에게 줄 설명
KINDS = {
    'trend': dict(name='검색 추이 분석', needs=('naver',), category='생활', emoji='📈', tone='t2',
                  about='네이버 검색어 추이로 요즘 소비자들이 어떤 피해·분쟁을 많이 찾아보는지 분석하고, 그런 일을 겪었을 때 할 일을 알려 준다.'),
    'shopping': dict(name='쇼핑 관심도 분석', needs=('naver',), category='쇼핑', emoji='🛍️', tone='t4',
                     about='네이버 쇼핑인사이트의 분야별 클릭 추이로 요즘 어떤 쇼핑 분야에 관심이 몰리는지 분석하고, 그 분야를 살 때 소비자가 챙길 점을 알려 준다.'),
    'news': dict(name='이번 주 소비자 뉴스 해설', needs=('naver',), category='생활', emoji='📰', tone='t1',
                 about='이번 주 소비자 뉴스를 쉽게 풀어 주고, 함께 준 법 조문을 근거로 소비자가 알아 둘 권리를 설명한다. 뉴스에 없는 내용은 보태지 않는다.'),
    'reports': dict(name='소보루 제보 동향', needs=('site',), category='생활', emoji='📊', tone='t3', every=7,  # 30일 집계라 매일 쓰면 같은 글이 됨: 1주에 한 번
                    about='소보루에 공개·게시된 제보 집계로 최근 어떤 피해 제보가 많았는지, 기업 답변은 어땠는지 숫자로만 전한다.'),
    'law': dict(name='법 바뀐 것 해설', needs=('law',), category='생활', emoji='⚖️', tone='t5',
                about='최근 시행됐거나 곧 시행되는 소비자 관련 법령을 쉽게 풀어 준다. 시행일·개정 이유는 자료 그대로 전한다.'),
    # 소보루 레터의 '갓 구운 오늘의 뉴스' 한 꼭지를 매거진 기사로 (운영자 2026-11-01: 뉴스 하나로 레터와 아티클 두 번 씀).
    # 자료는 레터가 고른 그 이슈의 기사들이라 generate(..., material=)로만 씀 (매일 돌림 ORDER·EXTRA에는 넣지 않음)
    'issue': dict(name='오늘의 경제 뉴스 풀어 읽기', needs=(), category='금융', emoji='📰', tone='t1',
                  about='오늘 기사량이 가장 많은 경제·소비 뉴스 하나를, 함께 준 기사들의 사실과 숫자만으로 뉴스레터 독자가 이해하기 쉽게 풀어 쓴다. 무슨 일이 있었나 → 왜 그런가 → 내 지갑엔 무슨 뜻인가 순서. 뉴스에 없는 내용은 보태지 않는다.'),
    # 주제별 깊이 보기 (topics=True): 하루 몫이 남으면 주제를 바꿔 가며 여러 편
    'rights': dict(name='소비자 권리 깊이 보기', needs=(), category='생활', emoji='💡', tone='t5', topics=True,
                   about='[주제] 하나를 골라, 함께 준 법 조문 원문을 근거로 소비자가 가진 권리와 사업자의 의무를 깊이 풀어 준다. 조문에 없는 기간·금액은 쓰지 않고, 주제와 맞지 않는 조문은 쓰지 않는다.'),
    'word': dict(name='검색어 깊이 보기', needs=('naver',), category='생활', emoji='🔍', tone='t2', topics=True,
                 about='[주제] 검색어와 그 곁 검색어의 1년 검색 추이를 견주어 언제 왜 관심이 몰렸는지(자료로 알 수 있는 만큼만) 분석하고, 최근 뉴스와 법 조문으로 소비자가 할 일을 알려 준다.'),
    'shopcat': dict(name='쇼핑 분야 깊이 보기', needs=('naver',), category='쇼핑', emoji='🛒', tone='t4', topics=True,
                    about='[주제] 쇼핑 분야 하나의 클릭 추이와 성별·연령·기기별 비중, 다른 분야와 견준 순위를 깊이 분석하고, 그 분야를 살 때 소비자가 챙길 점을 알려 준다.'),
    'fix': dict(name='이럴 땐 이렇게 (피해 해결)', needs=(), category='생활', emoji='🙋', tone='t5', topics=True,
                about='[주제]는 그 일을 겪은 소비자가 검색창에 그대로 치는 말이다. 제목에 이 말을 자연스럽게 담아(예: "헬스장이 환불을 거부한다면, 먼저 확인할 것들") '
                      '지금 그 상황에 놓인 독자가 순서대로 할 일을 알려 준다: 내게 어떤 권리가 있는지(함께 준 법 조문 근거), 업체에 무엇을 어떻게 요구할지, 증거를 어떻게 남길지, '
                      '그래도 안 되면 한국소비자원 1372 상담·피해구제 신청과 소보루 제보로 이어 간다. 조문에 없는 기간·금액은 쓰지 않는다.'),
    # 기획 기사 (운영자 요청 2026-10-20): 뉴스·통계·법령을 엮은 잡지 기사. 주제는 최근 뉴스에서 AI가 고른 '야마'
    # 숫자로 보는 생활비 (운영자 요청 2026-10-21): 통계청 품목별 물가에서 1년 새 크게 움직인 품목 하나를 골라 뉴스·법·통계로 풀어 씀
    'stat': dict(name='숫자로 보는 생활비', needs=('kosis',), category='생활', emoji='🧾', tone='t3', topics=True, long=True,
                 about='[주제] 품목의 물가가 1년 새 얼마나 움직였는지 통계청 자료로 보여 주고, 왜 그런지(자료의 뉴스·통계로 알 수 있는 만큼만), '
                       '내 지갑에 어떤 뜻인지, 아끼거나 피해를 막으려면 무엇을 하면 되는지를 이야기처럼 풀어 쓴다. 달별 지수는 흐름(오르다 내렸다)으로 풀어 쓴다.'),
    'feature': dict(name='소보루 기획 기사', needs=('naver',), category='생활', emoji='📌', tone='t1', topics=True, long=True,
                    about='[주제]를 소비자 잡지의 기획 기사로 깊이 쓴다. 최근 뉴스(무슨 일이 있었는지), 검색 추이 같은 통계(얼마나 관심이 몰리는지), '
                          '법 조문(소비자에게 어떤 권리가 있는지)을 엮어 하나의 이야기로 쓰고, 그래서 소비자는 무엇을 하면 되는지로 마무리한다. '
                          '[기획 각도]가 있으면 그 각도로 쓴다. 자료에 없는 사실은 보태지 않는다.'),
    # 기획 컷마다 쓰는 틀 (운영자 2026-11-15: '우리 기획기사 컷에 도움되는 것들'). 주제는 소보루 기획 기사처럼 최근 뉴스에서 고른 야마. 관리자에서 만들 때만 씀
    'c_back': dict(name='소비의 뒷면 · 피해 구조 파헤치기', needs=('naver',), category='생활', emoji='🔦', tone='t1', topics=True, cutkind=True,
                   about='[주제]에서 소비자가 겪는 피해가 어떤 구조(수수료·약관·유통 단계·플랫폼 책임 공백)에서 생기는지 파헤친다. 새 쇼핑 방식(라이브커머스·구독·해외직구·AI 추천·간편결제)의 함정과 문제가 생겼을 때 누가 책임지는지도 여기서 다룬다. 무슨 피해가 있었나 → 왜 반복되나(구조) → 누가 이득을 보고 누가 손해를 보나 → 책임은 누구에게 있나 → 무엇이 바뀌어야 하나 순서. 당사자 반론 자리를 꼭 둔다.'),
    'c_receipt': dict(name='영수증 너머 · 값이 매겨지는 구조', needs=('naver',), category='생활', emoji='🧾', tone='t3', topics=True, cutkind=True,
                      about='[주제]의 값·요금·숨은 비용(수수료·유지비·위약금·구독료 누적)이 왜 그렇게 매겨졌는지 영수증 너머를 따진다. 가격이 얼마나 움직였나(자료의 숫자) → 원가·수수료·세금·유통 가운데 무엇이 값을 올렸나(자료 안에서) → 같은 돈으로 소비자가 받는 것은 늘었나 줄었나 → 덜 내는 방법.'),
    'c_checkout': dict(name='체크아웃 · 결제 전 확인 목록', needs=('naver',), category='생활', emoji='✅', tone='t5', topics=True, cutkind=True,
                       about='[주제]를 결제하기 전에 소비자가 확인할 권리와 조건(청약철회·환불·위약금·자동결제·보증)을 법 조문 근거로 짚는다. 결제 전 → 결제 직후 → 문제가 생겼을 때 순서로, 확인할 곳과 물어볼 말을 구체적으로 쓴다. 조문에 없는 기간·금액은 쓰지 않는다.'),
    'c_label': dict(name='더 라벨 · 인터뷰 준비 노트', needs=('naver',), category='생활', emoji='🎙️', tone='t2', topics=True, cutkind=True, memo=True,
                    about='[주제]와 관련해 기자가 직접 만나 이야기를 들을 브랜드·사람 인터뷰를 준비하는 노트다. 기사가 아니다. 왜 지금 이 사람(브랜드)인지, 만날 후보(실명은 자료에 나온 기업·기관만, 개인은 "○○ 대표" 같은 역할로), 미리 확인할 사실, 물을 질문, 사진 찍을 장면을 정리한다. 답변은 지어내지 않는다.'),
    # 취향수집은 넥스트 카트에 합침 (운영자 2027-01-01). 예전 글이 이 종류를 가리킬 수 있어 틀만 남겨 둠(컷 목록에는 안 보임)
    'c_taste': dict(name='취향수집 · 요즘 돈 쓰는 곳', needs=('naver',), category='생활', emoji='🧺', tone='t2', topics=True, cutkind=True,
                    about='[주제]에 요즘 소비자가 어디에 마음과 돈을 쓰는지 검색 추이·뉴스로 보여 준다. 얼마나 관심이 몰렸나 → 누가 왜 사나(자료 안에서) → 이 취향의 비용과 함정 → 똑똑하게 즐기는 법.'),
    'c_cart': dict(name='넥스트 카트 · 요즘 소비가 어디로 가나', needs=('naver',), category='쇼핑', emoji='🛒', tone='t4', topics=True, cutkind=True,
                   about='[주제]에서 요즘 소비가 어디로 가는지 쓴다. 새로 생긴 쇼핑 방식(라이브커머스·구독·해외직구·AI 추천·간편결제 등)이 어떻게 돌아가는지, 소비자의 돈과 관심이 어디로 몰리는지 검색 추이·통계로 보여 주고, 그 변화가 소비자에게 무엇을 바꾸는지 짚는다. 특정 가게·상품을 소개하거나 구매를 권하지 않는다. 피해·책임 문제는 짧게만 짚는다(깊게는 소비의 뒷면에서).'),
    # 새 컷 (운영자 2027-01-01): 소보루만의 자료(제보)에서 출발하는 탐사, 제도가 실제로 작동하는지 점검하는 심층
    'c_after': dict(name='제보 그 후 · 제보 하나 끝까지', needs=('site',), category='생활', emoji='📮', tone='t3', topics=True, cutkind=True,
                    about='소비자고발제보센터에 들어온 [주제] 제보 하나를 끝까지 따라간다. 무슨 일이 있었나(제보 내용, 개인정보 없이) → 같은 피해가 얼마나 되나(소보루 제보 집계, 1372 상담 통계 자리) → 기업은 뭐라고 답했나(답변이 없으면 없다고, 반론 자리 필수) → 해결됐나 → 같은 일을 겪으면 무엇을 하나 순서. 제보자 이름·연락처는 쓰지 않는다.'),
    'c_gap': dict(name='제도의 빈틈 · 제도가 실제로 작동하나', needs=('naver',), category='생활', emoji='🧩', tone='t5', topics=True, cutkind=True,
                  about='[주제]와 관련된 소비자 제도(한국소비자원 피해구제·분쟁조정, 공정위 과징금·약관 시정, 지자체 단속 등)가 실제로 작동하는지 점검한다. 제도가 약속한 것 → 실제 숫자(처리 기간·건수·금액, 자료에 있는 것만) → 어디서 막히나 → 책임 기관의 설명 자리 → 무엇이 바뀌어야 하나 순서. 권고 기준과 법적 강제력이 있는 규정을 구분한다.'),
    'yama': dict(name='발제 도구 · 뉴스로 취재 야마 잡기', needs=('naver',), category='생활', emoji='🧭', tone='t1', topics=True, cutkind=True, memo=True,
                 about='[주제]의 일반 뉴스를 보고 소보루가 소비자 편에서 새로 취재할 야마(각도)를 잡는 취재 메모다. 기사가 아니다. 뉴스가 놓친 소비자 쪽 질문, 이 야마가 맞는 소보루 컷과 이유, 만날 소비자·기업·전문가, 기업에 보낼 질문, 확인할 자료·숫자, 찍을 사진, 예상 제목을 정리한다.'),
}
ORDER = ['trend', 'reports', 'news', 'shopping', 'law']  # 하루 한 번씩 쓰는 종류 (돌아가며 시작하는 순서)
PAUSED = {'reports'}  # 운영자 요청 2026-10-18: 제보로 쓰는 글은 아직 쓰지 않음 (매일·관리자 버튼 모두). 다시 쓰려면 여기서 뺌
EXTRA = ['feature', 'fix', 'stat', 'rights', 'word', 'feature', 'fix', 'stat', 'shopcat']  # ORDER를 한 바퀴 돈 뒤 몫이 남으면 돌아가며 채우는 주제별 글 (기획 기사·피해 해결 글을 더 자주)
# 연재(운영자 요청 2026-11-05): 글 종류마다 하루 한 편. 기획 기사는 분야(CATS)마다 한 편이라 따로
SERIES = [k for k in dict.fromkeys(ORDER + EXTRA) if k not in PAUSED and k != 'feature']

# 운영자 2026-11-05: 매거진 문체 = 라이프스타일 매거진 피처 기사(운영자가 보낸 '치킨 값' 기사 견본). 견본 문장을 베끼지 말고 결만 따른다
# 운영자 2026-11-05 (2차): 뉴스 기사·통계를 '아이즈 매거진' 결로 재구성 (운영자가 고른 견본: 콘택트렌즈 해외 직구 기사, docs/magazine-style-sample.md)
STYLE = ('[문체] 뉴스 기사와 통계를 재구성해 쓰는 컬처·라이프 매거진(아이즈 매거진 결)의 피처 기사다. 사실과 숫자는 뉴스처럼 정확하게, 글맛은 매거진처럼 쓴다.\n'
         '- 도입은 독자가 겪을 법한 한 장면으로 연다(예: "새벽 한 시, 장바구니에 담긴 컬러렌즈 한 통."). 장면 뒤에 이 이야기의 핵심 긴장을 한 문장으로 던진다.\n'
         '- 제목은 짧고 말을 거는 한 줄(예: "싸다고 눈에 넣어도 되나요"), summary 첫 줄은 무엇에 대한 글인지 담은 부제처럼 쓴다.\n'
         '- 소제목은 숫자나 대비로 만든 짧은 표제다(예: "108개의 장바구니", "콘택트렌즈는 립스틱이 아니다", "가장 어린 눈이 먼저 아프다", "결제 전, 단 하나의 확인").\n'
         '- 숫자는 기관 이름과 함께 정확히 쓰되 문장 리듬 속에 녹인다("걸러낸 게시물은 108건.", "그중 333건, 29.2%가 10대 이하였다."). 숫자 뒤엔 그것이 무엇을 뜻하는지 기자의 해석을 붙인다.\n'
         '- 흐름: 장면 → 무슨 일이 있었나(기관 발표·통계) → 왜 문제인가(법·제도) → 누가 가장 먼저 다치나(통계) → 결제·선택 전 할 일 하나 → 여운 있는 마지막 문장.\n'
         '- 분량은 길어도 된다. 자료가 허락하는 만큼 맥락과 해석을 충분히 쓴다.\n'
         '- 기본은 평서문 ~다. 다만 ~다만 되풀이하지 않고 끝맺음을 섞는다: "~인 셈이다", "~한 격이다", "~할 터", "~할 차례다", "~이 아닐까", 짧게 끊는 명사형 마무리("1인당 한 해 26마리를 먹는 셈.")도 가끔 쓴다.\n'
         '- 큰 숫자는 독자가 감을 잡게 자료 안의 다른 숫자와 나란히 놓아 비교한다(예: 국내 매장 수를 자료에 있는 다른 나라·다른 업종 숫자와 견주기). 비교할 숫자도 자료에 있어야 한다.\n'
         '- 숫자를 늘어놓고 끝내지 않고, 바로 이어 기자의 해석을 한두 문장 붙인다("단순 환산해 보자면", "불과 몇 년 사이", "이제 본론인 ~를 살펴볼 차례다").\n'
         '- 반대편 사정도 짚는다("물론 ~의 사정을 모르는 것은 아니다"). 과거의 비슷한 사례가 자료에 있으면 끌어와 지금과 견준다.\n'
         '- 소비자 편에서 묻고 생각하게 하는 질문을 한 소제목에 한 번쯤 던진다("하지만 소비자가 원하는 가격 인하가 이런 모습일까"). 말 거는 질문을 남발하지 않는다.\n'
         '- 소제목은 짧고 맛이 있는 표제다(예: "치킨에 진심인 나라", "5년 전보다 저렴해진 닭", "좋아하니까 생기는 욕심"). 안내문 꼴("~하는 법")이나 번호를 붙이지 않는다.\n'
         '- 문단은 4~6문장으로 길게 이어 쓰고, 목록은 거의 쓰지 않는다. 마무리는 교훈·안내가 아니라 여운이 남는 한두 문장으로 맺는다.\n')
# 운영자 2026-11-05: '이것도 기사야' — 소보루 매거진도 언론이라 다른 언론을 출처로 들지 않음("최근 보도에 따르면" X).
# 말한 주체(회사·기관·업계)를 출처로. 그리고 독자는 자료를 모르니 '자료에 ~가 없어 알 수 없다' 같은 문장도 쓰지 않음
SOURCE = ('[출처 쓰는 법] 소보루 매거진도 언론이다. 다른 언론을 출처로 들지 않는다. "보도에 따르면", "최근 보도에 따르면", "언론 보도에 따르면", "외신에 따르면", "○○일보·○○뉴스에 따르면", "~라고 보도했다"는 쓰지 않는다.\n'
          '- 뉴스에 나온 사실은 그 말을 한 주체를 출처로 쓴다: 회사가 밝힌 것이면 "여기어때에 따르면", 기관·통계면 "한국소비자원에 따르면"·"통계청 가계동향조사에 따르면", 업계 전반의 이야기면 "여행업계에 따르면". 주체를 알 수 없으면 출처 말 없이 사실만 쓰거나 그 내용을 뺀다.\n'
          '[자료 이야기 금지] 독자는 기자가 받은 자료를 모른다. "자료에는", "자료만으로는", "~의 실제 수치가 없어", "~는 알 수 없다", "확인되지 않는다", "정확한 수치는 나와 있지 않다"처럼 무엇이 없는지·모르는지를 쓰지 않는다. 없는 내용은 말없이 빼고, 있는 사실로만 쓴다.\n'
          '[우리 기사로 다시 쓰기] 받은 뉴스 여러 건의 사실을 짜 맞춰 소보루 기자가 직접 취재해 쓴 매거진 기사처럼 하나의 이야기로 새로 쓴다. '
          '뉴스 문장을 그대로 옮기지 않고 우리 문장·우리 구성으로 다시 쓴다. "보도", "뉴스", "기사", "자료", "제공된"이라는 말로 우리가 무엇을 받아 썼는지 드러내지 않는다.\n'
          '[출처·숫자는 구체적으로] 매거진 기사도 기사다. 숫자를 쓰는 문장에는 그 숫자를 낸 기관·회사·조사 이름(예: "한국교통안전공단 분석에 따르면", "한국소비자원이 접수한 피해구제 신청은")과 정확한 숫자·단위를 함께 쓴다. '
          '"자료가 ~라고 전했다", "관련 자료는", "한 조사에서는"처럼 누가 낸 숫자인지 흐리게 쓰지 않는다. 출처 이름을 [자료]에서 찾을 수 없는 숫자는 쓰지 않는다.\n'
          '[되풀이 금지] "~에 따르면"은 글 전체에서 한 번만 쓴다. 다음부터는 "~가 밝혔다", "~가 집계한 결과", "~의 분석으로는", "~가 내놓은 자료를 보면"처럼 바꿔 쓰거나 주어로 바로 시작한다. '
          '같은 낱말·같은 문장 끝·같은 표현을 가까이에서 되풀이하지 않는다(동어반복 금지). "보도에 따르면", "○○일보에 따르면", "언론에 따르면"은 어떤 경우에도 쓰지 않는다.\n'
          '[실명으로] 뉴스를 재구성한 우리 기사다. [자료]에 나온 기업·브랜드·플랫폼·기관 이름은 그대로 쓴다. "A사", "모 업체", "한 대형 플랫폼", "○○" 처럼 가리거나 감추지 않는다.\n'
          '[사례는 구체적으로] 사례를 들 때는 [자료]에 있는 만큼 누가(기관·법원·회사·지역), 언제, 무엇을, 어떤 결과(처분·판결·금액)였는지 밝힌다. 예: "서울중앙지법은 콘택트렌즈를 온라인으로 판 업자에게 의료기사법 위반으로 벌금형을 선고했다". '
          '"알려진 한 사례", "한 업체", "일각에서는", "한 관계자는", "업계 일부" 같은 흐린 말로 쓰지 않는다. 구체적으로 밝힐 내용이 [자료]에 없으면 그 사례는 쓰지 않는다.\n')
VAGUE = re.compile(r'알려진 (?:한 )?사례|(?<![A-Za-z가-힣])[A-Z]사(?=[는가의를에와도로\s,.]|$)|모 (?:업체|기업|회사|업자)|한 사례에서는|일각에서는|한 관계자는|(?:최근|언론|관련|일부|각종) 보도에 따르면|(?<![가-힣] )(?<![가-힣])보도에 따르면|외신에 따르면|언론에 따르면|매체에 따르면|(?<![가-힣] )(?<![가-힣])자료(?:에는|만으로는)|수치가 없어|알 수 없다|나와 있지 않')
SYSTEM = ('너는 소보루 매거진(소비자 라이프스타일 매거진)의 기자다. 잡지 기사체(평서문 ~다)로, 해요체·친구 말투·앱 안내문 말투(토스식) 없이 쓴다. 어려운 말은 문장 안에서 풀고, 소비자에게 쓸모 있는 분석 기사를 쓴다.\n'
          + STYLE + SOURCE +
          '지켜야 할 것:\n'
          '- [자료]에 있는 사실과 숫자만 쓴다. 자료에 없는 숫자(날짜·금액·비율·건수·순위·기간 모두)는 절대 쓰지 않는다.\n'
          '- 숫자를 새로 계산하지 않는다(더하기·빼기·몇 배·평균 금지). 자료에 계산돼 있는 값을 그대로 옮긴다.\n'
          '- 숫자는 자료에서 그 숫자가 붙어 있는 대상(회사·기관·지역·상품)·기간·단위와 함께 그대로 옮긴다. 여러 대상을 "각각"으로 묶을 때는 대상마다 자료의 숫자를 다시 확인한다.\n'
          '- 뉴스끼리 숫자가 다르면 한쪽을 고르지 말고 "보도마다 다르다"라고 쓰거나 그 숫자를 뺀다.\n'
          '- 뉴스에 "원문 속 숫자 문장(원문 확인)"이 있으면 요약보다 그 원문 문장을 믿고, 숫자는 원문 문장에서 대상과 함께 옮긴다.\n'
          '- 뉴스 요약은 중간에 잘려 "..."로 끝날 수 있다. 잘린 문장의 숫자는 누구의 숫자인지 끝까지 보이지 않으면 쓰지 않는다(예: "국민은행과 하나은행은 각각 119명..."은 하나은행 숫자가 잘린 것이니 각각의 숫자를 쓰지 않는다).\n'
          "- 날짜는 '10월 17일'처럼 풀어 쓴다.\n"
          "- 검색 추이 같은 통계는 '최근 달'·'최근 3달' 흐름을 중심으로 쓰고 기간을 함께 밝힌다. 몇 달 전 숫자를 요즘 일처럼 쓰지 않는다.\n"
          "- 목록이나 팁 개수를 숫자로 세지 않는다('3가지' 대신 '이렇게').\n"
          '- 인터넷 검색이나 네가 알고 있는 지식으로 사실을 보태지 않는다. 자료가 말하지 않는 원인·전망은 짐작하지 않고 쓰지 않는다(모른다고 쓰지도 않는다).\n'
          '- 기업은 자료의 숫자만 전하고 좋다·나쁘다·악덕·갑질 같은 평가나 비난을 하지 않는다. 사람 이름·연락처 같은 개인정보는 쓰지 않는다.\n'
          '- 법 이야기는 자료의 조문·법령 정보만 근거로, "~할 수 있다"처럼 단정하지 않게 쓴다. 법률 자문이 아니다.\n'
          '- [출처와 수치] 통계·조사의 숫자는 자료에 적힌 기관·통계 이름(뉴스의 숫자는 그 숫자를 밝힌 회사·기관, 언론사 이름은 쓰지 않음)과 기준 연도를 문장 안에 함께 밝힌다(예: "한국농촌경제연구원 농업전망 통계에 따르면 2023년 1인당 닭고기 소비량은 15.7kg"). 기관·통계 이름은 자료에 적힌 그대로 쓰고, 자료에 이름이 없으면 지어내지 않는다. 숫자·단위·연도는 자료와 한 글자도 다르지 않게 옮긴다.\n'
          '- 링크·주소는 본문에 쓰지 않는다(화면에서 따로 붙인다). HTML·마크다운 기호, 별표 강조(형광펜)는 쓰지 않는다.\n'
          'JSON 객체 하나로만 답한다: {"title": 40자 안팎 제목, "summary": [세 줄 요약, 문자열 3개], '
          '"highlight": 글 전체에서 가장 중요한 한 문장(자료의 사실·숫자로만), '
          '"intro": [소제목 앞 도입 문단 2~3개], '
          '"sections": [{"heading": 소제목, "paragraphs": [문단 3~5개], '
          '"points": [{"title": 짧은 요점 제목, "text": 그 요점을 2~4문장으로 푼 설명}] (요점을 하나씩 짚어 줄 소제목에만, 없으면 빈 목록), '
          '"terms": [{"word": 이 소제목에 나온 어려운 말, "meaning": 쉬운 풀이 한두 문장}] (없으면 빈 목록)}] 3~5개, '
          '"tips": ["이렇게 하세요"에 넣을 행동 요령 2~4개], "closing": {"heading": 마무리 소제목, "paragraphs": [마무리 문단 1~2개]}, "category": 분야 목록 중 하나}\n'
          '심층 분석 기사다: 숫자를 나열만 하지 말고 무엇이 눈에 띄는지, 소비자에게 어떤 뜻인지를 문단마다 풀어 쓴다(자료 안에서만).\n'
          '이모지·느낌표·말 거는 질문 남발은 쓰지 않는다. 제목·소제목 끝에 마침표를 찍지 않는다.')


# 운영자 2026-11-15: '전부다' — AI 기사 틀은 모두 매거진이 아니라 신문 기사체(경기일보 오민주 기자 문체), 1200~1300자. 소제목 없이 짧은 문단
NEWS_STYLE = True
NEWS_LEN = '1200~1300'
NEWS = ('너는 「소비자를위한신문」 기자다. 신문 스트레이트·기획 기사체(경기일보 오민주 기자 문체)로 쓴다. 매거진·칼럼체가 아니다. 해요체·말 거는 질문·장면 묘사 도입·여운 있는 맺음은 쓰지 않는다.\n'
        '[신문 기사체]\n'
        "- title: 주체+사안 '핵심어'…\"인용 또는 수치\" 꼴(예: 경기도 '똑버스'의 배신…\"예산 수백억 쓰는데 30분 대기\"). 35자 이내. 수치·인용은 자료에 있는 것만.\n"
        '- summary: 부제 두 줄 + 한 줄 요약. 부제는 숫자 대비 / 문제…대안 필요 식으로 명사형으로 끝낸다.\n'
        '- 리드(intro 첫 문단) 한 문장: "~하고 있지만 정작 ~하지 못하고 있는 것으로 나타났다." 또는 "~하면서 ~에 나섰다." 꼴.\n'
        '- 둘째 문단은 숫자를 낸 기관·기업을 주어로 시작해 자료의 숫자를 제시한다(예: "한국소비자원에 따르면"). 출처가 흐린 "취재를 종합하면"은 쓰지 않는다.\n'
        '- 문단은 모두 8~11개, 문단마다 1~3문장. 소제목은 쓰지 않는다(sections의 heading은 빈 문자열). 중간에 한 문장 전환 문단 "문제는 ~다."를 하나 넣는다.\n'
        '- 끝맺음은 ~했다·~것으로 나타났다·~그쳤다·~셈이다·~지적이다·~전망이다·~방침이다.\n'
        '- 숫자는 1만8천104건, 1억1천100만원, 439억원처럼 쓰고 자료 안의 숫자끼리 비율·배수로 견준다(새 계산은 하지 않는다). 연도는 첫 언급에 "지난해(2025년)"처럼 밝힌다.\n'
        '- 마지막 문단은 해당 기업·기관의 해명이나 대책이 들어갈 자리다(reporting.answer).\n')
# 운영자 2027-01-01: 네이버 규정 O(출처 없는 타 기사 발췌 감점)·A(출처 투명) — 신문 기사는 다른 언론의 단독 취재를 쓸 때 매체 이름을 밝힘 (매거진 SOURCE의 '다른 언론 출처 금지'를 바꿈)
NEWS_SOURCE = (SOURCE.replace('소보루 매거진도 언론이다', '소비자를위한신문은 언론이다').replace('매거진 기사처럼', '신문 기사로').replace('매거진 기사도 기사다', '신문 기사다')
               .replace(SOURCE[SOURCE.index('다른 언론을 출처로 들지 않는다.'):SOURCE.index('\n')],
                        '사실은 그것을 처음 밝힌 주체(기관·기업)를 출처로 쓴다. 다른 언론이 단독으로 취재한 내용을 쓸 때만 "○○일보 보도에 따르면"처럼 매체 이름을 밝힌다. 매체 이름 없는 "최근 보도에 따르면", "언론 보도에 따르면"은 쓰지 않는다.')
               .replace('"보도에 따르면", "○○일보에 따르면", "언론에 따르면"은 어떤 경우에도 쓰지 않는다.', '매체 이름 없는 "보도에 따르면", "언론에 따르면"은 쓰지 않는다.')
               .replace('"보도", "뉴스", "기사", "자료", "제공된"이라는 말로 우리가 무엇을 받아 썼는지 드러내지 않는다.', '"자료", "제공된"이라는 말로 우리가 무엇을 받았는지 드러내지 않는다. 다른 기사의 문장을 옮기지 않는다.'))
SYSTEM_NEWS = (NEWS + NEWS_SOURCE + naver_rules.RULES.replace('[ ]로 비워 둔다', 'reporting에 적고 본문에는 [취재 필요: …]로 비워 둔다')
               + SYSTEM[SYSTEM.index('지켜야 할 것:'):SYSTEM.index('JSON 객체 하나로만')]
               + 'JSON 객체 하나로만 답한다: {"title": 제목, "summary": [부제 두 줄과 한 줄 요약, 문자열 3개], "highlight": 가장 중요한 한 문장, '
               '"intro": [리드 문단과 기관·기업이 밝힌 숫자 문단], "sections": [{"heading": "", "paragraphs": [문단 2~3개], "points": [], "terms": []}] 2~3개, '
               '"tips": [], "closing": {"heading": "", "paragraphs": [마지막 문단 1개]}, "category": 분야 목록 중 하나}\n'
               '이모지·느낌표·강조 기호는 쓰지 않는다.')
AI_NOTE = naver_rules.AI_LINE


class Skip(Exception):
    """이 종류는 지금 만들 수 없음 (자료 없음·키 없음). 운영자에게 보여 줄 쉬운 말."""


# ---- 숫자 검사 ---------------------------------------------------------------
NUM = re.compile(r'\d+(?:,\d{3})*(?:\.\d+)?')


def norm(s):
    """'1,234' '01' '12.50' → '1234' '1' '12.5'"""
    s = str(s).replace(',', '')
    if '.' in s:
        ip, fp = s.split('.', 1); fp = fp.rstrip('0')
        return (ip.lstrip('0') or '0') + ('.' + fp if fp else '')
    return s.lstrip('0') or '0'


def _variants(x):
    # 반올림·버림·소수 한 자리까지는 같은 숫자로 봄
    out = {norm(repr(x) if isinstance(x, float) else str(x))}
    out |= {norm(str(int(round(x)))), norm(str(int(x))), norm('%.1f' % x)}
    return out


def fact_numbers(facts):
    """자료 속 숫자 모음 {(숫자, 단위)}. 단위 없는 숫자는 단위 ''. 20261017 같은 날짜는 2026·10·17로도.
    단위: 글자 속 숫자는 바로 뒤 글자(30% → %, 3만 원 → 30000 원), 값은 키 이름(증감률(%) → %, 공개 제보(건) → 건, 위 단계 키까지)."""
    out = set()
    def add(x, unit):
        for n in _variants(x): out.add((n, '')); out.add((n, unit)) if unit else None
    def text(s):
        for m in NUM.finditer(s):
            raw = m.group(); v = float(raw.replace(',', ''))
            out.add((norm(raw), '')); add(v, '')
            u = unit_after(s, m.end())
            if u: out.add((norm(raw), u[0])); add(v * u[1], u[0])
            if re.fullmatch(r'(19|20)\d{6}', raw): out.update({(norm(raw[:4]), ''), (norm(raw[4:6]), ''), (norm(raw[6:]), '')})
    def walk(v, unit):
        if isinstance(v, bool) or v is None: return
        if isinstance(v, (int, float)): add(abs(v), unit); return
        if isinstance(v, str): text(v); return
        if isinstance(v, dict):
            for k, x in v.items(): text(str(k)); walk(x, key_unit(str(k)) or unit)
            return
        if isinstance(v, (list, tuple)):
            for x in v: walk(x, unit)
    walk(facts, '')
    return out


# 이런 단위가 붙은 숫자는 자료에서도 같은 단위로 나와야 함 ('2배'는 자료 어딘가에 2가 있어도 안 됨)
UNITS = ('%', '배', '건', '명', '원', '위')
MULT = {'만': 10000, '억': 100000000, '천': 1000}


def unit_after(s, i):
    """숫자 뒤 단위 → (단위, 곱할 수) 또는 None. '3만 원' → ('원', 10000), '30 %' → ('%', 1)"""
    rest = s[i:i + 6]
    m = re.match(r'\s?([만억천])?\s?(%|배|건|명|원|위)', rest)
    if not m: return None
    return m.group(2), MULT.get(m.group(1), 1)


def key_unit(k):
    if '%' in k or '률' in k or '비중' in k: return '%'
    for u, words in (('건', ('건',)), ('명', ('명',)), ('원', ('원', '금액', '가격'))):
        if any(w in k for w in words): return u
    return ''


def check_text(text, facts):
    """[{line, numbers|words}] — 자료에 없는 숫자, 기업 평가로 읽힐 말."""
    allowed = fact_numbers(facts); problems = []
    for line in (text or '').splitlines():
        if not line.strip(): continue
        bad = []
        for m in NUM.finditer(line):
            v = float(m.group().replace(',', ''))
            u = unit_after(line, m.end())
            if u:
                if any((n, u[0]) in allowed for n in _variants(v * u[1])): continue
            elif (norm(m.group()), '') in allowed or (line[m.end():m.end() + 1] in MULT and any((n, '') in allowed for n in _variants(v * MULT[line[m.end()]]))):
                continue
            bad.append(m.group() + (line[m.end():m.end() + 1] if u and u[1] == 1 and line[m.end():m.end() + 1] in UNITS else ''))
        words = [w for w in BANNED if w in line and not (w == '최악' and re.search(r'(만의|역대|사상)\s*최악|최악의?\s*(폭락|하락|실적|성적|수준|기록|적자|가뭄|폭염|한파)', line))]  # '52년 만의 최악 폭락' 같은 사실 묘사는 평가가 아님
        if bad: problems.append({'line': line.strip()[:300], 'numbers': bad})
        words += VAGUE.findall(line)  # 다른 언론을 출처로·'자료에 없어 모른다' 문장 (운영자 2026-11-05)
        if words: problems.append({'line': line.strip()[:300], 'words': words})
    # 운영자 2026-11-05: '~에 따르면'은 글 전체에서 한 번만 (두 번째부터 걸림 → 재교열이 '밝혔다'·'집계했다' 등으로 바꿈)
    seen = 0
    for line in (text or '').splitlines():
        if '따르면' in line:
            seen += line.count('따르면')
            if seen > 1: problems.append({'line': line.strip()[:300], 'words': ['따르면 중복']})
    return problems


# ---- AI 글 → 화면 글 -----------------------------------------------------------
# 기자가 받은 자료를 독자에게 말하는 문장 (운영자 2026-11-05: '제공된 뉴스 요약만으로 ~는 확인할 수 없다'는 매거진 기사에 있으면 안 됨)
META_STRONG = re.compile(r'제공된|뉴스 요약|요약만으로|기사만으로|자료(?:에는|에서는|만으로|에 따르면|상으로|에 없|에도 없|가 없)|주어진 (?:자료|정보|뉴스)')
META_WEAK = re.compile(r'확인할 수 없|확인되지 않|알 수 없|나와 있지 않|밝혀지지 않|드러나지 않|언급되지 않|구체적인 (?:수치|내용)은')
META_CTX = re.compile(r'자료|요약|뉴스|기사|보도|정보|수치|통계|내용')


def drop_meta(text):
    """자료 이야기 문장을 통째로 지움 (소제목 줄은 그대로, 문장이 다 빠진 줄은 지움)"""
    out = []
    for line in (text or '').split('\n'):
        st = line.strip()
        if not st or st.startswith('#') or st.startswith('['): out.append(line); continue
        lead = re.match(r'^(\s*(?:[-*•※>]|\d+[.)])\s*)', line); head = lead.group(1) if lead else ''
        parts = re.split(r'(?<=[.!?])\s+', line[len(head):].strip())
        keep = [x for x in parts if not (META_STRONG.search(x) or (META_WEAK.search(x) and META_CTX.search(x)))]
        if len(keep) == len(parts): out.append(line)
        elif keep: out.append(head + ' '.join(keep))
    return re.sub(r'\n{3,}', '\n\n', '\n'.join(out)).strip()


ANALYSIS_KEY = '자료 분석(본지 계산)'
ANALYZE = ('[자료 분석] 이 기사는 받아쓰기가 아니라 자체기사다. [자료]의 "자료 분석(본지 계산)"은 본지가 기존 통계를 다시 계산한 것이다(변화율·비중·순위·최근과 이전 견주기·최고와 최저). '
           '이 가운데 다른 기사가 짚지 않은 새로운 점(예: 전체는 줄었는데 특정 유형만 늘었다, 비중이 몇 년 새 뒤집혔다) 하나를 골라 기사의 야마로 삼고 리드와 제목에 쓴다. '
           '그 숫자는 "소비자를위한신문이 ○○ 자료를 분석한 결과"처럼 본지 분석으로 밝히고, 분석에 쓴 원자료 기관 이름을 함께 쓴다. 분석에 없는 계산은 새로 하지 않는다.\n')


def _num(v):
    if isinstance(v, bool): return None
    if isinstance(v, (int, float)): return float(v)
    if isinstance(v, str) and re.fullmatch(r'-?[\d,]+(\.\d+)?', v.strip()): return float(v.replace(',', ''))
    return None


def _fmt(x): return f'{x:,.1f}'.rstrip('0').rstrip('.') if abs(x - round(x)) > 1e-9 else f'{int(round(x)):,}'


def _pct(a, b): return None if not b else round((a - b) / abs(b) * 100, 1)


def analyze(facts, limit=10):
    """운영자 2026-11-15: '기존 데이터들을 분석해서 새로운 인식을 도출' — 자료 속 숫자 묶음을 다시 계산해 문장으로.
    (이름, 숫자) 줄(시계열·항목별)을 찾아: 처음→끝 변화율, 최고·최저, 최근 3개와 그 전 3개 평균 견주기, 항목별 비중·순위. 계산 결과는 자료에 넣어 숫자 검사도 통과."""
    out = []
    def pairs_of(v):
        if isinstance(v, dict):
            ps = [(str(k), _num(x)) for k, x in v.items()]
            return ps if len(ps) >= 3 and all(n is not None for _, n in ps) else None
        if isinstance(v, list) and len(v) >= 3:
            if all(isinstance(r, (list, tuple)) and len(r) == 2 and _num(r[1]) is not None for r in v):
                return [(str(r[0]), _num(r[1])) for r in v]
            if all(isinstance(r, dict) for r in v):
                keys = [k for k in v[0] if all(isinstance(r.get(k), str) for r in v)]
                nums = [k for k in v[0] if all(_num(r.get(k)) is not None for r in v)]
                if keys and nums: return [(r[keys[0]], _num(r[nums[0]])) for r in v], nums[0]
        return None
    def walk(name, v, depth=0):
        if depth > 3 or len(out) >= limit: return
        got = pairs_of(v)
        if got:
            ps, col = got if isinstance(got, tuple) else (got, '')
            label = name + (f' · {col}' if col else '')
            vals = [n for _, n in ps]
            timeish = all(re.search(r'\d{4}|\d+월|\d+분기', k) for k, _ in ps)
            if timeish:
                ch = _pct(vals[-1], vals[0])
                if ch is not None: out.append(f'{label}: {ps[0][0]} {_fmt(vals[0])} → {ps[-1][0]} {_fmt(vals[-1])}, 변화율 {_fmt(ch)}%')
                hi, lo = max(ps, key=lambda p: p[1]), min(ps, key=lambda p: p[1])
                out.append(f'{label}: 가장 높은 때 {hi[0]}({_fmt(hi[1])}), 가장 낮은 때 {lo[0]}({_fmt(lo[1])})')
                if len(vals) >= 6:
                    a, b = sum(vals[-3:]) / 3, sum(vals[-6:-3]) / 3; ch = _pct(a, b)
                    if ch is not None: out.append(f'{label}: 최근 3개 평균 {_fmt(round(a, 1))}, 그 전 3개 평균 {_fmt(round(b, 1))}, 변화율 {_fmt(ch)}%')
            else:
                tot = sum(vals)
                if tot > 0 and all(x >= 0 for x in vals):
                    top = sorted(ps, key=lambda p: -p[1])[:3]
                    out.append(f'{label}: 합계 {_fmt(tot)} 가운데 ' + ', '.join(f'{k} {_fmt(round(x / tot * 100, 1))}%({i}위)' for i, (k, x) in enumerate(top, 1)))
                    if len(ps) >= 4: out.append(f'{label}: 상위 세 항목 비중 합 {_fmt(round(sum(x for _, x in top) / tot * 100, 1))}%')
            return
        if isinstance(v, dict):
            for k, x in v.items():
                if k != ANALYSIS_KEY: walk(f'{name} · {k}' if name else str(k), x, depth + 1)
        elif isinstance(v, list):
            for i, x in enumerate(v[:6]):
                walk(name, x, depth + 1)
    walk('', facts)
    return out[:limit]


def with_analysis(facts):
    lines = analyze(facts)
    return dict(facts, **{ANALYSIS_KEY: lines}) if lines else facts


def _plain(s, n=2000, hl=False):
    s = re.sub(r'https?://\S+', '', str(s or ''))           # 링크는 화면에서 따로
    if hl: s = re.sub(r'\*\*([^*\n]{1,60}?)\*\*', '\x00\\1\x01', s)   # 본문 문단은 **형광펜 강조**만 남김
    s = re.sub(r'[<>*#`]', '', s)
    return ' '.join(s.split())[:n].replace('\x00', '**').replace('\x01', '**')


REPORT_DEFAULT = {'case': '같은 일을 겪은 소비자(소보루 제보자) 한 명을 만나 어떤 일이 있었는지 직접 듣고 실명 또는 성·나이로 넣는다.',
                  'answer': '기사에 나온 기업·기관에 사실 확인과 입장을 묻고 답(답이 없으면 답하지 않았다는 사실)을 넣는다.',
                  'expert': '소비자학 교수나 변호사에게 이 문제를 어떻게 보는지 묻고 한두 문장을 넣는다.',
                  'data': '소보루에 들어온 같은 유형 제보 건수나 기자가 직접 조사한 숫자를 넣는다.',
                  'photo': '현장이나 화면을 기자가 직접 찍은 사진을 넣는다.'}


MEMO = ('[취재 메모] 이것은 독자에게 내보낼 기사가 아니라 기자가 볼 취재 계획이다. 짧고 분명한 메모체(~하기, ~확인)로 쓴다. 문체 규칙 중 도입 장면·여운 같은 기사 꾸밈은 따르지 않는다. '
        '사람의 말·답변·사례는 지어내지 않는다. 자료에 없는 숫자는 쓰지 않는다.\n'
        '같은 JSON 꼴로 답하되: title = 이 취재로 나갈 기사의 예상 제목, summary = 야마 세 줄, intro = 왜 지금 이 이야기인지(자료의 뉴스로) 1~2문단, '
        'sections = 소제목별 메모(예: "야마와 컷", "만날 사람", "물을 질문", "확인할 자료·숫자", "찍을 사진"). 질문·사람·자료는 points로 하나씩 (title 한 줄 + text 이유 한두 문장). '
        'tips = 바로 할 일, closing = 빈 문단이 아니면 기사에 쓸 첫 문장 후보.\n')


def assemble(out, kind, self_on=True):
    """AI JSON → (제목, 요약 세 줄, 본문, 분야). 형식이 틀리면 RuntimeError."""
    if not isinstance(out, dict): raise RuntimeError('AI 응답 형식이 달라요')
    title = _plain(out.get('title'), 120)
    summary = out.get('summary') or []
    if isinstance(summary, str): summary = [x for x in re.split(r'\n+', summary)]
    summary = [_plain(x, 130) for x in summary if _plain(x)][:3]
    parts = []
    for sec in (out.get('sections') or [])[:8]:
        if not isinstance(sec, dict): continue
        paras = sec.get('paragraphs') or []
        if isinstance(paras, str): paras = re.split(r'\n\s*\n|\n', paras)
        paras = [_plain(p, hl=True) for p in paras if _plain(p)][:6]
        if not paras: continue
        head = '' if NEWS_STYLE else _plain(sec.get('heading'), 60)
        emo = str(sec.get('emoji') or '').strip().replace('\ufe0f', '')
        # 운영자 2026-11-05: 매거진은 기사체 — 소제목에 이모지를 붙이지 않음
        block = ('## ' + head + '\n\n' if head else '') + '\n\n'.join(paras)
        for pt in ([] if NEWS_STYLE else (sec.get('points') or [])[:8]):  # '### 제목' + 설명. 번호는 화면에서 붙임 (본문에 숫자를 넣으면 숫자 검사에 걸림)
            if not isinstance(pt, dict): continue
            t, x = _plain(pt.get('title'), 80), _plain(pt.get('text'), 800, hl=True)
            if t and x: block += '\n\n### ' + re.sub(r'^\s*\d+[.)]\s*', '', t) + '\n\n' + x
        for tm in ([] if NEWS_STYLE else (sec.get('terms') or [])[:3]):  # '※ 낱말: 풀이' 용어 풀이
            if not isinstance(tm, dict): continue
            w, mean = _plain(tm.get('word'), 40), _plain(tm.get('meaning'), 300)
            if w and mean: block += '\n\n※ ' + w + ': ' + mean
        parts.append(block)
    intro = out.get('intro') or []
    if isinstance(intro, str): intro = re.split(r'\n\s*\n|\n', intro)
    intro = [_plain(p, hl=True) for p in intro if _plain(p)][:4]
    tips = out.get('tips') or []
    if isinstance(tips, str): tips = tips.split('\n')
    tips = [re.sub(r'^\s*(\d+[.)]|[-•·])\s*', '', _plain(t, 300)) for t in tips if _plain(t)][:5]
    if tips and not NEWS_STYLE: parts.append('## 이렇게 대비하자\n' + '\n'.join('- ' + t for t in tips))
    end = out.get('closing')
    if isinstance(end, dict):
        paras = end.get('paragraphs') or []
        if isinstance(paras, str): paras = [paras]
        paras = [_plain(p) for p in paras if _plain(p)][:3]
        if paras: parts.append(('' if NEWS_STYLE else '## ' + (_plain(end.get('heading'), 60) or '맺으며') + '\n\n') + '\n\n'.join(paras))
    hl = _plain(out.get('highlight'), 200)
    # 운영자 2026-11-05: '핵심만 쏙' 상자(토스식)는 매거진에서 뺌 — highlight는 받지만 본문에 넣지 않음
    rep = out.get('reporting') if isinstance(out.get('reporting'), dict) else {}
    def todo(key, label):
        t = re.sub(r'\d', '○', _plain(rep.get(key), 300))  # 숫자 검사에 걸리지 않게 (지시문에는 숫자가 필요 없음)
        return f'{TODO} · {label}] ' + (t or REPORT_DEFAULT[key])
    memo = KINDS.get(kind, {}).get('memo')
    if memo: self_on = False  # 취재 메모는 그 자체가 취재 계획 (맨 위 표시로 게시를 막음)
    if parts and self_on:  # 운영자 2026-11-15: 자체기사 — 기자가 채울 자리를 본문 흐름 안에 (사례는 도입 뒤, 반론은 첫 소제목 끝, 전문가는 둘째 소제목 끝, 자체 자료·사진은 맺음 앞)
        parts[0] += '\n\n' + todo('answer', '기업·기관 답변')
        parts[min(1, len(parts) - 1)] += '\n\n' + todo('expert', '전문가 멘트')
        parts.insert(max(len(parts) - 1, 0), todo('data', '자체 자료') + '\n\n' + todo('photo', '직접 찍은 사진'))
    intro = intro + [todo('case', '소비자 사례')] if intro and self_on else intro
    if intro and parts: parts.insert(0, '\n\n'.join(intro))  # 소제목 없는 도입 (뉴닉처럼 말 걸며 시작)
    if not title or not parts: raise RuntimeError('AI가 기사를 채우지 못했어요')
    cat = out.get('category') if out.get('category') in CATS else KINDS[kind]['category']
    if memo: parts.insert(0, f'{TODO} · 취재 메모] 기사가 아니라 취재 계획이에요. 취재한 뒤 기사로 다시 써 주세요.')
    elif NEWS_STYLE: parts.append(AI_NOTE)  # 신문 기사 끝 AI 활용 표시 (네이버 제휴 규정)
    return title, '\n'.join(summary), '\n\n'.join(parts), cat


def clean_personal(scrub, text):
    """연락처·이메일처럼 보이는 것은 지우되(companydesk.scrub), 2026-10-17 같은 날짜는 계좌번호로 잘못 지우지 않게 지켜 둠."""
    keep = []
    def hold(m): keep.append(m.group()); return '\ue010%d\ue011' % (len(keep) - 1)
    text = re.sub(r'(?<!\d)(19|20)\d\d[-.]\d{1,2}[-.]\d{1,2}(?!\d)', hold, text or '')
    return re.sub('\ue010(\\d+)\ue011', lambda m: keep[int(m.group(1))], scrub(text))


def http_get(url, timeout=15):
    """(상태 코드, 글). 테스트에서 바꿔 끼운다."""
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 soboru'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r: return r.status, r.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e: return e.code, ''


def _public_host(url):
    """뉴스 원문 주소가 http(s)이고 서버 안쪽(사설·루프백) 주소가 아닌지"""
    u = urllib.parse.urlparse(url or '')
    if u.scheme not in ('http', 'https') or not u.hostname: return False
    try: addrs = {a[4][0] for a in socket.getaddrinfo(u.hostname, u.port or (443 if u.scheme == 'https' else 80), proto=socket.IPPROTO_TCP)}
    except (socket.gaierror, UnicodeError, ValueError): return False
    return bool(addrs) and all(ipaddress.ip_address(a.split('%')[0]).is_global for a in addrs)


class _NoRedirectToPrivate(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _public_host(newurl): return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_page(url, timeout=6, limit=1_500_000):
    """뉴스 원문 HTML (확인용으로만 읽고 싣지 않음). 못 읽으면 ''. 테스트에서 바꿔 끼운다."""
    if not _public_host(url): return ''
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (compatible; soboru-factcheck)', 'Accept': 'text/html'})
    try:
        with urllib.request.build_opener(_NoRedirectToPrivate).open(req, timeout=timeout) as r:
            if 'html' not in (r.headers.get('Content-Type') or 'text/html'): return ''
            raw = r.read(limit); cs = r.headers.get_content_charset()
    except (urllib.error.URLError, OSError, ValueError): return ''
    if not cs:
        m = re.search(rb'charset=["\']?([\w-]+)', raw[:4000], re.I); cs = m.group(1).decode() if m else 'utf-8'
    try: return raw.decode(cs, 'replace')
    except LookupError: return raw.decode('utf-8', 'replace')


_real_fetch_page = fetch_page


def number_sentences(page, n=8):
    """원문 HTML → 숫자가 든 본문 문장 n개 (요약은 잘려서 누구의 숫자인지 빠질 수 있어, 원문 문장으로 대조)"""
    t = re.sub(r'(?is)<(script|style|noscript|header|footer|nav|aside|form)[^>]*>.*?</\1>', ' ', page or '')
    t = re.sub(r'(?i)<br\s*/?>|</p>|</div>|</li>', '\n', t)
    t = html.unescape(re.sub(r'<[^>]+>', ' ', t))
    out, seen = [], set()
    for line in t.split('\n'):
        line = ' '.join(line.split())
        for sent in re.split(r'(?<=[다요음함됨]\.)\s+|(?<=\.)\s+(?=[가-힣A-Z"“‘\'])', line):
            sent = sent.strip()
            if not (20 <= len(sent) <= 260) or not re.search(r'\d', sent) or not re.search(r'[가-힣]{2}', sent): continue
            if re.search(r'@|무단|전재|재배포|Copyright|저작권|구독|기자\s*=|ⓒ|©|입력\s*\d|수정\s*\d|\d{2,4}-\d{3,4}-\d{4}', sent, re.I): continue
            if sent in seen: continue
            seen.add(sent); out.append(sent)
            if len(out) >= n: return out
    return out


def law_oc(): return os.getenv('LAW_OC', '').strip()


# ---- 통계청 KOSIS (운영자 요청 2026-10-21: 물가만이 아니라 주제마다 맞는 통계표를 찾아 씀) --------------
KOSIS = 'https://kosis.kr/openapi/'
CPI_TABLE = ('101', 'DT_1J22003')  # 소비자물가지수(품목별)
CAT_CPI = {'음식': ['외식', '식료품', '커피', '라면', '쌀'], '통신': ['휴대전화료', '인터넷', '통신'], '여행': ['국제항공료', '숙박', '해외단체여행비', '국내단체여행비'],
           '자동차': ['휘발유', '경유', '자동차보험료', '자동차'], '쇼핑': ['의류', '신발', '가전', '생활용품'], '생활': ['전기료', '도시가스', '상수도', '관리비'],
           '금융': ['보험', '수수료'], '뷰티': ['화장품', '미용료'], '리콜': []}


def kosis_key(): return os.getenv('KOSIS_API_KEY', '').strip()


_KOSIS_MEMO = {}  # 한 번 도는 동안 같은 요청은 다시 안 보냄 (기사 여러 편이 같은 물가표를 씀)


def kosis_get(path, **params):
    """KOSIS 오픈API → 목록(dict들). 오류면 RuntimeError(키는 문구에 안 넣음)."""
    memo = (path, datetime.date.today().isoformat(), tuple(sorted(params.items())))
    if memo in _KOSIS_MEMO: return _KOSIS_MEMO[memo]
    out = _kosis_get(path, **params)
    if len(_KOSIS_MEMO) > 200: _KOSIS_MEMO.clear()
    _KOSIS_MEMO[memo] = out
    return out


def _kosis_get(path, **params):
    try: st, body = http_get(KOSIS + path + '?' + urllib.parse.urlencode(dict(method='getList', apiKey=kosis_key(), format='json', jsonVD='Y', **params)), 20)
    except (urllib.error.URLError, OSError, ValueError) as e: raise RuntimeError(f'KOSIS에 연결하지 못했어요 ({type(e).__name__})')
    if st != 200: raise RuntimeError(f'KOSIS 응답 오류 ({st})')
    try: data = json.loads(body)
    except ValueError: raise RuntimeError('KOSIS 응답을 읽지 못했어요')
    if isinstance(data, dict):
        if str(data.get('err')) == '30': return []  # 30: 결과 없음 (31·41은 한 번에 4만 칸 넘음, 10·11은 키 문제 → 오류로)
        raise RuntimeError('KOSIS: ' + str(data.get('errMsg') or data.get('err'))[:80])
    return [r for r in data if isinstance(r, dict)]


def kosis_table(org, tbl, recent=2):
    """통계표 최근 값. 표마다 항목·분류 칸 수와 주기(월·분기·연)가 달라, 차례로 시도해 처음 되는 것."""
    for prd in ('M', 'Q', 'Y'):
        for objs in ({'objL1': 'ALL'}, {'objL1': 'ALL', 'objL2': 'ALL'}, {'objL1': 'ALL', 'objL2': 'ALL', 'objL3': 'ALL'}):
            try: rows = kosis_get('Param/statisticsParameterData.do', orgId=org, tblId=tbl, itmId='ALL', prdSe=prd, newEstPrdCnt=str(recent), **objs)
            except RuntimeError: continue
            if rows: return rows
    return []


def kosis_rows(rows, words, n=24):
    """표의 줄을 글에 넣을 만큼만: 주제 낱말이 든 분류 먼저, 다음은 전체·계. 같은 줄의 앞 기간 값과 견준 증감률(%)도 붙임."""
    series = {}
    for r in rows:
        key = (r.get('C1_NM', ''), r.get('C2_NM', ''), r.get('C3_NM', ''), r.get('ITM_NM', ''))
        try: v = float(str(r.get('DT', '')).replace(',', ''))
        except ValueError: continue
        series.setdefault(key, []).append((str(r.get('PRD_DE', '')), v, r.get('UNIT_NM', '')))
    def score(k):
        name = ' '.join(k)
        return (-sum(1 for w in words if w and w in name), 0 if any(t in name for t in ('계', '전체', '전국', '총')) else 1, len(name))
    out = []
    for k in sorted(series, key=score)[:n]:
        pts = sorted(series[k]); prd, v, unit = pts[-1]
        row = {'분류': ' · '.join(x for x in k[:3] if x), '항목': k[3], '기간': prd, '값': v, '단위': unit}
        if len(pts) >= 2 and pts[-2][1]:
            row['앞 기간'] = pts[-2][0]; row['앞 기간 값'] = pts[-2][1]; row['앞 기간 대비 증감률(%)'] = round((v - pts[-2][1]) / pts[-2][1] * 100, 1)
        out.append(row)
    return out


def cpi_series():
    """품목별 소비자물가지수 최근 13달 {품목: [(YYYYMM, 지수)]} (전국, 지수 항목만, 같은 달 두 번이면 앞의 것).
    이 표는 첫 분류가 지역(전국·시도), 둘째가 품목이라: 전국 코드를 먼저 찾고 그 아래 품목 전부를 받음."""
    q = dict(orgId=CPI_TABLE[0], tblId=CPI_TABLE[1], itmId='ALL', prdSe='M')
    rows = kosis_get('Param/statisticsParameterData.do', objL1='ALL', newEstPrdCnt='13', **q)
    nat = next((r.get('C1') for r in rows if r.get('C1_NM') == '전국' and r.get('C1')), None)
    if nat:
        try: rows = kosis_get('Param/statisticsParameterData.do', objL1=nat, objL2='ALL', newEstPrdCnt='13', **q) or rows
        except RuntimeError: pass  # 둘째 분류가 없는 표면 처음 받은 것 그대로
    by = {}
    for r in rows:
        if r.get('ITM_NM') and '지수' not in str(r.get('ITM_NM')): continue  # 전년동월비 같은 다른 항목이 섞여 오면 지수만
        name = r.get('C2_NM') or r.get('C1_NM', '')
        try: by.setdefault(name, {}).setdefault(str(r.get('PRD_DE', '')), float(r.get('DT')))
        except (TypeError, ValueError): continue
    return {n: sorted(d.items()) for n, d in by.items() if n}


def yoy(pts):
    return round((pts[-1][1] - pts[-13][1]) / pts[-13][1] * 100, 1) if len(pts) >= 13 and pts[-13][1] else None


def cpi_movers(n=30):
    """1년 전보다 가장 많이 오르거나 내린 품목 [(품목, 상승률%)] (총지수·큰 묶음 빼고)"""
    out = []
    for name, pts in cpi_series().items():
        if not name or name == '총지수' or name.endswith(('부문', '지수')): continue
        y = yoy(pts)
        if y is not None: out.append((name, y))
    return sorted(out, key=lambda x: -abs(x[1]))[:n]


def kosis_cpi(words):
    """품목별 소비자물가지수: 낱말이 든 품목 + 총지수, 최근 달과 1년 전 같은 달 견준 상승률(%)"""
    by = cpi_series()
    pick = [n for n in by if n == '총지수'] + [n for n in by if n != '총지수' and any(w and (w in n or (len(n) >= 2 and n in w)) for w in words)][:6]
    out = []
    for n in pick:
        pts = by[n]; prd, v = pts[-1]
        row = {'품목': n, '기준 달': f'{prd[:4]}년 {int(prd[4:6])}월', '지수(2020=100)': v}
        if yoy(pts) is not None: row['1년 전 같은 달보다(%)'] = yoy(pts)
        if len(pts) >= 2 and pts[-2][1]: row['전달보다(%)'] = round((v - pts[-2][1]) / pts[-2][1] * 100, 1)
        out.append(row)
    return out if len(out) > 1 else []


def stamp(): return datetime.datetime.now().isoformat(timespec='seconds')


def install(S):
    app = S.app; conn = S.conn; desk = S.companydesk; jebo = S.jebo
    corpus = S.triage.corpus
    with conn() as db:
        # 더하기만 하는 변경: AI 기사의 자료·출처·검사 결과 (articles 표는 그대로)
        db.execute('''CREATE TABLE IF NOT EXISTS ai_articles(article_id INTEGER PRIMARY KEY,kind TEXT NOT NULL,facts TEXT NOT NULL,sources TEXT NOT NULL,
            check_ok INTEGER NOT NULL DEFAULT 0,problems TEXT NOT NULL DEFAULT '[]',trigger TEXT NOT NULL DEFAULT 'admin',created TEXT NOT NULL,checked TEXT NOT NULL)''')

    def naver(): return app.extensions.get('naverhub') or {}

    # 자료가 연결됐는지: (켜짐, 꺼졌을 때 이유). 공공데이터는 키가 생기면 여기에 'datago'를 더함
    SOURCES = {
        'naver': lambda: (bool(naver()) and naver()['ready'](), '네이버 API HUB 키가 없어요 (deploy/set-naver.sh)'),
        'law': lambda: (bool(law_oc()), '법제처 인증키(LAW_OC)가 없어요 (deploy/set-law.sh)'),
        'kosis': lambda: (bool(kosis_key()), '통계청 KOSIS 인증키(KOSIS_API_KEY)가 없어요 (deploy/set-kosis.sh)'),
        'site': lambda: (True, ''),
    }

    def kind_ready(kind):
        for need in KINDS[kind]['needs']:
            ok, why = SOURCES[need]()
            if not ok: return False, why
        return True, ''

    def src(name, url): return {'name': name, 'url': url if str(url).startswith(('https://', 'http://')) else '', 'fetched_at': stamp()}

    # ---- 자료 모으기 ----------------------------------------------------------
    def collect_trend():
        import naverhub
        series = naver()['trend'](TREND_WORDS, 3)
        start, end, unit = naverhub.periods(3)
        rows = []
        for name, s in series:
            vals = [v for _, v in s]
            if len(vals) < 8: continue
            last, prev = statistics.mean(vals[-4:]), statistics.mean(vals[-8:-4])
            peak = max(s, key=lambda p: p[1])
            rows.append({'검색어': name, '최근 4주 평균 지수': round(last, 1), '그 전 4주 평균 지수': round(prev, 1),
                         '증감률(%)': round((last - prev) / prev * 100) if prev else None, '가장 많이 찾은 주': peak[0], '그 주 지수': round(peak[1], 1),
                         '주별 지수': [[p, round(v, 1)] for p, v in s[-8:]]})
        if not rows: raise Skip('검색 추이 자료가 모자라요')
        rows.sort(key=lambda r: -(r['증감률(%)'] if r['증감률(%)'] is not None else -1e9))
        facts = {'자료': '네이버 데이터랩 검색어트렌드', '기간': f'{start} ~ {end}', '단위': '주',
                 '지수 설명': '검색량 그대로가 아니라 기간 안에서 가장 많이 찾은 때를 100으로 둔 상대 지수예요. 검색어끼리 같은 기준이라 견줄 수 있어요.',
                 '검색어별 추이(증감률 큰 순)': rows, '가장 많이 오른 검색어': rows[0]['검색어']}
        return {'facts': facts, 'sources': [src('네이버 데이터랩 검색어트렌드 (NAVER API HUB)', 'https://datalab.naver.com/keyword/trendSearch.naver')],
                'topic': rows[0]['검색어']}

    def collect_shopping():
        import naverhub
        nv = naver(); rows = nv['shop_overview'](3)
        rows = [r for r in rows if r['change'] is not None]
        if len(rows) < 3: raise Skip('쇼핑 관심도 자료가 모자라요')
        start, end, unit = naverhub.periods(3)
        n = max(1, max(len(r['series']) for r in rows) // 4)
        top = rows[0]
        labels = {'f': '여성', 'm': '남성', 'pc': 'PC', 'mo': '모바일'}
        split = {}
        for what, label in (('gender', '성별 클릭 비중(%)'), ('age', '연령별 클릭 비중(%)'), ('device', '기기별 클릭 비중(%)')):
            got = nv['shop_split'](top['code'], what, 3)
            split[label] = {(labels.get(k) or (dict(naverhub.AGES).get(k) or k)): v for k, v in got.items()}
        facts = {'자료': '네이버 데이터랩 쇼핑인사이트 (분야별 클릭 추이)', '기간': f'{start} ~ {end}', '단위': '주',
                 '증감 기준': f'최근 {n}주 평균 클릭 지수를 그 전 {n}주 평균과 견준 증감률이에요',
                 '분야별 증감률(%) (큰 순)': [{'분야': r['name'], '증감률(%)': r['change']} for r in rows],
                 '가장 많이 오른 분야': top['name'], f"{top['name']} 클릭 비중": split}
        return {'facts': facts, 'sources': [src('네이버 데이터랩 쇼핑인사이트 (NAVER API HUB)', 'https://datalab.naver.com/shoppingInsight/sCategory.naver')],
                'topic': top['name'], 'category': '쇼핑'}

    def collect_news():
        nv = naver(); items, seen = [], set()
        since = datetime.date.today() - datetime.timedelta(days=NEWS_DAYS)
        for q in NEWS_QUERIES:
            for it in nv['search']('news', q, display=10, sort='date')['items']:
                try: day = datetime.date(*map(int, it['date'].split('.')))
                except (ValueError, TypeError): continue
                if day < since or it['url'] in seen: continue
                seen.add(it['url']); items.append(it)
        items = items[:6]
        if len(items) < 2: raise Skip(f'최근 {NEWS_DAYS}일 소비자 뉴스가 모자라요')
        scrub = lambda t: clean_personal(desk.scrub, t)
        hits = corpus.related(' '.join(i['title'] + ' ' + i['summary'] for i in items[:3]), limit=3)
        facts = {'자료': '네이버 뉴스 검색 (제목·요약만)', '기간': f'{since.isoformat()} ~ {datetime.date.today().isoformat()}',
                 '뉴스': news_facts(items),
                 '관련 법 조문(법령 원문)': [{'조문': h['label'], '원문': corpus.clip(h['text'], 700)} for h in hits]}
        sources = [src(f"{i['source']} · {i['title'][:40]}", i['url']) for i in items] + [src(f"국가법령정보센터 · {h['label']}", h['source']) for h in hits]
        return {'facts': facts, 'sources': sources, 'topic': items[0]['title']}

    def collect_reports(days=30):
        # 공개 동의 + 게시된 제보만 (비밀글·게시 전·반려·중복은 숫자에도 넣지 않음). 제목·내용은 쓰지 않고 집계만.
        today = datetime.datetime.now()
        a = (today - datetime.timedelta(days=days)).isoformat(timespec='seconds'); b = (today - datetime.timedelta(days=2 * days)).isoformat(timespec='seconds')
        with conn() as db:
            rows = db.execute("""SELECT c.id,c.category,c.company_id,c.status,c.review,c.reviewed_at,c.created,c.forwarded_at,co.name AS co_name,co.status AS co_status
                FROM cases c LEFT JOIN companies co ON co.id=c.company_id
                WHERE c.public_consent=1 AND c.published=1 AND c.review NOT IN ('rejected','duplicate') AND c.created>=?""", (b,)).fetchall()
            recent = [r for r in rows if r['created'] >= a]
            fwd = [r for r in recent if r['forwarded_at'] and r['company_id'] and r['co_status'] in ('active', 'listed') and jebo.valid(r)]
            first = jebo.first_answers(db, [r['id'] for r in fwd])
        if len(recent) < jebo.MIN_N: raise Skip(f'최근 {days}일 공개 제보가 {jebo.MIN_N}건보다 적어요')
        cats = {}
        for r in rows:
            c = cats.setdefault(jebo.cat_label(r['category']), [0, 0])
            c[0 if r['created'] >= a else 1] += 1
        by_cat = sorted(([k, v[0], v[1]] for k, v in cats.items() if v[0]), key=lambda x: -x[1])
        per = {}
        for r in fwd:
            p = per.setdefault(r['company_id'], {'기업': r['co_name'], 'n': 0, 'answered': 0, 'waits': []})
            p['n'] += 1
            if r['id'] in first:
                p['answered'] += 1; h = jebo.hours(r['forwarded_at'], first[r['id']])
                if h is not None and h >= 0: p['waits'].append(h)
        cos = []
        for p in sorted(per.values(), key=lambda p: -p['n']):
            if p['n'] < jebo.MIN_N: continue  # 표본이 적으면 비율을 내지 않음 (기업 페이지와 같은 기준)
            cos.append({'기업': p['기업'], '기업에 전달된 공개 제보(건)': p['n'], '답변한 제보(건)': p['answered'], '답변률(%)': round(100 * p['answered'] / p['n']),
                        '첫 답변까지 걸린 시간(중앙값)': jebo.fmt_hours(statistics.median(p['waits'])) if p['waits'] else '–'})
        facts = {'자료': '소보루에 공개·게시된 제보 집계 (비공개 제보 제외, 중복·반려 제외)', '집계 기간': f'최근 {days}일 ({a[:10]} ~ {today:%Y-%m-%d})',
                 '최근 공개 제보(건)': len(recent), f'그 전 {days}일 공개 제보(건)': len(rows) - len(recent),
                 '유형별 공개 제보 [유형, 최근(건), 그 전(건)] (많은 순)': by_cat,
                 '기업별 답변 (공개 제보 %d건 이상인 기업만, 많은 순)' % jebo.MIN_N: cos[:5],
                 '기업 숫자 안내': '숫자만 전하고 기업을 평가하지 않아요. 답변률은 기업이 답변을 1번 이상 단 제보 ÷ 기업에 전달된 공개 제보예요.'}
        return {'facts': facts, 'sources': [src('소보루 공개 제보 통계', SITE + '/reports')], 'topic': by_cat[0][0] if by_cat else ''}

    # 제보 그 후 (운영자 2027-01-01): 공개 동의 + 게시된 제보 가운데 기업에 전달된 것 하나. 주제 = 접수번호
    def after_cases(days=120):
        since = (datetime.datetime.now() - datetime.timedelta(days=days)).isoformat(timespec='seconds')
        with conn() as db:
            rows = db.execute("""SELECT c.id,c.receipt FROM cases c JOIN companies co ON co.id=c.company_id
                WHERE c.public_consent=1 AND c.published=1 AND c.review NOT IN ('rejected','duplicate') AND c.forwarded_at!='' AND c.forwarded_at IS NOT NULL AND c.created>=?
                ORDER BY c.id DESC LIMIT 60""", (since,)).fetchall()
            first = jebo.first_answers(db, [r['id'] for r in rows])
        return [r['receipt'] for r in sorted(rows, key=lambda r: (r['id'] not in first, -r['id']))]  # 기업 답변을 받은 제보부터

    def collect_after(topic):
        scrub = lambda t: clean_personal(desk.scrub, t)
        with conn() as db:
            c = db.execute("""SELECT c.*,co.name AS co_name FROM cases c LEFT JOIN companies co ON co.id=c.company_id
                WHERE c.receipt=? AND c.public_consent=1 AND c.published=1""", (topic,)).fetchone()
            if not c: raise Skip(f'"{topic}" 공개 제보를 찾지 못했어요')
            answers = [scrub(r['body'])[:800] for r in db.execute("SELECT body FROM messages WHERE case_id=? AND author='기업 답변' ORDER BY id", (c['id'],))]
            since = (datetime.datetime.now() - datetime.timedelta(days=90)).isoformat(timespec='seconds')
            same_co = db.execute("SELECT COUNT(*) FROM cases WHERE company_id=? AND public_consent=1 AND published=1 AND review NOT IN ('rejected','duplicate') AND created>=?",
                                 (c['company_id'], since)).fetchone()[0] if c['company_id'] else 0
            same_cat = db.execute("SELECT COUNT(*) FROM cases WHERE category=? AND public_consent=1 AND published=1 AND review NOT IN ('rejected','duplicate') AND created>=?",
                                  (c['category'], since)).fetchone()[0]
        co = c['co_name'] or c['company']
        facts = {'자료': '소비자고발제보센터에 공개 동의·게시된 제보 한 건과 소보루 제보 집계 (제보자 개인정보 제외)', '주제': topic,
                 '제보': {'접수일': c['created'][:10], '유형': jebo.cat_label(c['category']), '기업': co, '제목': scrub(c['subject'])[:120],
                        '내용(요약 전 원문 일부)': scrub(c['description'])[:900], '제보자가 바란 것': scrub(c['request_text'])[:300], '진행 단계': c['status']},
                 '기업 답변': answers or '기업 답변 없음 (기업에 전달됨)',
                 '최근 90일 같은 기업 공개 제보(건)': same_co, '최근 90일 같은 유형 공개 제보(건)': same_cat,
                 '빈 자리': '1372 소비자상담센터 같은 유형 상담 건수, 제보자 인터뷰, 기업 반론은 기자가 채운다'}
        sources = [src(f'소비자고발제보센터 제보 {topic}', f'{SITE}/reports')]
        try: news = recent_news(f'{co} {jebo.cat_label(c["category"])}', days=60, n=4)
        except Exception: news = []
        if news: facts['같은 기업·유형 최근 뉴스(제목·요약만)'] = news_facts(news); sources += [src(f"{i['source']} · {i['title'][:40]}", i['url']) for i in news]
        hits = corpus.related(scrub(c['subject']) + ' ' + jebo.cat_label(c['category']), limit=3)
        if hits:
            facts['관련 법 조문(원문)'] = [{'조문': h['label'], '원문': corpus.clip(h['text'], 600)} for h in hits]
            sources += [src(f"국가법령정보센터 · {h['label']}", h['source']) for h in hits]
        return {'facts': facts, 'sources': sources, 'topic': topic, 'category': '생활'}

    def law_xml(path, params):
        last = None
        for base in ('http://www.law.go.kr', 'https://www.law.go.kr'):
            try:
                st, body = http_get(base + path + '?' + urllib.parse.urlencode(dict(OC=law_oc(), type='XML', **params)), 20)
                if st == 200 and body.strip().startswith('<'): return ET.fromstring(body.encode('utf-8'))
                last = st
            except (OSError, ET.ParseError) as e: last = type(e).__name__
        raise Skip(f'법제처 응답을 받지 못했어요 ({last})')

    def collect_law(back=14, ahead=30):
        today = datetime.date.today()
        d0, d1 = today - datetime.timedelta(days=back), today + datetime.timedelta(days=ahead)
        root = law_xml('/DRF/lawSearch.do', {'target': 'law', 'display': 100, 'efYd': f'{d0:%Y%m%d}~{d1:%Y%m%d}'})
        iso = lambda s: f'{s[:4]}-{s[4:6]}-{s[6:8]}' if re.fullmatch(r'\d{8}', s or '') else (s or '')
        laws = []
        for el in root.iter('law'):
            t = lambda k: (el.findtext(k) or '').strip()
            name = t('법령명한글')
            if not name or not any(w in name for w in LAW_WORDS): continue
            laws.append({'법령': name, '구분': t('법령구분명'), '제정·개정': t('제개정구분명'), '공포일': iso(t('공포일자')), '시행일': iso(t('시행일자')),
                         '소관 부처': t('소관부처명'), '_mst': t('법령일련번호')})
        if not laws: raise Skip('최근·곧 시행되는 소비자 관련 법령이 없어요')
        # 오늘과 가까운 시행일 먼저 (곧 시행 → 막 시행)
        laws.sort(key=lambda l: abs((datetime.date.fromisoformat(l['시행일']) - today).days) if re.fullmatch(r'\d{4}-\d\d-\d\d', l['시행일']) else 999)
        laws = laws[:3]
        for l in laws:
            mst = l.pop('_mst')
            if not mst: continue
            try: d = law_xml('/DRF/lawService.do', {'target': 'law', 'MST': mst})
            except Skip: continue
            why = ' '.join(' '.join(x.itertext()) for x in d.iter('제개정이유내용')).strip() or ' '.join(' '.join(x.itertext()) for x in d.iter('개정문내용')).strip()
            if why: l['개정 이유(원문 일부)'] = corpus.clip(' '.join(why.split()), 1500)
        facts = {'자료': '법제처 국가법령정보 Open API', '오늘': today.isoformat(), '찾은 범위(시행일)': f'{d0.isoformat()} ~ {d1.isoformat()}', '법령': laws}
        sources = [src(f"국가법령정보센터 · {l['법령']}", 'https://www.law.go.kr/법령/' + l['법령']) for l in laws]
        return {'facts': facts, 'sources': sources, 'topic': laws[0]['법령']}

    # ---- 주제별 깊이 보기 ------------------------------------------------------
    def recent_news(q, days=30, n=4):
        if not SOURCES['naver']()[0]: return []
        since = datetime.date.today() - datetime.timedelta(days=days); out = []
        try: items = naver()['search']('news', q, display=10, sort='date')['items']
        except Exception: return []  # 뉴스는 곁들이는 자료라 못 가져와도 글은 씀
        for it in items:
            try: day = datetime.date(*map(int, it['date'].split('.')))
            except (ValueError, TypeError): continue
            if day >= since: out.append(it)
        return out[:n]

    def originals(items):
        """뉴스마다 원문을 열어 숫자가 든 문장을 모음 {url: [문장]} (네이버 요약은 100자 안팎이라 잘림). 테스트에서는 fetch_page를 바꿔 끼울 때만."""
        if app.config.get('TESTING') and fetch_page is _real_fetch_page: return {}
        urls = [i['url'] for i in items if i.get('url')]
        def one(u):
            try: return u, number_sentences(fetch_page(u))
            except Exception: return u, []
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex: return dict(ex.map(one, urls))

    def news_facts(items):
        scrub = lambda t: clean_personal(desk.scrub, t); orig = originals(items); out = []
        for i in items:
            row = {'제목': scrub(i['title']), '요약': scrub(i['summary']), '언론사': i['source'], '날짜': i['date']}
            if orig.get(i['url']): row['원문 속 숫자 문장(원문 확인)'] = [scrub(x) for x in orig[i['url']]]
            out.append(row)
        return out

    def collect_rights(topic, q=None):
        hits = corpus.related(q or topic, limit=5)
        if len(hits) < 2: raise Skip(f'"{topic}"와 맞는 법 조문을 찾지 못했어요')
        news = recent_news(q or topic)
        facts = {'자료': '소보루 법령 원문 모음 (국가법령정보센터 법령·소비자분쟁해결기준·찾기 쉬운 생활법령정보)', '주제': topic,
                 '관련 법 조문(원문)': [{'조문': h['label'], '원문': corpus.clip(h['text'], 900)} for h in hits]}
        if news: facts['최근 관련 뉴스(제목·요약만)'] = news_facts(news)
        sources = [src(f"국가법령정보센터 · {h['label']}", h['source']) for h in hits] + [src(f"{i['source']} · {i['title'][:40]}", i['url']) for i in news]
        return {'facts': facts, 'sources': sources, 'topic': topic}

    def collect_word(topic):
        import naverhub
        words = [topic] + WORD_TOPICS[topic][:4]
        series = naver()['trend'](words, 12)
        start, end, unit = naverhub.periods(12)
        partial = (datetime.date.fromisoformat(end) + datetime.timedelta(days=1)).day != 1  # 이번 달이 덜 찼으면 마지막 달은 뺌
        month = lambda p: f'{p[:4]}년 {int(p[5:7])}월'
        rows = []
        for name, s in series:
            s = s[:-1] if partial and s else s
            vals = [v for _, v in s]
            if len(vals) < 6: continue
            last, prev = statistics.mean(vals[-3:]), statistics.mean(vals[-6:-3])
            peak = max(s, key=lambda p: p[1])
            row = {'검색어': name, '최근 달': month(s[-1][0]), '최근 달 지수': round(vals[-1], 1), '최근 3달 평균 지수': round(last, 1), '그 전 3달 평균 지수': round(prev, 1),
                   '증감률(%)': round((last - prev) / prev * 100) if prev else None, '달별 지수': [[month(p), round(v, 1)] for p, v in s[-6:]]}
            if peak in s[-3:]: row.update({'가장 많이 찾은 달': month(peak[0]), '그 달 지수': round(peak[1], 1)})  # 오래된 정점은 글이 옛날 이야기처럼 보여 뺌
            rows.append(row)
        if not rows or rows[0]['검색어'] != topic: raise Skip(f'"{topic}" 검색 추이 자료가 모자라요')
        news = recent_news(topic)
        hits = corpus.related(' '.join(words), limit=3)
        facts = {'자료': '네이버 데이터랩 검색어트렌드', '주제 검색어': topic, '기간': f'{start} ~ {end}', '단위': '달',
                 '지수 설명': '검색량 그대로가 아니라 기간 안에서 다섯 검색어 가운데 가장 많이 찾은 때를 100으로 둔 상대 지수예요. 검색어끼리 견줄 수 있어요.',
                 '검색어별 추이': rows}
        if news: facts['최근 관련 뉴스(제목·요약만)'] = news_facts(news)
        if hits: facts['관련 법 조문(원문)'] = [{'조문': h['label'], '원문': corpus.clip(h['text'], 600)} for h in hits]
        sources = ([src('네이버 데이터랩 검색어트렌드 (NAVER API HUB)', 'https://datalab.naver.com/keyword/trendSearch.naver')]
                   + [src(f"{i['source']} · {i['title'][:40]}", i['url']) for i in news] + [src(f"국가법령정보센터 · {h['label']}", h['source']) for h in hits])
        return {'facts': facts, 'sources': sources, 'topic': topic}

    def collect_shopcat(topic):
        import naverhub
        nv = naver(); rows = nv['shop_overview'](3)
        ranked = [r for r in rows if r['change'] is not None]
        me = next((r for r in ranked if r['name'] == topic), None)
        if not me or len(me['series']) < 8: raise Skip(f'{topic} 쇼핑 관심도 자료가 모자라요')
        start, end, unit = naverhub.periods(3)
        n = max(1, len(me['series']) // 4)
        labels = {'f': '여성', 'm': '남성', 'pc': 'PC', 'mo': '모바일'}
        facts = {'자료': '네이버 데이터랩 쇼핑인사이트 (분야별 클릭 추이)', '분야': topic, '기간': f'{start} ~ {end}', '단위': '주',
                 '증감 기준': f'최근 {n}주 평균 클릭 지수를 그 전 {n}주 평균과 견준 증감률이에요',
                 f'{topic} 증감률(%)': me['change'], '증감률 순위': f'{len(ranked)}개 분야 가운데 {ranked.index(me) + 1}위',
                 f'{topic} 주별 클릭 지수': [[p, round(v, 1)] for p, v in me['series'][-12:]],
                 '다른 분야 증감률(%)': [{'분야': r['name'], '증감률(%)': r['change']} for r in ranked if r is not me]}
        for what, label in (('gender', '성별 클릭 비중(%)'), ('age', '연령별 클릭 비중(%)'), ('device', '기기별 클릭 비중(%)')):
            got = nv['shop_split'](me['code'], what, 3)
            facts[label] = {(labels.get(k) or (dict(naverhub.AGES).get(k) or k)): v for k, v in got.items()}
        return {'facts': facts, 'sources': [src('네이버 데이터랩 쇼핑인사이트 (NAVER API HUB)', 'https://datalab.naver.com/shoppingInsight/sCategory.naver')],
                'topic': topic, 'category': '쇼핑'}

    # ---- 기획 기사: 주제(야마) 고르기 · 자료 모으기 ------------------------------------
    def chat(system, user, max_tokens, timeout=AI_TIMEOUT):
        """매거진 글은 GPT-6 Luna(낮은 추론)로만 씀 (운영자 요청 2026-10-30: 더 싼 모델로, 오류가 나도 다른 모델로 다시 쓰지 않음). WRITER_MODEL로 바꿀 수 있음."""
        key = os.getenv('OPENAI_API_KEY', '').strip()
        if not key: raise RuntimeError('OpenAI API 키가 없어요')
        model = os.getenv('WRITER_MODEL', '').strip() or WRITER_MODEL
        if re.match(r'(gpt-([5-9]|\d\d)|o\d)', model):  # 생각하는 모델: temperature 없음, 생각할 자리만큼 한도를 늘림
            opts = {'max_completion_tokens': max_tokens + 1500, 'reasoning_effort': 'low'}
        else: opts = {'max_tokens': max_tokens, 'temperature': 0.4}
        body = {'model': model, 'response_format': {'type': 'json_object'}, **opts,
                'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}]}
        st, res = desk.post_json('https://api.openai.com/v1/chat/completions', {'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'}, body, timeout)
        if st != 200: raise RuntimeError(f'AI 응답 오류 ({st}) ' + str((res.get('error') or {}).get('message', ''))[:120].replace(key, '***'))
        try: return json.loads(res['choices'][0]['message']['content'])
        except (KeyError, IndexError, TypeError, ValueError): raise RuntimeError('AI 응답을 읽지 못했어요')

    def clean_topic(t): return ' '.join(re.sub(r'[:\n\r]', ' ', str(t or '')).split())[:24]

    def feature_ideas(day):
        """최근 사흘 소비자 뉴스 제목에서 AI가 기획 주제를 고름: [{topic, angle, category}]. 뉴스·AI가 안 되면 []."""
        if not SOURCES['naver']()[0] or not desk.ai_ready(): return []
        heads, seen = [], set()
        for q in FEATURE_QUERIES:
            for it in recent_news(q, days=3, n=10):
                t = clean_personal(desk.scrub, it['title'])
                if t not in seen: seen.add(t); heads.append(t)
        if len(heads) < 5: return []
        since = (datetime.date.fromisoformat(day) - datetime.timedelta(days=FEATURE_FRESH)).isoformat()
        with conn() as db: titles = [r[0] for r in db.execute("SELECT title FROM articles WHERE origin='ai' AND substr(created,1,10)>=? ORDER BY id DESC LIMIT 80", (since,))]
        user = ('[최근 소비자 뉴스 제목]\n' + '\n'.join('- ' + h for h in heads[:80]) + '\n[최근 우리가 쓴 기사 제목]\n' + '\n'.join('- ' + t for t in titles))
        system = ('너는 소비자 잡지 소보루의 편집장이다. 뉴스 제목들을 보고 소비자에게 쓸모 있고 읽고 싶어질 기획 기사 주제(야마)를 12개 고른다.\n'
                  '- 같은 일을 다룬 뉴스는 하나의 주제로 묶는다. 우리가 최근 쓴 기사와 소재가 겹치는 주제는 낱말이 달라도 고르지 않는다(외식비·외식 물가는 같은 소재). 주제끼리도 겹치지 않게 한다.\n'
                  '- topic은 뉴스 검색에 넣을 2~12자 낱말(예: 배달앱 수수료), angle은 기사의 각도 한 문장(숫자 없이), category는 '
                  + ', '.join(CATS) + ' 가운데 하나. 분야가 한쪽으로 몰리지 않게 고르게 고른다.\n'
                  'JSON으로만 답한다: {"ideas": [{"topic": ..., "angle": ..., "category": ...}]}')
        try: out = chat(system, user, 1500)
        except Exception: return []  # 주제 고르기가 안 되면 분야별 기본 주제로
        ideas, seen = [], set()
        for i in (out.get('ideas') or [])[:16] if isinstance(out, dict) else []:
            if not isinstance(i, dict): continue
            t = clean_topic(i.get('topic'))
            if len(t) < 2 or t in seen: continue
            angle = _plain(i.get('angle'), 120)
            seen.add(t); ideas.append({'topic': t, 'angle': '' if re.search(r'\d', angle) else angle,  # 각도에 숫자가 있으면 지어낸 숫자일 수 있어 뺌
                                       'category': i.get('category') if i.get('category') in CATS else '생활'})
        return ideas

    def feature_pool(day):
        """오늘의 기획 주제 후보: 뉴스로 고른 것(하루 한 번 만들어 둠) + 분야별 기본 주제"""
        saved = setting('writer_feature_pool', {})
        if not (isinstance(saved, dict) and saved.get('day') == day):
            saved = {'day': day, 'ideas': feature_ideas(day)}; put('writer_feature_pool', saved)
        return (saved.get('ideas') or []) + [{'topic': t, 'angle': '', 'category': c} for c, ts in FEATURE_TOPICS.items() for t in ts]

    def cat_counts(day, days=7):
        """최근 며칠 사이 분야별 생활정보 글 수 (게시·초안 모두)"""
        since = (datetime.date.fromisoformat(day) - datetime.timedelta(days=days - 1)).isoformat()
        got = {c: 0 for c in CATS}
        with conn() as db:
            for r in db.execute("SELECT category,COUNT(*) FROM articles WHERE substr(created,1,10)>=? GROUP BY category", (since,)):
                if r[0] in got: got[r[0]] = r[1]
        return got

    def trend_fact(q):
        """검색어 하나의 1년 검색 추이 요약 (통계는 곁들이는 자료라 못 가져오면 None)"""
        if not SOURCES['naver']()[0]: return None
        try:
            import naverhub
            series = naver()['trend']([q], 12); start, end, unit = naverhub.periods(12)
            vals = series[0][1] if series else []
            if (datetime.date.fromisoformat(end) + datetime.timedelta(days=1)).day != 1: vals = vals[:-1]  # 덜 찬 이번 달은 뺌
            if len(vals) < 6: return None
            month = lambda p: f'{p[:4]}년 {int(p[5:7])}월'
            v = [x for _, x in vals]; last, prev = statistics.mean(v[-3:]), statistics.mean(v[-6:-3]); peak = max(vals, key=lambda p: p[1])
            out = {'검색어': q, '기간': f'{start} ~ {end}', '단위': '달', '지수 설명': '기간 안에서 가장 많이 찾은 달을 100으로 둔 상대 지수예요',
                   '최근 달': month(vals[-1][0]), '최근 달 지수': round(v[-1], 1), '최근 3달 평균 지수': round(last, 1), '그 전 3달 평균 지수': round(prev, 1),
                   '증감률(%)': round((last - prev) / prev * 100) if prev else None}
            if peak in vals[-3:]: out['가장 많이 찾은 달'] = month(peak[0])
            return out
        except Exception: return None

    def kosis_facts(q, category):
        """주제에 맞는 KOSIS 통계: 품목별 소비자물가 + 주제로 찾은 통계표 두 개까지. 하루 동안은 같은 검색을 다시 하지 않음(KOSIS 호출 줄이기)."""
        words = [w for w in q.split() if len(w) >= 2] + [q] + CAT_CPI.get(category, [])
        cache = setting('writer_kosis', {}); cache = cache if isinstance(cache, dict) and cache.get('day') == datetime.date.today().isoformat() else {'day': datetime.date.today().isoformat()}
        out = {}
        try:
            cpi = kosis_cpi(words)
            if cpi: out['소비자물가지수(통계청 KOSIS, 품목별)'] = cpi
        except RuntimeError: pass
        found = cache.get('q:' + q)
        if found is None:
            try: found = [(t['ORG_ID'], t['TBL_ID'], _plain(t.get('TBL_NM', ''), 80)) for t in kosis_get('statisticsSearch.do', searchNm=q, resultCount='5', sort='RANK') if t.get('ORG_ID') and t.get('TBL_ID')]
            except RuntimeError: found = []
            cache['q:' + q] = found; put('writer_kosis', cache)
        n = 0
        for org, tbl, name in found:
            if n >= 2 or (org, tbl) == CPI_TABLE: continue
            rows = kosis_rows(kosis_table(org, tbl), words)
            if rows: out[f'관련 통계: {name} (통계청 KOSIS)'] = rows; n += 1
        return out

    def enrich(got, kind, topic):
        """모든 글을 종합 기사로 (운영자 요청 2026-10-21): 자료에 뉴스·법 조문·검색 추이가 없으면 주제로 찾아 곁들임. 못 찾으면 있는 자료로만."""
        facts, sources = got['facts'], got['sources']
        q = clean_topic(topic or got.get('topic') or '')
        if not q: return got
        keys = ' '.join(facts)
        if '뉴스' not in keys:
            news = recent_news(q, days=30, n=5)
            if news: facts['최근 관련 뉴스(제목·요약만)'] = news_facts(news); sources += [src(f"{i['source']} · {i['title'][:40]}", i['url']) for i in news]
        if '조문' not in keys and '법령' not in keys:
            hits = corpus.related(q, limit=3)
            if hits:
                facts['관련 법 조문(원문)'] = [{'조문': h['label'], '원문': corpus.clip(h['text'], 600)} for h in hits]
                sources += [src(f"국가법령정보센터 · {h['label']}", h['source']) for h in hits]
        if SOURCES['kosis']()[0]:
            st = kosis_facts(q, got.get('category') or KINDS[kind]['category'])
            for name, val in st.items(): facts[name] = val
            if st: sources.append(src('통계청 국가통계포털(KOSIS)', 'https://kosis.kr'))
        if '추이' not in keys and kind not in ('shopping', 'shopcat', 'reports'):
            tf = trend_fact(q)
            if tf: facts['검색 추이(네이버 데이터랩)'] = tf; sources.append(src('네이버 데이터랩 검색어트렌드 (NAVER API HUB)', 'https://datalab.naver.com/keyword/trendSearch.naver'))
        return got

    def collect_feature(topic):
        today = datetime.date.today().isoformat()
        idea = next((i for i in feature_pool(today) if i['topic'] == topic), {'angle': '', 'category': '생활'})
        news = recent_news(topic, days=30, n=6)
        hits = corpus.related((topic + ' ' + idea['angle']).strip(), limit=4)
        if len(news) < 2 and len(hits) < 2: raise Skip(f'"{topic}" 뉴스와 법 조문이 모자라요')
        facts = {'자료': '네이버 뉴스 검색(제목·요약만) · 네이버 데이터랩 검색어트렌드 · 소보루 법령 원문 모음', '주제': topic}
        if idea['angle']: facts['기획 각도'] = idea['angle']
        if news: facts['최근 관련 뉴스(제목·요약만)'] = news_facts(news)
        sources = [src(f"{i['source']} · {i['title'][:40]}", i['url']) for i in news]
        tf = trend_fact(topic)
        if tf: facts['검색 추이(네이버 데이터랩)'] = tf; sources.append(src('네이버 데이터랩 검색어트렌드 (NAVER API HUB)', 'https://datalab.naver.com/keyword/trendSearch.naver'))
        if hits:
            facts['관련 법 조문(원문)'] = [{'조문': h['label'], '원문': corpus.clip(h['text'], 700)} for h in hits]
            sources += [src(f"국가법령정보센터 · {h['label']}", h['source']) for h in hits]
        return {'facts': facts, 'sources': sources, 'topic': topic, 'category': idea['category']}

    def collect_stat(topic):
        by = cpi_series(); pts = by.get(topic)
        if not pts or yoy(pts) is None: raise Skip(f'"{topic}" 물가 자료가 모자라요')
        month = lambda p: f'{p[:4]}년 {int(p[4:6])}월'
        cat = next((c for c, ws in CAT_CPI.items() if any(w in topic or topic in w for w in ws)), '생활')
        total = by.get('총지수')
        facts = {'자료': '통계청 소비자물가조사 (품목별 소비자물가지수, 2020=100)', '주제': topic, '기준 달': month(pts[-1][0]),
                 '1년 전 같은 달보다(%)': yoy(pts), '전달보다(%)': round((pts[-1][1] - pts[-2][1]) / pts[-2][1] * 100, 1) if pts[-2][1] else None,
                 '달별 지수': [[month(p), v] for p, v in pts]}
        if total and yoy(total) is not None: facts['전체 물가(총지수) 1년 상승률(%)'] = yoy(total)
        try: facts['1년 새 많이 움직인 다른 품목(%)'] = [{'품목': n, '1년 상승률(%)': y} for n, y in cpi_movers(8) if n != topic][:6]
        except RuntimeError: pass
        return {'facts': facts, 'sources': [src('통계청 소비자물가조사 (KOSIS)', 'https://kosis.kr/statHtml/statHtml.do?orgId=101&tblId=DT_1J22003')], 'topic': topic, 'category': cat}

    def topic_list(kind):
        import naverhub
        if kind == 'yama': return [i['topic'] for i in feature_pool(datetime.date.today().isoformat()) if i.get('angle')]  # 오늘 뉴스로 고른 주제만
        if kind == 'c_after': return after_cases()
        if kind == 'feature' or kind in CUT_KINDS: return [i['topic'] for i in feature_pool(datetime.date.today().isoformat())]
        if kind == 'stat':
            try: return [n for n, _ in cpi_movers()]
            except RuntimeError: return []
        return {'fix': list(FIX_TOPICS), 'rights': RIGHTS_TOPICS, 'word': list(WORD_TOPICS), 'shopcat': [n for _, n in naverhub.SHOP_CATS]}[kind]

    def pick_topic(kind, day, avoid=(), cat=None):
        """FRESH_DAYS 안에 쓰지 않은 주제 가운데 가장 오래전에 쓴(또는 한 번도 안 쓴) 것. 없으면 None.
        기획 기사는 30일 안에 어느 종류로든 쓴 주제를 빼고, 최근 글이 적은 분야의 주제부터 (뉴스로 고른 주제가 먼저)."""
        feature = kind == 'feature'
        since = (datetime.date.fromisoformat(day) - datetime.timedelta(days=(FEATURE_FRESH if feature else FRESH_DAYS) - 1)).isoformat(); last = {}
        with conn() as db:
            for r in db.execute('SELECT ext_key,created FROM articles WHERE ext_key LIKE ?', ('ai:%' if feature else f'ai:{kind}:%',)):
                parts = r['ext_key'].split(':')
                if len(parts) >= 4: last[parts[2]] = max(last.get(parts[2], ''), r['created'][:10])
        if feature:
            n = cat_counts(day); pool = [i for i in feature_pool(day) if not cat or i['category'] == cat]  # cat: 그 분야 주제만
            free = [(n.get(i['category'], 0), k, i['topic']) for k, i in enumerate(pool) if last.get(i['topic'], '') < since and i['topic'] not in avoid]
            return min(free)[2] if free else None
        free = [t for t in topic_list(kind) if last.get(t, '') < since and t not in avoid]
        return min(free, key=lambda t: last.get(t, '')) if free else None

    COLLECT = {'trend': collect_trend, 'shopping': collect_shopping, 'news': collect_news, 'reports': collect_reports, 'law': collect_law,
               'rights': collect_rights, 'fix': lambda t: collect_rights(t, FIX_TOPICS.get(t)), 'word': collect_word, 'shopcat': collect_shopcat, 'feature': collect_feature, 'stat': collect_stat,
               **{k: collect_feature for k in CUT_KINDS + TOOL_KINDS + ['c_taste']}, 'c_after': collect_after}

    def collect(kind, topic=None):
        ok, why = kind_ready(kind)
        if not ok: raise Skip(why)
        if KINDS[kind].get('topics') and not topic:
            topic = pick_topic(kind, datetime.date.today().isoformat())
            if not topic: raise Skip(f'최근 {FRESH_DAYS}일 안에 주제를 다 썼어요')
        try: got = COLLECT[kind](topic) if KINDS[kind].get('topics') else COLLECT[kind]()
        except Skip: raise
        except Exception as e:  # 네이버 오류 문구(NaverError)는 그대로, 그 밖은 이름만 (키가 섞이지 않게)
            raise Skip(str(e)[:120] if type(e).__name__ == 'NaverError' else f'자료를 가져오지 못했어요 ({type(e).__name__})')
        if kind != 'reports':  # 제보 동향은 제보 집계만 (다른 자료와 섞지 않음)
            try: got = enrich(got, kind, topic)
            except Exception: pass
        got['facts'] = dict(got['facts'], **CONST)
        return got

    # ---- 설정 ---------------------------------------------------------------
    def setting(key, default):
        with conn() as db: row = db.execute('SELECT value FROM soboru_settings WHERE key=?', (key,)).fetchone()
        try: return json.loads(row[0]) if row else default
        except ValueError: return default

    def put(key, value):
        with conn() as db: db.execute('INSERT OR REPLACE INTO soboru_settings(key,value) VALUES(?,?)', (key, json.dumps(value, ensure_ascii=False)))

    def settings():
        s = setting('writer', {})
        # publish: 자동으로 쓴 글 중 숫자 검사를 통과한 글은 관리자 승인 없이 바로 게시 (운영자 요청 2026-10-17, 관리자에서 멈출 수 있음)
        # per_run: 아침·오후·저녁 한 번에 쓰는 글 수. 하루 한 번 쓰던 때(v 3 전) 저장한 값은 새 기본(5개씩)으로
        per = s.get('per_run') if s.get('v') == 3 and s.get('per_run') in PER_RUN else DEFAULT_PER_RUN
        # cats: 분야(CATS)마다 하루 한 편씩 기획 기사 (운영자 요청 2026-11-05: '각 카테고리당 하루 1편씩'), 아침·오후·저녁에 나눠 씀
        return {'auto': 0 if s.get('auto') == 0 else 1, 'per_run': per, 'per_day': per * len(SLOTS), 'publish': 0 if s.get('publish') == 0 else 1,
                'cats': 0 if s.get('cats') == 0 else 1,
                # self: 네이버 자체기사용 [취재 필요] 자리를 본문에 넣음 (운영자 2026-11-15). 켜 두면 그 자리가 남은 글은 자동 게시되지 않음
                'self': 0 if s.get('self') == 0 else 1,
                # yama: 서버가 받는 네이버 뉴스에서 할 만한 소비자 취재 야마를 하루 YAMA_PER_DAY개 자동으로 (운영자 2026-11-15)
                'yama': 0 if s.get('yama') == 0 else 1}

    def save_settings(auto, per_run, publish, cats=None, self_on=None, yama=None):
        cats = settings()['cats'] if cats is None else cats
        self_on = settings()['self'] if self_on is None else self_on
        yama = settings()['yama'] if yama is None else yama
        put('writer', {'auto': auto, 'per_run': per_run if per_run in PER_RUN else DEFAULT_PER_RUN, 'publish': publish, 'cats': cats, 'self': self_on, 'yama': yama, 'v': 3})

    def log(entry):
        rows = setting('writer_log', [])
        put('writer_log', ([dict(entry, at=stamp())] + rows)[:30])

    # ---- AI로 쓰기 · 저장 -------------------------------------------------------
    def ask_ai(kind, facts, topic=None, long_form=False, self_on=True):
        k = KINDS[kind]
        # 매거진 기사처럼 (운영자 2026-10-21 뉴닉 롱리드 분량 → 2026-10-24 '글이 아티클 같지 않아': 안내문·블로그가 아니라 잡지 기사로)
        long = ("[분량·구성] 생활 매거진의 피처 기사다. 블로그 안내문이나 사용 설명서처럼 쓰지 않는다. 본문은 {len}자. "
                "도입(intro)은 소제목 없이 2~3문단: 독자가 겪을 법한 한 장면이나, 규모가 확 와닿는 자료 속 숫자와 비교로 시작하고, "
                "이어서 자료의 숫자나 사실로 '왜 지금 이 이야기인지'를 보여 준 뒤, 이 기사가 무엇을 따라가 볼지 한 문장으로 예고한다. "
                "'이 글은 ~하는 분께', '오늘은 ~을 알아볼게요', '정리해 볼게요' 같은 블로그식·해요체 말은 쓰지 않는다. 도입에도 자료에 없는 사실·숫자는 쓰지 않는다. "
                "소제목은 {heads}개이고 기사의 흐름을 만든다: 무슨 일이 벌어지고 있나(자료의 숫자·사실) → 왜 그런가(구조·배경을 자료 안에서) → 내 지갑·생활엔 무슨 뜻인가 → 그래서 어떻게 할까. "
                "소제목은 '~하는 법', '~하기 위한 조건' 같은 안내문 꼴이 아니라 짧고 맛이 있는 표제로 쓴다(예: '치킨에 진심인 나라', '5년 전보다 저렴해진 닭'). "
                "소제목마다 문단 {paras}개, 문단은 3~5문장으로 앞 문단을 받아 이어지게 쓰고, 문장마다 새 줄을 띄우지 않는다. 목록·번호는 꼭 필요할 때 한 소제목에서만 points로 쓴다(요점마다 짧은 제목 + 2~4문장). "
                "숫자는 문장 속 근거로 녹이고, 바로 뒤에 그것이 독자의 생활에 어떤 뜻인지 기사 문장으로 풀어 준다. 어려운 말은 문장 안에서 풀거나 terms로 따로 풀이한다. "
                "지어낸 인용·전문가 말·사례 인물은 쓰지 않는다(그 자리는 reporting으로 남긴다). 같은 말을 되풀이하거나 분량을 채우려고 늘이지 않는다. "
                "소제목마다 독자가 바로 써먹을 것(확인할 곳, 준비할 것, 물어볼 말)을 자료가 말하는 범위에서 하나 이상 담고, '주의하세요' 같은 뻔한 말로만 끝내지 않는다. "
                "제목은 기사 제목처럼 핵심 사실이나 물음을 담아 쓰고(무엇이, 왜, 얼마나) 낚시성 표현은 쓰지 않는다. "
                "closing은 기사의 한 줄 결론과 앞으로 지켜볼 점으로 맺고, 글과 맞는 소보루 기능 하나를 자연스럽게 권한다: "
                "소비자 제보(피해를 남기면 기업에 전달해 답을 받아 줘요), 커뮤니티(직접 사서 써 본 후기, 골라주세요 투표, 수다방), 사기 주의(돈 보내기 전에 사이트 주소·전화번호·계좌번호 검색), "
                "법률 질문(소비자 법 궁금증), 기업 답변(기업별 제보와 소보루 등급).\n")
        # 운영자 2026-11-06: 매거진 기사는 어떤 글도 길게 쓰지 않고 1500자 정도로 (AI 값). long_form은 나중에 다시 켤 때를 위해 남겨 둠(지금은 안 씀)
        if NEWS_STYLE and not long_form:
            long = (f"[분량·구성] 신문 기사다. 본문은 공백 포함 {CUT_LENS.get(kind, CUT_LEN) if k.get('cutkind') else NEWS_LEN}자. 리드 한 문장 → 기관·기업이 밝힌 숫자 → 왜 그런가(구조·제도) → 문제는 ~다 → 소비자 피해·영향 → 대안·전문가 자리 → 기업·기관 해명 자리 순서. "
                    "지어낸 인용·전문가 말·사례 인물은 쓰지 않는다(그 자리는 reporting으로 남긴다). 같은 말을 되풀이하거나 분량을 채우려고 늘이지 않는다.\n")
        if long_form: size = ('3500~4500', '3~5', '3~5', 12000)
        else: size = (k.get('length') or '1300~1700', '2~3', '2', 8000 if kind in CUT_LENS else 5000)
        long = long.replace('{len}', size[0]).replace('{heads}', size[1]).replace('{paras}', size[2])
        cut = CUT_OF.get(kind, '소비의 뒷면')
        if k.get('memo'): long, self_on = MEMO, False
        if kind == 'yama': cut_line = '[컷] 소보루 컷: ' + '; '.join(f'{c}({d})' for c, d in CUTS.items()) + '. 이 가운데 가장 맞는 컷을 골라 메모에 쓴다.\n'
        else: cut_line = f"[컷] {cut}: {CUTS[cut]}. 이 컷의 시선으로 쓴다.\n"
        user = (f"[글 종류] {k['name']}: {k['about']}\n" + cut_line + (f"[주제] {topic}\n" if topic else '') + long + (ANALYZE if ANALYSIS_KEY in facts else '') + (SELF if self_on else '') + "[분야 목록] " + ', '.join(CATS) + "\n"
                f"[자료]\n{json.dumps(facts, ensure_ascii=False, indent=1)}")
        sysmsg = SYSTEM_NEWS.replace('{d}', str(datetime.date.today().day)) if NEWS_STYLE else SYSTEM
        return chat(sysmsg, user, size[3], AI_TIMEOUT * 3)

    def long_cat(day):
        """그날 길게 쓰는 기획 기사 분야 하나 (날마다 분야를 돌아가며)"""
        return CATS[datetime.date.fromisoformat(day).toordinal() % len(CATS)]

    def save_check(db, article_id, title, summary, body, facts):
        problems = check_text('\n'.join([title, summary, body]), facts)
        db.execute('UPDATE ai_articles SET check_ok=?,problems=?,checked=? WHERE article_id=?', (0 if problems else 1, json.dumps(problems, ensure_ascii=False), stamp(), article_id))
        return problems

    SAME_SYSTEM = ('너는 잡지 편집장이야. [새 기사]가 [최근 30일 기사] 가운데 하나와 같은 주제인지 판단해. 같은 주제란 독자가 "이거 얼마 전에 읽은 얘기네" 할 만큼 '
                   '핵심 소재가 같은 것(예: "외식비 부담 늘었다"와 "외식 물가 얼마나 올랐나"). 같은 분야라도 소재가 다르면 다른 주제야. '
                   'JSON만: {"same": true 또는 false, "title": "같은 주제인 최근 기사 제목(없으면 빈 문자열)"}')

    def same_topic(title, summary, exclude=None, cat=None):
        """최근 30일 AI 글과 같은 주제면 그 글 제목 (운영자 지적 2026-10-21: 외식비 글이 또 올라옴). 판단을 못 하면 None(쓰기는 막지 않음)."""
        since = (datetime.date.today() - datetime.timedelta(days=30)).isoformat()
        with conn() as db:
            # 운영자 2026-11-06 'AI 값 비싸면 안 돼': 최근 제목 500개를 통째로 보내던 것을 같은 분야 위주 최근 80개로 (글이 쌓일수록 입력이 커지던 곳)
            rows = [r for r in db.execute("SELECT id,title,category FROM articles WHERE origin='ai' AND substr(created,1,10)>=? ORDER BY id DESC LIMIT 500", (since,)) if r['id'] != exclude]
        titles = [r['title'] for r in rows if cat and r['category'] == cat][:60]
        titles += [r['title'] for r in rows if r['title'] not in titles][:80 - len(titles)]
        if not titles: return None
        user = '[새 기사]\n' + title + '\n' + (summary or '')[:300] + '\n\n[최근 30일 기사]\n' + '\n'.join('- ' + t for t in titles)
        try: got = chat(SAME_SYSTEM, user, 300)
        except RuntimeError: return None
        return (str(got.get('title') or '비슷한 글') if isinstance(got, dict) and got.get('same') is True else None)

    PAIR_SYSTEM = ('너는 잡지 교열 기자야. [자료]와 [글]을 비교해서, 글 속 숫자가 자료와 다른 대상·기간·단위에 붙은 문장만 찾아. '
                   '예: 자료는 "국민 119명, 하나 89명"인데 글은 "국민은행과 하나은행이 각각 119명". 뉴스 요약이 "..."로 잘려 대상과 숫자의 짝이 끝까지 보이지 않는데 글이 짝을 지어 쓴 문장도 찾아. 숫자가 자료에 있는지가 아니라 누구의·무엇의 숫자인지가 맞는지를 봐. 뉴스에 "원문 속 숫자 문장(원문 확인)"이 있으면 요약보다 그 원문 문장을 기준으로 봐. '
                   '문제가 없으면 빈 목록. JSON만: {"problems": [{"line": "글의 그 문장", "why": "자료에서는 무엇이 몇인지 짧게"}]}')

    def pair_check(title, summary, body, facts):
        """숫자가 맞는 대상에 붙었는지 AI 교열 (숫자 검사는 자료에 그 숫자가 있는지만 봐서, 은행 A의 숫자를 은행 B에 붙여도 통과함).
        문제 [{line, pair}]. 교열을 못 하면 바로 게시하지 않게 문제 하나로 돌려줌."""
        text = '\n'.join([title, summary, body])
        if not NUM.search(text): return []
        user = '[자료]\n' + json.dumps(facts, ensure_ascii=False)[:24000] + '\n\n[글]\n' + text[:12000]
        try: got = chat(PAIR_SYSTEM, user, 1500)
        except RuntimeError as e: return [{'line': '숫자 짝 검사를 못 했어요', 'pair': str(e)[:120]}]
        out = []
        for p in (got.get('problems') or [])[:10] if isinstance(got, dict) else []:
            if isinstance(p, dict) and str(p.get('line', '')).strip():
                out.append({'line': _plain(p['line'], 300), 'pair': _plain(p.get('why', ''), 200) or '숫자가 다른 대상에 붙었어요'})
        return out

    def generate(kind, trigger='admin', force=False, day=None, topic=None, avoid=(), material=None, key=None, cat=None):
        """{status: made|exists|skip|error, id, reason, published}. 관리자가 만든 글은 초안(draft). 매일 자동으로 쓴 글은
        '바로 게시'가 켜져 있고 숫자 검사를 통과하면 게시하고, 아니면 초안으로 남긴다."""
        if kind not in KINDS: return {'status': 'error', 'reason': '모르는 글 종류예요'}
        today = day or datetime.date.today().isoformat()
        if KINDS[kind].get('topics'):  # 주제별 글은 주제마다 하루 한 번 (같은 주제는 FRESH_DAYS 동안 다시 안 씀)
            topic = topic or pick_topic(kind, today, avoid, cat)
            if not topic:
                res = {'status': 'skip', 'reason': f'최근 {FRESH_DAYS}일 안에 주제를 다 썼어요'}; log(dict(res, kind=kind, trigger=trigger)); return res
            key = f'ai:{kind}:{topic}:{today}'
        elif not key: key = f'ai:{kind}:{today}'
        with conn() as db: old = db.execute('SELECT id,status FROM articles WHERE ext_key=?', (key,)).fetchone()
        if old and (not force or old['status'] != 'draft'): return {'status': 'exists', 'id': old['id'], 'reason': '오늘 이미 만든 초안이 있어요'}
        every = KINDS[kind].get('every', 1)
        if trigger == 'daily' and every > 1:
            since = (datetime.date.fromisoformat(day or datetime.date.today().isoformat()) - datetime.timedelta(days=every - 1)).isoformat()
            with conn() as db:
                recent = db.execute("SELECT 1 FROM ai_articles x JOIN articles a ON a.id=x.article_id WHERE x.kind=? AND substr(x.created,1,10)>=?", (kind, since)).fetchone()
            if recent:
                res = {'status': 'skip', 'reason': '%d일에 한 번만 써요' % every}; log(dict(res, kind=kind, trigger=trigger)); return res
        try:
            if material is not None:  # 레터처럼 자료를 이미 모아 온 경우: 주제로 뉴스·법 조문·통계를 곁들임
                got = {'facts': dict(material['facts']), 'sources': list(material.get('sources') or []), 'category': material.get('category', '')}
                try: got = enrich(got, kind, topic)
                except Exception: pass
                got['facts'] = dict(got['facts'], **CONST)
            else: got = collect(kind, topic)
            got['facts'] = with_analysis(got['facts'])  # 운영자 2026-11-15: 기존 통계를 다시 계산해 새로운 점을 찾음 (자체기사)
            title, summary, body, cat = assemble(ask_ai(kind, got['facts'], topic, long_form=False, self_on=settings()['self'] == 1), kind, settings()['self'] == 1)
            summary, body = drop_meta(summary), drop_meta(body)  # 자료 이야기 문장은 쓰지 않음 (운영자 2026-11-05)
        except Skip as e: res = {'status': 'skip', 'reason': str(e), 'topic': topic}; log(dict(res, kind=kind, trigger=trigger)); return res
        except RuntimeError as e: res = {'status': 'error', 'reason': str(e), 'topic': topic}; log(dict(res, kind=kind, trigger=trigger)); return res
        title, summary, body = (clean_personal(desk.scrub, t) for t in (title, summary, body))  # 연락처처럼 보이는 것은 지움
        if trigger in ('daily', 'letter'):  # 최근 30일 안에 같은 제목 글이 있으면 또 올리지 않음
            since = (datetime.date.today() - datetime.timedelta(days=30)).isoformat()
            with conn() as db:
                same = [r['id'] for r in db.execute('SELECT id,title FROM articles WHERE substr(created,1,10)>=?', (since,)) if ''.join(r['title'].split()) == ''.join(title.split()) and (not old or r['id'] != old['id'])]
            if same:
                res = {'status': 'skip', 'reason': '같은 제목의 글이 이미 있어요', 'topic': topic}; log(dict(res, kind=kind, trigger=trigger)); return res
            dup = same_topic(title, summary, old['id'] if old else None, got.get('category') or cat) if trigger == 'daily' else None  # 레터 뉴스는 그날 큰 이슈라 비슷한 주제여도 씀
            if dup:
                res = {'status': 'skip', 'reason': f'최근 30일 안에 비슷한 주제의 글이 있어요 ({dup[:40]})', 'topic': topic}; log(dict(res, kind=kind, trigger=trigger)); return res
        k = KINDS[kind]; cat = got.get('category') or cat; first = got['sources'][0] if got['sources'] else {'name': '', 'url': ''}
        facts_s, sources_s = json.dumps(got['facts'], ensure_ascii=False), json.dumps(got['sources'], ensure_ascii=False)
        with conn() as db:
            if old:
                aid = old['id']
                db.execute("UPDATE articles SET title=?,summary=?,body=?,category=?,source_name=?,source_url=?,status='draft',updated=? WHERE id=?",
                           (title, summary, body, cat, first['name'][:120], first['url'][:500], stamp(), aid))
            else:
                aid = db.execute("INSERT INTO articles(title,summary,body,category,emoji,tone,source_name,source_url,status,origin,ext_key,created,updated) VALUES(?,?,?,?,?,?,?,?,'draft','ai',?,?,?)",
                                 (title, summary, body, cat, k['emoji'], k['tone'], first['name'][:120], first['url'][:500], key, stamp(), stamp())).lastrowid
            db.execute('INSERT OR REPLACE INTO ai_articles(article_id,kind,facts,sources,trigger,created,checked) VALUES(?,?,?,?,?,?,?)',
                       (aid, kind, facts_s, sources_s, trigger, stamp(), stamp()))
            problems = save_check(db, aid, title, summary, body, got['facts'])
        if not problems:  # 숫자가 다 자료에 있어도, 누구의 숫자인지 바뀌었으면 초안으로 (운영자 지적 2026-10-20: 하나은행 89명 → 119명)
            problems = pair_check(title, summary, body, got['facts'])
            if problems:
                with conn() as db: db.execute('UPDATE ai_articles SET check_ok=0,problems=? WHERE article_id=?', (json.dumps(problems, ensure_ascii=False), aid))
        with conn() as db:
            published = trigger in ('daily', 'letter') and not problems and settings()['publish'] == 1 and TODO not in body  # [취재 필요]가 남은 자체기사 초안은 자동 게시하지 않음
            if published: db.execute("UPDATE articles SET status='published',published_at=?,updated=? WHERE id=?", (stamp(), stamp(), aid))
        art = app.extensions.get('soboru_art')  # 저장한 글처럼 AI 일러스트 자동 그리기 (키가 있을 때만)
        if art: art['auto']('life', aid, wait=trigger in ('daily', 'letter'))
        res = {'status': 'made', 'id': aid, 'published': published, 'topic': topic, 'reason': '숫자 검토 필요 %d곳' % len(problems) if problems else ('바로 게시했어요' if published else '')}
        log(dict(res, kind=kind, trigger=trigger))
        return res

    def slots_passed(now=None):
        """오늘 지난 쓰기 때 수 (아침 7시 전에 손으로 돌려도 한 번 몫은 씀)"""
        try:
            from zoneinfo import ZoneInfo
            now = now or datetime.datetime.now(ZoneInfo('Asia/Seoul'))
        except Exception: now = now or datetime.datetime.now()
        return max(1, sum(1 for h in SLOTS if now.hour >= h))

    def cats_done(day, pub_only):
        """오늘 기획 기사가 있는 분야 (바로 게시가 켜져 있으면 게시된 글만)"""
        with conn() as db:
            return {r[0] for r in db.execute("SELECT DISTINCT a.category FROM ai_articles x JOIN articles a ON a.id=x.article_id WHERE a.origin='ai' AND x.kind='feature' AND substr(x.created,1,10)=?"
                                               + (" AND a.status='published'" if pub_only else ''), (day,))}

    def daily_cats(day, now, pub_only, counts):
        """분야(CATS)마다 하루 한 편 기획 기사. 때마다 몫(len(CATS) * 지난 때 / 때 수)만큼, 아직 글이 없는 분야를 CATS 순서로 채움.
        한 분야에서 주제 두 개까지 해 보고 안 되면 그 분야는 다음 때로 넘김."""
        goal = -(-len(CATS) * slots_passed(now) // len(SLOTS)); out = []
        have = cats_done(day, pub_only)
        for cat in CATS:
            if len(have) >= goal: break
            if cat in have: continue
            tried = set()
            for _ in range(2):
                r = dict(generate('feature', 'daily', day=day, avoid=tried, cat=cat), kind='feature', category=cat); out.append(r)
                if counts(r): have.add(cat); break
                if r['status'] == 'skip' and '주제를 다 썼어요' in r.get('reason', ''): break
                if r.get('topic'): tried.add(r['topic'])
        return out

    def daily_series(day, now, pub_only, counts):
        """글 종류(검색 추이·뉴스 해설·쇼핑 관심도·법 해설·피해 해결·생활비·권리·검색어·쇼핑 분야)마다 하루 한 편 (운영자 요청 2026-11-05: '이것들도 같이 1편씩 연재').
        때마다 몫(종류 수 * 지난 때 / 때 수)만큼 아직 오늘 글이 없는 종류를 SERIES 순서로. 주제별 글은 주제 두 개까지 해 봄."""
        goal = -(-len(SERIES) * slots_passed(now) // len(SLOTS)); out = []
        with conn() as db:
            have = {r[0] for r in db.execute("SELECT DISTINCT x.kind FROM ai_articles x JOIN articles a ON a.id=x.article_id WHERE x.trigger='daily' AND x.kind!='feature' AND substr(x.created,1,10)=?"
                                               + (" AND a.status='published'" if pub_only else ''), (day,))}
        for kind in SERIES:
            if len(have & set(SERIES)) >= goal: break
            if kind in have: continue
            ok, why = kind_ready(kind)
            if not ok: out.append({'status': 'skip', 'kind': kind, 'reason': why}); continue
            tried = set()
            for _ in range(2 if KINDS[kind].get('topics') else 1):
                r = dict(generate(kind, 'daily', day=day, avoid=tried), kind=kind); out.append(r)
                if counts(r): have.add(kind); break
                if r['status'] != 'made' and not r.get('topic'): break
                if r.get('topic'): tried.add(r['topic'])
        return out

    def daily(today=None, now=None):
        """아침·오후·저녁마다 per_run개씩 (ORDER 한 바퀴 → 남으면 EXTRA 주제별 글). 지난 때 몫까지 채움(서버가 꺼져 있었을 때).
        꺼 뒀거나 AI 키가 없으면 아무것도 안 함. 게시 여부는 generate가 정함."""
        cfg = settings(); day = today or datetime.date.today().isoformat()
        if not cfg['auto']: return [{'status': 'off', 'reason': '자동 쓰기를 꺼 두었어요'}]
        if not desk.ai_ready(): log({'status': 'skip', 'kind': '', 'trigger': 'daily', 'reason': 'OpenAI API 키가 없어요'}); return [{'status': 'skip', 'reason': 'OpenAI API 키가 없어요'}]
        # 몫은 게시된 글로 셈 (운영자 지적 2026-10-20: 검사에 걸려 초안으로 남은 글까지 세면 저녁에 5개가 안 올라옴). 바로 게시를 꺼 뒀으면 초안도 셈.
        pub_only = cfg['publish'] == 1
        with conn() as db:
            done = db.execute("SELECT COUNT(*) FROM ai_articles x JOIN articles a ON a.id=x.article_id WHERE x.trigger='daily' AND x.kind!='yama' AND substr(x.created,1,10)=?"
                              + (" AND a.status='published'" if pub_only else ''), (day,)).fetchone()[0]
        counts = lambda r: r['status'] == 'made' and (r.get('published') or not pub_only)
        out = []
        if cfg['cats']:  # 연재: 분야마다 한 편 + 글 종류마다 한 편, 아침·오후·저녁에 나눠 씀 (지난 때 몫까지). 한 번에 몇 개 몫은 쓰지 않음
            return daily_cats(day, now, pub_only, counts) + daily_series(day, now, pub_only, counts) + daily_yama(day, now, cfg)
        want = cfg['per_run'] * slots_passed(now) - done; turn = setting('writer_turn', 0)
        turn = turn if isinstance(turn, int) else 0
        if want <= 0: return out  # 오늘 몫은 이미 다 씀 (순서도 그대로)
        budget = want * 2 + 2  # 걸린 글 대신 더 쓰더라도 AI를 끝없이 부르지 않게: 한 번에 만드는 글은 몫의 두 배까지
        for i in range(len(ORDER)):
            if want <= 0 or budget <= 0: break
            kind = ORDER[(turn + i) % len(ORDER)]
            if kind in PAUSED: continue
            ok, why = kind_ready(kind)
            if not ok: out.append({'status': 'skip', 'kind': kind, 'reason': why}); continue
            r = dict(generate(kind, 'daily', day=day), kind=kind); out.append(r)
            if r['status'] == 'made': budget -= 1
            if counts(r): want -= 1
        put('writer_turn', (turn + 1) % len(ORDER))
        # 아직 하루 몫이 남으면 주제별 깊이 보기 글로 돌아가며 채움 (실패가 이어져도 AI를 끝없이 부르지 않게 횟수를 막음)
        xturn = setting('writer_xturn', 0); xturn = xturn if isinstance(xturn, int) else 0
        dead, tried = set(), set()  # tried: 이번에 못 쓴 주제 (같은 제목·자료 모자람·검사에 걸림) — 같은 주제로 AI를 다시 부르지 않게
        nxt = xturn
        for i in range(want * 2 + len(EXTRA) * 2):
            if want <= 0 or budget <= 0 or len(dead) == len(EXTRA): break
            kind = EXTRA[(xturn + i) % len(EXTRA)]
            if kind in dead: continue
            ok, why = kind_ready(kind)
            if not ok: dead.add(kind); out.append({'status': 'skip', 'kind': kind, 'reason': why}); continue
            r = dict(generate(kind, 'daily', day=day, avoid=tried), kind=kind); out.append(r)
            nxt = xturn + i + 1
            if r['status'] == 'made': budget -= 1
            if counts(r): want -= 1
            elif r['status'] == 'skip' and '주제를 다 썼어요' in r.get('reason', ''): dead.add(kind)
            elif r.get('topic'): tried.add(r['topic'])
        put('writer_xturn', nxt % len(EXTRA))  # 다음 때는 이번에 멈춘 바로 다음 종류부터
        return out + daily_yama(day, now, cfg)

    def daily_yama(day, now, cfg):
        """운영자 2026-11-15: '일반 네이버뉴스 있으니까 할만한 것도 자동으로' — 오늘 뉴스로 고른 주제(feature_pool)마다 소비자 취재 야마 메모.
        하루 YAMA_PER_DAY개를 아침·오후·저녁에 나눠, 관리자 기사 목록에 초안(취재 메모)으로 쌓음. 게시되지 않음."""
        if not cfg.get('yama') or not kind_ready('yama')[0]: return []
        goal = -(-YAMA_PER_DAY * slots_passed(now) // len(SLOTS)); out = []
        with conn() as db:
            have = db.execute("SELECT COUNT(*) FROM ai_articles WHERE kind='yama' AND trigger='daily' AND substr(created,1,10)=?", (day,)).fetchone()[0]
        tried = set()
        for _ in range(max(0, goal - have) * 2):
            if have >= goal: break
            r = dict(generate('yama', 'daily', day=day, avoid=tried), kind='yama'); out.append(r)
            if r['status'] == 'made': have += 1
            elif r['status'] == 'skip' and '주제를 다 썼어요' in r.get('reason', ''): break
            if r.get('topic'): tried.add(r['topic'])
        return out

    # ---- 화면에서 쓰는 정보 ------------------------------------------------------
    def ai_info(row):
        try: problems = json.loads(row['problems'])
        except ValueError: problems = []
        try: sources = json.loads(row['sources'])
        except ValueError: sources = []
        return {'kind': row['kind'], 'kind_name': KINDS.get(row['kind'], {}).get('name', row['kind']), 'ok': bool(row['check_ok']), 'problems': problems,
                'sources': sources, 'facts': row['facts'], 'trigger': row['trigger'], 'created': row['created'], 'checked': row['checked']}

    def ai_article(article_id):
        with conn() as db:
            row = db.execute("SELECT x.* FROM ai_articles x JOIN articles a ON a.id=x.article_id AND a.origin='ai' WHERE x.article_id=?", (article_id,)).fetchone()
        return ai_info(row) if row else None

    def ai_marks():
        if g.get('_ai_marks') is None:
            with conn() as db:
                g._ai_marks = {r['article_id']: ai_info(r) for r in db.execute("SELECT x.* FROM ai_articles x JOIN articles a ON a.id=x.article_id AND a.origin='ai'")}
        return g._ai_marks
    app.jinja_env.globals.update(ai_article=ai_article, ai_marks=ai_marks)

    # ---- 관리자 화면 -----------------------------------------------------------
    def job_state(): return setting('writer_job', {})

    @app.route('/admin/life/ai', methods=['GET', 'POST'])
    @S.admin_only
    def admin_life_ai():
        if request.method == 'POST':
            kind = request.form.get('kind', '')
            if kind not in KINDS: abort(400)
            if kind in PAUSED: flash('이 글 종류는 지금 쓰지 않도록 멈춰 두었어요.'); return redirect(url_for('admin_life_ai'))
            if not desk.ai_ready(): flash('OpenAI API 키가 없어서 기사를 쓸 수 없어요.'); return redirect(url_for('admin_life_ai'))
            ok, why = kind_ready(kind)
            if not ok: flash(why); return redirect(url_for('admin_life_ai'))
            force = request.form.get('force') == '1'
            if app.config.get('TESTING'):
                r = generate(kind, 'admin', force)
                return done(r)
            if job_state().get('state') == 'running' and job_state().get('at', '') > (datetime.datetime.now() - datetime.timedelta(minutes=5)).isoformat():
                flash('다른 기사를 쓰고 있어요. 잠시 뒤 다시 눌러 주세요.'); return redirect(url_for('admin_life_ai_job'))
            put('writer_job', {'state': 'running', 'kind': kind, 'at': stamp()})
            def run():
                try: r = generate(kind, 'admin', force)
                except Exception as e: r = {'status': 'error', 'reason': f'기사를 쓰지 못했어요 ({type(e).__name__})'}
                put('writer_job', dict(r, state='done', kind=kind, at=stamp()))
            threading.Thread(target=run, daemon=True).start()  # AI가 1분 가까이 걸릴 수 있어 뒤에서 (서버 응답 시간 제한)
            return redirect(url_for('admin_life_ai_job'))
        with conn() as db:
            rows = db.execute("SELECT a.id,a.title,a.status,a.category,a.created,x.* FROM ai_articles x JOIN articles a ON a.id=x.article_id AND a.origin='ai' ORDER BY a.id DESC LIMIT 60").fetchall()
        card = lambda k: dict(KINDS[k], key=k, cut=CUT_OF.get(k, '') if k != 'yama' else '알맞은 컷을 골라 줘요', ready=kind_ready(k)[0], why=kind_ready(k)[1])
        kinds = [card(k) for k in dict.fromkeys(ORDER + EXTRA) if k not in PAUSED]
        cut_kinds = [card(k) for k in CUT_KINDS]
        tool_kinds = [card(k) for k in TOOL_KINDS]
        items = [dict(ai_info(r), id=r['id'], title=r['title'], status=r['status'], category=r['category']) for r in rows]
        return render_template('admin_life_ai.html', kinds=kinds, cut_kinds=cut_kinds, tool_kinds=tool_kinds, yama_n=YAMA_PER_DAY, items=items, cfg=settings(), cats_n=len(CATS), series_n=len(SERIES), ai_ready=desk.ai_ready(), logs=setting('writer_log', [])[:10],
                               per_run=PER_RUN, sources={k: f()[0] for k, f in SOURCES.items()})

    def done(r):
        if r['status'] in ('made', 'exists'):
            flash({'made': '초안을 만들었어요. 내용과 숫자를 확인하고 게시해 주세요.' + (f" ({r['reason']})" if r.get('reason') else ''),
                   'exists': '오늘 이미 만든 초안이 있어 그 글을 열었어요. 새로 쓰려면 \'다시 쓰기\'를 눌러 주세요.'}[r['status']])
            return redirect(url_for('admin_life_edit', article_id=r['id']))
        flash(('지금은 만들 수 없어요: ' if r['status'] == 'skip' else '기사를 쓰지 못했어요: ') + r.get('reason', ''))
        return redirect(url_for('admin_life_ai'))

    @app.route('/admin/life/ai/job')
    @S.admin_only
    def admin_life_ai_job():
        j = job_state()
        if j.get('state') == 'done':
            put('writer_job', {}); return done(j)
        if j.get('state') != 'running': return redirect(url_for('admin_life_ai'))
        return render_template('admin_life_ai.html', waiting=KINDS.get(j.get('kind'), {}).get('name', ''), kinds=[], cut_kinds=[], items=[], cfg=settings(), cats_n=len(CATS), series_n=len(SERIES), ai_ready=True, logs=[], per_run=PER_RUN, sources={})

    @app.route('/admin/life/ai/settings', methods=['POST'])
    @S.admin_only
    def admin_life_ai_settings():
        per = request.form.get('per_run', type=int)
        if request.form.get('act') in ('stop', 'start'):   # 맨 위 '자동 게시 멈추기·다시 켜기' 버튼: 쓰기는 계속, 게시만 켜고 끔
            on = request.form.get('act') == 'start'; save_settings(1, settings()['per_run'], int(on))
            flash('자동 게시를 다시 켰어요. 검사를 통과한 글은 바로 올라가요.' if on else '자동 게시를 멈췄어요. 글은 계속 써서 올릴 글(초안)에 쌓아 둬요.')
            return redirect(url_for('admin_life_ai'))
        save_settings(1 if request.form.get('auto') else 0, per, 1 if request.form.get('publish') else 0, 1 if request.form.get('cats') else 0, 1 if request.form.get('self') else 0,
                      1 if request.form.get('yama') else 0)
        flash('자동 쓰기 설정을 저장했어요.')
        return redirect(url_for('admin_life_ai'))

    # ---- 올라간 글을 잡지 기사체로 다시 쓰기 (운영자 2026-11-05: '지금 올라가 있는 아티클들은 전부 매거진 기사체로 바꿔') ----
    with conn() as db:
        db.execute('CREATE TABLE IF NOT EXISTS life_restyle(article_id INTEGER PRIMARY KEY,title TEXT,summary TEXT,body TEXT,created TEXT)')
        # 운영자 2026-11-05 (2차): 피처 기사 문체로 한 번 더 — 글마다 몇 번째 문체로 바꿨는지 (1 = 기사체, 2 = 피처 문체)
        db.execute('CREATE TABLE IF NOT EXISTS life_restyle_ver(article_id INTEGER PRIMARY KEY,ver INTEGER)')
        db.execute('INSERT OR IGNORE INTO life_restyle_ver SELECT article_id,1 FROM life_restyle')
        # 운영자 2026-11-05: 이미 올라간 글의 '제공된 뉴스 요약만으로 ~확인할 수 없다' 같은 문장을 지움 (AI 없이, 한 번). 바꾸기 전 글은 life_restyle에
        if not db.execute("SELECT 1 FROM soboru_settings WHERE key='writer_meta_scrub' AND value='2'").fetchone():
            for a in db.execute('SELECT id,title,summary,body FROM articles').fetchall():
                summ, body = drop_meta(a['summary'] or ''), drop_meta(a['body'] or '')
                if (summ, body) != (re.sub(r'\n{3,}', '\n\n', (a['summary'] or '')).strip(), re.sub(r'\n{3,}', '\n\n', (a['body'] or '')).strip()):
                    db.execute('INSERT OR IGNORE INTO life_restyle VALUES(?,?,?,?,?)', (a['id'], a['title'], a['summary'], a['body'], stamp()))
                    db.execute('UPDATE articles SET summary=?,body=?,updated=? WHERE id=?', (summ, body, stamp(), a['id']))
            db.execute("INSERT OR REPLACE INTO soboru_settings(key,value) VALUES('writer_meta_scrub','2')")
    RESTYLE_VER = 3  # 3 = '보도에 따르면'·'자료에 없어 알 수 없다' 문장 고치기 (그런 문장이 있는 글만 AI로, 나머지는 번호만 올림)
    RESTYLE_SYSTEM = ('너는 소비자 라이프스타일 매거진 소보루의 교열 기자다. [글]을 잡지 기사체(평서문 ~다)로 다시 쓴다.\n'
                      '- 해요체·친구 말투·앱 안내문 말투(토스식)를 모두 평서문으로 바꾼다. 예: "확인해요" → "확인해야 한다", "있어요" → "있다", "~해 보세요" → "~해 볼 만하다".\n'
                      '- 내용·사실·숫자·순서는 바꾸지 않는다. 숫자는 한 글자도 바꾸지 말고, 새 숫자를 보태지 않는다. 문장을 지어 보태지 않는다.\n'
                      '- 줄 맨 앞의 표시(## 소제목, ### 요점, - 목록, ※ 용어 풀이)는 그대로 둔다. 소제목 글은 안내문 꼴("~하는 법", "이렇게 대비하자")이면 짧고 맛이 있는 표제로 다듬어도 된다(예: "치킨에 진심인 나라").\n'
                      '- **강조** 별표는 지우고 글자만 남긴다(매거진엔 형광펜이 없다).\n'
                      '- 통계 숫자 문장에 [글]에 이미 적힌 기관·통계 이름이 있으면 그대로 살린다. 없는 이름을 보태지 않는다.\n'
                      '- 이모지·느낌표는 지운다. 제목·소제목 끝에 마침표를 찍지 않는다. 독자에게 말을 거는 질문은 서술문으로 바꾼다.\n'
                      '- 다른 언론을 출처로 든 문장("최근 보도에 따르면", "○○일보에 따르면", "~라고 보도했다")은 그 말을 한 회사·기관·업계를 출처로 바꾼다(예: "여기어때에 따르면", "여행업계에 따르면"). 주체를 알 수 없으면 출처 말만 지우고 사실은 남긴다.\n'
                      '- "자료에는 ~가 없어 알 수 없다", "~는 확인되지 않는다"처럼 무엇이 없는지·모르는지를 말하는 문장은 통째로 지운다(앞뒤 문장은 자연스럽게 잇는다).\n'
                      '- 끝맺음이 ~다만 되풀이되면 "~인 셈이다", "~한 격이다", "~할 터"처럼 섞어 라이프스타일 매거진 피처 기사 결로 다듬는다(내용·숫자는 그대로).\n'
                      'JSON만: {"title": 제목, "summary": [요약 줄들, 받은 줄 수 그대로], "body": 본문 전체}')
    EMO_RE = re.compile('[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F]')

    def restyle_prep(body):
        """AI에 보내기 전 코드로 걷어 냄: '핵심만 쏙' 상자 줄, 소제목 이모지, ✅·🤝 머리말."""
        out = []
        for line in (body or '').split('\n'):
            st = line.strip()
            if st.startswith('> '): continue
            if st.startswith('#'):
                line = EMO_RE.sub('', line).replace('  ', ' ').rstrip()
                line = re.sub(r'^(#+)\s+', r'\1 ', line)
                if line.strip() == '## 이렇게 하세요': line = '## 이렇게 대비하자'
                if line.strip() == '## 소보루가 도와드릴게요': line = '## 맺으며'
            out.append(line)
        return re.sub(r'\n{3,}', '\n\n', '\n'.join(out)).strip()

    def restyle(article_id):
        """글 하나를 기사체로. 'done'·'skip:이유'. 바꾸기 전 글은 life_restyle에 남김(되돌리기용)."""
        with conn() as db:
            a = db.execute('SELECT id,title,summary,body FROM articles WHERE id=?', (article_id,)).fetchone()
            if not a: return 'skip:글 없음'
            v = db.execute('SELECT ver FROM life_restyle_ver WHERE article_id=?', (article_id,)).fetchone()
            if v and v[0] >= RESTYLE_VER: return 'skip:이미 바꿈'
            if v and v[0] >= 2 and not VAGUE.search(' '.join((a['title'], a['summary'] or '', a['body'] or ''))):
                db.execute('INSERT OR REPLACE INTO life_restyle_ver VALUES(?,?)', (article_id, RESTYLE_VER)); return 'same'  # 피처 문체는 이미, 고칠 출처 문장도 없음
        body = restyle_prep(a['body'])
        summ = [x for x in (a['summary'] or '').split('\n') if x.strip()]
        out = chat(RESTYLE_SYSTEM, json.dumps({'title': a['title'], 'summary': summ, 'body': body}, ensure_ascii=False), 9000, AI_TIMEOUT * 3)
        title = _plain(out.get('title'), 120)
        new_sum = out.get('summary') or []
        if isinstance(new_sum, str): new_sum = new_sum.split('\n')
        new_sum = [_plain(x, 200) for x in new_sum if _plain(x)][:max(len(summ), 1)]
        new_body = str(out.get('body') or '').strip()
        if not title or len(new_body) < len(body) * 0.6: return 'skip:AI가 글을 줄여 버림'
        before = {norm(n) for n in NUM.findall(a['title'] + ' ' + (a['summary'] or '') + ' ' + body)}
        after = {norm(n) for n in NUM.findall(title + ' ' + ' '.join(new_sum) + ' ' + new_body)}
        if after - before: return 'skip:숫자가 달라짐 (' + ', '.join(sorted(after - before))[:40] + ')'
        with conn() as db:
            db.execute('INSERT OR IGNORE INTO life_restyle VALUES(?,?,?,?,?)', (a['id'], a['title'], a['summary'], a['body'], stamp()))  # 맨 처음 글을 남김 (되돌리기용)
            db.execute('INSERT OR REPLACE INTO life_restyle_ver VALUES(?,?)', (a['id'], RESTYLE_VER))
            db.execute('UPDATE articles SET title=?,summary=?,body=?,updated=? WHERE id=?', (title, '\n'.join(new_sum) if summ else (a['summary'] or ''), new_body, stamp(), a['id']))
        return 'done'

    def restyle_all():
        with conn() as db:
            ids = [r[0] for r in db.execute("SELECT a.id FROM articles a LEFT JOIN life_restyle_ver r ON r.article_id=a.id WHERE a.status='published' AND (r.ver IS NULL OR r.ver<?) ORDER BY a.id DESC", (RESTYLE_VER,))]
        st = {'state': 'running', 'total': len(ids), 'done': 0, 'skip': [], 'at': stamp()}
        put('restyle_job', st)
        for i in ids:
            try: r = restyle(i)
            except Exception as e: r = 'skip:' + str(e)[:60]
            if r == 'done': st['done'] += 1
            elif r == 'same': st['total'] -= 1
            else: st['skip'].append({'id': i, 'why': r[5:]})
            st['at'] = stamp(); put('restyle_job', st)
        st['state'] = 'done'; put('restyle_job', st)
        return st

    @app.route('/admin/life/ai/restyle', methods=['POST'])
    @S.admin_only
    def admin_life_restyle():
        if not desk.ai_ready(): flash('OpenAI API 키가 없어서 바꿀 수 없어요.'); return redirect(url_for('admin_life_ai'))
        if request.form.get('act') == 'undo':
            with conn() as db:
                rows = db.execute('SELECT * FROM life_restyle').fetchall()
                for r in rows: db.execute('UPDATE articles SET title=?,summary=?,body=?,updated=? WHERE id=?', (r['title'], r['summary'], r['body'], stamp(), r['article_id']))
                db.execute('DELETE FROM life_restyle'); db.execute('DELETE FROM life_restyle_ver')
            put('restyle_job', {}); flash(f'글 {len(rows)}개를 바꾸기 전으로 되돌렸어요.'); return redirect(url_for('admin_life_ai'))
        j = setting('restyle_job', {})
        if j.get('state') == 'running' and j.get('at', '') > (datetime.datetime.now() - datetime.timedelta(minutes=5)).isoformat():
            flash('이미 바꾸고 있어요. 잠시 뒤 새로 고쳐 보세요.'); return redirect(url_for('admin_life_ai'))
        if app.config.get('TESTING'): restyle_all()
        else: threading.Thread(target=restyle_all, daemon=True).start()
        flash('올라간 글을 매거진 문체로 다듬기 시작했어요. 글 하나에 30초쯤 걸려요. 이 화면을 새로 고치면 얼마나 바꿨는지 보여요.')
        return redirect(url_for('admin_life_ai'))

    app.jinja_env.globals['restyle_job'] = lambda: setting('restyle_job', {})

    # 생활정보 글 고치기: AI 글은 저장할 때 같은 자료로 숫자를 다시 검사하고, 검토 필요 글은 확인 체크 없이는 게시하지 않음
    old_edit = app.view_functions['admin_life_edit']
    def admin_life_edit(article_id):
        if request.method == 'POST' and S.admin_active():
            act = request.form.get('act', 'save')
            with conn() as db:
                x = db.execute("SELECT x.facts FROM ai_articles x JOIN articles a ON a.id=x.article_id AND a.origin='ai' WHERE x.article_id=?", (article_id,)).fetchone()
                if act == 'delete': db.execute('DELETE FROM ai_articles WHERE article_id=?', (article_id,))
                elif x:
                    f = request.form
                    problems = save_check(db, article_id, f.get('title', ''), f.get('summary', ''), f.get('body', ''), json.loads(x['facts']))
                    if act == 'publish' and problems and not f.get('ack_numbers'):
                        db.commit()
                        flash(f'자료에 없는 숫자·표현이 {len(problems)}곳 있어 게시하지 않았어요. 고치거나, 직접 확인했다면 \'숫자를 직접 확인했어요\'에 체크하고 게시해 주세요.')
                        return redirect(url_for('admin_life_edit', article_id=article_id))
        return old_edit(article_id)
    app.view_functions['admin_life_edit'] = admin_life_edit  # 원래 함수가 이미 admin_only라 로그인 확인은 그쪽에서

    FIX_SYSTEM = ('너는 잡지 교열 기자야. [문제]에 적힌 문장을 [자료]대로 고쳐. 자료에 없는 숫자는 새로 넣지 말고, 맞는 숫자를 자료에서 찾을 수 없으면 그 숫자 부분을 빼고 문장을 자연스럽게 다듬어. '
                  '[문제]에 "보도에 따르면"·"○○일보에 따르면"처럼 다른 언론을 출처로 든 말이 있으면 그 말을 한 회사·기관·업계를 출처로 바꿔(예: "여기어때에 따르면", "여행업계에 따르면"), 알 수 없으면 출처 말만 지워. "자료에는 ~가 없어 알 수 없다"처럼 무엇이 없는지·모르는지 말하는 문장은 after를 빈 문자열로 해서 지워. '
                  '[문제]의 말이 "따르면 중복"이면 그 문장의 "~에 따르면"을 "~가 밝혔다"·"~가 집계한 결과"처럼 다른 말로 바꿔(내용·숫자는 그대로). '
                  '[문제]에 "알려진 한 사례", "일각에서는", "한 관계자는"처럼 흐린 말이 있으면 [자료]에서 누가(기관·법원·회사·지역)·언제·무엇을·어떤 결과였는지 찾아 구체적으로 고쳐. [자료]에 없으면 그 문장을 빼고 앞뒤를 자연스럽게 이어(after는 빈 문자열). '
                  '말투(기사체 ~다)와 나머지 내용은 그대로 둬. JSON만: {"fixes": [{"before": "글에 있는 문장 그대로(한 글자도 바꾸지 말고)", "after": "고친 문장"}]}')

    def proofread(article_id):
        """재교열: 숫자 검사 + 숫자 짝 검사 → 걸린 문장을 AI가 자료대로 고쳐 저장 → 다시 검사.
        다시 검사해도 문제가 남으면 게시 중인 글은 초안으로 내림. {status: ok|fixed|left|error, fixed: [...], problems: [...]}"""
        with conn() as db:
            r = db.execute("SELECT a.id,a.title,a.summary,a.body,a.status,x.facts FROM articles a JOIN ai_articles x ON x.article_id=a.id WHERE a.id=?", (article_id,)).fetchone()
        if not r: return {'status': 'error', 'reason': 'AI 글이 아니에요'}
        facts = json.loads(r['facts']); parts = {'title': r['title'] or '', 'summary': r['summary'] or '', 'body': r['body'] or ''}
        def check(p):
            got = check_text('\n'.join(p.values()), facts)
            return got + [x for x in pair_check(p['title'], p['summary'], p['body'], facts) if x not in got]
        problems = check(parts)
        if any(x.get('line') == '숫자 짝 검사를 못 했어요' for x in problems): return {'status': 'error', 'reason': problems[0].get('pair', 'AI 교열을 못 했어요')}
        fixed = []
        if problems:
            user = ('[자료]\n' + json.dumps(facts, ensure_ascii=False)[:24000] + '\n\n[문제]\n' + json.dumps(problems, ensure_ascii=False)
                    + '\n\n[글]\n' + '\n'.join(parts.values())[:12000])
            try: got = chat(FIX_SYSTEM, user, 2500)
            except RuntimeError as e: return {'status': 'error', 'reason': str(e)}
            for f in (got.get('fixes') or [])[:15] if isinstance(got, dict) else []:
                if not isinstance(f, dict): continue
                before, after = str(f.get('before', '')).strip(), str(f.get('after', '')).strip()
                if not before or before == after: continue
                for k in parts:
                    if before in parts[k]: parts[k] = parts[k].replace(before, clean_personal(desk.scrub, after)); fixed.append({'before': before[:300], 'after': after[:300]}); break
            if fixed: problems = check(parts)
        with conn() as db:
            if fixed: db.execute('UPDATE articles SET title=?,summary=?,body=?,updated=? WHERE id=?', (parts['title'][:120], parts['summary'], parts['body'], stamp(), article_id))
            db.execute('UPDATE ai_articles SET check_ok=?,problems=?,checked=? WHERE article_id=?', (0 if problems else 1, json.dumps(problems, ensure_ascii=False), stamp(), article_id))
            if problems and r['status'] == 'published': db.execute("UPDATE articles SET status='draft',updated=? WHERE id=?", (stamp(), article_id))
        return {'status': 'left' if problems else ('fixed' if fixed else 'ok'), 'fixed': fixed, 'problems': problems, 'unpublished': bool(problems and r['status'] == 'published')}

    @app.route('/admin/life/<int:article_id>/proofread', methods=['POST'])
    @S.admin_only
    def admin_life_proofread(article_id):
        """관리자 글 화면 '재교열하기' 버튼. AI를 두세 번 불러 오래 걸릴 수 있어 뒤에서 돌리고 글 화면에 결과를 보여 줌."""
        if not desk.ai_ready(): flash('OpenAI API 키가 없어서 재교열할 수 없어요.'); return redirect(url_for('admin_life_edit', article_id=article_id))
        def run():
            try: res = proofread(article_id)
            except Exception as e: res = {'status': 'error', 'reason': f'재교열하지 못했어요 ({type(e).__name__})'}
            jobs = setting('writer_proof', {}); jobs = jobs if isinstance(jobs, dict) else {}
            jobs[str(article_id)] = dict(res, state='done', at=stamp()); put('writer_proof', jobs)
        jobs = setting('writer_proof', {}); jobs = jobs if isinstance(jobs, dict) else {}
        jobs[str(article_id)] = {'state': 'running', 'at': stamp()}; put('writer_proof', jobs)
        if app.config.get('TESTING'): run()
        else: threading.Thread(target=run, daemon=True).start()
        return redirect(url_for('admin_life_edit', article_id=article_id) + '#ai-check')

    def proof_state(article_id):
        """글 화면에 보여 줄 재교열 결과 (한 번 보여 주면 지움, 돌고 있으면 그대로)"""
        jobs = setting('writer_proof', {}); jobs = jobs if isinstance(jobs, dict) else {}
        j = jobs.get(str(article_id))
        if not j: return None
        if j.get('state') == 'running' and j.get('at', '') < (datetime.datetime.now() - datetime.timedelta(minutes=5)).isoformat():
            j = {'state': 'done', 'status': 'error', 'reason': '시간이 너무 걸려서 멈췄어요. 다시 눌러 주세요.'}
        if j.get('state') == 'done': jobs.pop(str(article_id), None); put('writer_proof', jobs)
        return j
    app.jinja_env.globals.update(proof_state=proof_state)

    def recheck(days=7):
        """최근 days일에 게시된 AI 글을 숫자 검사 + 숫자 짝 검사로 다시 봄. 걸린 글은 초안으로 돌리고 어디가 문제인지 남김
        (관리자 > 생활정보 글에서 고치고 다시 게시). [{id, title, problems}]"""
        since = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
        with conn() as db:
            rows = db.execute("SELECT a.id,a.title,a.summary,a.body,x.facts FROM articles a JOIN ai_articles x ON x.article_id=a.id "
                              "WHERE a.origin='ai' AND a.status='published' AND substr(a.created,1,10)>=? ORDER BY a.id", (since,)).fetchall()
        out = []
        for r in rows:
            try: facts = json.loads(r['facts'])
            except ValueError: continue
            problems = check_text('\n'.join([r['title'], r['summary'] or '', r['body'] or '']), facts) or pair_check(r['title'], r['summary'] or '', r['body'] or '', facts)
            if not problems or problems[0].get('line') == '숫자 짝 검사를 못 했어요': continue  # 검사를 못 한 글은 그대로 둠
            with conn() as db:
                db.execute("UPDATE articles SET status='draft',updated=? WHERE id=?", (stamp(), r['id']))
                db.execute('UPDATE ai_articles SET check_ok=0,problems=?,checked=? WHERE article_id=?', (json.dumps(problems, ensure_ascii=False), stamp(), r['id']))
            out.append({'id': r['id'], 'title': r['title'], 'problems': problems})
        log({'status': 'recheck', 'kind': '', 'trigger': 'recheck', 'reason': f'최근 {days}일 게시 글 {len(rows)}개 중 {len(out)}개를 초안으로 돌렸어요'})
        return out

    app.extensions['soboru_writer'] = {'kosis_facts': kosis_facts, 'recheck': recheck, 'proofread': proofread, 'generate': generate, 'daily': daily, 'collect': collect, 'kind_ready': kind_ready, 'settings': settings, 'save_settings': save_settings, 'check_text': check_text, 'chat': chat}
    S.writer_daily = daily


def main(argv):
    """서버 예약 작업: python -m soboru_writer [--kind 종류] [--dry] [--recheck 일수] [--kosis 검색어]. --kosis는 통계청 연결 확인, --recheck는 게시된 글을 다시 검사해 걸린 글을 초안으로, --dry는 자료만 모아 보여 줌(AI·저장 없음)."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import app as site
    import soboru_writer as mod  # app.py가 붙인 모듈 (python -m으로 부르면 이 파일은 __main__이라 Skip이 다른 클래스)
    Skip = mod.Skip
    w = site.app.extensions['soboru_writer']
    with site.app.app_context():
        if '--dry' in argv:
            for k in ([argv[argv.index('--kind') + 1]] if '--kind' in argv else dict.fromkeys(ORDER + EXTRA)):
                try: print(k, json.dumps(w['collect'](k), ensure_ascii=False, indent=1)[:3000])
                except Skip as e: print(k, '건너뜀:', e)
            return 0
        if '--kosis' in argv:  # KOSIS 연결 확인: python -m soboru_writer --kosis 외식비
            i = argv.index('--kosis'); q = argv[i + 1] if len(argv) > i + 1 else '외식비'
            print(json.dumps(w['kosis_facts'](q, '생활'), ensure_ascii=False, indent=1)[:4000] or '찾은 통계가 없어요')
            return 0
        if '--recheck' in argv:  # 게시된 글 다시 검사: python -m soboru_writer --recheck [일수]
            i = argv.index('--recheck'); days = int(argv[i + 1]) if len(argv) > i + 1 and argv[i + 1].isdigit() else 7
            got = w['recheck'](days)
            for r in got: print('초안으로', r['id'], r['title'], '·', '; '.join(p.get('pair') or ', '.join(p.get('numbers') or p.get('words') or []) for p in r['problems']))
            print(f'{len(got)}개를 초안으로 돌렸어요')
            return 0
        if '--kind' in argv:
            out = [dict(w['generate'](argv[argv.index('--kind') + 1], 'daily'), kind=argv[argv.index('--kind') + 1])]
        else:
            out = w['daily']()
    for r in out: print(r.get('kind', ''), r['status'], r.get('id', ''), r.get('reason', ''))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
