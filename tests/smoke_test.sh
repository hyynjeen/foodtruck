#!/usr/bin/env bash
# 푸드트럭 API 스모크 테스트
#   사용법: bash tests/smoke_test.sh [BASE] [ADMIN_PIN]
#   예)    bash tests/smoke_test.sh http://localhost
#          bash tests/smoke_test.sh http://<EC2-퍼블릭-IP> 1234
# ADMIN_PIN 을 주지 않으면 환경 변수 ADMIN_PIN, 그다음 프로젝트의 .env 에서 읽는다.
# S3 백업 시험은 서버에 S3_BUCKET 이 설정된 경우에만 실행한다.
set -u

BASE="${1:-http://localhost}"
BASE="${BASE%/}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ENV_FILE="$SCRIPT_DIR/../.env"
PIN="${2:-${ADMIN_PIN:-}}"
if [ -z "$PIN" ] && [ -f "$ENV_FILE" ]; then
  PIN="$(grep -E '^ADMIN_PIN=' "$ENV_FILE" | tail -1 | cut -d= -f2- | tr -d '\r"')"
fi
if [ -z "$PIN" ]; then
  echo "ADMIN_PIN 을 알 수 없습니다. 두 번째 인자나 환경 변수로 넘겨 주세요." >&2
  exit 2
fi

PASS=0
FAIL=0
CODE=""
BODY=""

# req METHOD PATH [JSON] [admin]  → CODE, BODY 설정
req() {
  local method="$1" path="$2" data="${3:-}" admin="${4:-}"
  local args=(-s -m 15 -X "$method" -w $'\n%{http_code}')
  [ -n "$data" ] && args+=(-H "Content-Type: application/json" --data "$data")
  [ "$admin" = "admin" ] && args+=(-H "X-Admin-Pin: $PIN")
  [ "$admin" = "badpin" ] && args+=(-H "X-Admin-Pin: wrong-$PIN")
  local out
  out="$(curl "${args[@]}" "$BASE$path" 2>/dev/null)"
  CODE="${out##*$'\n'}"
  BODY="${out%$'\n'*}"
  [ -z "$CODE" ] && CODE="000"
}

# check "설명" 기대코드 [본문에 포함돼야 할 문자열]
check() {
  local name="$1" want="$2" needle="${3:-}"
  if [ "$CODE" = "$want" ] && { [ -z "$needle" ] || printf '%s' "$BODY" | grep -qF -- "$needle"; }; then
    PASS=$((PASS + 1))
    printf 'PASS  %-44s (HTTP %s)\n' "$name" "$CODE"
  else
    FAIL=$((FAIL + 1))
    printf 'FAIL  %-44s (HTTP %s, 기대 %s%s)\n' "$name" "$CODE" "$want" "${needle:+, 포함: $needle}"
    printf '      응답: %.300s\n' "$BODY"
  fi
}

json_num() { printf '%s' "$BODY" | grep -o "\"$1\":[0-9]*" | head -1 | cut -d: -f2; }

echo "== 대상: $BASE"

# 1. 헬스 체크 (DB 연결 포함)
req GET /api/health
check "헬스 체크 status=ok, db=ok" 200 '"db":"ok"'

# 2. 메뉴 조회
req GET /api/menus
check "메뉴 조회" 200 '"menus":'
MENU_ID="$(printf '%s' "$BODY" | grep -o '"id":[0-9]*' | head -1 | cut -d: -f2)"
if [ -z "$MENU_ID" ]; then
  echo "메뉴 ID를 찾을 수 없어 중단합니다."
  exit 1
fi
echo "      시험 메뉴 id=$MENU_ID"

# 운영자 PIN 확인
req GET /api/admin/config "" badpin
check "틀린 PIN → 401" 401
req GET /api/admin/config "" admin
check "운영자 PIN 확인" 200 '"ok":true'
S3_ON=0
printf '%s' "$BODY" | grep -qF '"s3_enabled":true' && S3_ON=1

# 시험 메뉴를 판매 중으로 맞추고, 끝나면 원래대로(판매 중) 복구
req PATCH "/api/admin/menus/$MENU_ID" '{"sold_out":false}' admin
check "시험 준비: 메뉴 판매 중" 200 '"sold_out":false'
trap 'curl -s -m 10 -X PATCH -H "Content-Type: application/json" -H "X-Admin-Pin: $PIN" --data "{\"sold_out\":false}" "$BASE/api/admin/menus/$MENU_ID" >/dev/null' EXIT

# 3. 모바일 주문
req POST /api/orders "{\"items\":[{\"menu_id\":$MENU_ID,\"qty\":2}],\"payment_method\":\"CARD\",\"customer_note\":\"smoke test\"}"
check "모바일 주문 접수" 201 '"channel":"MOBILE"'
ORDER_ID="$(json_num id)"
ORDER_NO="$(json_num order_no)"
echo "      주문 id=$ORDER_ID, 번호=$ORDER_NO"

# 입력 검증
req POST /api/orders '{"items":[],"payment_method":"CARD"}'
check "빈 주문 → 400" 400
req POST /api/orders "{\"items\":[{\"menu_id\":$MENU_ID,\"qty\":11}],\"payment_method\":\"CARD\"}"
check "수량 11개 → 400" 400
req POST /api/orders '{"items":[{"menu_id":999999,"qty":1}],"payment_method":"CARD"}'
check "없는 메뉴 → 400" 400

# 4. 품절 처리 후 주문 거부
req PATCH "/api/admin/menus/$MENU_ID" '{"sold_out":true}' admin
check "품절 처리" 200 '"sold_out":true'
req POST /api/orders "{\"items\":[{\"menu_id\":$MENU_ID,\"qty\":1}],\"payment_method\":\"TRANSFER\"}"
check "품절 메뉴 주문 → 409" 409 "품절된 메뉴"
req PATCH "/api/admin/menus/$MENU_ID" '{"sold_out":false}' admin
check "판매 재개" 200 '"sold_out":false'

# 5. 결제 확인 전 조리 시작 거부 → 결제 확인
req POST "/api/admin/orders/$ORDER_ID/status" '{"status":"COOKING"}' admin
check "결제 전 조리 시작 → 409" 409
req POST "/api/admin/orders/$ORDER_ID/pay" "" admin
check "결제 확인" 200 '"payment_status":"PAID"'

# 6. 상태 변경 (순서 규칙)
req POST "/api/admin/orders/$ORDER_ID/status" '{"status":"DONE"}' admin
check "접수 → 완료 건너뛰기 → 409" 409
req POST "/api/admin/orders/$ORDER_ID/status" '{"status":"COOKING"}' admin
check "접수 → 조리 중" 200 '"status":"COOKING"'
req POST "/api/admin/orders/$ORDER_ID/status" '{"status":"RECEIVED"}' admin
check "조리 중 → 접수 역행 → 409" 409
req POST "/api/admin/orders/$ORDER_ID/status" '{"status":"DONE"}' admin
check "조리 중 → 완료" 200 '"status":"DONE"'

# 7. 손님 상태 조회
req GET "/api/orders/status?no=$ORDER_NO"
check "손님 상태 조회 (완료)" 200 '"status":"DONE"'
req GET "/api/orders/status?no=999999"
check "없는 주문 번호 → 404" 404

# 8. 내역 조회
TODAY="$(TZ=Asia/Seoul date +%F 2>/dev/null || date +%F)"
req GET "/api/admin/history?date=$TODAY" "" admin
check "오늘 내역 조회" 200 "\"order_no\":$ORDER_NO"
req GET "/api/admin/history.csv?date=$TODAY" "" admin
check "내역 CSV 다운로드" 200
req GET "/api/admin/history" "" ""
check "PIN 없이 내역 → 401" 401

# 9. S3 백업 (S3_BUCKET 설정 시에만)
if [ "$S3_ON" = "1" ]; then
  req POST /api/admin/backup "{\"date\":\"$TODAY\"}" admin
  check "S3 백업 업로드" 201 "$TODAY/orders.json"
  req GET /api/admin/backups "" admin
  check "S3 백업 목록 + presigned URL" 200 "$TODAY/orders.csv"
else
  echo "SKIP  S3 백업 시험 (서버에 S3_BUCKET 미설정)"
  req GET /api/admin/backups "" admin
  check "S3 미설정 표시" 200 '"enabled":false'
fi

echo "== 결과: PASS $PASS / FAIL $FAIL"
[ "$FAIL" -eq 0 ]
