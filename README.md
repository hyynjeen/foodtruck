# 🚚 푸드트럭 주문 관리 웹 서비스

행사장을 다니는 푸드트럭 1대(메뉴 4종)를 위한 주문 관리 서비스입니다.

- **손님**은 휴대전화 브라우저로 메뉴를 고르고, 결제 수단을 선택해 주문한 뒤 준비 상태를 확인합니다.
- **운영자**는 태블릿으로 현장 주문을 받고, POS 결제가 확인되면 "결제 확인"을 누른 뒤 접수 → 조리 중 → 완료 순으로 처리합니다.
- 결제 기능 자체(카드 승인·이체 조회)는 구현하지 않습니다. 결제는 휴대용 POS에서 하고, 서비스는 **결제 수단 선택과 운영자의 결제 확인**으로 흐름만 관리합니다.

Docker Compose로 nginx + Flask API + PostgreSQL을 묶어 AWS EC2(Ubuntu)에 배포합니다. 선택적으로 다음 AWS 연동을 사용할 수 있습니다(설정하지 않아도 로컬에서 그대로 동작).

- S3: 일일 주문 내역 백업
- IAM 역할: 액세스 키 없이 S3·CloudWatch 권한 부여
- CloudWatch Logs: 컨테이너 로그 수집

## 화면 URL

| 화면 | URL | 사용자 |
|---|---|---|
| 손님 주문 | `http://<서버>/` | 손님(모바일 웹) |
| 주문 상태 | `http://<서버>/status.html?no=주문번호` | 손님 |
| 운영자 | `http://<서버>/admin.html` | 운영자(PIN 필요) |
| 시스템 구성도 | `http://<서버>/architecture.html` | 발표·설명용 |

손님 화면 상단에는 운영자 링크를 노출하지 않습니다.

## 시스템 구성도

### 현재 구성

![현재 구성: 손님 휴대폰·운영자 태블릿 → 인터넷 → IGW → EC2(nginx → api → postgres + pgdata). api는 IAM 역할로 S3에 백업, 로그는 CloudWatch Logs로 전송](web/img/architecture-current.png)

### 확장 계획 (여러 푸드트럭)

![확장 계획: ALB → 2개 AZ의 Auto Scaling Group(EC2 또는 ECS Fargate) → RDS PostgreSQL Multi-AZ, S3 + CloudFront, ECR, CloudWatch](web/img/architecture-scale.png)

같은 그림을 서비스의 `/architecture.html`에서도 볼 수 있고, 페이지에서 PNG·SVG로 저장할 수 있습니다. 이미지 파일은 `web/img/architecture-*.png`와 `.svg`입니다.

그림을 고칠 때는 `web/architecture.html`의 인라인 SVG를 수정한 뒤, 아래 명령으로 이미지 파일을 다시 만드세요. PNG는 Chrome 또는 Edge가 설치된 PC에서 만들어집니다.

```bash
bash tools/export_diagrams.sh
```

| 구성 요소 | 역할 |
|---|---|
| nginx | 정적 파일(`/usr/share/nginx/html`) 제공, `location /api/ { proxy_pass http://api:5000; }`로 API 전달 |
| api | Flask + gunicorn. psycopg(v3)로 직접 SQL을 실행하고 주문 규칙 검증, S3 백업(boto3) 담당 |
| db | postgres:16-alpine. 이름 있는 볼륨 `pgdata`에 저장. `pg_isready` 헬스체크 |
| IAM 역할 | EC2 인스턴스 프로파일. 컨테이너(boto3)와 Docker 데몬(awslogs)이 임시 자격 증명으로 S3·CloudWatch 사용 |
| S3 | 영업 종료 백업 보관. 퍼블릭 액세스 차단을 유지하고 presigned URL(10분)로 다운로드 |
| CloudWatch Logs | `/foodtruck` 로그 그룹에 nginx·api 스트림 |

확장 계획(여러 트럭)은 구성도 페이지 2번 그림에 있습니다. ALB → Auto Scaling Group(여러 AZ의 EC2 또는 ECS Fargate) → RDS PostgreSQL Multi-AZ로 확장하고, S3 + CloudFront(메뉴 이미지), ECR(컨테이너 이미지), CloudWatch(로그·지표)를 사용합니다. 모든 테이블의 `truck_id`로 트럭별 데이터를 분리합니다.

## 폴더 구조

```
foodtruck/
├─ compose.yaml          # nginx · api · db (+ 볼륨 pgdata)
├─ compose.aws.yaml      # EC2용 오버라이드: CloudWatch Logs(awslogs)
├─ .env.example          # DB 접속 정보 · ADMIN_PIN · AWS_REGION · S3_BUCKET
├─ nginx/default.conf
├─ api/                  # Flask 앱 (app.py, Dockerfile, requirements.txt)
├─ web/                  # index.html, status.html, admin.html, architecture.html, css/, js/
│  └─ img/               # menu/ 음식 사진(출처 CREDITS.md), architecture-*.png·svg 구성도
├─ tools/export_diagrams.sh   # 구성도 인라인 SVG → 이미지 파일(SVG·PNG)
└─ tests/smoke_test.sh
```

## 로컬 실행

```bash
cp .env.example .env            # 비밀번호와 ADMIN_PIN을 바꾸세요. AWS_REGION, S3_BUCKET은 비워 둬도 됨
docker compose up -d --build
docker compose ps               # db (healthy), api, nginx 모두 Up
curl http://localhost/api/health   # {"db":"ok","status":"ok"}
bash tests/smoke_test.sh http://localhost
```

- 처음 시작할 때 api가 테이블을 만들고, 메뉴가 비어 있으면 떡볶이 4000, 순대 4000, 어묵 3000, 튀김세트 5000을 사진과 함께 넣습니다.
- `S3_BUCKET`이 비어 있으면 S3 기능이 꺼지고, 운영자 내역 탭에 **"S3 미설정"**이 표시됩니다. 나머지 기능은 모두 동작합니다.
- **학교·회사망에서 빌드 중 pip가 `CERTIFICATE_VERIFY_FAILED`로 실패하는 경우**: 그 네트워크가 HTTPS를 검사하고 있는 것입니다. 기관 루트 CA(PEM)를 `api/certs/*.crt`로 넣고 다시 빌드하세요. `*.crt`는 커밋되지 않으며, EC2에서는 필요 없습니다.

## AWS 콘솔 준비 (S3 · IAM · EC2)

### 1. S3 버킷 만들기
1. S3 → 버킷 만들기. 이름 예: `foodtruck-backup-<학번>`(전 세계에서 고유해야 함). 리전은 EC2와 같게 합니다(이 프로젝트의 EC2는 `ap-southeast-2` 시드니).
2. **"모든 퍼블릭 액세스 차단"은 켠 상태로 유지**합니다. 다운로드는 presigned URL로만 합니다.
3. 나머지는 기본값으로 생성합니다.

### 2. IAM 역할 만들기
1. IAM → 역할 → 역할 생성 → 신뢰할 수 있는 엔터티: **AWS 서비스 / EC2**.
2. 권한 정책을 연결합니다.
   - S3 권한: 실습에서는 `AmazonS3FullAccess`를 써도 됩니다. 권장하는 방법은 해당 버킷만 허용하는 인라인 정책입니다.
     ```json
     {
       "Version": "2012-10-17",
       "Statement": [
         { "Effect": "Allow", "Action": "s3:ListBucket",
           "Resource": "arn:aws:s3:::foodtruck-backup-<학번>" },
         { "Effect": "Allow", "Action": ["s3:PutObject", "s3:GetObject"],
           "Resource": "arn:aws:s3:::foodtruck-backup-<학번>/*" }
       ]
     }
     ```
   - `CloudWatchAgentServerPolicy`: awslogs 드라이버의 로그 그룹·스트림 생성과 `PutLogEvents` 권한입니다.
3. 역할 이름 예: `foodtruck-ec2-role`.

### 3. EC2 시작 · 역할 연결
1. EC2 → 인스턴스 시작: **Ubuntu Server 24.04 LTS**, t2.micro/t3.micro, 키 페어(.pem) 선택.
2. 보안 그룹 인바운드 규칙:
   - HTTP 80 – `0.0.0.0/0`
   - SSH 22 – **내 IP**
3. 고급 세부 정보 → **IAM 인스턴스 프로파일: `foodtruck-ec2-role`**. 이미 만든 인스턴스라면 작업 → 보안 → IAM 역할 수정으로 연결합니다.
4. **메타데이터 홉 제한을 2로** 설정합니다. 고급 세부 정보 → 메타데이터 응답 홉 제한 = 2로 하거나, 생성 후 아래 명령을 실행하세요. Docker 컨테이너 안의 boto3가 IAM 역할 자격 증명을 받으려면 필요합니다. 기본값 1이면 컨테이너에서 "자격 증명을 찾을 수 없습니다" 오류가 납니다.
   ```bash
   aws ec2 modify-instance-metadata-options --instance-id <i-xxxx> \
     --http-tokens required --http-put-response-hop-limit 2 --http-endpoint enabled
   ```
5. EC2에서 역할이 적용됐는지 확인합니다.
   ```bash
   sudo snap install aws-cli --classic
   aws sts get-caller-identity     # "Arn": "arn:aws:sts::...:assumed-role/foodtruck-ec2-role/i-..." 이면 정상
   aws s3 ls s3://foodtruck-backup-<학번>
   ```

## EC2 배포

```bash
# 내 PC에서
chmod 400 mykey.pem
ssh -i mykey.pem ubuntu@<EC2-퍼블릭-IP>

# EC2에서: Docker 설치
sudo apt update
sudo apt install -y docker.io docker-compose-v2 git
sudo systemctl enable --now docker          # 재부팅 시 Docker 자동 시작
sudo usermod -aG docker ubuntu && newgrp docker

# 코드 가져오기 (git clone 또는 내 PC에서 scp -i mykey.pem -r foodtruck ubuntu@<IP>:~)
git clone <저장소 URL> foodtruck && cd foodtruck
cp .env.example .env
nano .env        # POSTGRES_PASSWORD, ADMIN_PIN 변경, AWS_REGION=ap-southeast-2, S3_BUCKET=foodtruck-backup-<학번>

# AWS 연동(CloudWatch Logs 포함)으로 실행
docker compose -f compose.yaml -f compose.aws.yaml up -d --build
# (AWS 없이 실행하려면: docker compose up -d --build)

docker compose ps
bash tests/smoke_test.sh http://localhost           # EC2 안에서
bash tests/smoke_test.sh http://<EC2-퍼블릭-IP>      # 내 PC에서 (ADMIN_PIN을 두 번째 인자로)
```

- `restart: unless-stopped`이므로 EC2를 재부팅하면 Docker가 시작될 때 컨테이너도 자동으로 다시 올라옵니다.
- 로그 확인 방법:
  - CloudWatch 콘솔 → 로그 그룹 `/foodtruck` → 스트림 `nginx`, `api`
  - 명령: `aws logs tail /foodtruck --follow`
- 백업 확인: `aws s3 ls s3://foodtruck-backup-<학번>/truck-1/ --recursive`

## 주요 기능과 규칙

| 기능 | 내용 |
|---|---|
| 메뉴 · 품절 | 운영자가 품절을 켜면 손님 화면에 "품절"로 표시되고 버튼이 비활성화됩니다. 서버도 다시 검사해, 품절 메뉴가 포함된 주문을 **409 "품절된 메뉴: ○○"**로 거부합니다. |
| 주문 접수 | 손님(MOBILE)과 운영자 현장 주문(ONSITE) 두 경로가 있습니다. 주문 번호는 영업일(KST)마다 1부터 매기며, advisory lock과 UNIQUE 제약으로 동시 주문에도 겹치지 않습니다. 빈 주문, 수량 1~10 밖, 없는 메뉴는 400입니다. |
| 결제 흐름 | 결제 수단(카드/계좌이체)을 선택하면 POS 결제 안내가 나옵니다. 운영자가 "결제 확인"을 누르면 UNPAID → PAID가 됩니다. **결제 확인 전에는 조리를 시작할 수 없습니다(409).** 현장 주문은 접수할 때 결제 확인을 함께 체크할 수 있습니다. |
| 상태 변경 | 접수 → 조리 중 → 완료 순서로만 바뀝니다. 건너뛰기와 되돌리기는 409로 거부하며, 진행 중인 주문만 취소할 수 있습니다. 결제는 완료됐는데 아직 끝나지 않은 주문은 노란색으로 강조합니다. 목록은 5초마다 새로고침되고, 진행 중/완료/전체로 걸러 볼 수 있습니다. |
| 손님 상태 조회 | `/status.html?no=N`에서 오늘 주문의 상태를 큰 글씨와 진행 단계로 보여 주고 5초마다 갱신합니다. 완료되면 "픽업해 주세요", 없는 번호면 "주문을 찾을 수 없습니다"를 표시합니다. 주문 번호는 localStorage에 저장됩니다. |
| 내역 | 날짜별 전체 주문 목록과 요약(총 주문 수, 상태별·채널별 건수, 결제 완료 매출)을 보여 주고 CSV(UTF-8 BOM)로 내려받을 수 있습니다. 결제 완료 매출에서 취소된 주문은 뺍니다. |
| S3 백업 | "영업 종료 · S3 백업" 버튼은 선택한 날짜 내역을 `s3://버킷/truck-1/YYYY-MM-DD/orders.csv`와 `orders.json`으로 올립니다. "S3 백업 목록"에서 10분 유효한 presigned URL로 내려받을 수 있습니다. |
| 메뉴 사진 | 손님 화면은 메뉴를 사진 카드로 보여 줍니다(휴대폰 2열, 넓은 화면 4열). 품절 메뉴는 사진이 흑백이 되고 "품절"이 덮이며, 운영자 현장 주문 버튼에도 사진이 나옵니다. 사진 파일은 `web/img/menu/`에 두고 nginx가 제공합니다. 운영자는 메뉴 탭에서 `image_url`을 서버 경로(`/img/menu/파일.jpg`)나 https 주소로 바꾸거나 지울 수 있습니다. 비어 있으면 기본 아이콘을 표시합니다. 사진 출처는 손님 화면 하단과 `web/img/menu/CREDITS.md`에 있습니다. |
| 결제 내역(영수증) · 결제 연결 | 앱 안에서 돈이 오가지 않고 실제 결제는 트럭 앞 POS(카드) 또는 계좌이체로 합니다. 앱과 결제를 잇는 열쇠는 **주문 번호와 금액**입니다. 손님 앱은 "결제할 때 이 화면을 사장님께 보여 주세요 · 주문 번호 N · 금액 · 수단"을 크게 보여 주고, 이체는 **입금자명 뒤에 주문 번호**를 붙이도록 안내합니다(예: 홍길동37). 사장님이 같은 번호·금액의 "결제 확인 · 계좌이체 6,500원" 버튼을 누르면 서버에 `PAID`와 `paid_at`이 기록되고, 손님 영수증은 5초 안에 "결제 완료 12:34"로 바뀝니다. 실제 PG 연동은 사업자 등록·PG 계약이 필요해 범위 밖입니다. |
| 현장 주문 우선 | 진행 중 목록은 **조리 순서**로 정렬됩니다: ① 이미 조리 중 ② 우선 그룹: 현장 주문(줄 선 손님), 그리고 결제 확인 후 15분이 지난 앱 주문 ③ 나머지 앱 주문. 같은 그룹 안에서는 접수 번호 순입니다. 앱 주문이 끝없이 밀리지 않도록 15분 뒤 우선 그룹으로 올립니다(기아 방지, `PRIORITY_AGING_MIN`). 손님 앱은 이 순서 기준으로 "내 앞에 N건 대기 중"을 보여 줍니다. |
| 주문 상한 (현장 15 + 앱 10) | 진행 중(접수·조리 중) 주문 자리를 **채널별로 나눕니다: 현장 15건, 앱 10건, 합계 25건**. 앱 주문이 몰려도 줄 선 현장 손님 자리 15개는 항상 남습니다. 해당 채널이 상한에 닿으면 그 채널의 새 주문만 **409**로 거절합니다(앱: "지금은 앱 주문이 10건 진행 중이라…트럭 앞에서 주문해 주세요"). 주문 번호는 채널과 관계없이 영업일마다 하나의 번호표(1, 2, 3, …)를 같이 씁니다. 상한 검사는 번호 발급과 같은 advisory lock 안에서 하므로 동시에 들어와도 넘치지 않습니다. 손님 앱은 10초마다 `/api/menus`의 `capacity.MOBILE`을 보고 마감 배너를 띄우고 주문 버튼을 막습니다. 운영자 화면에는 현장·앱 진행 막대가 따로 나옵니다. 상한은 `app.py`의 `MAX_ACTIVE`입니다. |
| 메뉴 추가 · 가격 변경 | 운영자 "메뉴 · 리뷰" 탭에서 메뉴를 추가하고(이름 1~20자, 가격 0~1,000,000원 10원 단위) 이름과 가격을 바꿀 수 있습니다. 이름이 겹치면 409(UNIQUE 인덱스)입니다. 주문 항목은 주문 당시 이름·가격을 **스냅샷**으로 저장하므로 가격을 바꿔도 지난 주문 금액과 매출은 그대로입니다. 메뉴는 주문 이력이 있어 삭제하지 않고 품절로 내립니다. |
| 메뉴별 별점 · 리뷰 | 가게가 하나이므로 **음식마다** 별점(1~5)과 한 줄 리뷰(200자)를 받습니다. 리뷰는 **이 휴대폰으로 주문하고 음식을 받은(완료) 손님만**, 주문의 메뉴마다 1번 쓸 수 있습니다. 주문 응답에서 한 번만 주는 무작위 `order_token`(서버 DB와 손님 localStorage에만 존재)으로 본인을 확인하므로, 남의 주문 번호로는 쓸 수 없습니다. 메뉴 카드에 평균 별점과 개수가 나오고, 누르면 리뷰 목록 시트가 열립니다. 운영자는 부적절한 리뷰를 삭제할 수 있습니다. |
| 손님 주문 취소 | 손님은 "내 주문" 상세에서 **결제 전·조리 전(접수, 결제 대기)** 주문을 직접 취소할 수 있습니다(같은 `order_token`으로 본인 확인). 결제된 주문은 환불이 필요하므로 앱에서 막고(409) 사장님께 요청하도록 안내합니다. |
| 운영자 보호 | `/api/admin/*`는 `X-Admin-Pin` 헤더가 `.env`의 `ADMIN_PIN`과 같아야 하며, 다르면 401입니다. PIN은 sessionStorage에 보관합니다. |

### API

| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/api/health` | `{"status":"ok","db":"ok"}` (DB 연결 확인, 실패 시 503) |
| GET | `/api/menus` | 메뉴 목록(평균 별점 포함) + `capacity` `{"active":3,"max":25,"ONSITE":{"active":1,"max":15,"open":true},"MOBILE":{...}}` |
| POST | `/api/orders` | 모바일 주문 `{"items":[{"menu_id":1,"qty":2}],"payment_method":"CARD","customer_note":""}` |
| GET | `/api/orders/status?no=N` | 오늘 주문 상태 · 영수증 · `queue_ahead`(내 앞 대기 수) |
| POST | `/api/orders/cancel` | 손님 본인 취소 `{"order_token":"..."}` (접수·결제 전만) |
| GET | `/api/menus/<id>/reviews` | 메뉴 리뷰 목록(최근 30개) |
| GET | `/api/reviews/mine` | `X-Order-Token` 헤더의 주문에서 리뷰할 수 있는 메뉴 |
| POST | `/api/reviews` | 리뷰 작성 `{"order_token":"...","menu_id":1,"rating":5,"comment":""}` |
| GET | `/api/admin/config` | PIN 확인 + S3 설정 여부 |
| GET/POST | `/api/admin/menus` | 메뉴 목록 / 추가 `{"name":"김말이","price":3500}` |
| PATCH | `/api/admin/menus/<id>` | 이름·가격 `{"price":4500}`, 품절 `{"sold_out":true}`, 이미지 `{"image_url":"..."}` |
| GET/DELETE | `/api/admin/reviews`, `/api/admin/reviews/<id>` | 리뷰 목록 / 삭제 |
| POST | `/api/admin/orders` | 현장 주문 (`"paid": true`로 결제 확인 동시 처리) |
| GET | `/api/admin/orders?filter=active\|done\|all` | 오늘 주문 목록 (active는 조리 순서, 각 주문에 `priority`) |
| POST | `/api/admin/orders/<id>/pay` | 결제 확인 |
| POST | `/api/admin/orders/<id>/status` | `{"status":"COOKING"\|"DONE"\|"CANCELED"}` |
| GET | `/api/admin/history?date=YYYY-MM-DD`, `/api/admin/history.csv` | 내역 · CSV |
| POST | `/api/admin/backup` | S3 백업 `{"date":"YYYY-MM-DD"}` (미설정 시 503) |
| GET | `/api/admin/backups` | 백업 목록 + presigned URL (미설정 시 `"enabled":false`) |

## 시험 결과

2026-12-15에 두 환경에서 `bash tests/smoke_test.sh`를 실행했습니다.

- 로컬(Windows 11 + Docker Desktop 28.4, S3 미설정): **PASS 24 / FAIL 0**
- EC2(Ubuntu 26.04, t3.micro, ap-southeast-2, `compose.aws.yaml` 포함): **PASS 25 / FAIL 0** (S3 백업 시험 포함)

| 기능 | 시험 | 기대 | 결과 |
|---|---|---|---|
| 헬스 체크 | `GET /api/health` | 200 `db: ok` | ✅ PASS |
| 메뉴 조회 | `GET /api/menus` | 200, 시드 4종 | ✅ PASS |
| 운영자 보호 | 틀린 PIN / PIN 없이 내역 조회 | 401 / 401 | ✅ PASS |
| 운영자 보호 | 올바른 PIN | 200 | ✅ PASS |
| 모바일 주문 | 정상 주문 | 201, 주문 번호 발급 | ✅ PASS |
| 주문 검증 | 빈 주문 / 수량 11 / 없는 메뉴 / 잘못된 JSON / qty=true | 400 | ✅ PASS |
| 품절 | 품절 처리 후 해당 메뉴 주문 | 409 "품절된 메뉴: 떡볶이" | ✅ PASS |
| 결제 확인 | 결제 전 조리 시작 | 409 | ✅ PASS |
| 결제 확인 | 결제 확인 | 200, PAID | ✅ PASS |
| 상태 변경 | 접수 → 완료(건너뛰기) / 조리 중 → 접수(역행) | 409 / 409 | ✅ PASS |
| 상태 변경 | 접수 → 조리 중 → 완료 | 200 | ✅ PASS |
| 손님 상태 조회 | 있는 번호 / 없는 번호 | 200 DONE / 404 | ✅ PASS |
| 내역 | 오늘 내역 · CSV | 200, CSV는 UTF-8 BOM | ✅ PASS |
| 현장 주문 | `paid:true` 현장 주문 | 201, ONSITE · PAID | ✅ PASS (수동) |
| 동시 주문 | 주문 20건 동시 전송 | 번호 2~21 중복 없음 | ✅ PASS (수동) |
| 메뉴 이미지 | `javascript:` URL / `/img/../` 경로 / https URL / `/img/menu/*.jpg` | 400 / 400 / 200 / 200 | ✅ PASS (수동) |
| S3 미설정 | 백업 목록 / 백업 실행 | 200 `enabled:false` / 503 "S3 미설정" | ✅ PASS |
| S3 백업 | 업로드 · 목록 · presigned URL (EC2, 버킷 `foodtruck-backup-2124065`) | 201 / 200, `truck-1/날짜/orders.csv·json` 생성 | ✅ PASS (EC2) |
| CloudWatch Logs | `compose.aws.yaml`로 실행 (EC2) | `/foodtruck` 그룹에 `api`·`nginx` 스트림 | ✅ PASS (EC2) |
| S3 비공개 | 서명 없이 버킷 주소 접근 | 403 | ✅ PASS (EC2) |
| 정적 페이지 | `/`, `/status.html`, `/admin.html`, `/architecture.html`, css, js | 200 | ✅ PASS |
| 데이터 유지 | `docker compose restart` 후 | 주문 22건 그대로 | ✅ PASS |
| 데이터 유지 | `docker compose down` → `up -d` 후 | 주문 22건 그대로 | ✅ PASS |
| 데이터 유지 | EC2 재부팅(`systemctl reboot`) 후 | 컨테이너 3개 자동 기동, 주문 4건·메뉴 사진 설정 그대로, smoke test 25/25 | ✅ PASS (EC2) |
| 현장 우선 · 메뉴 · 리뷰 · 취소 | `bash tests/feature_test.sh` (35개 항목, 로컬) | 현장 주문이 앞선 모바일 주문보다 먼저, 리뷰는 완료 후 1회·토큰 필수, 메뉴 추가·중복 409·가격 검증, 가격 변경 후 지난 주문 금액 유지, 결제된 주문 취소 409 | ✅ PASS 35/35 |
| 주문 상한 | 앱 10건 진행 중 → 앱 주문 / 현장 주문, 현장 15건 → 현장 주문, 앱 1자리 남기고 10건 동시 전송, 주문 번호 | 409 / 201 / 409, 201 1건 + 409 9건, 번호는 채널 구분 없이 연속 | ✅ PASS (수동) |
| CloudWatch 설정 | `docker compose -f compose.yaml -f compose.aws.yaml config` | awslogs 설정 반영, AWS_REGION 없으면 거부 | ✅ PASS (실제 전송은 EC2에서 확인) |

## 모바일(앱) 화면

손님 화면은 휴대폰 앱이라고 보고 만들었습니다. 폭 640px 이하에서는 하단 탭(메뉴 / 내 주문)과 장바구니 바가 나오고, `manifest.webmanifest`로 홈 화면에 추가하면 주소창 없이 앱처럼 열립니다(설치 안내 팝업은 HTTPS가 있어야 뜨고, HTTP에서는 브라우저 메뉴의 "홈 화면에 추가"로 바로가기를 만듭니다).

![모바일 화면: 메뉴·장바구니 / 내 주문 / 결제 대기·취소 / 완료·별점 리뷰 / 메뉴 리뷰 시트](web/img/screens/mobile-app.png)

왼쪽부터 메뉴(별점·장바구니 바), 내 주문 목록, 결제 대기 주문(사장님께 보여 줄 번호·금액, 내 앞 대기 수, 이체 안내, 주문 취소), 완료 주문(메뉴별 별점 남기기), 메뉴 리뷰 시트입니다.

## 데이터 유지 확인 방법

주문 데이터는 이름 있는 볼륨 `pgdata`(실제 이름 `foodtruck_pgdata`)에 저장됩니다. **`docker compose down`, `restart`, 이미지 재빌드, 서버 재부팅을 해도 유지됩니다. 볼륨까지 지우는 `docker compose down -v`를 쓸 때만 삭제됩니다.**

```bash
# 1) 주문 하나 넣고 개수 확인
docker compose exec db sh -c 'psql -U $POSTGRES_USER -d $POSTGRES_DB -c "select count(*) from orders"'

# 2) 재시작 / 내렸다 올리기 / (EC2) 재부팅
docker compose restart
docker compose down && docker compose up -d
sudo reboot            # EC2: 재접속 후 docker compose ps 로 자동 기동 확인

# 3) 같은 명령으로 개수가 그대로인지 확인, 화면에서도 /admin.html 내역 탭으로 확인
docker volume ls | grep pgdata
```

## 접속이 끊길 때 (학교·회사망)

### 증상
학교망 PC에서 운영자 화면에 PIN을 넣으면 "서버에 연결할 수 없습니다"가 뜨고, 그 뒤 1~2분 동안 이 서버 IP로 가는 모든 연결(웹·SSH)이 끊겼습니다. 서버 자체는 정상이었습니다. 같은 1분 동안 EC2 자신이 퍼블릭 IP로 접속하면 60/60 성공했고, 학교망 PC는 17/60만 성공했습니다.

### 원인
요청을 하나씩 보내 보며 차단을 일으키는 요청을 찾았습니다(2026-12-15).

| 요청 | 결과 |
|---|---|
| `/admin.html`, `/js/admin.js`, `X-Admin-Pin` 헤더 | 정상 |
| `/api/admin/orders`, `/api/admin/history`, `/api/admin/backups` | 정상 |
| `/api/admin/ping`, `/api/staff/ping` | **요청 즉시 서버 IP 전체가 30초 이상 차단** |

주소에 시스템 명령어 이름인 **`ping`**이 들어가면, 학교 보안 장비가 명령어 주입 공격으로 오인해 목적지 IP를 잠시 막는 것으로 판단했습니다. 운영자 화면은 PIN을 넣는 순간 이 주소를 호출했기 때문에 로그인할 때마다 차단이 걸렸습니다.

### 조치
PIN 확인 API를 `/api/admin/ping`에서 **`/api/admin/config`**로 바꿨습니다(S3 설정도 함께 돌려주는 API라 이름도 내용에 맞습니다). 다른 API 경로에도 `ping`, `cmd`, `exec`처럼 명령어로 오인될 수 있는 단어를 쓰지 않습니다.

## 보안 메모 · 한계

- `.env`(DB 비밀번호, PIN)는 `.gitignore`로 커밋하지 않습니다. AWS 액세스 키는 어디에도 저장하지 않고 IAM 역할을 사용합니다.
- 실습 구성은 HTTP(80)만 사용하므로 PIN이 평문으로 전송됩니다. 실제 운영에서는 ALB + ACM 인증서나 Let's Encrypt로 HTTPS를 적용하세요.
- 운영자 PIN은 단일 공유 비밀번호이며, 시도 횟수 제한은 없습니다.
