"""Sao lưu hằng ngày 09:15, sau lượt 08:00 của pipeline (phiếu d2, P2). Logic ở scripts/ops/sao_luu.py.

Đổi 2026-12-17: 07:00 → 09:15 vì máy EC2 chỉ bật quanh lịch 08:00 (bật 07:45, tự tắt từ 09:30 khi mọi lượt đã xong,
deploy/vm/tat_khi_xong.sh). Bản sao lưu vì vậy chụp trạng thái sau lượt 08:00 của ngày.

Chỉ có lịch khi RETAIL_BACKUP_SCHEDULE_ENABLED=true, và chỉ máy chạy production đặt biến này: hai máy cùng đẩy thì ghi
đè cùng tên file trên Volume. Không dùng pool retail_writer: chỉ đọc state.json/history.jsonl (ghi nguyên tử) và các DB.
"""
from datetime import timedelta
import json
import os
import subprocess

import pendulum
from airflow.sdk import DAG, Param, get_current_context, task
from airflow.exceptions import AirflowFailException


def _call(*args, timeout):
    command = ['/opt/pipeline/bin/python', '-m', 'scripts.ops.sao_luu', *args]
    result = subprocess.run(command, cwd='/opt/retail', timeout=timeout, capture_output=True, text=True)
    # sao_luu.py không in secret và che secret trong lỗi của pg_dump/psql, nên in nguyên stdout/stderr được.
    if result.stdout:
        print(result.stdout)
    if result.stderr:
        print(result.stderr)
    if result.returncode:
        # Lỗi cấu hình/sai mã băm không tự hết khi thử lại.
        raise AirflowFailException(f'Sao lưu {args[0]} lỗi, exit={result.returncode}')
    return json.loads(result.stdout.strip().splitlines()[-1])


with DAG(
    dag_id='sao_luu_hang_ngay',
    description='pg_dump DB tài khoản + metadata Airflow, chép sổ release/hợp đồng; giữ 14 bản trên VM và Volume.',
    start_date=pendulum.datetime(2026, 12, 18, tz='Asia/Ho_Chi_Minh'),
    schedule='15 9 * * *' if os.getenv('RETAIL_BACKUP_SCHEDULE_ENABLED') == 'true' else None,
    catchup=False,
    max_active_runs=1,
    is_paused_upon_creation=True,
    dagrun_timeout=timedelta(minutes=50),
    default_args={'retries': 1, 'retry_delay': timedelta(minutes=5), 'execution_timeout': timedelta(minutes=40)},
    # day_len_volume=false: chỉ tạo bản trên đĩa (chạy thử local, không ghi cloud và không đọc sổ hợp đồng trên Volume).
    params={'day_len_volume': Param(True, type='boolean')},
    tags=['retail', 'sao_luu'],
) as dag:
    @task
    def tao_ban_sao_luu():
        args = ['tao'] if get_current_context()['params']['day_len_volume'] else ['tao', '--khong-volume']
        return _call(*args, timeout=2100)

    @task
    def day_len_volume(result):
        if not get_current_context()['params']['day_len_volume']:
            print('Bỏ qua: day_len_volume=false')
            return None
        return _call('day', '--file', result['file'], timeout=2100)

    day_len_volume(tao_ban_sao_luu())
