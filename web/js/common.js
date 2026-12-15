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
