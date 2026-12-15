"""푸드트럭 주문 관리 API (Flask + psycopg3 + PostgreSQL, 선택적으로 S3 백업)."""
import csv
import hmac
import io
import json
import logging
import os
import re
import secrets
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import psycopg
from flask import Flask, Response, jsonify, request
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from werkzeug.exceptions import HTTPException

KST = ZoneInfo("Asia/Seoul")
TRUCK_ID = 1
MAX_QTY = 10
MAX_LINES = 20

ADMIN_PIN = os.environ.get("ADMIN_PIN", "")
AWS_REGION = os.environ.get("AWS_REGION", "").strip()
S3_BUCKET = os.environ.get("S3_BUCKET", "").strip()
S3_ENABLED = bool(S3_BUCKET)
PRESIGN_SECONDS = 600
# 조리 순서: 현장(줄 선 손님) 우선. 단, 모바일 주문도 결제 확인 후 이 시간(분)이 지나면
# 현장 주문과 같은 우선순위로 올라가 계속 밀리지 않게 한다(기아 방지).
PRIORITY_AGING_MIN = 15
MAX_PRICE = 1_000_000
# 동시에 진행 중(접수·조리 중)일 수 있는 주문 수 상한: 현장 15건, 앱 10건, 합계 25건.
# 채널마다 자리를 따로 두므로 앱 주문이 몰려도 줄 선 현장 손님 자리(15건)는 항상 남는다.
# 주문 번호는 채널과 관계없이 영업일마다 하나의 번호표(1, 2, 3, ...)를 같이 쓴다.
MAX_ACTIVE = {"ONSITE": 15, "MOBILE": 10}
MAX_ACTIVE_ORDERS = sum(MAX_ACTIVE.values())  # 25

DB_CONNINFO = make_conninfo(
    host=os.environ.get("DB_HOST", "db"),
    port=os.environ.get("DB_PORT", "5432"),
    dbname=os.environ.get("DB_NAME", "foodtruck"),
    user=os.environ.get("DB_USER", "foodtruck"),
    password=os.environ.get("DB_PASSWORD", ""),
    connect_timeout=5,
)

STATUS_LABEL = {"RECEIVED": "접수", "COOKING": "조리 중", "DONE": "완료", "CANCELED": "취소"}
CHANNEL_LABEL = {"ONSITE": "현장", "MOBILE": "모바일"}
PAY_METHOD_LABEL = {"CARD": "카드", "TRANSFER": "계좌이체"}
PAY_STATUS_LABEL = {"UNPAID": "결제 대기", "PAID": "결제 완료"}
# 허용되는 상태 전이: 접수 → 조리 중 → 완료, 진행 중에는 취소 가능
TRANSITIONS = {"RECEIVED": {"COOKING", "CANCELED"}, "COOKING": {"DONE", "CANCELED"}}

SEED_MENUS = [
    ("떡볶이", 4000, "/img/menu/tteokbokki.jpg"),
    ("순대", 4000, "/img/menu/sundae.jpg"),
    ("어묵", 3000, "/img/menu/eomuk.jpg"),
    ("튀김세트", 5000, "/img/menu/twigim.jpg"),
]
# image_url: http(s) 주소(S3 객체 URL 등) 또는 같은 서버의 /img/ 아래 경로
LOCAL_IMAGE_RE = re.compile(r"^/img/(?!.*\.\.)[A-Za-z0-9._/-]+\.(?:jpg|jpeg|png|webp|gif)$")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS menus (
    id          SERIAL PRIMARY KEY,
    truck_id    INT     NOT NULL DEFAULT 1,
    name        TEXT    NOT NULL,
    price       INT     NOT NULL CHECK (price >= 0),
    sold_out    BOOLEAN NOT NULL DEFAULT FALSE,
    sort_order  INT     NOT NULL DEFAULT 0
);
ALTER TABLE menus ADD COLUMN IF NOT EXISTS image_url TEXT;

CREATE TABLE IF NOT EXISTS orders (
    id              SERIAL PRIMARY KEY,
    truck_id        INT  NOT NULL DEFAULT 1,
    business_date   DATE NOT NULL,
    order_no        INT  NOT NULL,
    channel         TEXT NOT NULL CHECK (channel IN ('ONSITE', 'MOBILE')),
    status          TEXT NOT NULL DEFAULT 'RECEIVED'
                    CHECK (status IN ('RECEIVED', 'COOKING', 'DONE', 'CANCELED')),
    payment_method  TEXT NOT NULL CHECK (payment_method IN ('CARD', 'TRANSFER')),
    payment_status  TEXT NOT NULL DEFAULT 'UNPAID' CHECK (payment_status IN ('UNPAID', 'PAID')),
    customer_note   TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (truck_id, business_date, order_no)
);
-- 결제 확인 시각(영수증 표시용). 기존 DB 에도 컬럼만 추가된다
ALTER TABLE orders ADD COLUMN IF NOT EXISTS paid_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS order_items (
    id          SERIAL PRIMARY KEY,
    order_id    INT  NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    menu_id     INT  REFERENCES menus(id),
    menu_name   TEXT NOT NULL,
    unit_price  INT  NOT NULL,
    qty         INT  NOT NULL CHECK (qty BETWEEN 1 AND 10)
);
CREATE INDEX IF NOT EXISTS idx_order_items_order ON order_items (order_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_menus_name ON menus (truck_id, name);

-- 리뷰: 앱으로 주문한 손님만(주문 시 받은 토큰으로 본인 확인), 완료된 주문의 메뉴마다 1개
ALTER TABLE orders ADD COLUMN IF NOT EXISTS order_token TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS idx_orders_token ON orders (order_token);
CREATE TABLE IF NOT EXISTS reviews (
    id          SERIAL PRIMARY KEY,
    menu_id     INT  NOT NULL REFERENCES menus(id) ON DELETE CASCADE,
    order_id    INT  NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    rating      INT  NOT NULL CHECK (rating BETWEEN 1 AND 5),
    comment     TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (order_id, menu_id)
);
CREATE INDEX IF NOT EXISTS idx_reviews_menu ON reviews (menu_id, created_at DESC);
"""

app = Flask(__name__)
app.json.ensure_ascii = False
log = logging.getLogger("foodtruck")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


@app.errorhandler(ApiError)
def handle_api_error(e):
    return jsonify(error=e.message), e.status


@app.errorhandler(HTTPException)
def handle_http_error(e):
    messages = {404: "없는 API 경로입니다", 405: "허용되지 않는 메서드입니다"}
    return jsonify(error=messages.get(e.code, e.description)), e.code


@app.errorhandler(Exception)
def handle_unexpected(e):
    log.exception("unhandled error: %s", e)
    return jsonify(error="서버 오류가 발생했습니다"), 500


def get_conn():
    return psycopg.connect(DB_CONNINFO, row_factory=dict_row)


def today_kst():
    return datetime.now(KST).date()


def init_db():
    """테이블이 없으면 만들고, 메뉴가 비어 있으면 시드 입력. 워커 간 경합은 advisory lock으로 직렬화."""
    for attempt in range(1, 31):
        try:
            with get_conn() as conn:
                conn.execute("SELECT pg_advisory_xact_lock(777001)")
                conn.execute(SCHEMA_SQL)
                count = conn.execute(
                    "SELECT count(*) AS n FROM menus WHERE truck_id = %s", (TRUCK_ID,)
                ).fetchone()["n"]
                if count == 0:
                    for i, (name, price, image_url) in enumerate(SEED_MENUS, start=1):
                        conn.execute(
                            "INSERT INTO menus (truck_id, name, price, sort_order, image_url) "
                            "VALUES (%s, %s, %s, %s, %s)",
                            (TRUCK_ID, name, price, i, image_url),
                        )
                    log.info("seeded %d menus", len(SEED_MENUS))
            log.info("database ready (S3 backup: %s)", "on" if S3_ENABLED else "off")
            return
        except psycopg.OperationalError as e:
            log.warning("DB not ready (attempt %d): %s", attempt, e)
            time.sleep(2)
    raise RuntimeError("database unavailable")


# ---------------------------------------------------------------- helpers
def parse_date(value):
    if not value:
        return today_kst()
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ApiError(400, "날짜 형식은 YYYY-MM-DD 입니다")


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def fmt_kst(ts):
    return ts.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S") if ts else None


def menu_row(r):
    avg = r.get("avg_rating")
    return {
        "id": r["id"],
        "name": r["name"],
        "price": r["price"],
        "sold_out": r["sold_out"],
        "sort_order": r["sort_order"],
        "image_url": r["image_url"],
        "avg_rating": float(avg) if avg is not None else None,
        "review_count": r.get("review_count") or 0,
    }


# 메뉴 + 별점 평균·리뷰 수
MENU_SELECT = """
SELECT m.*, r.avg_rating, r.review_count
FROM menus m
LEFT JOIN (SELECT menu_id, ROUND(AVG(rating)::numeric, 1) AS avg_rating,
                  COUNT(*)::int AS review_count
           FROM reviews GROUP BY menu_id) r ON r.menu_id = m.id
WHERE m.truck_id = %s
"""


def list_menus(conn):
    rows = conn.execute(MENU_SELECT + " ORDER BY m.sort_order, m.id", (TRUCK_ID,)).fetchall()
    return [menu_row(r) for r in rows]


def get_menu(conn, menu_id):
    row = conn.execute(MENU_SELECT + " AND m.id = %s", (TRUCK_ID, menu_id)).fetchone()
    if not row:
        raise ApiError(404, "메뉴를 찾을 수 없습니다")
    return menu_row(row)


def capacity(conn, business_date=None):
    """오늘 진행 중 주문 수와 상한 (합계 + 채널별)"""
    rows = conn.execute(
        "SELECT channel, count(*) AS n FROM orders WHERE truck_id = %s AND business_date = %s "
        "AND status IN ('RECEIVED', 'COOKING') GROUP BY channel",
        (TRUCK_ID, business_date or today_kst())).fetchall()
    counts = {r["channel"]: r["n"] for r in rows}
    cap = {"active": sum(counts.values()), "max": MAX_ACTIVE_ORDERS}
    for ch, mx in MAX_ACTIVE.items():
        n = counts.get(ch, 0)
        cap[ch] = {"active": n, "max": mx, "open": n < mx}
    return cap


FULL_MESSAGE = {
    "MOBILE": f"지금은 앱 주문이 {MAX_ACTIVE['MOBILE']}건 진행 중이라 앱 주문을 잠시 받지 않습니다. "
              "잠시 후 다시 시도하시거나 트럭 앞에서 주문해 주세요",
    "ONSITE": f"현장 주문이 {MAX_ACTIVE['ONSITE']}건 진행 중이라 새 현장 주문을 받을 수 없습니다. "
              "완료·취소로 줄어들면 다시 받을 수 있습니다",
}


def kitchen_sort(orders):
    """진행 중 주문의 조리 순서.
    1) 이미 조리 중인 주문
    2) 우선 주문: 현장 주문, 또는 결제 확인 후 PRIORITY_AGING_MIN 분이 지난 모바일 주문
    3) 나머지 모바일 주문
    같은 그룹 안에서는 주문 번호(접수) 순. 각 주문에 priority(ONSITE/AGED/NORMAL)를 붙인다."""
    now = datetime.now(KST)

    def key(o):
        if o["channel"] == "ONSITE":
            o["priority"] = "ONSITE"
        elif o["paid_at"] and now - datetime.strptime(o["paid_at"], "%Y-%m-%d %H:%M:%S") \
                .replace(tzinfo=KST) >= timedelta(minutes=PRIORITY_AGING_MIN):
            o["priority"] = "AGED"
        else:
            o["priority"] = "NORMAL"
        return (0 if o["status"] == "COOKING" else 1,
                0 if o["priority"] != "NORMAL" else 1, o["order_no"])

    return sorted(orders, key=key)


def load_orders(conn, business_date, statuses=None, order_id=None, order_no=None):
    sql = "SELECT * FROM orders WHERE truck_id = %s AND business_date = %s"
    params = [TRUCK_ID, business_date]
    if statuses:
        sql += " AND status = ANY(%s)"
        params.append(list(statuses))
    if order_id is not None:
        sql += " AND id = %s"
        params.append(order_id)
    if order_no is not None:
        sql += " AND order_no = %s"
        params.append(order_no)
    sql += " ORDER BY order_no"
    orders = conn.execute(sql, params).fetchall()
    if not orders:
        return []
    items = conn.execute(
        "SELECT order_id, menu_id, menu_name, unit_price, qty FROM order_items "
        "WHERE order_id = ANY(%s) ORDER BY id",
        ([o["id"] for o in orders],),
    ).fetchall()
    by_order = {}
    for it in items:
        by_order.setdefault(it["order_id"], []).append(
            {k: it[k] for k in ("menu_id", "menu_name", "unit_price", "qty")}
        )
    result = []
    for o in orders:
        its = by_order.get(o["id"], [])
        result.append({
            "id": o["id"],
            "business_date": o["business_date"].isoformat(),
            "order_no": o["order_no"],
            "channel": o["channel"],
            "status": o["status"],
            "payment_method": o["payment_method"],
            "payment_status": o["payment_status"],
            "customer_note": o["customer_note"],
            "paid_at": fmt_kst(o["paid_at"]),
            "created_at": fmt_kst(o["created_at"]),
            "updated_at": fmt_kst(o["updated_at"]),
            "items": its,
            "total": sum(i["unit_price"] * i["qty"] for i in its),
        })
    return result


def get_order_by_id(conn, order_id):
    row = conn.execute(
        "SELECT business_date FROM orders WHERE id = %s AND truck_id = %s", (order_id, TRUCK_ID)
    ).fetchone()
    if not row:
        raise ApiError(404, "주문을 찾을 수 없습니다")
    return load_orders(conn, row["business_date"], order_id=order_id)[0]


def create_order(payload, channel, mark_paid=False):
    if not isinstance(payload, dict):
        raise ApiError(400, "JSON 본문이 필요합니다")
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        raise ApiError(400, "주문할 메뉴를 하나 이상 선택해 주세요")
    if len(items) > MAX_LINES:
        raise ApiError(400, f"주문 항목은 최대 {MAX_LINES}개입니다")
    lines = []
    for it in items:
        if not isinstance(it, dict) or not is_int(it.get("menu_id")) or not is_int(it.get("qty")):
            raise ApiError(400, "주문 항목 형식이 올바르지 않습니다 (menu_id, qty 정수)")
        if not 1 <= it["qty"] <= MAX_QTY:
            raise ApiError(400, f"수량은 1~{MAX_QTY}개만 가능합니다")
        lines.append((it["menu_id"], it["qty"]))

    method = payload.get("payment_method")
    if method not in PAY_METHOD_LABEL:
        raise ApiError(400, "결제 수단을 선택해 주세요 (CARD 또는 TRANSFER)")
    note = payload.get("customer_note") or None
    if note is not None:
        if not isinstance(note, str):
            raise ApiError(400, "요청사항은 문자열이어야 합니다")
        note = note.strip()[:100] or None

    business_date = today_kst()
    token = secrets.token_urlsafe(18) if channel == "MOBILE" else None
    with get_conn() as conn:
        # 같은 트럭·같은 영업일의 번호 발급을 직렬화 → 동시 주문에도 번호 중복 없음
        conn.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)",
            (TRUCK_ID, int(business_date.strftime("%Y%m%d"))),
        )
        # 채널별 상한 검사도 같은 잠금 안에서 → 동시에 들어와도 채널별 상한을 넘지 않는다
        if not capacity(conn, business_date)[channel]["open"]:
            raise ApiError(409, FULL_MESSAGE[channel])
        ids = sorted({m for m, _ in lines})
        menus = {
            r["id"]: r
            for r in conn.execute(
                "SELECT * FROM menus WHERE truck_id = %s AND id = ANY(%s)", (TRUCK_ID, ids)
            ).fetchall()
        }
        missing = [str(i) for i in ids if i not in menus]
        if missing:
            raise ApiError(400, "존재하지 않는 메뉴: " + ", ".join(missing))
        sold_out = [menus[i]["name"] for i in ids if menus[i]["sold_out"]]
        if sold_out:
            raise ApiError(409, "품절된 메뉴: " + ", ".join(sold_out))

        order_no = conn.execute(
            "SELECT COALESCE(MAX(order_no), 0) + 1 AS n FROM orders "
            "WHERE truck_id = %s AND business_date = %s",
            (TRUCK_ID, business_date),
        ).fetchone()["n"]
        order_id = conn.execute(
            "INSERT INTO orders (truck_id, business_date, order_no, channel, payment_method, "
            "payment_status, customer_note, paid_at, order_token) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, CASE WHEN %s THEN now() END, %s) RETURNING id",
            (TRUCK_ID, business_date, order_no, channel, method,
             "PAID" if mark_paid else "UNPAID", note, mark_paid, token),
        ).fetchone()["id"]
        for menu_id, qty in lines:
            m = menus[menu_id]
            conn.execute(
                "INSERT INTO order_items (order_id, menu_id, menu_name, unit_price, qty) "
                "VALUES (%s, %s, %s, %s, %s)",
                (order_id, menu_id, m["name"], m["price"], qty),
            )
        order = load_orders(conn, business_date, order_id=order_id)[0]
    if token:
        # 주문 응답에서 한 번만 전달 → 손님 휴대폰(localStorage)에 저장, 리뷰 작성 시 본인 확인용
        order["order_token"] = token
    return order


def validate_menu_fields(payload, partial):
    """메뉴 추가(partial=False)·수정(partial=True) 입력 검증 → {컬럼명: 값}"""
    if not isinstance(payload, dict):
        raise ApiError(400, "JSON 본문이 필요합니다")
    out = {}
    if "name" in payload or not partial:
        name = payload.get("name")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 20:
            raise ApiError(400, "메뉴 이름은 1~20자로 입력해 주세요")
        out["name"] = name.strip()
    if "price" in payload or not partial:
        price = payload.get("price")
        if not is_int(price) or not 0 <= price <= MAX_PRICE or price % 10:
            raise ApiError(400, f"가격은 0~{MAX_PRICE:,}원 사이, 10원 단위 정수로 입력해 주세요")
        out["price"] = price
    if "sold_out" in payload:
        if not isinstance(payload["sold_out"], bool):
            raise ApiError(400, "sold_out 은 true/false 여야 합니다")
        out["sold_out"] = payload["sold_out"]
    if "image_url" in payload:
        url = payload["image_url"]
        if url is None or (isinstance(url, str) and not url.strip()):
            url = None
        else:
            url = url.strip() if isinstance(url, str) else ""
            remote = url.startswith(("https://", "http://")) and len(url) <= 500
            if not (remote or LOCAL_IMAGE_RE.match(url)):
                raise ApiError(400, "이미지 URL은 http(s):// 주소(500자 이하) 또는 "
                                    "/img/... 이미지 경로여야 합니다")
        out["image_url"] = url
    return out


def history_data(conn, business_date):
    orders = load_orders(conn, business_date)
    by_status = {s: 0 for s in STATUS_LABEL}
    by_channel = {c: 0 for c in CHANNEL_LABEL}
    paid_sales = 0
    for o in orders:
        by_status[o["status"]] += 1
        by_channel[o["channel"]] += 1
        if o["payment_status"] == "PAID" and o["status"] != "CANCELED":
            paid_sales += o["total"]
    return {
        "date": business_date.isoformat(),
        "truck_id": TRUCK_ID,
        "summary": {
            "total_orders": len(orders),
            "by_status": by_status,
            "by_channel": by_channel,
            "paid_sales": paid_sales,
        },
        "orders": orders,
    }


def history_csv(orders):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["주문번호", "접수시각", "채널", "메뉴", "금액", "결제수단", "결제상태",
                "주문상태", "요청사항", "최종변경시각"])
    for o in orders:
        w.writerow([
            o["order_no"], o["created_at"], CHANNEL_LABEL[o["channel"]],
            " / ".join(f'{i["menu_name"]} x{i["qty"]}' for i in o["items"]),
            o["total"], PAY_METHOD_LABEL[o["payment_method"]],
            PAY_STATUS_LABEL[o["payment_status"]], STATUS_LABEL[o["status"]],
            o["customer_note"] or "", o["updated_at"],
        ])
    return "﻿" + buf.getvalue()  # UTF-8 BOM: 엑셀에서 한글이 깨지지 않게


# ---------------------------------------------------------------- S3
_s3 = None


def s3_client():
    """자격 증명은 boto3 기본 체인(EC2 인스턴스 IAM 역할)에서 가져온다. 코드/.env 에 키를 두지 않는다."""
    global _s3
    if not S3_ENABLED:
        raise ApiError(503, "S3 미설정: .env 의 S3_BUCKET 이 비어 있습니다")
    if _s3 is None:
        import boto3
        from botocore.config import Config

        # presigned URL 이 전역 엔드포인트(s3.amazonaws.com)로 만들어지면 서울 등 리전 버킷에서
        # 리다이렉트·서명 오류가 날 수 있어 리전 엔드포인트를 명시한다.
        _s3 = boto3.client(
            "s3",
            region_name=AWS_REGION or None,
            endpoint_url=f"https://s3.{AWS_REGION}.amazonaws.com" if AWS_REGION else None,
            config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"},
                          retries={"max_attempts": 3}),
        )
    return _s3


def s3_call(fn, *args, **kwargs):
    from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError

    try:
        return fn(*args, **kwargs)
    except NoCredentialsError:
        raise ApiError(502, "AWS 자격 증명을 찾을 수 없습니다 (EC2에 IAM 역할이 연결되어 있는지 확인)")
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code", "")
        raise ApiError(502, f"S3 오류: {code or e}")
    except BotoCoreError as e:
        raise ApiError(502, f"S3 연결 오류: {e}")


def s3_prefix():
    return f"truck-{TRUCK_ID}/"


# ---------------------------------------------------------------- 공개 API
@app.get("/api/health")
def health():
    try:
        with get_conn() as conn:
            conn.execute("SELECT 1")
        return jsonify(status="ok", db="ok")
    except Exception as e:  # noqa: BLE001
        log.warning("health check failed: %s", e)
        return jsonify(status="error", db="error"), 503


@app.get("/api/menus")
def public_menus():
    with get_conn() as conn:
        return jsonify(menus=list_menus(conn), capacity=capacity(conn))


@app.post("/api/orders")
def public_create_order():
    payload = request.get_json(silent=True)
    order = create_order(payload, "MOBILE")
    return jsonify(order=order), 201


@app.get("/api/orders/status")
def public_order_status():
    raw = request.args.get("no", "")
    if not raw.isdigit() or int(raw) < 1:
        raise ApiError(400, "주문 번호를 확인해 주세요")
    with get_conn() as conn:
        found = load_orders(conn, today_kst(), order_no=int(raw))
        if not found:
            raise ApiError(404, "주문을 찾을 수 없습니다")
        active = kitchen_sort(load_orders(conn, today_kst(), statuses=["RECEIVED", "COOKING"]))
    o = found[0]
    out = {k: o[k] for k in (
        "order_no", "business_date", "channel", "status", "payment_method", "payment_status",
        "paid_at", "customer_note", "items", "total", "created_at", "updated_at")}
    # 내 앞에 남은 주문 수(조리 순서 기준). 접수 상태일 때만 의미가 있다
    nos = [a["order_no"] for a in active]
    out["queue_ahead"] = (nos.index(o["order_no"])
                          if o["status"] == "RECEIVED" and o["order_no"] in nos else None)
    return jsonify(order=out)


@app.post("/api/orders/cancel")
def public_cancel_order():
    """손님 본인 취소: 주문 토큰(이 휴대폰에서 주문한 증명)이 있어야 하고,
    결제 전·조리 전(접수 상태)일 때만 가능. 결제 후에는 환불이 필요하므로 사장님이 취소한다."""
    payload = request.get_json(silent=True) or {}
    with get_conn() as conn:
        o = order_by_token(conn, payload.get("order_token"), lock=True)
        row = conn.execute("SELECT status, payment_status FROM orders WHERE id = %s",
                           (o["id"],)).fetchone()
        if row["status"] != "RECEIVED":
            raise ApiError(409, f"'{STATUS_LABEL[row['status']]}' 상태의 주문은 취소할 수 없습니다")
        if row["payment_status"] == "PAID":
            raise ApiError(409, "이미 결제된 주문은 환불이 필요하므로 트럭 앞에서 사장님께 말씀해 주세요")
        conn.execute("UPDATE orders SET status = 'CANCELED', updated_at = now() WHERE id = %s",
                     (o["id"],))
        return jsonify(order=get_order_by_id(conn, o["id"]))


@app.get("/api/menus/<int:menu_id>/reviews")
def public_menu_reviews(menu_id):
    with get_conn() as conn:
        menu = get_menu(conn, menu_id)
        rows = conn.execute(
            "SELECT rating, comment, created_at FROM reviews WHERE menu_id = %s "
            "ORDER BY created_at DESC LIMIT 30", (menu_id,)).fetchall()
    return jsonify(menu=menu, reviews=[
        {"rating": r["rating"], "comment": r["comment"], "date": fmt_kst(r["created_at"])[:10]}
        for r in rows])


def order_by_token(conn, token, lock=False):
    if not isinstance(token, str) or not 10 <= len(token) <= 64:
        raise ApiError(401, "주문 확인 정보가 없습니다. 이 휴대폰에서 주문한 내역만 리뷰할 수 있습니다")
    row = conn.execute(
        "SELECT id, order_no, business_date, status FROM orders WHERE order_token = %s"
        + (" FOR UPDATE" if lock else ""), (token,)).fetchone()
    if not row:
        raise ApiError(401, "주문 확인 정보가 올바르지 않습니다")
    return row


@app.get("/api/reviews/mine")
def public_my_reviews():
    """X-Order-Token 헤더의 주문에서 리뷰할 수 있는 메뉴와 이미 남긴 별점"""
    with get_conn() as conn:
        o = order_by_token(conn, request.headers.get("X-Order-Token"))
        items = conn.execute(
            "SELECT DISTINCT oi.menu_id, oi.menu_name, r.rating, r.comment "
            "FROM order_items oi LEFT JOIN reviews r "
            "  ON r.order_id = oi.order_id AND r.menu_id = oi.menu_id "
            "WHERE oi.order_id = %s AND oi.menu_id IS NOT NULL ORDER BY oi.menu_id",
            (o["id"],)).fetchall()
    return jsonify(order_no=o["order_no"], status=o["status"],
                   can_review=o["status"] == "DONE", items=items)


@app.post("/api/reviews")
def public_create_review():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise ApiError(400, "JSON 본문이 필요합니다")
    menu_id, rating = payload.get("menu_id"), payload.get("rating")
    if not is_int(menu_id):
        raise ApiError(400, "menu_id 가 필요합니다")
    if not is_int(rating) or not 1 <= rating <= 5:
        raise ApiError(400, "별점은 1~5 사이 정수입니다")
    comment = payload.get("comment") or None
    if comment is not None:
        if not isinstance(comment, str):
            raise ApiError(400, "리뷰 내용은 문자열이어야 합니다")
        comment = comment.strip()[:200] or None
    with get_conn() as conn:
        o = order_by_token(conn, payload.get("order_token"), lock=True)
        if o["status"] != "DONE":
            raise ApiError(409, "음식을 받은 뒤(완료된 주문)에 리뷰를 남길 수 있습니다")
        if not conn.execute("SELECT 1 FROM order_items WHERE order_id = %s AND menu_id = %s",
                            (o["id"], menu_id)).fetchone():
            raise ApiError(400, "이 주문에 포함된 메뉴만 리뷰할 수 있습니다")
        row = conn.execute(
            "INSERT INTO reviews (menu_id, order_id, rating, comment) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (order_id, menu_id) DO NOTHING RETURNING id",
            (menu_id, o["id"], rating, comment)).fetchone()
        if not row:
            raise ApiError(409, "이미 리뷰를 남긴 메뉴입니다")
        menu = get_menu(conn, menu_id)
    return jsonify(review_id=row["id"], menu=menu), 201


# ---------------------------------------------------------------- 운영자 API
@app.before_request
def require_admin_pin():
    if request.path.startswith("/api/admin/"):
        given = request.headers.get("X-Admin-Pin", "")
        if not ADMIN_PIN or not hmac.compare_digest(given.encode(), ADMIN_PIN.encode()):
            raise ApiError(401, "운영자 PIN이 올바르지 않습니다")


@app.get("/api/admin/config")
def admin_config():
    return jsonify(ok=True, s3_enabled=S3_ENABLED, s3_bucket=S3_BUCKET or None,
                   aws_region=AWS_REGION or None)


@app.get("/api/admin/menus")
def admin_menus():
    with get_conn() as conn:
        return jsonify(menus=list_menus(conn))


@app.post("/api/admin/menus")
def admin_create_menu():
    fields = validate_menu_fields(request.get_json(silent=True), partial=False)
    with get_conn() as conn:
        try:
            row = conn.execute(
                "INSERT INTO menus (truck_id, name, price, sold_out, image_url, sort_order) "
                "VALUES (%s, %s, %s, %s, %s, "
                "  (SELECT COALESCE(MAX(sort_order), 0) + 1 FROM menus WHERE truck_id = %s)) "
                "RETURNING id",
                (TRUCK_ID, fields["name"], fields["price"], fields.get("sold_out", False),
                 fields.get("image_url"), TRUCK_ID)).fetchone()
        except psycopg.errors.UniqueViolation:
            raise ApiError(409, f"이미 있는 메뉴 이름입니다: {fields['name']}")
        return jsonify(menu=get_menu(conn, row["id"])), 201


@app.patch("/api/admin/menus/<int:menu_id>")
def admin_update_menu(menu_id):
    """이름·가격·품절·사진 변경. 가격을 바꿔도 지난 주문은 order_items 의 스냅샷 가격이 그대로 남는다"""
    fields = validate_menu_fields(request.get_json(silent=True), partial=True)
    if not fields:
        raise ApiError(400, "변경할 항목(name, price, sold_out, image_url)이 없습니다")
    sets = ", ".join(f"{k} = %s" for k in fields)  # 키는 검증 함수가 정한 컬럼명뿐(사용자 입력 아님)
    with get_conn() as conn:
        try:
            row = conn.execute(
                f"UPDATE menus SET {sets} WHERE id = %s AND truck_id = %s RETURNING id",
                (*fields.values(), menu_id, TRUCK_ID)).fetchone()
        except psycopg.errors.UniqueViolation:
            raise ApiError(409, f"이미 있는 메뉴 이름입니다: {fields.get('name')}")
        if not row:
            raise ApiError(404, "메뉴를 찾을 수 없습니다")
        return jsonify(menu=get_menu(conn, menu_id))


@app.get("/api/admin/reviews")
def admin_reviews():
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT r.id, r.rating, r.comment, r.created_at, m.name AS menu_name, "
            "       o.order_no, o.business_date "
            "FROM reviews r JOIN menus m ON m.id = r.menu_id JOIN orders o ON o.id = r.order_id "
            "WHERE m.truck_id = %s ORDER BY r.created_at DESC LIMIT 100", (TRUCK_ID,)).fetchall()
    return jsonify(reviews=[{
        "id": r["id"], "rating": r["rating"], "comment": r["comment"],
        "menu_name": r["menu_name"], "order_no": r["order_no"],
        "business_date": r["business_date"].isoformat(), "created_at": fmt_kst(r["created_at"]),
    } for r in rows])


@app.delete("/api/admin/reviews/<int:review_id>")
def admin_delete_review(review_id):
    with get_conn() as conn:
        row = conn.execute("DELETE FROM reviews WHERE id = %s RETURNING id", (review_id,)).fetchone()
    if not row:
        raise ApiError(404, "리뷰를 찾을 수 없습니다")
    return jsonify(deleted=review_id)


@app.post("/api/admin/orders")
def admin_create_order():
    payload = request.get_json(silent=True)
    mark_paid = isinstance(payload, dict) and payload.get("paid") is True
    order = create_order(payload, "ONSITE", mark_paid=mark_paid)
    return jsonify(order=order), 201


@app.get("/api/admin/orders")
def admin_orders():
    flt = request.args.get("filter", "active")
    statuses = {"active": ["RECEIVED", "COOKING"], "done": ["DONE"], "all": None}
    if flt not in statuses:
        raise ApiError(400, "filter 는 active, done, all 중 하나입니다")
    with get_conn() as conn:
        orders = load_orders(conn, today_kst(), statuses=statuses[flt])
        cap = capacity(conn)
    if flt == "active":
        orders = kitchen_sort(orders)  # 조리 순서(현장 우선)대로 내려 준다
    return jsonify(date=today_kst().isoformat(), orders=orders,
                   priority_aging_min=PRIORITY_AGING_MIN, capacity=cap)


@app.post("/api/admin/orders/<int:order_id>/status")
def admin_change_status(order_id):
    payload = request.get_json(silent=True) or {}
    target = payload.get("status")
    if target not in STATUS_LABEL:
        raise ApiError(400, "status 는 RECEIVED, COOKING, DONE, CANCELED 중 하나입니다")
    with get_conn() as conn:
        row = conn.execute(
            "SELECT status, payment_status FROM orders WHERE id = %s AND truck_id = %s FOR UPDATE",
            (order_id, TRUCK_ID),
        ).fetchone()
        if not row:
            raise ApiError(404, "주문을 찾을 수 없습니다")
        current = row["status"]
        if target not in TRANSITIONS.get(current, set()):
            raise ApiError(409, f"'{STATUS_LABEL[current]}' 상태에서 '{STATUS_LABEL[target]}'(으)로 "
                                "변경할 수 없습니다")
        if target == "COOKING" and row["payment_status"] != "PAID":
            raise ApiError(409, "결제 확인 후에 조리를 시작할 수 있습니다")
        conn.execute("UPDATE orders SET status = %s, updated_at = now() WHERE id = %s",
                     (target, order_id))
        return jsonify(order=get_order_by_id(conn, order_id))


@app.post("/api/admin/orders/<int:order_id>/pay")
def admin_confirm_payment(order_id):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT status, payment_status FROM orders WHERE id = %s AND truck_id = %s FOR UPDATE",
            (order_id, TRUCK_ID),
        ).fetchone()
        if not row:
            raise ApiError(404, "주문을 찾을 수 없습니다")
        if row["status"] == "CANCELED":
            raise ApiError(409, "취소된 주문은 결제 확인할 수 없습니다")
        if row["payment_status"] == "PAID":
            raise ApiError(409, "이미 결제 확인된 주문입니다")
        conn.execute(
            "UPDATE orders SET payment_status = 'PAID', paid_at = now(), updated_at = now() "
            "WHERE id = %s",
            (order_id,),
        )
        return jsonify(order=get_order_by_id(conn, order_id))


@app.get("/api/admin/history")
def admin_history():
    d = parse_date(request.args.get("date"))
    with get_conn() as conn:
        return jsonify(history_data(conn, d))


@app.get("/api/admin/history.csv")
def admin_history_csv():
    d = parse_date(request.args.get("date"))
    with get_conn() as conn:
        orders = load_orders(conn, d)
    return Response(
        history_csv(orders).encode("utf-8"),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="orders-{d.isoformat()}.csv"'},
    )


@app.post("/api/admin/backup")
def admin_backup():
    payload = request.get_json(silent=True) or {}
    d = parse_date(payload.get("date") or request.args.get("date"))
    s3 = s3_client()
    with get_conn() as conn:
        data = history_data(conn, d)
    data["exported_at"] = datetime.now(KST).isoformat(timespec="seconds")
    base = f"{s3_prefix()}{d.isoformat()}/"
    files = [
        (base + "orders.csv", history_csv(data["orders"]).encode("utf-8"), "text/csv; charset=utf-8"),
        (base + "orders.json", json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"),
         "application/json; charset=utf-8"),
    ]
    uploaded = []
    for key, body, ctype in files:
        s3_call(s3.put_object, Bucket=S3_BUCKET, Key=key, Body=body, ContentType=ctype)
        uploaded.append({"key": key, "uri": f"s3://{S3_BUCKET}/{key}", "size": len(body)})
    log.info("backup uploaded: %s", [u["uri"] for u in uploaded])
    return jsonify(date=d.isoformat(), bucket=S3_BUCKET,
                   total_orders=data["summary"]["total_orders"], files=uploaded), 201


@app.get("/api/admin/backups")
def admin_backups():
    if not S3_ENABLED:
        return jsonify(enabled=False, message="S3 미설정", backups=[])
    s3 = s3_client()
    paginator = s3.get_paginator("list_objects_v2")
    objects = []
    for page in s3_call(lambda: list(paginator.paginate(Bucket=S3_BUCKET, Prefix=s3_prefix()))):
        objects.extend(page.get("Contents", []))
    objects.sort(key=lambda o: o["Key"], reverse=True)
    backups = [{
        "key": o["Key"],
        "size": o["Size"],
        "last_modified": fmt_kst(o["LastModified"]),
        "url": s3_call(s3.generate_presigned_url, "get_object",
                       Params={"Bucket": S3_BUCKET, "Key": o["Key"]}, ExpiresIn=PRESIGN_SECONDS),
    } for o in objects]
    return jsonify(enabled=True, bucket=S3_BUCKET, prefix=s3_prefix(),
                   expires_in=PRESIGN_SECONDS, backups=backups)


init_db()
