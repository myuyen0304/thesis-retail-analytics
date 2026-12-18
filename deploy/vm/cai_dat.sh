#!/usr/bin/env bash
# Cài Airflow production lên máy AWS EC2 (Ubuntu 24.04, x86_64) bằng Docker Compose (phiếu d2, P3). Hướng dẫn: deploy/vm/README_vm.md.
# Vận hành cách 2: máy chỉ bật quanh lịch 08:00 (EventBridge bật 07:45; timer retail-tat-khi-xong tắt khi lượt đã xong).
#
#   sudo bash cai_dat.sh --code /tmp/code_213e8fb.tar --phu /tmp/vm_p1p3.tar [--da-tat-lich-may-pm] [--cap-nhat-code]
#
# Chạy lại nhiều lần được. Lần 1 dừng sau khi tạo .env.airflow.local để PM điền; lần 2 (đã điền, đã chép data/) mới dựng
# image và bật container. Không phụ thuộc tên user admin của VM (ubuntu của AMI, hay tên khác): chỉ cần chạy bằng sudo.
# Airflow chạy dưới user hệ thống retail; container chạy uid 50000 như image gốc.
#
# Cách A: code bị băm vào code_version lấy từ commit 213e8fb (đúng bản đang active trên Databricks); các file P1–P3 lấy từ
# nhánh P1–P3 (tar --phu). Trước và sau khi dựng image đều so code_version; lệch thì dừng, không dựng thêm release.
set -euo pipefail

KY_VONG_CODE_VERSION="d87e8add0459252d1f89b831f4ac8c8e59c680864ee1cebac7e117c5cdbfa1d2"
RUN_USER="retail"
APP_DIR="/home/${RUN_USER}/retail-analytics"
CODE_TAR=""
PHU_TAR=""
DA_TAT_LICH=0
CAP_NHAT_CODE=0
AIRFLOW_UID=50000

loi() { echo "DỪNG: $*" >&2; exit 1; }
buoc() { echo; echo "=== $* ==="; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --code) CODE_TAR="$2"; shift 2 ;;
    --phu) PHU_TAR="$2"; shift 2 ;;
    --da-tat-lich-may-pm) DA_TAT_LICH=1; shift ;;
    --cap-nhat-code) CAP_NHAT_CODE=1; shift ;;
    *) loi "tham số lạ: $1 (xem đầu file)" ;;
  esac
done

[[ $EUID -eq 0 ]] || loi "chạy bằng sudo"
. /etc/os-release
[[ "$ID" == "ubuntu" ]] || loi "script viết cho Ubuntu, máy này là $ID"
[[ "$(uname -m)" == "x86_64" ]] || loi "cần VM x86_64 (image Airflow dựng cho amd64)"

# ---------------------------------------------------------------- 1. Docker Engine + compose plugin
buoc "1. Docker Engine và compose plugin"
if docker compose version >/dev/null 2>&1; then
  echo "Đã có: $(docker --version); $(docker compose version)"
else
  # Theo hướng dẫn chính thức docs.docker.com/engine/install/ubuntu (apt repository).
  apt-get update
  apt-get install -y ca-certificates curl
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${UBUNTU_CODENAME:-$VERSION_CODENAME} stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
# Docker tự lên mỗi lần máy Start; container có restart: unless-stopped tự lên theo, nên lịch 08:00 chạy mà không cần SSH.
systemctl enable --now docker >/dev/null
systemctl enable containerd >/dev/null 2>&1 || true
systemctl is-enabled docker >/dev/null || loi "docker.service chưa enable"

# ---------------------------------------------------------------- 2. User chạy Airflow
buoc "2. User ${RUN_USER}"
id "$RUN_USER" >/dev/null 2>&1 || useradd -m -s /bin/bash "$RUN_USER"
usermod -aG docker "$RUN_USER"
# Lệnh tắt cho mọi thao tác compose: luôn kèm --env-file (compose không lấy biến ${...} từ env_file).
if ! grep -q 'alias dc=' "/home/${RUN_USER}/.bashrc"; then
  echo "alias dc='docker compose --env-file .env.airflow.local -f docker-compose.airflow.yml'" >> "/home/${RUN_USER}/.bashrc"
fi
echo "User ${RUN_USER} thuộc nhóm docker; lệnh tắt: dc (chạy trong ${APP_DIR})."

# ---------------------------------------------------------------- 3. Tường lửa trong VM
buoc "3. Tường lửa ufw: chỉ mở SSH"
# Lớp chính là Security Group của EC2 (chỉ mở 22 cho IP của PM). ufw là lớp thứ hai. Cổng 8080 bind 127.0.0.1 nên không ra mạng.
ufw allow OpenSSH >/dev/null
ufw --force enable >/dev/null
ufw status | sed -n '1,6p'

# ---------------------------------------------------------------- 4. Code (cách A)
buoc "4. Code: 213e8fb + file P1–P3"
if [[ -f "$APP_DIR/scripts/pipeline/cli.py" && $CAP_NHAT_CODE -eq 0 ]]; then
  echo "Đã có code ở $APP_DIR, giữ nguyên (muốn thay code thì thêm --cap-nhat-code)."
else
  [[ -f "$CODE_TAR" && -f "$PHU_TAR" ]] || loi "cần --code <tar của 213e8fb> và --phu <tar file P1–P3> (README_vm.md bước 2)"
  STAGE="$(mktemp -d)"
  tar -xf "$CODE_TAR" -C "$STAGE"
  tar -xf "$PHU_TAR" -C "$STAGE"
  CV="$(python3 "$STAGE/deploy/vm/code_version.py" "$STAGE")"
  echo "code_version của gói: $CV"
  echo "code_version kỳ vọng: $KY_VONG_CODE_VERSION"
  [[ "$CV" == "$KY_VONG_CODE_VERSION" ]] || loi "code_version lệch bản active; không dựng image (dựng sẽ tạo release mới ~183 bảng). Báo Claude."
  if [[ -d "$APP_DIR/scripts" ]]; then
    # Xóa code cũ trong các thư mục bị băm để file thừa của bản trước không làm lệch code_version. Không đụng data/,
    # warehouse/, backups/, .env.airflow.local.
    rm -rf "$APP_DIR/scripts" "$APP_DIR/retail_dbt" "$APP_DIR/apps" "$APP_DIR/deploy"
  fi
  mkdir -p "$APP_DIR"
  cp -a "$STAGE/." "$APP_DIR/"
  rm -rf "$STAGE"
fi
CV="$(python3 "$APP_DIR/deploy/vm/code_version.py" "$APP_DIR")"
[[ "$CV" == "$KY_VONG_CODE_VERSION" ]] || loi "code_version của $APP_DIR = $CV, khác $KY_VONG_CODE_VERSION. Báo Claude."
echo "ĐẠT: code_version = $CV (bằng bản active)."

# ---------------------------------------------------------------- 5. Thư mục chạy
buoc "5. Thư mục data/, warehouse/, backups/"
cd "$APP_DIR"
mkdir -p data data/ui_nhap_cloud data_demo warehouse/pipeline/docker warehouse/ui_nhap backups
# Container ghi vào ba thư mục mount warehouse/pipeline, backups, data/ui_nhap_cloud bằng uid 50000 (user airflow của image);
# phần còn lại thuộc retail. Chỉ đổi chủ file đang sai chủ: chạy lại lúc container đang chạy không làm gián đoạn ghi.
GHI=("$APP_DIR/warehouse/pipeline" "$APP_DIR/backups" "$APP_DIR/data/ui_nhap_cloud")
chown "$RUN_USER:$RUN_USER" "$APP_DIR"
find "$APP_DIR" -mindepth 1 \( -path "${GHI[0]}" -o -path "${GHI[1]}" -o -path "${GHI[2]}" \) -prune \
  -o \( ! -user "$RUN_USER" -o ! -group "$RUN_USER" \) -exec chown -h "$RUN_USER:$RUN_USER" {} +
find "${GHI[@]}" \( ! -uid "$AIRFLOW_UID" -o ! -gid 0 \) -exec chown -h "$AIRFLOW_UID:0" {} +
chmod 700 backups

# ---------------------------------------------------------------- 6. File secret
buoc "6. .env.airflow.local"
ENV_FILE="$APP_DIR/.env.airflow.local"
if [[ ! -f "$ENV_FILE" ]]; then
  install -m 600 -o "$RUN_USER" -g "$RUN_USER" "$APP_DIR/.env.airflow.example" "$ENV_FILE"
  echo "Đã tạo $ENV_FILE (quyền 600) từ mẫu. Điền giá trị theo README_vm.md bước 4, chép data/ theo bước 5,"
  echo "rồi chạy lại đúng lệnh này. Chưa dựng image."
  exit 0
fi
chown "$RUN_USER:$RUN_USER" "$ENV_FILE"
chmod 600 "$ENV_FILE"

# Đọc giá trị một khóa (dòng cuối thắng như compose), không in ra màn hình.
gia_tri() { grep -E "^[[:space:]]*$1=" "$ENV_FILE" | tail -n 1 | cut -d= -f2- | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/"; return 0; }

RONG="$(grep -nE '^[[:space:]]*[A-Za-z_][A-Za-z0-9_]*=[[:space:]]*$' "$ENV_FILE" | cut -d= -f1 || true)"
[[ -z "$RONG" ]] || loi "các dòng sau để trống, điền hoặc xóa hẳn dòng (biến rỗng đè giá trị mặc định): $(echo $RONG)"

BAT_BUOC="RETAIL_AIRFLOW_ADMIN_USER RETAIL_AIRFLOW_ADMIN_PASSWORD AIRFLOW_JWT_SECRET AIRFLOW_DB_PASSWORD
RETAIL_PIPELINE_SCHEDULE_ENABLED RETAIL_PIPELINE_DEFAULT_TARGET RETAIL_BACKUP_SCHEDULE_ENABLED"
if [[ "$(gia_tri RETAIL_PIPELINE_DEFAULT_TARGET)" == "databricks" ]]; then
  BAT_BUOC="$BAT_BUOC DATABRICKS_HOST DATABRICKS_WAREHOUSE_ID RETAIL_DATABRICKS_CATALOG RETAIL_PIPELINE_CLIENT_ID
RETAIL_PIPELINE_CLIENT_SECRET RETAIL_APP_DBX_CLIENT_ID RETAIL_APP_DBX_CLIENT_SECRET RETAIL_AI_DBX_CLIENT_ID
RETAIL_AI_DBX_CLIENT_SECRET RETAIL_NHAP_VOLUME RETAIL_AUTH_BACKUP_DSN"
fi
THIEU=""
for key in $BAT_BUOC; do [[ -n "$(gia_tri "$key")" ]] || THIEU="$THIEU $key"; done
[[ -z "$THIEU" ]] || loi "thiếu giá trị:$THIEU"
[[ "$(gia_tri RETAIL_AIRFLOW_ADMIN_USER)" != "admin" ]] || loi "RETAIL_AIRFLOW_ADMIN_USER không được là admin"
for key in AIRFLOW_DB_PASSWORD AIRFLOW_JWT_SECRET RETAIL_AIRFLOW_ADMIN_PASSWORD; do
  v="$(gia_tri "$key")"
  [[ ${#v} -ge 20 ]] || loi "$key ngắn hơn 20 ký tự; sinh bằng: openssl rand -hex 32"
done
[[ "$(gia_tri AIRFLOW_DB_PASSWORD)" =~ ^[A-Za-z0-9_-]+$ ]] || loi "AIRFLOW_DB_PASSWORD chỉ dùng chữ, số, _ và - (nằm trong URL kết nối)"
if [[ "$(gia_tri RETAIL_PIPELINE_SCHEDULE_ENABLED)" == "true" || "$(gia_tri RETAIL_BACKUP_SCHEDULE_ENABLED)" == "true" ]]; then
  [[ $DA_TAT_LICH -eq 1 ]] || loi "lịch đang bật trong .env.airflow.local của VM. Bước BẮT BUỘC: tắt lịch và dừng Airflow trên máy PM
  (README_vm.md bước 6) rồi mới chạy lại với --da-tat-lich-may-pm. Hai nơi cùng ghi sẽ đè sổ release và bản sao lưu."
fi
echo "ĐẠT: đủ biến, quyền 600 (không in giá trị)."

# ---------------------------------------------------------------- 7. Dữ liệu
buoc "7. data/"
[[ -f data/sales.csv && -f data/orders.csv ]] || loi "data/ chưa có dữ liệu (README_vm.md bước 5)"
echo "data/: $(du -sh data | cut -f1); state.json: $([[ -f warehouse/pipeline/docker/state.json ]] && echo có || echo không có)"

# ---------------------------------------------------------------- 8. Dựng image, kiểm lại, bật
buoc "8. Dựng image và bật Airflow"
chay_dc() { sudo -u "$RUN_USER" -H bash -c 'cd "$1" && shift && docker compose --env-file .env.airflow.local -f docker-compose.airflow.yml "$@"' _ "$APP_DIR" "$@"; }
chay_dc config -q
chay_dc build
CV_IMAGE="$(sudo -u "$RUN_USER" docker run --rm --network none --entrypoint /opt/pipeline/bin/python -w /opt/retail \
  retail-airflow:local -c 'from scripts.pipeline.cli import code_version; print(code_version())')"
echo "code_version trong image: $CV_IMAGE"
[[ "$CV_IMAGE" == "$KY_VONG_CODE_VERSION" ]] || loi "code_version trong image lệch; không bật container. Báo Claude."
sudo -u "$RUN_USER" docker run --rm --network none --entrypoint pg_dump retail-airflow:local --version
chay_dc up -d airflow-api airflow-scheduler airflow-dag-processor

# ---------------------------------------------------------------- 9. Tự tắt máy khi lượt 08:00 xong
buoc "9. systemd timer retail-tat-khi-xong (mỗi 10 phút từ 09:30)"
# Chỉ tắt khi không còn lượt nào chạy và lượt 08:00 hôm nay đã kết thúc; có /home/retail/giu_may_bat thì giữ máy.
# Mỗi lần chạy script này đều tạo file cờ: PM đang làm việc trên máy. Lý do: unpause retail_batch_pipeline lúc chiều thì
# Airflow (catchup=False) tạo ngay lượt 08:00 của hôm đó; lượt xong là máy đủ điều kiện tắt, giữa lúc đang nghiệm thu.
# PM xóa file cờ ở bước cuối README §12.
install -d -o "$RUN_USER" -g "$RUN_USER" "/home/${RUN_USER}"
[[ -e "/home/${RUN_USER}/giu_may_bat" ]] || sudo -u "$RUN_USER" touch "/home/${RUN_USER}/giu_may_bat"
install -m 644 "$APP_DIR/deploy/vm/retail-tat-khi-xong.service" /etc/systemd/system/retail-tat-khi-xong.service
install -m 644 "$APP_DIR/deploy/vm/retail-tat-khi-xong.timer" /etc/systemd/system/retail-tat-khi-xong.timer
systemctl daemon-reload
systemctl enable --now retail-tat-khi-xong.timer >/dev/null
systemctl list-timers retail-tat-khi-xong.timer --no-pager | sed -n '1,3p'
echo
echo "XONG. Các DAG mới tạo đều paused. Bước tiếp theo: README_vm.md bước 8 (mở giao diện qua SSH) và bước 9 (lượt đầu)."
echo "Tự tắt máy đang TẠM NGỪNG vì có /home/${RUN_USER}/giu_may_bat. Xong việc: sudo rm /home/${RUN_USER}/giu_may_bat"
