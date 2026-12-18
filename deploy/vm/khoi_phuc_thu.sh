#!/usr/bin/env bash
# Khôi phục thử bản sao lưu (phiếu d2, P2): pg_restore vào một Postgres TẠM trong Docker, đếm dòng, rồi xóa container tạm.
# Không đụng Neon, không đụng Postgres metadata đang chạy, không ghi lên cloud.
#
#   bash deploy/vm/khoi_phuc_thu.sh                       # bản mới nhất trong backups/
#   bash deploy/vm/khoi_phuc_thu.sh sao_luu_20261218.tar.gz
#
# Chạy bằng user thuộc nhóm docker (user retail trên VM), từ thư mục gốc của code. Thư mục backups/ thuộc uid 50000,
# quyền 700, nên mọi thao tác đọc file làm bên trong container tạm bằng root, user trên máy không cần quyền đọc.
# Đạt: số tài khoản khôi phục = số đếm lúc sao lưu (manifest.json) và dump metadata Airflow khôi phục không lỗi. Mã thoát: 0 đạt, 1 lỗi, 3 không có số để so.
set -euo pipefail

APP_DIR="${APP_DIR:-$(cd "$(dirname "$0")/../.." && pwd)}"
BACKUPS="$APP_DIR/backups"
# pg_restore phải cùng hoặc mới hơn pg_dump trong image Airflow (bản 18, deploy/airflow/Dockerfile).
PG_IMAGE="${PG_IMAGE:-postgres:18}"
FILE="${1:-}"
if [[ -n "$FILE" && ! "$FILE" =~ ^sao_luu_[0-9]{8}\.tar\.gz$ ]]; then
  echo "Tên file phải có dạng sao_luu_<yyyymmdd>.tar.gz" >&2; exit 1
fi
[[ -d "$BACKUPS" ]] || { echo "Không có thư mục $BACKUPS" >&2; exit 1; }

NAME="retail-khoi-phuc-thu-$$"
PW="$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"   # mật khẩu tạm, chỉ sống cùng container tạm
cleanup() { docker rm -f "$NAME" >/dev/null 2>&1 || true; }
trap cleanup EXIT

echo "Dựng Postgres tạm $NAME ($PG_IMAGE), không có mạng..."
docker run -d --name "$NAME" --network none -e POSTGRES_PASSWORD="$PW" \
  -v "$BACKUPS":/sao_luu:ro "$PG_IMAGE" >/dev/null
# Server tạm lúc khởi tạo chỉ nghe unix socket; chờ cổng 127.0.0.1 để chắc là server thật đã lên.
for _ in $(seq 1 60); do
  if docker exec "$NAME" pg_isready -q -h 127.0.0.1 -U postgres; then break; fi
  sleep 2
done
docker exec "$NAME" pg_isready -q -h 127.0.0.1 -U postgres || { echo "Postgres tạm không lên" >&2; exit 1; }

docker exec -i -u root -e PGPASSWORD="$PW" -e FILE="$FILE" "$NAME" bash -s <<'TRONG_CONTAINER'
set -euo pipefail
export PGHOST=127.0.0.1 PGUSER=postgres
cd /sao_luu
if [[ -z "$FILE" ]]; then
  FILE="$(ls -1 sao_luu_*.tar.gz 2>/dev/null | sort | tail -n 1 || true)"
  [[ -n "$FILE" ]] || { echo "backups/ chưa có bản sao lưu nào" >&2; exit 1; }
fi
[[ -f "$FILE" && -f "$FILE.sha256" ]] || { echo "Thiếu $FILE hoặc $FILE.sha256" >&2; exit 1; }
echo "Bản kiểm: $FILE"
sha256sum -c "$FILE.sha256"
WORK="$(mktemp -d)"
tar -xzf "$FILE" -C "$WORK"
DIR="$WORK/${FILE%.tar.gz}"
MANIFEST="$DIR/manifest.json"

so_trong_manifest() {  # manifest.json do sao_luu.py ghi, mỗi khóa một dòng (indent=2)
  grep -o "\"$1\": [0-9a-z]*" "$MANIFEST" | head -n 1 | awk '{print $2}'
}

createdb thu_tai_khoan
pg_restore --no-owner --no-privileges --exit-on-error -d thu_tai_khoan "$DIR/neon_tai_khoan.dump"
SCHEMA="$(grep -o '"schema": "[a-z_][a-z0-9_]*"' "$MANIFEST" | head -n 1 | cut -d'"' -f4)"
TK="$(psql -X -At -d thu_tai_khoan -c "select count(*) from ${SCHEMA}.users")"
TK_KV="$(so_trong_manifest so_tai_khoan)"

createdb thu_airflow
pg_restore --no-owner --no-privileges --exit-on-error -d thu_airflow "$DIR/airflow_metadata.dump"
DR="$(psql -X -At -d thu_airflow -c 'select count(*) from dag_run')"
DR_KV="$(so_trong_manifest so_dag_run)"

echo "Tài khoản (${SCHEMA}.users): khôi phục $TK, lúc sao lưu $TK_KV"
echo "Airflow dag_run: khôi phục $DR, lúc sao lưu $DR_KV (chỉ để xem: Airflow tạo dag_run liên tục nên có thể lệch vài dòng)"
echo "File khác trong bản: $(cd "$DIR" && find pipeline hop_dong -type f 2>/dev/null | wc -l) (sổ release, hợp đồng)"
if [[ "$TK_KV" == "null" || -z "$TK_KV" ]]; then
  echo "KHÔNG SO ĐƯỢC: lúc sao lưu có tài khoản mới giữa chừng nên manifest không ghi số; so tay với trang quản trị." >&2
  exit 3
fi
if [[ "$TK" != "$TK_KV" ]]; then
  echo "KHÔNG ĐẠT: số tài khoản khôi phục khác lúc sao lưu" >&2
  exit 1
fi
echo "ĐẠT: khôi phục thử khớp số tài khoản; DB metadata Airflow khôi phục được."
TRONG_CONTAINER
echo "Đã xóa Postgres tạm."
