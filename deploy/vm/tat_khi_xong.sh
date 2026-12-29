#!/usr/bin/env bash
# Tắt máy EC2 khi lượt 08:00 đã xong (vận hành cách 2). systemd timer retail-tat-khi-xong.timer gọi mỗi 10 phút từ 09:30
# giờ Việt Nam; chạy bằng root. Không bao giờ tắt cứng giữa lượt: chỉ shutdown khi scripts/ops/quyet_dinh_tat.py trả 0,
# tức đủ điều kiện (a) không dag_run running/queued, (b) lượt retail_batch_pipeline theo lịch hôm nay đã success/failed,
# (c) không có file cờ /home/retail/giu_may_bat, (d) máy đã bật ít nhất 20 phút.
# Shutdown behavior của instance là Stop, nên `shutdown -h now` = Stop (không mất đĩa). Log: journalctl -u retail-tat-khi-xong
#
# Giữ máy khi demo hoặc sửa:   sudo -u retail touch /home/retail/giu_may_bat
# Trả lại chế độ tự tắt:        sudo rm /home/retail/giu_may_bat
# Chỉ thử quyết định, không tắt: sudo bash deploy/vm/tat_khi_xong.sh --thu
set -uo pipefail

APP_DIR="${APP_DIR:-/home/retail/retail-analytics}"
CO_GIU_MAY="${CO_GIU_MAY:-/home/retail/giu_may_bat}"
THU=0
[[ "${1:-}" == "--thu" ]] && THU=1

if [[ -e "$CO_GIU_MAY" ]]; then
  echo "GIỮ MÁY: có file cờ $CO_GIU_MAY"
  exit 0
fi
cd "$APP_DIR" || { echo "GIỮ MÁY: không có $APP_DIR"; exit 0; }

# Hỏi Airflow trong container (CLI đọc DB metadata); lỗi thì giữ máy.
if ! DU_LIEU="$(timeout 600 docker compose --env-file .env.airflow.local -f docker-compose.airflow.yml exec -T airflow-scheduler \
      python /opt/retail/scripts/ops/quyet_dinh_tat.py thu-thap 2>/dev/null | tail -n 1)"; then
  echo "GIỮ MÁY: không hỏi được Airflow (container chưa lên hoặc CLI lỗi)"
  exit 0
fi

KET_QUA="$(printf '%s' "$DU_LIEU" | python3 "$APP_DIR/scripts/ops/quyet_dinh_tat.py" quyet --co-giu-may "$CO_GIU_MAY" 2>&1)"
MA=$?
echo "$KET_QUA"
if [[ $MA -eq 0 && $THU -eq 0 ]]; then
  logger -t retail-tat-khi-xong "$KET_QUA"
  /sbin/shutdown -h now
fi
exit 0
