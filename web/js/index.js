// 손님 주문 화면 (휴대폰에서는 앱처럼: 하단 탭 + 장바구니 바)
const MAX_QTY = 10;
let menus = [];
let full = false; // 진행 중 주문이 상한(25건)에 도달하면 주문 불가
const cart = {}; // menu_id -> qty

const $ = (id) => document.getElementById(id);

// 메뉴 탭 상단: 오늘 주문이 있으면 "내 주문" 바로가기
function renderRecentBanner() {
  const n = todaysOrders().length;
  $("recent").classList.toggle("hidden", n === 0);
  $("recent-count").textContent = n;
}

function renderMenus() {
  if (!menus.length) {
    $("menu").innerHTML = '<p class="muted">등록된 메뉴가 없습니다.</p>';
    return;
  }
  $("menu").innerHTML = menus.map((m) => {
    const qty = cart[m.id] || 0;
    // 사진이 없거나 불러오지 못하면 회색 자리 표시(🍢)만 남는다
    const img = m.image_url
      ? `<img src="${esc(m.image_url)}" alt="${esc(m.name)} 사진" loading="lazy" onerror="this.remove()">`
      : "";
    return `
      <div class="menu-item ${m.sold_out ? "soldout" : ""} ${qty ? "picked" : ""}">
        <div class="menu-photo">${img}${m.sold_out ? '<span class="soldout-cover">품절</span>' : ""}</div>
        <div class="menu-info">
          <div class="menu-name">${esc(m.name)}</div>
          <div class="menu-price">${won(m.price)}</div>
          <button type="button" class="menu-rating" data-review="${m.id}">
            ${m.review_count ? `<span class="stars">★</span> ${m.avg_rating.toFixed(1)} <span class="muted">(${m.review_count})</span>` : '<span class="muted">리뷰 없음</span>'}
          </button>
        </div>
        <div class="qty">
          <button type="button" data-id="${m.id}" data-d="-1" aria-label="${esc(m.name)} 빼기"
            ${m.sold_out || qty === 0 ? "disabled" : ""}>−</button>
          <span class="n">${qty}</span>
          <button type="button" data-id="${m.id}" data-d="1" aria-label="${esc(m.name)} 담기"
            ${m.sold_out || qty >= MAX_QTY ? "disabled" : ""}>+</button>
        </div>
      </div>`;
  }).join("");
  updateTotal();
}

function updateTotal() {
  let total = 0, count = 0;
  for (const m of menus) {
    const q = cart[m.id] || 0;
    total += q * m.price;
    count += q;
  }
  $("total").textContent = won(total);
  $("submit").disabled = count === 0 || full;
  $("submit").textContent = full ? "지금은 주문을 받지 않아요"
    : count ? `${count}개 주문하기 · ${won(total)}` : "메뉴를 담아 주세요";
  $("cb-submit").disabled = full;
  $("cb-submit").textContent = full ? "주문 마감" : "주문하기";
  // 휴대폰 하단 장바구니 바
  $("cartbar").classList.toggle("hidden", count === 0);
  $("cb-count").textContent = `${count}개`;
  $("cb-total").textContent = won(total);
}

// 주문 상한 안내: 앱 주문 자리(12건)가 다 차면 배너 + 주문 버튼 비활성
// (현장 주문은 자리가 따로 있어 트럭 앞에서는 계속 주문할 수 있다)
function renderCapacity(cap) {
  const m = cap && cap.MOBILE;
  full = !!m && !m.open;
  $("busy").classList.toggle("hidden", !full);
  if (full) {
    const onsiteOpen = cap.ONSITE && cap.ONSITE.open;
    $("busy").innerHTML =
      `<b>⏳ 지금은 앱 주문이 많아 잠시 앱 주문을 받지 않아요</b><br>` +
      `<span class="small">진행 중인 앱 주문 ${m.active}건 / 최대 ${m.max}건 · 줄어들면 자동으로 다시 열려요` +
      `${onsiteOpen ? "<br>급하시면 <b>트럭 앞에서 직접 주문</b>할 수 있어요" : ""}</span>`;
  }
}

async function loadMenus() {
  try {
    const data = await api("/api/menus");
    menus = data.menus;
    renderCapacity(data.capacity);
    // 품절된 메뉴는 장바구니에서 제거
    for (const m of menus) if (m.sold_out && cart[m.id]) delete cart[m.id];
    renderMenus();
  } catch (e) {
    showAlert($("msg"), "error", e.message);
  }
}

$("menu").addEventListener("click", (ev) => {
  const rv = ev.target.closest("button[data-review]");
  if (rv) return openReviews(Number(rv.dataset.review));
  const btn = ev.target.closest("button[data-id]");
  if (!btn) return;
  const id = Number(btn.dataset.id);
  const next = Math.min(MAX_QTY, Math.max(0, (cart[id] || 0) + Number(btn.dataset.d)));
  if (next === 0) delete cart[id]; else cart[id] = next;
  renderMenus();
});

// 장바구니 바: 결제 수단을 아직 안 보고 왔으면 결제 영역으로 이동, 본 뒤에는 바로 주문
$("cb-submit").addEventListener("click", () => {
  if (full) return;
  const pay = $("pay-card");
  const rect = pay.getBoundingClientRect();
  if (rect.top > window.innerHeight - 120) {
    pay.scrollIntoView({ behavior: "smooth", block: "start" });
  } else {
    $("submit").click();
  }
});

$("submit").addEventListener("click", async () => {
  hideAlert($("msg"));
  const items = Object.entries(cart).map(([id, qty]) => ({ menu_id: Number(id), qty }));
  if (!items.length) return;
  const method = document.querySelector('input[name="pay"]:checked').value;
  $("submit").disabled = true;
  $("cb-submit").disabled = true;
  try {
    const { order } = await api("/api/orders", {
      method: "POST",
      body: { items, payment_method: method, customer_note: $("note").value },
    });
    saveOrder(order);
    for (const k of Object.keys(cart)) delete cart[k];
    $("note").value = "";
    $("done-no").textContent = order.order_no;
    $("done-owner").innerHTML =
      `결제할 때 이 화면을 사장님께 보여 주세요<br>주문 번호 <b>${order.order_no}</b> · ` +
      `<b>${won(order.total)}</b> · ${LABEL.method[order.payment_method]}`;
    $("done-receipt").innerHTML = receiptHtml(order);
    $("done-pay").innerHTML = payGuide(order) +
      " 결제 확인 후 조리를 시작합니다. 이 내역은 아래 <b>내 주문</b> 탭에서 다시 볼 수 있습니다.";
    $("done-status-link").href = `/status.html?no=${order.order_no}`;
    $("order-form").classList.add("hidden");
    $("done").classList.remove("hidden");
    window.scrollTo(0, 0);
  } catch (e) {
    showAlert($("msg"), "error", e.message);
    window.scrollTo(0, 0);
    if (e.status === 409 || e.status === 400) await loadMenus(); // 품절 등 최신 메뉴로 갱신
  } finally {
    $("cb-submit").disabled = false;
    updateTotal();
    renderRecentBanner();
  }
});

// 메뉴별 리뷰 보기(바텀 시트)
async function openReviews(menuId) {
  $("sheet-body").innerHTML = '<p class="muted">불러오는 중…</p>';
  $("sheet").classList.remove("hidden");
  try {
    const { menu, reviews } = await api(`/api/menus/${menuId}/reviews`);
    $("sheet-title").textContent = `${menu.name} 리뷰`;
    $("sheet-body").innerHTML = `
      <div class="rv-summary">
        <span class="stars big">${menu.review_count ? starsText(menu.avg_rating) : "☆☆☆☆☆"}</span>
        <b>${menu.review_count ? menu.avg_rating.toFixed(1) : "-"}</b>
        <span class="muted">리뷰 ${menu.review_count}개</span>
      </div>
      ${reviews.length ? reviews.map((r) => `
        <div class="rv-item">
          <div><span class="stars">${starsText(r.rating)}</span> <span class="muted small">${esc(r.date)}</span></div>
          ${r.comment ? `<div>${esc(r.comment)}</div>` : ""}
        </div>`).join("") : '<p class="muted">아직 리뷰가 없습니다. 음식을 받은 뒤 <b>내 주문</b> 탭에서 첫 리뷰를 남겨 주세요!</p>'}`;
  } catch (e) {
    $("sheet-body").innerHTML = `<div class="alert error">${esc(e.message)}</div>`;
  }
}
$("sheet-close").addEventListener("click", () => $("sheet").classList.add("hidden"));
$("sheet").addEventListener("click", (ev) => { if (ev.target === $("sheet")) $("sheet").classList.add("hidden"); });

$("again").addEventListener("click", () => {
  $("done").classList.add("hidden");
  $("order-form").classList.remove("hidden");
  loadMenus();
});

renderRecentBanner();
loadMenus();
setInterval(loadMenus, 10000); // 품절·주문 마감 상태 주기적 반영
