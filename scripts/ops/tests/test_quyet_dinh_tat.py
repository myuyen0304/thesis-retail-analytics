"""Kiểm logic quyết định tắt máy EC2 sau lượt 08:00 (không gọi Airflow hay shutdown thật)."""
import datetime as dt
import io
import json
import subprocess
from types import SimpleNamespace

import pytest

from scripts.ops import quyet_dinh_tat as q


HOM_NAY = dt.date(2026, 12, 18)
DAGS = ['nhap_du_lieu_do', 'retail_batch_pipeline', 'retail_dot_pipeline', 'sao_luu_hang_ngay']


def run(dag_id='retail_batch_pipeline', state='success', when='2026-12-18T01:00:00+00:00', kind='scheduled'):
    # 01:00 UTC = 08:00 giờ Việt Nam
    return {'dag_id': dag_id, 'run_id': f'{kind}__{when}', 'state': state, 'run_after': when,
            'logical_date': when if kind == 'scheduled' else '', 'start_date': when, 'end_date': ''}


def decide(runs, co_giu_may=False, uptime=3600, dags=DAGS, hom_nay=HOM_NAY):
    return q.quyet({'dags': dags, 'runs': runs}, hom_nay=hom_nay, co_giu_may=co_giu_may, uptime_giay=uptime)


def test_tat_khi_du_dieu_kien():
    tat, ly_do = decide([run(state='success')])
    assert tat and 'đủ điều kiện' in ly_do


def test_luot_hom_nay_failed_cung_tat():
    assert decide([run(state='failed')])[0]


@pytest.mark.parametrize('state', ['running', 'queued'])
def test_luot_hom_nay_chua_xong_thi_giu(state):
    tat, ly_do = decide([run(state=state)])
    assert not tat and 'đang chạy hoặc chờ' in ly_do


def test_dag_khac_dang_chay_thi_giu():
    runs = [run(), run('sao_luu_hang_ngay', 'running', '2026-12-18T02:15:00+00:00')]
    tat, ly_do = decide(runs)
    assert not tat and 'sao_luu_hang_ngay' in ly_do


def test_luot_tay_dang_chay_khong_co_logical_date_thi_giu():
    runs = [run(), run('retail_dot_pipeline', 'queued', '2026-12-18T02:00:00+00:00', kind='manual')]
    assert not decide(runs)[0]


def test_chua_co_luot_hom_nay_thi_giu():
    tat, ly_do = decide([run(when='2026-12-17T01:00:00+00:00')])
    assert not tat and 'chưa có lượt theo lịch' in ly_do


def test_luot_tay_hom_nay_khong_thay_luot_lich():
    tat, _ = decide([run(kind='manual', when='2026-12-18T01:30:00+00:00')])
    assert not tat


def test_ngay_tinh_theo_gio_viet_nam():
    # 17:30 UTC ngày 17 = 00:30 ngày 18 giờ Việt Nam
    assert decide([run(when='2026-12-17T17:30:00+00:00')])[0]
    # 16:30 UTC ngày 17 = 23:30 ngày 17 giờ Việt Nam
    assert not decide([run(when='2026-12-17T16:30:00+00:00')])[0]


def test_ngay_lay_theo_run_after_khi_logical_date_la_hom_truoc():
    # Timetable kiểu data interval: logical_date là đầu kỳ (hôm qua), run_after mới là lúc chạy (hôm nay).
    r = run(when='2026-12-18T01:00:00+00:00')
    r['logical_date'] = '2026-12-17T01:00:00+00:00'
    assert decide([r])[0]


def test_file_co_giu_may():
    tat, ly_do = decide([run()], co_giu_may=True)
    assert not tat and 'file cờ' in ly_do


def test_may_moi_bat_thi_giu():
    tat, ly_do = decide([run()], uptime=5 * 60)
    assert not tat and 'mới bật' in ly_do


def test_khong_thay_dag_thi_giu():
    tat, ly_do = decide([run()], dags=['nhap_du_lieu_do'])
    assert not tat and 'không thấy DAG' in ly_do


def test_doc_json_list_bo_qua_log_va_mau():
    text = '[2026-12-18T01:00:00] INFO bắt đầu\n\x1b[37m[{"dag_id": "a"}]\x1b[0m\n'
    assert q.doc_json_list(text) == [{'dag_id': 'a'}]
    assert q.doc_json_list('[]\n') == []
    with pytest.raises(ValueError):
        q.doc_json_list('No data found\n')


def test_thu_thap_hoi_dung_lenh(monkeypatch):
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        if args[1:3] == ['dags', 'list']:
            out = json.dumps([{'dag_id': d} for d in ['retail_batch_pipeline', 'sao_luu_hang_ngay']])
        elif '--state' in args and args[3] == 'sao_luu_hang_ngay' and args[5] == 'running':
            out = json.dumps([run('sao_luu_hang_ngay', 'running')])
        elif '--start-date' in args:
            out = json.dumps([run()])
        else:
            out = '[]'
        return SimpleNamespace(returncode=0, stdout=out + '\n')

    monkeypatch.setattr(subprocess, 'run', fake_run)
    data = q.thu_thap(now=dt.datetime(2026, 12, 18, 3, tzinfo=dt.timezone.utc))
    assert data['dags'] == ['retail_batch_pipeline', 'sao_luu_hang_ngay']
    assert {r['dag_id'] for r in data['runs']} == {'retail_batch_pipeline', 'sao_luu_hang_ngay'}
    assert ['airflow', 'dags', 'list-runs', 'retail_batch_pipeline', '--start-date', '2026-12-16', '-o', 'json'] in calls
    assert all(c[-2:] == ['-o', 'json'] for c in calls)


def test_main_quyet_ma_thoat(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr('sys.stdin', io.StringIO(json.dumps({'dags': DAGS, 'runs': [run()]})))
    assert q.main(['quyet', '--co-giu-may', str(tmp_path / 'khong_co'), '--uptime-giay', '3600',
                   '--hom-nay', '2026-12-18']) == 0
    assert capsys.readouterr().out.startswith('TẮT')
    (tmp_path / 'co').write_text('')
    monkeypatch.setattr('sys.stdin', io.StringIO(json.dumps({'dags': DAGS, 'runs': [run()]})))
    assert q.main(['quyet', '--co-giu-may', str(tmp_path / 'co'), '--uptime-giay', '3600', '--hom-nay', '2026-12-18']) == 1
    monkeypatch.setattr('sys.stdin', io.StringIO('không phải json'))
    assert q.main(['quyet', '--uptime-giay', '3600']) == 2
