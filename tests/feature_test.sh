#!/usr/bin/env bash
# 새 기능 시험: 현장 우선 순서, 메뉴 추가·가격 변경, 메뉴별 리뷰, 손님 취소
# 사용법: bash tests/feature_test.sh http://localhost PIN
# 주의: 시험용 메뉴(TestMenuNNNN)를 하나 추가하고 품절로 남긴다. 시연 서버에서는 돌리지 말 것
H=${1:-http://localhost}
PIN=${2:?pin}
TMPF=$(mktemp); trap 'rm -f "$TMPF"' EXIT
pass=0; fail=0
ok(){ if [ "$1" = "$2" ]; then echo "PASS $3"; pass=$((pass+1)); else echo "FAIL $3 (got $1 want $2)"; fail=$((fail+1)); fi; }
J='Content-Type: application/json'
code(){ curl -s -o "$TMPF" -w '%{http_code}' "$@"; }
jget(){ grep -oE "\"$1\":(\"[^\"]*\"|[0-9.]+|null|true|false)" "$TMPF" | head -1 | cut -d: -f2- | tr -d '"'; }

# 모바일 주문 A (토큰)
ok "$(code -X POST -H "$J" --data '{"items":[{"menu_id":1,"qty":1},{"menu_id":3,"qty":1}],"payment_method":"TRANSFER"}' $H/api/orders)" 201 "mobile order"
A_NO=$(jget order_no); A_ID=$(jget id); A_TOK=$(jget order_token)
[ ${#A_TOK} -ge 20 ] && ok 1 1 "order_token issued" || ok 0 1 "order_token issued"
# 현장 주문 B (A 보다 늦게 접수)
ok "$(code -X POST -H "$J" -H "X-Admin-Pin: $PIN" --data '{"items":[{"menu_id":2,"qty":1}],"payment_method":"CARD","paid":true}' $H/api/admin/orders)" 201 "onsite order"
B_NO=$(jget order_no)
grep -q order_token "$TMPF" && ok has none "onsite has no token" || ok none none "onsite has no token"
# 진행 중 목록에서 B(현장)가 A(모바일)보다 앞
code -H "X-Admin-Pin: $PIN" "$H/api/admin/orders?filter=active" >/dev/null
first=$(grep -oE '"order_no":[0-9]+' "$TMPF" | cut -d: -f2 | tr '\n' ' ')
posA=$(echo $first | tr ' ' '\n' | grep -nx "$A_NO" | cut -d: -f1); posB=$(echo $first | tr ' ' '\n' | grep -nx "$B_NO" | cut -d: -f1)
[ "$posB" -lt "$posA" ] && ok 1 1 "onsite before mobile in kitchen order" || ok 0 1 "onsite before mobile ($first)"
grep -q '"priority":"ONSITE"' "$TMPF" && ok 1 1 "priority field" || ok 0 1 "priority field"
# 손님 상태: 내 앞 대기 수
code "$H/api/orders/status?no=$A_NO" >/dev/null; qa=$(jget queue_ahead)
[ "$qa" != "null" ] && [ "$qa" -ge 1 ] && ok 1 1 "queue_ahead=$qa" || ok 0 1 "queue_ahead ($qa)"
# 리뷰: 완료 전 409, 토큰 없이 401
ok "$(code -X POST -H "$J" --data "{\"order_token\":\"$A_TOK\",\"menu_id\":1,\"rating\":5}" $H/api/reviews)" 409 "review before DONE"
ok "$(code -X POST -H "$J" --data '{"order_token":"wrongwrongwrongwrong","menu_id":1,"rating":5}' $H/api/reviews)" 401 "review bad token"
# 결제→조리→완료
code -X POST -H "X-Admin-Pin: $PIN" $H/api/admin/orders/$A_ID/pay >/dev/null
code -X POST -H "$J" -H "X-Admin-Pin: $PIN" --data '{"status":"COOKING"}' $H/api/admin/orders/$A_ID/status >/dev/null
ok "$(code -X POST -H "$J" -H "X-Admin-Pin: $PIN" --data '{"status":"DONE"}' $H/api/admin/orders/$A_ID/status)" 200 "order done"
ok "$(code -H "X-Order-Token: $A_TOK" $H/api/reviews/mine)" 200 "reviews/mine"
ok "$(jget can_review)" true "can_review"
ok "$(code -X POST -H "$J" --data "{\"order_token\":\"$A_TOK\",\"menu_id\":2,\"rating\":5}" $H/api/reviews)" 400 "review menu not in order"
ok "$(code -X POST -H "$J" --data "{\"order_token\":\"$A_TOK\",\"menu_id\":1,\"rating\":6}" $H/api/reviews)" 400 "rating 6 rejected"
ok "$(code -X POST -H "$J" --data "{\"order_token\":\"$A_TOK\",\"menu_id\":1,\"rating\":4,\"comment\":\"<b>\\ub9db\\uc788\\uc5b4\\uc694</b>\"}" $H/api/reviews)" 201 "review created"
ok "$(code -X POST -H "$J" --data "{\"order_token\":\"$A_TOK\",\"menu_id\":1,\"rating\":1}" $H/api/reviews)" 409 "duplicate review"
ok "$(code $H/api/menus/1/reviews)" 200 "menu reviews list"
grep -q '"review_count":[1-9]' "$TMPF" && ok 1 1 "menu review_count" || ok 0 1 "menu review_count"
ok "$(code -H "X-Admin-Pin: $PIN" $H/api/admin/reviews)" 200 "admin reviews"
RV=$(jget id)
ok "$(code -X DELETE $H/api/admin/reviews/$RV)" 401 "delete review needs PIN"
ok "$(code -X DELETE -H "X-Admin-Pin: $PIN" $H/api/admin/reviews/$RV)" 200 "admin delete review"
# 메뉴 추가 / 가격 변경
NAME="TestMenu$RANDOM"
ok "$(code -X POST -H "$J" -H "X-Admin-Pin: $PIN" --data "{\"name\":\"$NAME\",\"price\":3500}" $H/api/admin/menus)" 201 "add menu"
M_ID=$(jget id)
ok "$(code -X POST -H "$J" -H "X-Admin-Pin: $PIN" --data "{\"name\":\"$NAME\",\"price\":3500}" $H/api/admin/menus)" 409 "duplicate menu name"
ok "$(code -X POST -H "$J" -H "X-Admin-Pin: $PIN" --data '{"name":"x","price":-1}' $H/api/admin/menus)" 400 "negative price"
ok "$(code -X POST -H "$J" -H "X-Admin-Pin: $PIN" --data '{"name":"x","price":1234}' $H/api/admin/menus)" 400 "price not 10-unit"
ok "$(code -X POST -H "$J" --data '{"name":"x","price":1000}' $H/api/admin/menus)" 401 "add menu needs PIN"
# 옛 가격 주문 후 가격 변경 → 지난 주문 금액 유지
code -X POST -H "$J" --data "{\"items\":[{\"menu_id\":$M_ID,\"qty\":2}],\"payment_method\":\"CARD\"}" $H/api/orders >/dev/null
C_NO=$(jget order_no); C_TOK=$(jget order_token)
ok "$(code -X PATCH -H "$J" -H "X-Admin-Pin: $PIN" --data '{"price":4500}' $H/api/admin/menus/$M_ID)" 200 "price change"
ok "$(jget price)" 4500 "new price"
code "$H/api/orders/status?no=$C_NO" >/dev/null; ok "$(jget total)" 7000 "old order keeps snapshot price"
# 손님 취소
ok "$(code -X POST -H "$J" --data '{"order_token":"wrongwrongwrongwrong"}' $H/api/orders/cancel)" 401 "cancel bad token"
ok "$(code -X POST -H "$J" --data "{\"order_token\":\"$C_TOK\"}" $H/api/orders/cancel)" 200 "customer cancel"
ok "$(jget status)" CANCELED "status canceled"
ok "$(code -X POST -H "$J" --data "{\"order_token\":\"$C_TOK\"}" $H/api/orders/cancel)" 409 "cancel twice"
ok "$(code -X POST -H "$J" --data "{\"order_token\":\"$A_TOK\"}" $H/api/orders/cancel)" 409 "cancel done order"
code -X POST -H "$J" --data '{"items":[{"menu_id":1,"qty":1}],"payment_method":"CARD"}' $H/api/orders >/dev/null
D_ID=$(jget id); D_TOK=$(jget order_token)
code -X POST -H "X-Admin-Pin: $PIN" $H/api/admin/orders/$D_ID/pay >/dev/null
ok "$(code -X POST -H "$J" --data "{\"order_token\":\"$D_TOK\"}" $H/api/orders/cancel)" 409 "cancel paid order blocked"
code -X POST -H "$J" -H "X-Admin-Pin: $PIN" --data '{"status":"CANCELED"}' $H/api/admin/orders/$D_ID/status >/dev/null
# 테스트 메뉴는 품절 처리(주문 이력이 있어 삭제하지 않음)
code -X PATCH -H "$J" -H "X-Admin-Pin: $PIN" --data '{"sold_out":true}' $H/api/admin/menus/$M_ID >/dev/null
echo "== $pass passed, $fail failed (test menu id $M_ID: $NAME)"
[ $fail -eq 0 ]
