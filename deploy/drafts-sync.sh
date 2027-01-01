#!/usr/bin/env bash
# 기사 초안 받기 (운영자 2027-01-01: 기사 스레드가 매일 쓰는 컷 기사를 배포 없이 관리자 > 기사 초안에).
# 저장소 drafts 브랜치의 content/drafts/*.json 을 /var/lib/soboru-drafts 로 가져옴. 관리자 기사 초안 화면이 새 key만 넣음 (article_drafts.py).
# update.sh 가 매시 정각 cron(/etc/cron.d/soboru-drafts)으로 설치. 손으로: sudo bash /opt/soboru/app/deploy/drafts-sync.sh
set -uo pipefail
APP=/opt/soboru/app; OUT=/var/lib/soboru-drafts
git -C $APP fetch -q origin +refs/heads/drafts:refs/remotes/origin/drafts 2>/dev/null || exit 0  # drafts 브랜치가 아직 없으면 조용히 끝
mkdir -p $OUT
TMP="$(mktemp -d)"
if git -C $APP archive refs/remotes/origin/drafts content/drafts 2>/dev/null | tar -x -C "$TMP" 2>/dev/null; then
  find "$TMP/content/drafts" -maxdepth 1 -name '*.json' -exec cp -f {} $OUT/ \;
fi
rm -rf "$TMP"
chmod -R u+rwX,go+rX $OUT
