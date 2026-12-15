"""푸드트럭 주문 관리 API (Flask + psycopg3 + PostgreSQL, 선택적으로 S3 백업)."""
import csv
import hmac
import io
import json
import logging
import os
import re
import time
from datetime import date, datetime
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

CREATE TABLE IF NOT EXISTS order_items (
    id          SERIAL PRIMARY KEY,
    order_id    INT  NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    menu_id     INT  REFERENCES menus(id),
    menu_name   TEXT NOT NULL,
    unit_price  INT  NOT NULL,
    qty         INT  NOT NULL CHECK (qty BETWEEN 1 AND 10)
);
CREATE INDEX IF NOT EXISTS idx_order_items_order ON order_items (order_id);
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
    return {
        "id": r["id"],
        "name": r["name"],
        "price": r["price"],
        "sold_out": r["sold_out"],
        "sort_order": r["sort_order"],
        "image_url": r["image_url"],
    }


def list_menus(conn):
    rows = conn.execute(
        "SELECT * FROM menus WHERE truck_id = %s ORDER BY sort_order, id", (TRUCK_ID,)
    ).fetchall()
    return [menu_row(r) for r in rows]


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
    with get_conn() as conn:
        # 같은 트럭·같은 영업일의 번호 발급을 직렬화 → 동시 주문에도 번호 중복 없음
        conn.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)",
            (TRUCK_ID, int(business_date.strftime("%Y%m%d"))),
        )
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
            "payment_status, customer_note) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (TRUCK_ID, business_date, order_no, channel, method,
             "PAID" if mark_paid else "UNPAID", note),
        ).fetchone()["id"]
        for menu_id, qty in lines:
            m = menus[menu_id]
            conn.execute(
                "INSERT INTO order_items (order_id, menu_id, menu_name, unit_price, qty) "
                "VALUES (%s, %s, %s, %s, %s)",
                (order_id, menu_id, m["name"], m["price"], qty),
            )
        return load_orders(conn, business_date, order_id=order_id)[0]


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
        return jsonify(menus=list_menus(conn))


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
    o = found[0]
    return jsonify(order={k: o[k] for k in (
        "order_no", "business_date", "status", "payment_method", "payment_status",
        "items", "total", "created_at", "updated_at")})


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


@app.patch("/api/admin/menus/<int:menu_id>")
def admin_update_menu(menu_id):
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise ApiError(400, "JSON 본문이 필요합니다")
    sets, params = [], []
    if "sold_out" in payload:
        if not isinstance(payload["sold_out"], bool):
            raise ApiError(400, "sold_out 은 true/false 여야 합니다")
        sets.append("sold_out = %s")
        params.append(payload["sold_out"])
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
        sets.append("image_url = %s")
        params.append(url)
    if not sets:
        raise ApiError(400, "변경할 항목(sold_out, image_url)이 없습니다")
    with get_conn() as conn:
        row = conn.execute(
            f"UPDATE menus SET {', '.join(sets)} WHERE id = %s AND truck_id = %s RETURNING *",
            (*params, menu_id, TRUCK_ID),
        ).fetchone()
    if not row:
        raise ApiError(404, "메뉴를 찾을 수 없습니다")
    return jsonify(menu=menu_row(row))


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
    return jsonify(date=today_kst().isoformat(), orders=orders)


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
            "UPDATE orders SET payment_status = 'PAID', updated_at = now() WHERE id = %s",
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
