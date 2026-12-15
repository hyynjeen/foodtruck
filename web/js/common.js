// 공통 유틸 (빌드 도구·외부 라이브러리 없음)
const LABEL = {
  status: { RECEIVED: "접수", COOKING: "조리 중", DONE: "완료", CANCELED: "취소" },
  channel: { ONSITE: "현장", MOBILE: "모바일" },
  method: { CARD: "카드", TRANSFER: "계좌이체" },
  pay: { UNPAID: "결제 대기", PAID: "결제 완료" },
};

class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

async function api(path, { method = "GET", body, headers = {} } = {}) {
  const opts = { method, headers: { ...headers } };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, opts);
  } catch (e) {
    throw new ApiError(0, "서버에 연결할 수 없습니다. 네트워크를 확인해 주세요.");
  }
  let data = null;
  try { data = await res.json(); } catch (e) { /* 빈 응답 */ }
  if (!res.ok) throw new ApiError(res.status, (data && data.error) || `요청 실패 (${res.status})`);
  return data;
}

function won(n) {
  return Number(n || 0).toLocaleString("ko-KR") + "원";
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

function itemsText(items) {
  return items.map((i) => `${i.menu_name} ×${i.qty}`).join(", ");
}

function todayKST() {
  // 브라우저 시간대와 관계없이 서울 기준 날짜(YYYY-MM-DD)
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Seoul" }).format(new Date());
}

function showAlert(el, type, msg) {
  el.className = `alert ${type}`;
  el.textContent = msg;
  el.classList.remove("hidden");
}

function hideAlert(el) {
  el.classList.add("hidden");
}

// 영수증(주문·결제 내역) HTML. 손님이 POS 앞에서 보여 주면 사장님이 번호·금액을 맞춰 볼 수 있게 한다
function receiptHtml(o) {
  const paid = o.payment_status === "PAID";
  const canceled = o.status === "CANCELED";
  const rows = o.items.map((i) => `
    <tr><td>${esc(i.menu_name)} <span class="muted">× ${i.qty}</span></td>
        <td class="num">${won(i.unit_price * i.qty)}</td></tr>`).join("");
  const payBadge = canceled
    ? '<span class="badge st-CANCELED">주문 취소</span>'
    : paid
      ? `<span class="badge paid">결제 완료${o.paid_at ? " " + o.paid_at.slice(11, 16) : ""}</span>`
      : '<span class="badge unpaid">결제 대기</span>';
  return `
    <div class="receipt ${canceled ? "canceled" : ""}">
      <div class="rc-head">
        <span>주문 번호</span><b class="rc-no">${o.order_no}</b>
      </div>
      <div class="rc-meta">${esc(o.created_at.slice(0, 16))} 접수${o.channel ? " · " + LABEL.channel[o.channel] + " 주문" : ""}</div>
      <table class="rc-items"><tbody>${rows}</tbody></table>
      <div class="rc-total"><span>합계</span><b>${won(o.total)}</b></div>
      <div class="rc-pay"><span>결제 수단 <b>${LABEL.method[o.payment_method]}</b></span>${payBadge}</div>
      ${o.customer_note ? `<div class="rc-note">요청사항: ${esc(o.customer_note)}</div>` : ""}
    </div>`;
}

// 결제 안내: 이체는 입금자명에 주문 번호를 붙여 받아 통장 내역과 주문을 맞춘다
function payGuide(o) {
  return o.payment_method === "TRANSFER"
    ? `계좌이체 입금자명 뒤에 <b>주문 번호 ${o.order_no}</b>를 붙여 보내 주세요 (예: 홍길동${o.order_no}).`
    : "트럭 앞 POS 단말기에서 <b>카드</b>로 결제해 주세요.";
}

// 손님이 오늘 주문한 번호(이 휴대폰에만 저장)
const STORE_KEY = "foodtruck_orders";

function savedOrders() {
  try { return JSON.parse(localStorage.getItem(STORE_KEY)) || []; } catch (e) { return []; }
}

function todaysOrders() {
  const today = todayKST();
  return savedOrders().filter((o) => o.date === today);
}

function saveOrder(order) {
  const list = todaysOrders(); // 지난 날짜는 정리
  // token: 주문 응답에서 한 번만 받는 값. 이 휴대폰에서 주문했다는 증명 → 리뷰 작성에 사용
  list.push({ no: order.order_no, date: order.business_date || todayKST(), token: order.order_token || null });
  localStorage.setItem(STORE_KEY, JSON.stringify(list.slice(-10)));
}

function tokenFor(no) {
  const hit = todaysOrders().find((o) => String(o.no) === String(no));
  return hit ? hit.token : null;
}

// 별점 표시: 4 → ★★★★☆
function starsText(n) {
  const r = Math.round(Number(n) || 0);
  return "★".repeat(r) + "☆".repeat(5 - r);
}

// 내 주문 목록: 번호마다 현재 상태·결제 상태·금액을 받아 카드로 표시. 표시한 건수를 돌려준다
async function renderMyOrders(el) {
  const list = todaysOrders().reverse(); // 최근 주문 먼저
  if (!list.length) {
    el.innerHTML = '<p class="muted">오늘 이 휴대폰으로 주문한 내역이 없습니다.</p>';
    return 0;
  }
  const rows = (await Promise.all(list.map(async ({ no }) => {
    try {
      return (await api(`/api/orders/status?no=${no}`)).order;
    } catch (e) {
      return e.status === 404 ? null : { order_no: no, unknown: true };
    }
  }))).filter(Boolean);
  el.innerHTML = rows.map((o) => o.unknown
    ? `<a class="my-order" href="/status.html?no=${o.order_no}"><span class="no">${o.order_no}</span>
         <span class="body muted">상태를 불러오지 못했습니다</span></a>`
    : `<a class="my-order" href="/status.html?no=${o.order_no}">
        <span class="no">${o.order_no}</span>
        <span class="body">
          <span class="tags">
            <span class="badge st-${o.status}">${LABEL.status[o.status]}</span>
            <span class="badge ${o.payment_status === "PAID" ? "paid" : "unpaid"}">${LABEL.pay[o.payment_status]} · ${LABEL.method[o.payment_method]}</span>
            ${o.status === "DONE" && tokenFor(o.order_no) ? '<span class="badge review">⭐ 리뷰 쓰기</span>' : ""}
          </span>
          <span class="items">${esc(itemsText(o.items))}</span>
        </span>
        <span class="amt">${won(o.total)}</span>
      </a>`).join("") || '<p class="muted">오늘 주문 내역이 없습니다.</p>';
  return rows.length;
}
