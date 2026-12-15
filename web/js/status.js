// 손님 주문 상태 조회 (/status.html?no=번호)
const $ = (id) => document.getElementById(id);
const ORDER = ["RECEIVED", "COOKING", "DONE"];
let timer = null;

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
  const unpaid = o.payment_status === "UNPAID" && o.status !== "CANCELED";
  $("r-unpaid").classList.toggle("hidden", !unpaid);
  if (unpaid) {
    $("r-unpaid").innerHTML =
      `아직 <b>결제 대기</b> 상태입니다. 트럭 앞 POS에서 <b>${LABEL.method[o.payment_method]}</b> 결제를 해 주세요. 결제 확인 후 조리를 시작합니다.`;
  }
  if (o.status === "CANCELED") {
    $("r-unpaid").classList.remove("hidden");
    $("r-unpaid").textContent = "주문이 취소되었습니다. 문의는 트럭 앞에서 해 주세요.";
  }
  $("r-items").textContent = `${itemsText(o.items)} · ${won(o.total)} · 접수 ${o.created_at.slice(11, 16)}`;
  $("r-time").textContent = new Date().toLocaleTimeString("ko-KR");
}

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
  $("no").value = no;
  refresh(no);
  timer = setInterval(() => refresh(no), 5000);
}

$("lookup").addEventListener("submit", (ev) => {
  ev.preventDefault();
  const no = $("no").value.trim();
  if (!no) return;
  history.replaceState(null, "", `?no=${encodeURIComponent(no)}`);
  start(no);
});

const initial = new URLSearchParams(location.search).get("no");
if (initial) start(initial);
