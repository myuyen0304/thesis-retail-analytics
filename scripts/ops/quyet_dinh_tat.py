"""Quyết định có tắt máy EC2 sau lượt 08:00 không (phiếu d2, vận hành cách 2). Chỉ dùng thư viện chuẩn.

Hai lệnh, do deploy/vm/tat_khi_xong.sh gọi:

  # trong container airflow-scheduler: hỏi Airflow CLI, in một dòng JSON {"dags": [...], "runs": [...]}
  python /opt/retail/scripts/ops/quyet_dinh_tat.py thu-thap
  # trên máy VM (python3 trần): đọc JSON đó từ stdin, in quyết định; thoát 0 = tắt, 1 = giữ, 2 = lỗi (giữ)
  python3 scripts/ops/quyet_dinh_tat.py quyet --co-giu-may /home/retail/giu_may_bat

Chỉ tắt khi đủ cả ba điều kiện của phiếu, cộng một chốt an toàn:
  (a) không dag_run nào ở trạng thái running hoặc queued, ở mọi DAG;
  (b) lượt theo lịch (run_id bắt đầu bằng scheduled__) của retail_batch_pipeline ngày hôm nay (giờ Việt Nam) đã kết thúc,
      success hoặc failed;
  (c) không có file cờ giữ máy (/home/retail/giu_may_bat);
  (d) máy đã bật ít nhất 20 phút, để PM kịp tạo file cờ khi bật máy tay buổi chiều.
Không đọc được Airflow (container chưa lên, CLI lỗi) thì giữ máy; lịch Stop cứng 13:00 của EventBridge là chốt cuối.
"""
import argparse
import datetime as dt
import json
from pathlib import Path
import re
import subprocess
import sys
from zoneinfo import ZoneInfo

TZ = ZoneInfo('Asia/Ho_Chi_Minh')
DANG_CHAY = ('running', 'queued')
DA_XONG = ('success', 'failed')
CAN_XONG = ('retail_batch_pipeline',)
UPTIME_TOI_THIEU = 20 * 60
_ANSI = re.compile(r'\x1b\[[0-9;]*[A-Za-z]')


def doc_json_list(text):
    """Lấy mảng JSON cuối cùng trong stdout của Airflow CLI (rich có thể chèn mã màu, log có thể lẫn vào stdout)."""
    found = None
    for line in _ANSI.sub('', text).splitlines():
        line = line.strip()
        if not line.startswith('['):
            continue
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, list):
            found = value
    if found is None:
        raise ValueError('Không thấy mảng JSON trong kết quả Airflow CLI')
    return found


def _airflow(*args):
    result = subprocess.run(['airflow', *args, '-o', 'json'], capture_output=True, text=True, timeout=180)
    if result.returncode:
        raise RuntimeError(f'airflow {" ".join(args)} lỗi, exit={result.returncode}')
    return doc_json_list(result.stdout)


def thu_thap(can_xong=CAN_XONG, now=None):
    """Chạy trong container: mọi run running/queued của mọi DAG + các run gần đây của DAG cần xong."""
    now = now or dt.datetime.now(dt.timezone.utc)
    dags = sorted(row['dag_id'] for row in _airflow('dags', 'list'))
    runs = []
    for dag_id in dags:
        for state in DANG_CHAY:
            runs += _airflow('dags', 'list-runs', dag_id, '--state', state)
    since = (now - dt.timedelta(days=2)).strftime('%Y-%m-%d')
    for dag_id in can_xong:
        if dag_id in dags:
            runs += _airflow('dags', 'list-runs', dag_id, '--start-date', since)
    return {'dags': dags, 'runs': runs}


def _ngay_vn(value):
    moment = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    return moment.astimezone(TZ).date()


def quyet(du_lieu, *, hom_nay, co_giu_may, uptime_giay, can_xong=CAN_XONG, uptime_toi_thieu=UPTIME_TOI_THIEU):
    """Trả về (tắt hay không, lý do). Thiếu thông tin thì luôn giữ máy."""
    if co_giu_may:
        return False, 'có file cờ giữ máy'
    if uptime_giay < uptime_toi_thieu:
        return False, f'máy mới bật {int(uptime_giay // 60)} phút, chờ đủ {uptime_toi_thieu // 60} phút'
    runs = du_lieu.get('runs') or []
    dang_chay = sorted({f"{r['dag_id']}/{r['run_id']} ({r['state']})" for r in runs if r.get('state') in DANG_CHAY})
    if dang_chay:
        return False, 'còn lượt đang chạy hoặc chờ: ' + ', '.join(dang_chay)
    for dag_id in can_xong:
        if dag_id not in (du_lieu.get('dags') or []):
            return False, f'không thấy DAG {dag_id}'
        hom_nay_runs = [r for r in runs if r.get('dag_id') == dag_id and str(r.get('run_id', '')).startswith('scheduled__')
                        and _ngay_vn(r.get('run_after') or r['logical_date']) == hom_nay]
        if not hom_nay_runs:
            return False, f'{dag_id}: chưa có lượt theo lịch của ngày {hom_nay.isoformat()}'
        chua_xong = [r['run_id'] for r in hom_nay_runs if r.get('state') not in DA_XONG]
        if chua_xong:
            return False, f'{dag_id}: lượt hôm nay chưa kết thúc: ' + ', '.join(chua_xong)
    return True, 'đủ điều kiện: không lượt nào đang chạy, lượt 08:00 hôm nay đã kết thúc, không có file cờ'


def main(argv=None):
    parser = argparse.ArgumentParser(description='Quyết định tắt máy sau lượt 08:00.')
    sub = parser.add_subparsers(dest='lenh', required=True)
    sub.add_parser('thu-thap')
    p = sub.add_parser('quyet')
    p.add_argument('--co-giu-may', default='/home/retail/giu_may_bat')
    p.add_argument('--uptime-giay', type=float, help='mặc định đọc /proc/uptime')
    p.add_argument('--hom-nay', help='yyyy-mm-dd, mặc định hôm nay giờ Việt Nam')
    args = parser.parse_args(argv)
    try:
        if args.lenh == 'thu-thap':
            print(json.dumps(thu_thap(), ensure_ascii=False))
            return 0
        du_lieu = json.loads(sys.stdin.read())
        uptime = args.uptime_giay if args.uptime_giay is not None else float(
            Path('/proc/uptime').read_text().split()[0])
        hom_nay = dt.date.fromisoformat(args.hom_nay) if args.hom_nay else dt.datetime.now(TZ).date()
        tat, ly_do = quyet(du_lieu, hom_nay=hom_nay, co_giu_may=Path(args.co_giu_may).exists(), uptime_giay=uptime)
    except Exception as error:   # mọi lỗi đều nghiêng về giữ máy
        print(f'GIỮ MÁY (lỗi): {error}', file=sys.stderr)
        return 2
    print(('TẮT: ' if tat else 'GIỮ MÁY: ') + ly_do)
    return 0 if tat else 1


if __name__ == '__main__':
    sys.exit(main())
