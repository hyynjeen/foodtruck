// 운영자 화면
const $ = (id) => document.getElementById(id);
const PIN_KEY = "foodtruck_admin_pin";
let pin = sessionStorage.getItem(PIN_KEY) || "";
let menus = [];
let s3 = { enabled: false };
const onsiteCart = {}; // menu_id -> qty
let filter = "active";
let pollTimer = null;
let busy = false;
let full = false; // 진행 중 주문 상한 도달

// ---------------------------------------------------------------- 인증
function adminApi(path, opts = {}) {
  return api(path, { ...opts, headers: { ...(opts.headers || {}), "X-Admin-Pin": pin } }).catch((e) => {
    if (e.status === 401) lock("PIN이 올바르지 않거나 변경되었습니다. 다시 입력해 주세요.");
    throw e;
  });
}

function lock(message) {
  pin = "";
  sessionStorage.removeItem(PIN_KEY);
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = null;
  $("app").classList.add("hidden");
  $("logout").classList.add("hidden");
  $("pin-screen").classList.remove("hidden");
  if (message) showAlert($("pin-msg"), "error", message);
  $("pin").value = "";
  $("pin").focus();
}

async function unlock() {
  const info = await adminApi("/api/admin/config");
  s3 = { enabled: info.s3_enabled, bucket: info.s3_bucket };
  sessionStorage.setItem(PIN_KEY, pin);
  $("pin-screen").classList.add("hidden");
  $("app").classList.remove("hidden");
  $("logout").classList.remove("hidden");
  hideAlert($("pin-msg"));
  renderS3State();
  await loadMenus();
  await loadOrders();
  pollTimer = setInterval(loadOrders, 5000);
}

$("pin-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  pin = $("pin").value.trim();
  try { await unlock(); } catch (e) { if (e.status !== 401) showAlert($("pin-msg"), "error", e.message); }
});
$("logout").addEventListener("click", (ev) => { ev.preventDefault(); lock(); });

// ---------------------------------------------------------------- 탭
document.querySelectorAll(".tabs[role=tablist] button").forEach((b) => {
  b.addEventListener("click", () => {
    document.querySelectorAll(".tabs[role=tablist] button").forEach((x) => x.classList.toggle("active", x === b));
    for (const t of ["orders", "menus", "history"]) $(`tab-${t}`).classList.toggle("hidden", t !== b.dataset.tab);
    hideAlert($("msg"));
    if (b.dataset.tab === "menus") { loadMenus(); loadReviews(); }
    if (b.dataset.tab === "history") { loadHistory(); loadBackups(); }
  });
});

function flash(type, text) {
  showAlert($("msg"), type, text);
  clearTimeout(flash.t);
  flash.t = setTimeout(() => hideAlert($("msg")), 4000);
}

// ---------------------------------------------------------------- 메뉴
async function loadMenus() {
  const data = await adminApi("/api/admin/menus");
  menus = data.menus;
  for (const m of menus) if (m.sold_out) delete onsiteCart[m.id];
  renderQuickMenu();
  renderMenuAdmin();
}

function renderQuickMenu() {
  $("quick-menu").innerHTML = menus.map((m) => `
    <button class="btn quick" data-id="${m.id}" ${m.sold_out ? "disabled" : ""}>
      ${m.image_url ? `<img src="${esc(m.image_url)}" alt="" loading="lazy" onerror="this.remove()">` : ""}
      ${esc(m.name)}<span class="p">${m.sold_out ? "품절" : won(m.price)}</span>
    </button>`).join("");
  renderOnsiteCart();
}

function renderOnsiteCart() {
  const lines = menus.filter((m) => onsiteCart[m.id]);
  $("onsite-cart").innerHTML = lines.length
    ? lines.map((m) => `
      <div class="cart-line">
        <span class="name">${esc(m.name)}</span>
        <div class="qty">
          <button data-id="${m.id}" data-d="-1" aria-label="빼기">−</button>
          <span class="n">${onsiteCart[m.id]}</span>
          <button data-id="${m.id}" data-d="1" aria-label="더하기" ${onsiteCart[m.id] >= 10 ? "disabled" : ""}>+</button>
        </div>
        <span style="min-width:70px;text-align:right">${won(m.price * onsiteCart[m.id])}</span>
      </div>`).join("")
    : '<p class="muted small">메뉴 버튼을 눌러 담으세요.</p>';
  const total = lines.reduce((s, m) => s + m.price * onsiteCart[m.id], 0);
  $("onsite-total").textContent = won(total);
  $("onsite-submit").disabled = lines.length === 0 || full;
}

function changeOnsite(id, d) {
  const next = Math.min(10, Math.max(0, (onsiteCart[id] || 0) + d));
  if (next === 0) delete onsiteCart[id]; else onsiteCart[id] = next;
  $("onsite-result").classList.add("hidden");
  renderOnsiteCart();
}

$("quick-menu").addEventListener("click", (ev) => {
  const b = ev.target.closest("button[data-id]");
  if (b) changeOnsite(Number(b.dataset.id), 1);
});
$("onsite-cart").addEventListener("click", (ev) => {
  const b = ev.target.closest("button[data-id]");
  if (b) changeOnsite(Number(b.dataset.id), Number(b.dataset.d));
});

$("onsite-submit").addEventListener("click", async () => {
  const items = Object.entries(onsiteCart).map(([id, qty]) => ({ menu_id: Number(id), qty }));
  if (!items.length) return;
  $("onsite-submit").disabled = true;
  try {
    const { order } = await adminApi("/api/admin/orders", {
      method: "POST",
      body: {
        items,
        payment_method: document.querySelector('input[name="onsite-pay"]:checked').value,
        paid: $("onsite-paid").checked,
      },
    });
    for (const k of Object.keys(onsiteCart)) delete onsiteCart[k];
    $("onsite-paid").checked = false;
    $("onsite-no").textContent = order.order_no;
    $("onsite-result").classList.remove("hidden");
    renderOnsiteCart();
    await loadOrders();
  } catch (e) {
    flash("error", e.message);
    if (e.status === 409) await loadMenus();
    renderOnsiteCart();
  }
});

function renderMenuAdmin() {
  $("menu-admin").innerHTML = menus.map((m) => `
    <div class="m">
      <div>${m.image_url ? `<img class="thumb-sm" src="${esc(m.image_url)}" alt="" onerror="this.remove()">` : ""}<b>${esc(m.name)}</b>
        <span class="muted">${won(m.price)}</span>
        ${m.sold_out ? '<span class="soldout-tag">품절</span>' : ""}
        <span class="small">${m.review_count ? `<span class="stars">★</span> ${m.avg_rating.toFixed(1)} (${m.review_count})` : '<span class="muted">리뷰 없음</span>'}</span></div>
      <div class="row">
        <input type="text" id="name-${m.id}" value="${esc(m.name)}" maxlength="20" aria-label="메뉴 이름" style="flex:2">
        <input type="number" id="price-${m.id}" value="${m.price}" min="0" max="1000000" step="10" aria-label="가격" style="flex:1">
        <button class="btn sm" data-act="edit" data-id="${m.id}">이름·가격 저장</button>
      </div>
      <div class="row">
        <input type="text" id="img-${m.id}" value="${esc(m.image_url || "")}" placeholder="/img/menu/파일.jpg 또는 https://..." style="flex:1">
        <button class="btn sm" data-act="img" data-id="${m.id}">이미지 저장</button>
      </div>
      <button class="btn ${m.sold_out ? "ok" : "danger"}" data-act="sold" data-id="${m.id}" data-v="${!m.sold_out}">
        ${m.sold_out ? "판매 재개" : "품절 처리"}
      </button>
    </div>`).join("");
}

$("menu-admin").addEventListener("click", async (ev) => {
  const b = ev.target.closest("button[data-act]");
  if (!b) return;
  const id = Number(b.dataset.id);
  const body = b.dataset.act === "sold"
    ? { sold_out: b.dataset.v === "true" }
    : b.dataset.act === "edit"
      ? { name: $(`name-${id}`).value.trim(), price: Number($(`price-${id}`).value) }
      : { image_url: $(`img-${id}`).value.trim() };
  const before = menus.find((m) => m.id === id);
  b.disabled = true;
  try {
    const { menu } = await adminApi(`/api/admin/menus/${id}`, { method: "PATCH", body });
    flash("success", b.dataset.act === "sold"
      ? `${menu.name}: ${menu.sold_out ? "품절 처리" : "판매 재개"}`
      : b.dataset.act === "edit"
        ? `${menu.name}: ${won(before ? before.price : menu.price)} → ${won(menu.price)} 저장`
        : `${menu.name}: 이미지 ${menu.image_url ? "저장" : "삭제"}`);
    await loadMenus();
  } catch (e) {
    flash("error", e.message);
    b.disabled = false;
  }
});

$("menu-add").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const body = { name: $("add-name").value.trim(), price: Number($("add-price").value) };
  if ($("add-img").value.trim()) body.image_url = $("add-img").value.trim();
  try {
    const { menu } = await adminApi("/api/admin/menus", { method: "POST", body });
    flash("success", `메뉴 추가: ${menu.name} ${won(menu.price)}`);
    ev.target.reset();
    await loadMenus();
  } catch (e) {
    flash("error", e.message);
  }
});

async function loadReviews() {
  try {
    const { reviews } = await adminApi("/api/admin/reviews");
    $("rv-list").innerHTML = reviews.length
      ? `<div class="table-wrap"><table>
          <thead><tr><th>메뉴</th><th>별점</th><th>내용</th><th>주문</th><th>작성</th><th></th></tr></thead>
          <tbody>${reviews.map((r) => `
            <tr><td><b>${esc(r.menu_name)}</b></td>
              <td class="stars">${starsText(r.rating)}</td>
              <td>${esc(r.comment || "")}</td>
              <td>${esc(r.business_date.slice(5))} #${r.order_no}</td>
              <td>${esc(r.created_at.slice(5, 16))}</td>
              <td><button class="btn danger sm" data-rv="${r.id}">삭제</button></td></tr>`).join("")}
          </tbody></table></div>`
      : '<p class="muted">아직 리뷰가 없습니다.</p>';
  } catch (e) {
    if (e.status !== 401) $("rv-list").innerHTML = `<div class="alert error">${esc(e.message)}</div>`;
  }
}
$("rv-load").addEventListener("click", loadReviews);
$("rv-list").addEventListener("click", async (ev) => {
  const b = ev.target.closest("button[data-rv]");
  if (!b || !confirm("이 리뷰를 삭제할까요?")) return;
  try {
    await adminApi(`/api/admin/reviews/${b.dataset.rv}`, { method: "DELETE" });
    flash("success", "리뷰를 삭제했습니다");
    await Promise.all([loadReviews(), loadMenus()]);
  } catch (e) {
    flash("error", e.message);
  }
});

// ---------------------------------------------------------------- 주문 목록
async function loadOrders() {
  if (busy) return;
  try {
    const data = await adminApi(`/api/admin/orders?filter=${filter}`);
    renderOrders(data.orders);
    renderCapacity(data.capacity);
    $("last-refresh").textContent = new Date().toLocaleTimeString("ko-KR");
  } catch (e) {
    if (e.status !== 401) flash("error", e.message);
  }
}

// 진행 중 주문 자리: 현장 12 + 앱 12 = 24 (주문 번호는 함께 사용)
function renderCapacity(cap) {
  if (!cap || !cap.ONSITE) return;
  full = !cap.ONSITE.open; // 현장 자리가 다 차면 현장 주문 접수 버튼을 막는다
  const bar = (label, c) => {
    const pct = Math.min(100, Math.round((c.active / c.max) * 100));
    const cls = !c.open ? "full" : c.active >= c.max - 2 ? "near" : "";
    return `<div class="cap-line ${cls}"><span>${label} <b>${c.active}</b> / ${c.max}</span>
      <span class="cap-bar"><span style="width:${pct}%"></span></span>
      <span class="small">${!c.open ? "마감" : c.active >= c.max - 2 ? "곧 마감" : "받는 중"}</span></div>`;
  };
  $("cap-line").innerHTML =
    `<div class="small muted" style="margin-bottom:4px">진행 중 주문 ${cap.active} / ${cap.max}건 (채널별 상한, 주문 번호는 공통)</div>` +
    bar("현장", cap.ONSITE) + bar("앱", cap.MOBILE);
  $("onsite-full").classList.toggle("hidden", !full);
  if (full) {
    $("onsite-full").textContent = `현장 주문 ${cap.ONSITE.max}건이 진행 중이라 새 현장 주문을 받을 수 없습니다. 완료·취소로 줄어들면 다시 열립니다.`;
  }
  renderOnsiteCart();
}

function orderActions(o) {
  const btns = [];
  const live = o.status === "RECEIVED" || o.status === "COOKING";
  if (o.payment_status === "UNPAID" && o.status !== "CANCELED") {
    btns.push(`<button class="btn ok sm" data-act="pay" data-id="${o.id}">결제 확인 · ${LABEL.method[o.payment_method]} ${won(o.total)}</button>`);
  }
  if (o.status === "RECEIVED") {
    const unpaid = o.payment_status !== "PAID";
    btns.push(`<button class="btn primary sm" data-act="status" data-to="COOKING" data-id="${o.id}" ${unpaid ? "disabled" : ""}>조리 시작</button>`);
    if (unpaid) btns.push('<span class="hint">결제 확인 후 조리 가능</span>');
  }
  if (o.status === "COOKING") {
    btns.push(`<button class="btn primary sm" data-act="status" data-to="DONE" data-id="${o.id}">완료 (픽업 호출)</button>`);
  }
  if (live) {
    btns.push(`<button class="btn danger sm" data-act="status" data-to="CANCELED" data-id="${o.id}" data-no="${o.order_no}">취소</button>`);
  }
  return btns.join("");
}

function renderOrders(orders) {
  $("order-count").textContent = `(${orders.length}건)`;
  if (!orders.length) {
    $("orders").innerHTML = '<p class="muted">표시할 주문이 없습니다.</p>';
    return;
  }
  $("orders").innerHTML = orders.map((o) => {
    const attention = o.payment_status === "PAID" && (o.status === "RECEIVED" || o.status === "COOKING");
    return `
      <article class="order st-${o.status} ${attention ? "attention" : ""}">
        <div class="order-head">
          <span class="order-no">#${o.order_no}</span>
          <span class="badge ${o.channel === "ONSITE" ? "onsite" : "mobile"}">${LABEL.channel[o.channel]}</span>
          ${o.priority === "ONSITE" && o.status === "RECEIVED" ? '<span class="badge onsite">현장 우선</span>' : ""}
          ${o.priority === "AGED" && o.status === "RECEIVED" ? '<span class="badge aged">결제 후 15분+ 우선</span>' : ""}
          <span class="badge ${o.payment_status === "PAID" ? "paid" : "unpaid"}">${LABEL.pay[o.payment_status]} · ${LABEL.method[o.payment_method]}</span>
          <span class="badge st-${o.status}">${LABEL.status[o.status]}</span>
          <span class="spacer"></span>
          <span class="muted small">접수 ${o.created_at.slice(11, 16)}${o.paid_at ? ` · 결제 ${o.paid_at.slice(11, 16)}` : ""}</span>
        </div>
        <div class="order-items">${esc(itemsText(o.items))} · <b>${won(o.total)}</b></div>
        ${o.customer_note ? `<div class="small">📝 ${esc(o.customer_note)}</div>` : ""}
        <div class="order-actions">${orderActions(o)}</div>
      </article>`;
  }).join("");
}

$("filters").addEventListener("click", (ev) => {
  const b = ev.target.closest("button[data-f]");
  if (!b) return;
  filter = b.dataset.f;
  document.querySelectorAll("#filters button").forEach((x) => x.classList.toggle("active", x === b));
  loadOrders();
});

$("orders").addEventListener("click", async (ev) => {
  const b = ev.target.closest("button[data-act]");
  if (!b) return;
  if (b.dataset.to === "CANCELED" && !confirm(`#${b.dataset.no} 주문을 취소할까요? (결제된 주문이면 POS에서 환불 처리)`)) return;
  b.disabled = true;
  busy = true;
  try {
    if (b.dataset.act === "pay") {
      await adminApi(`/api/admin/orders/${b.dataset.id}/pay`, { method: "POST" });
    } else {
      await adminApi(`/api/admin/orders/${b.dataset.id}/status`, { method: "POST", body: { status: b.dataset.to } });
    }
  } catch (e) {
    flash("error", e.message);
  } finally {
    busy = false;
    loadOrders();
  }
});

// ---------------------------------------------------------------- 내역 · S3
$("h-date").value = todayKST();
$("h-load").addEventListener("click", loadHistory);
$("h-date").addEventListener("change", loadHistory);

async function loadHistory() {
  const d = $("h-date").value || todayKST();
  try {
    const data = await adminApi(`/api/admin/history?date=${d}`);
    const s = data.summary;
    $("h-label").textContent = `· ${data.date}`;
    const stat = (k, v) => `<div class="stat"><div class="k">${k}</div><div class="v">${v}</div></div>`;
    $("h-stats").innerHTML = [
      stat("총 주문", `${s.total_orders}건`),
      stat("결제 완료 매출", won(s.paid_sales)),
      stat("상태별", Object.entries(s.by_status).map(([k, v]) => `${LABEL.status[k]} ${v}`).join(" · ")),
      stat("채널별", Object.entries(s.by_channel).map(([k, v]) => `${LABEL.channel[k]} ${v}`).join(" · ")),
    ].join("");
    $("h-stats").querySelectorAll(".stat:nth-child(n+3) .v").forEach((el) => (el.style.fontSize = "1rem"));
    $("h-rows").innerHTML = data.orders.length
      ? data.orders.map((o) => `
        <tr>
          <td><b>${o.order_no}</b></td>
          <td>${o.created_at.slice(11)}</td>
          <td><span class="badge ${o.channel === "ONSITE" ? "onsite" : "mobile"}">${LABEL.channel[o.channel]}</span></td>
          <td>${esc(itemsText(o.items))}</td>
          <td>${won(o.total)}</td>
          <td>${LABEL.method[o.payment_method]}</td>
          <td><span class="badge ${o.payment_status === "PAID" ? "paid" : "unpaid"}">${LABEL.pay[o.payment_status]}</span></td>
          <td><span class="badge st-${o.status}">${LABEL.status[o.status]}</span></td>
          <td>${esc(o.customer_note || "")}</td>
        </tr>`).join("")
      : '<tr><td colspan="9" class="muted">해당 날짜의 주문이 없습니다.</td></tr>';
  } catch (e) {
    flash("error", e.message);
  }
}

$("h-csv").addEventListener("click", async () => {
  const d = $("h-date").value || todayKST();
  try {
    const res = await fetch(`/api/admin/history.csv?date=${d}`, { headers: { "X-Admin-Pin": pin } });
    if (res.status === 401) return lock("PIN을 다시 입력해 주세요.");
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || "CSV 생성 실패");
    const url = URL.createObjectURL(await res.blob());
    const a = Object.assign(document.createElement("a"), { href: url, download: `orders-${d}.csv` });
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (e) {
    flash("error", e.message);
  }
});

function renderS3State() {
  $("s3-state").textContent = s3.enabled ? `S3: ${s3.bucket}` : "S3 미설정";
  $("s3-state").className = `badge ${s3.enabled ? "paid" : "unpaid"}`;
  $("h-backup").disabled = !s3.enabled;
  $("b-load").disabled = !s3.enabled;
}

$("h-backup").addEventListener("click", async () => {
  const d = $("h-date").value || todayKST();
  if (!confirm(`${d} 주문 내역을 S3에 백업할까요? (같은 날짜 파일은 덮어씁니다)`)) return;
  $("h-backup").disabled = true;
  try {
    const r = await adminApi("/api/admin/backup", { method: "POST", body: { date: d } });
    $("backup-msg").className = "alert success";
    $("backup-msg").innerHTML = `백업 완료 (${r.total_orders}건)<br>` +
      r.files.map((f) => `<code>${esc(f.uri)}</code> (${f.size.toLocaleString()} B)`).join("<br>");
    loadBackups();
  } catch (e) {
    showAlert($("backup-msg"), "error", e.message);
  } finally {
    $("h-backup").disabled = !s3.enabled;
  }
});

$("b-load").addEventListener("click", loadBackups);

async function loadBackups() {
  if (!s3.enabled) {
    $("b-list").innerHTML = '<p class="muted">S3 미설정 — .env 의 AWS_REGION, S3_BUCKET 을 설정하고 EC2에 IAM 역할을 연결하면 사용할 수 있습니다.</p>';
    return;
  }
  $("b-list").innerHTML = '<p class="muted">불러오는 중…</p>';
  try {
    const data = await adminApi("/api/admin/backups");
    $("b-list").innerHTML = data.backups.length
      ? `<div class="table-wrap"><table>
          <thead><tr><th>키 (s3://${esc(data.bucket)}/)</th><th>크기</th><th>수정 시각</th><th></th></tr></thead>
          <tbody>${data.backups.map((b) => `
            <tr><td><code>${esc(b.key)}</code></td><td>${b.size.toLocaleString()} B</td>
            <td>${esc(b.last_modified)}</td>
            <td><a class="btn sm" href="${esc(b.url)}" target="_blank" rel="noopener">다운로드</a></td></tr>`).join("")}
          </tbody></table></div>`
      : '<p class="muted">아직 백업이 없습니다.</p>';
  } catch (e) {
    $("b-list").innerHTML = `<div class="alert error">${esc(e.message)}</div>`;
  }
}

// ---------------------------------------------------------------- 시작
if (pin) unlock().catch(() => {});
