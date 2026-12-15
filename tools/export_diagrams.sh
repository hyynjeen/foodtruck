#!/usr/bin/env bash
# web/architecture.html 의 인라인 SVG 구성도를 독립 이미지 파일로 내보낸다.
#   bash tools/export_diagrams.sh
# 결과: web/img/architecture-current.svg/.png, web/img/architecture-scale.svg/.png
# PNG 는 Chrome 또는 Edge 의 headless 스크린샷으로 만든다(없으면 SVG 만 생성).
set -euo pipefail
cd "$(dirname "$0")/.."
SRC=web/architecture.html
OUT=web/img
mkdir -p "$OUT"

# 페이지 <head> 의 ".diagram .xxx { ... }" 규칙을 SVG 안 <style> 로 옮긴다
STYLE="$(grep -E '^\s*\.diagram \.' "$SRC" | sed -E 's/^\s*\.diagram //')"

names=(current scale)
for i in 1 2; do
  name="${names[$((i - 1))]}"
  svg="$OUT/architecture-$name.svg"
  # i 번째 <svg class="diagram" ...> ~ </svg> 블록 추출
  body="$(awk -v n="$i" '
    /<svg class="diagram"/ { c++ }
    c == n && !done { print; if (/<\/svg>/) done = 1 }
  ' "$SRC")"
  # 여는 태그(여러 줄)를 독립 SVG 용으로 교체
  body="$(printf '%s\n' "$body" | awk '
    !opened && /<svg / { skipping = 1 }
    skipping { if (/>/) { skipping = 0; opened = 1 } ; next }
    { print }
  ')"
  {
    echo '<?xml version="1.0" encoding="UTF-8"?>'
    echo '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 600" width="1000" height="600">'
    echo '  <style>'
    echo '    svg { font-family: "Malgun Gothic", "Apple SD Gothic Neo", "Noto Sans KR", "Noto Sans CJK KR", sans-serif; }'
    printf '%s\n' "$STYLE" | sed 's/^/    /'
    echo '  </style>'
    echo '  <rect width="1000" height="600" fill="#ffffff"/>'
    printf '%s\n' "$body"
  } > "$svg"
  echo "SVG  $svg"
done

BROWSER=""
for b in "/c/Program Files/Google/Chrome/Application/chrome.exe" \
         "/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe" \
         "$(command -v google-chrome || true)" "$(command -v chromium || true)"; do
  [ -n "$b" ] && [ -x "$b" ] && BROWSER="$b" && break
done
if [ -z "$BROWSER" ]; then
  echo "Chrome/Edge 가 없어 PNG 는 만들지 않았습니다."
  exit 0
fi

to_url() {  # Git Bash 경로 → file:/// URL
  local p
  p="$(cd "$(dirname "$1")" && pwd -W 2>/dev/null || pwd)/$(basename "$1")"
  echo "file:///${p#/}"
}
for name in "${names[@]}"; do
  svg="$OUT/architecture-$name.svg"
  png="$OUT/architecture-$name.png"
  png_abs="$(cd "$OUT" && (pwd -W 2>/dev/null || pwd))/architecture-$name.png"
  "$BROWSER" --headless=new --disable-gpu --hide-scrollbars --force-device-scale-factor=2 \
    --window-size=1000,600 --screenshot="$png_abs" "$(to_url "$svg")" >/dev/null 2>&1 || true
  [ -s "$png" ] && echo "PNG  $png" || echo "PNG 생성 실패: $png"
done
