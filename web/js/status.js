// 손님 "내 주문" 탭: /status.html → 오늘 내 주문 목록, /status.html?no=번호 → 영수증 + 진행 상태
const $ = (id) => document.getElementById(id);
const ORDER = ["RECEIVED", "COOKING", "DONE"];
let timer = null;
let reviewLoaded = false;

function render(o) {
  $("result").classList.remove("hidden");
  hideAlert($("msg"));
  $("r-no").textContent = o.order_no;
  $("r-status").textContent = LABEL.status[o.status];
  $("r-status").style.color = o.status === "DONE" ? "var(--ok)" : o.status === "CANCELED" ? "var(--muted)" : "";
  const idx = ORDER.indexOf(o.status);
  document.querySelectorAll(".step").forEach((el, i) => {
    el.classList.toggle("done", idx >= 0 && (i < idx || o.status === "DONE"));
    el.classList.toggle("current", i === idx && o.status !== "DONE");
  });
  $("steps").classList.toggle("hidden", o.status === "CANCELED");
  $("pickup").classList.toggle("hidden", o.status !== "DONE");
  // 조리 순서 기준 내 앞 대기 (현장 주문이 우선이라 번호 순과 다를 수 있음)
  const q = o.queue_ahead;
  $("r-queue").classList.toggle("hidden", q === null || q === undefined);
  if (q !== null && q !== undefined) {
    $("r-queue").innerHTML = q === 0
      ? (o.payment_status === "PAID" ? "곧 조리를 시작합니다 🍳" : "결제 확인되면 바로 조리를 시작합니다")
      : `내 앞에 <b>${q}</b>건 대기 중${o.channel === "MOBILE" ? ' <span class="small muted">· 현장 주문 우선</span>' : ""}`;
  }
  if (o.status === "DONE" && !reviewLoaded) { reviewLoaded = true; loadReview(o.order_no); }
  const unpaid = o.payment_status === "UNPAID" && o.status !== "CANCELED";
  // 결제 대기: POS 앞에서 사장님께 보여 줄 번호·금액을 크게
  $("r-owner").classList.toggle("hidden", !unpaid);
  if (unpaid) {
    $("r-owner").innerHTML =
      `결제할 때 이 화면을 사장님께 보여 주세요<br>주문 번호 <b>${o.order_no}</b> · ` +
      `<b>${won(o.total)}</b> · ${LABEL.method[o.payment_method]}`;
  }
  $("r-unpaid").classList.toggle("hidden", !unpaid && o.status !== "CANCELED");
  if (unpaid) {
    $("r-unpaid").innerHTML = "아직 <b>결제 대기</b> 상태입니다. " + payGuide(o) + " 결제 확인 후 조리를 시작합니다.";
  }
  if (o.status === "CANCELED") {
    $("r-unpaid").textContent = "취소된 주문입니다. 문의는 트럭 앞에서 해 주세요.";
  } else if (o.status === "RECEIVED" && o.payment_status === "PAID") {
    $("r-unpaid").classList.remove("hidden");
    $("r-unpaid").textContent = "결제된 주문은 환불이 필요해 앱에서 취소할 수 없어요. 취소는 트럭 앞에서 사장님께 말씀해 주세요.";
  }
  // 본인 취소: 이 휴대폰에서 주문했고, 결제 전·조리 전일 때만
  $("r-cancel").classList.toggle("hidden",
    !(o.status === "RECEIVED" && o.payment_status === "UNPAID" && tokenFor(o.order_no)));
  $("r-receipt").innerHTML = receiptHtml(o);
  $("r-time").textContent = new Date().toLocaleTimeString("ko-KR");
}

// ---------------------------------------------------------------- 메뉴별 별점 리뷰
// 이 휴대폰에서 주문했고(토큰 보유) 음식을 받은(완료) 주문만, 메뉴마다 1번
async function loadReview(no) {
  const token = tokenFor(no);
  const box = $("r-review");
  if (!token) {
    // 숨기지 않고 이유를 알려 준다 (리뷰 기능 이전 주문 / 다른 기기에서 한 주문 / 현장 주문)
    box.classList.remove("hidden");
    box.innerHTML = `<h2 style="margin:0 0 4px">⭐ 리뷰</h2>
      <p class="small" style="margin:0">이 주문은 리뷰를 남길 수 없어요. 리뷰는 <b>이 휴대폰(브라우저)으로 앱에서 주문</b>하고
      음식을 받은 주문에만 쓸 수 있습니다. 다른 기기에서 주문했거나 리뷰 기능이 생기기 전 주문, 현장 주문은 제외돼요.</p>`;
    return;
  }
  try {
    const data = await api("/api/reviews/mine", { headers: { "X-Order-Token": token } });
    if (!data.can_review || !data.items.length) return box.classList.add("hidden");
    box.classList.remove("hidden");
    box.innerHTML = `<h2 style="margin:0 0 4px">⭐ 음식은 어떠셨나요?</h2>
      <p class="small muted" style="margin:0 0 8px">메뉴마다 별점을 남겨 주세요. 다른 손님들이 메뉴 화면에서 볼 수 있어요.</p>` +
      data.items.map((it) => it.rating
        ? `<div class="rv-row done"><b>${esc(it.menu_name)}</b>
             <span class="stars">${starsText(it.rating)}</span><span class="small muted">등록됨</span>
             ${it.comment ? `<div class="small" style="width:100%">${esc(it.comment)}</div>` : ""}</div>`
        : `<form class="rv-row" data-menu="${it.menu_id}">
             <b>${esc(it.menu_name)}</b>
             <span class="star-pick" role="radiogroup" aria-label="${esc(it.menu_name)} 별점">
               ${[1, 2, 3, 4, 5].map((n) => `<button type="button" data-n="${n}" aria-label="${n}점">☆</button>`).join("")}
             </span>
             <input type="text" maxlength="200" placeholder="한 줄 리뷰 (선택)">
             <button class="btn primary sm" disabled>등록</button>
           </form>`).join("");
  } catch (e) {
    box.classList.remove("hidden");
    box.innerHTML = `<div class="alert error">${esc(e.message)}</div>`;
  }
}

$("r-review").addEventListener("click", (ev) => {
  const star = ev.target.closest(".star-pick button");
  if (!star) return;
  const form = star.closest("form");
  const n = Number(star.dataset.n);
  form.dataset.rating = n;
  form.querySelectorAll(".star-pick button").forEach((b) => {
    const on = Number(b.dataset.n) <= n;
    b.textContent = on ? "★" : "☆";
    b.classList.toggle("on", on);
  });
  form.querySelector(".btn").disabled = false;
});

$("r-review").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const form = ev.target;
  const btn = form.querySelector(".btn");
  btn.disabled = true;
  const no = new URLSearchParams(location.search).get("no");
  try {
    await api("/api/reviews", {
      method: "POST",
      body: {
        order_token: tokenFor(no),
        menu_id: Number(form.dataset.menu),
        rating: Number(form.dataset.rating),
        comment: form.querySelector("input").value,
      },
    });
    await loadReview(no);
  } catch (e) {
    showAlert($("msg"), "error", e.message);
    if (e.status === 409) await loadReview(no); else btn.disabled = false;
  }
});

$("r-cancel").addEventListener("click", async () => {
  const no = new URLSearchParams(location.search).get("no");
  if (!confirm(`주문 번호 ${no} 주문을 취소할까요?`)) return;
  $("r-cancel").disabled = true;
  try {
    const { order } = await api("/api/orders/cancel", { method: "POST", body: { order_token: tokenFor(no) } });
    render(order);
    stop();
    showAlert($("msg"), "success", "주문이 취소되었습니다.");
  } catch (e) {
    showAlert($("msg"), "error", e.message);
    refresh(no);
  } finally {
    $("r-cancel").disabled = false;
  }
});

async function refresh(no) {
  try {
    const { order } = await api(`/api/orders/status?no=${encodeURIComponent(no)}`);
    render(order);
    if (order.status === "DONE" || order.status === "CANCELED") stop(); // 최종 상태면 폴링 중단
  } catch (e) {
    if (e.status === 404 || e.status === 400) {
      $("result").classList.add("hidden");
      showAlert($("msg"), "error", "주문을 찾을 수 없습니다");
      stop();
    } else {
      showAlert($("msg"), "error", e.message); // 일시 오류는 계속 재시도
    }
  }
}

function stop() {
  if (timer) clearInterval(timer);
  timer = null;
}

function start(no) {
  stop();
  $("list-view").classList.add("hidden");
  $("detail-view").classList.remove("hidden");
  refresh(no);
  timer = setInterval(() => refresh(no), 5000);
}

// 목록 보기: 이 휴대폰의 오늘 주문. 진행 중인 주문이 있으면 15초마다 갱신
async function showList() {
  $("detail-view").classList.add("hidden");
  $("list-view").classList.remove("hidden");
  await renderMyOrders($("mine"));
}

$("lookup").addEventListener("submit", (ev) => {
  ev.preventDefault();
  const no = $("no").value.trim();
  if (!no) return;
  location.href = `/status.html?no=${encodeURIComponent(no)}`;
});

const initial = new URLSearchParams(location.search).get("no");
if (initial) {
  start(initial);
} else {
  showList();
  setInterval(() => renderMyOrders($("mine")), 15000);
}
