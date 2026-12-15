// 손님 주문 화면
const MAX_QTY = 10;
const STORE_KEY = "foodtruck_orders";
let menus = [];
const cart = {}; // menu_id -> qty

const $ = (id) => document.getElementById(id);

function savedOrders() {
  try { return JSON.parse(localStorage.getItem(STORE_KEY)) || []; } catch (e) { return []; }
}

function saveOrder(order) {
  const today = todayKST();
  const list = savedOrders().filter((o) => o.date === today); // 지난 날짜는 정리
  list.push({ no: order.order_no, date: order.business_date || today });
  localStorage.setItem(STORE_KEY, JSON.stringify(list.slice(-10)));
}

function renderRecent() {
  const today = todayKST();
  const list = savedOrders().filter((o) => o.date === today);
  $("recent").classList.toggle("hidden", list.length === 0);
  $("recent-list").innerHTML = list
    .map((o) => `<a class="btn sm" href="/status.html?no=${o.no}">#${o.no} 상태 보기</a>`)
    .join("");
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
  $("submit").disabled = count === 0;
  $("submit").textContent = count ? `${count}개 주문하기 · ${won(total)}` : "메뉴를 담아 주세요";
}

async function loadMenus() {
  try {
    const data = await api("/api/menus");
    menus = data.menus;
    // 품절된 메뉴는 장바구니에서 제거
    for (const m of menus) if (m.sold_out && cart[m.id]) delete cart[m.id];
    renderMenus();
  } catch (e) {
    showAlert($("msg"), "error", e.message);
  }
}

$("menu").addEventListener("click", (ev) => {
  const btn = ev.target.closest("button[data-id]");
  if (!btn) return;
  const id = Number(btn.dataset.id);
  const next = Math.min(MAX_QTY, Math.max(0, (cart[id] || 0) + Number(btn.dataset.d)));
  if (next === 0) delete cart[id]; else cart[id] = next;
  renderMenus();
});

$("submit").addEventListener("click", async () => {
  hideAlert($("msg"));
  const items = Object.entries(cart).map(([id, qty]) => ({ menu_id: Number(id), qty }));
  if (!items.length) return;
  const method = document.querySelector('input[name="pay"]:checked').value;
  $("submit").disabled = true;
  try {
    const { order } = await api("/api/orders", {
      method: "POST",
      body: { items, payment_method: method, customer_note: $("note").value },
    });
    saveOrder(order);
    for (const k of Object.keys(cart)) delete cart[k];
    $("note").value = "";
    $("done-no").textContent = order.order_no;
    $("done-items").textContent = `${itemsText(order.items)} · ${won(order.total)}`;
    $("done-pay").innerHTML =
      `<b>${LABEL.method[order.payment_method]}</b> 결제를 선택하셨습니다. 트럭 앞 POS에서 주문 번호 ` +
      `<b>${order.order_no}번</b>을 말씀하고 결제해 주세요. 결제 확인 후 조리를 시작합니다.`;
    $("done-status-link").href = `/status.html?no=${order.order_no}`;
    $("order-form").classList.add("hidden");
    $("done").classList.remove("hidden");
    window.scrollTo(0, 0);
  } catch (e) {
    showAlert($("msg"), "error", e.message);
    window.scrollTo(0, 0);
    if (e.status === 409 || e.status === 400) await loadMenus(); // 품절 등 최신 메뉴로 갱신
  } finally {
    updateTotal();
  }
});

$("again").addEventListener("click", () => {
  $("done").classList.add("hidden");
  $("order-form").classList.remove("hidden");
  renderRecent();
  loadMenus();
});

renderRecent();
loadMenus();
setInterval(loadMenus, 15000); // 품절 상태 주기적 반영
