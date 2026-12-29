"""Kiểm kiem_secret: bắt token giả trong repo git tạm, không in giá trị, bỏ qua chỗ giữ chỗ.

Token giả ghép lúc chạy ('dapi' + hex) để chính file test không bị máy quét bắt.
"""
import subprocess

import pytest

from scripts.ops import kiem_secret as ks


TOKEN = 'dapi' + '0123456789abcdef' * 2
DEEPSEEK = 'sk-' + 'A1b2C3d4' * 4
OAUTH = 'dose' + 'f' * 32


def git_repo(tmp_path, files):
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
    subprocess.run(['git', '-C', str(tmp_path), 'add', '--', *files], check=True)
    return tmp_path


def test_bat_token_trong_file_dang_theo_doi_khong_in_gia_tri(tmp_path, capsys):
    repo = git_repo(tmp_path, {'sach.py': 'x = 1\n', 'cau_hinh/lo.py': f'a = 1\nTOKEN = "{TOKEN}"\n'})
    assert ks.main(['--root', str(repo)]) == 1
    out = capsys.readouterr()
    assert 'cau_hinh/lo.py:2: token_databricks' in out.out
    assert TOKEN not in out.out + out.err
    assert 'sach.py' not in out.out


def test_file_chua_theo_doi_khong_quet(tmp_path, capsys):
    repo = git_repo(tmp_path, {'sach.py': 'x = 1\n'})
    (repo / '.env.airflow.local').write_text(f'RETAIL_PIPELINE_CLIENT_SECRET={OAUTH}\n', encoding='utf-8')
    assert ks.main(['--root', str(repo)]) == 0
    assert 'SẠCH' in capsys.readouterr().out


@pytest.mark.parametrize('line, kind', [
    (f'DATABRICKS_TOKEN={TOKEN}', 'token_databricks'),
    (f'RETAIL_PIPELINE_CLIENT_SECRET={OAUTH}', 'secret_oauth_databricks'),
    (f"client_secret = '{'Zq9' * 8}'", 'client_secret'),
    (f'DEEPSEEK_API_KEY={DEEPSEEK}', 'khoa_sk'),
    ('url = "postgresql://app:' + 'Hh7' * 6 + '@ep-x.neon.tech/neondb?sslmode=require"', 'postgres_co_mat_khau'),
    ('AIRFLOW__DATABASE__SQL_ALCHEMY_CONN: postgresql+psycopg2://airflow:' + 'airflow@airflow-db/airflow',
     'postgres_co_mat_khau'),
    ('-----BEGIN ' + 'PRIVATE KEY-----', 'khoa_rieng_pem'),
])
def test_bat_tung_mau(line, kind):
    assert kind in ks.quet_dong(line)


@pytest.mark.parametrize('line', [
    "client_secret=os.environ['RETAIL_PIPELINE_CLIENT_SECRET']",
    'client_id=values[1], client_secret=values[2], auth_type="oauth-m2m"',
    'RETAIL_PIPELINE_CLIENT_SECRET=',
    'RETAIL_PIPELINE_CLIENT_SECRET=${RETAIL_PIPELINE_CLIENT_SECRET}',
    'postgresql+psycopg2://airflow:${AIRFLOW_DB_PASSWORD:?thiếu}@airflow-db/airflow',
    'RETAIL_AUTH_BACKUP_DSN=postgresql://retail_backup_ro:<mat_khau>@ep-xxx.neon.tech/neondb',
    'postgresql://user@localhost/db',
    'task-runner sk-short',
])
def test_khong_bat_cho_giu_cho(line):
    assert ks.quet_dong(line) == []


def test_ngoai_le_theo_file_va_loai(tmp_path, monkeypatch, capsys):
    line = 'x: postgresql://a:' + 'Kk8' * 6 + '@db/a\n'
    repo = git_repo(tmp_path, {'thu.yml': line, 'khac.yml': line})
    monkeypatch.setattr(ks, 'CHO_PHEP', {('thu.yml', 'postgres_co_mat_khau'): 'chỉ để thử'})
    assert ks.main(['--root', str(repo)]) == 1
    out = capsys.readouterr().out
    assert 'bỏ qua thu.yml:1' in out and 'khac.yml:1: postgres_co_mat_khau' in out


def test_file_nhi_phan_bo_qua(tmp_path):
    path = tmp_path / 'a.bin'
    path.write_bytes(b'\0\1' + TOKEN.encode())
    assert ks.quet_file(path) == []


def test_git_loi_tra_ma_2(tmp_path, capsys):
    assert ks.main(['--root', str(tmp_path / 'khong_co')]) == 2
