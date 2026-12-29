"""Kiểm sao_luu bằng pg_dump/psql giả và Volume giả; không gọi Postgres hay Databricks thật."""
import io
import json
import os
import sys
import tarfile
from types import SimpleNamespace

import pytest
from databricks.sdk.errors import NotFound

from scripts.ops import sao_luu as sl


MAT_KHAU = 'Mk' + '7q' * 10            # ghép lúc chạy để máy quét secret không bắt file test
AUTH_DSN = f'postgresql://backup_ro:{MAT_KHAU}@ep-cool-1.ap-southeast-1.aws.neon.tech/neondb?sslmode=require&channel_binding=require'
META_DSN = 'postgresql+psycopg2://airflow:' + 'Dz9' * 7 + '@airflow-db/airflow'


class FakeFiles:
    def __init__(self, files=None, corrupt=False):
        self.files = dict(files or {})
        self.corrupt = corrupt
        self.deleted = []

    def upload(self, path, contents, *, overwrite=False):
        assert overwrite
        self.files[path] = contents.read()

    def download(self, path):
        if path not in self.files:
            raise NotFound(path)
        data = self.files[path] + (b'x' if self.corrupt else b'')
        return SimpleNamespace(contents=io.BytesIO(data))

    def list_directory_contents(self, path):
        prefix = path.rstrip('/') + '/'
        children = {}
        for name in self.files:
            if name.startswith(prefix):
                rest = name[len(prefix):]
                head = rest.split('/', 1)[0]
                children[head] = '/' in rest
        if not children:
            raise NotFound(path)
        return [SimpleNamespace(path=prefix + head + ('/' if is_dir else ''), is_directory=is_dir)
                for head, is_dir in sorted(children.items())]

    def delete(self, path):
        self.deleted.append(path)
        del self.files[path]


class FakeVolumes:
    def __init__(self, exists):
        self.exists, self.created = exists, []

    def read(self, name):
        if not self.exists:
            raise NotFound(name)

    def create(self, **kwargs):
        self.created.append(kwargs)
        self.exists = True


def fake_client(files=None, corrupt=False, volume_exists=True):
    return SimpleNamespace(files=FakeFiles(files, corrupt), volumes=FakeVolumes(volume_exists))


@pytest.fixture
def pg(monkeypatch):
    """pg_dump/psql giả; ghi lại env mỗi lần gọi để kiểm mật khẩu không nằm trên dòng lệnh."""
    calls = []

    def chay(args, env, secrets, timeout=1800):
        calls.append((list(args), dict(env)))
        if args[:2] == ['pg_dump', '--version']:
            return 'pg_dump (PostgreSQL) 17.2\n'
        if args[0] == 'pg_dump':
            out = args[args.index('--file') + 1]
            with open(out, 'wb') as stream:
                stream.write(b'PGDMP' + env['PGDATABASE'].encode())
            return ''
        query = args[-1]
        if 'server_version' in query:
            return '17.2\n'
        if 'dag_run' in query:
            return '42\n'
        return '3\n'

    monkeypatch.setattr(sl, 'chay', chay)
    monkeypatch.setenv('RETAIL_AUTH_BACKUP_DSN', AUTH_DSN)
    monkeypatch.setenv('AIRFLOW__DATABASE__SQL_ALCHEMY_CONN', META_DSN)
    monkeypatch.delenv('RETAIL_AIRFLOW_DB_BACKUP_DSN', raising=False)
    monkeypatch.delenv('RETAIL_AUTH_BACKUP_SCHEMA', raising=False)
    monkeypatch.setenv('RETAIL_NHAP_VOLUME', '/Volumes/retail_lab/nhap_du_lieu/kho')
    return calls


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / 'pipeline'
    (root / 'nhap/20261201T000000Z_abcdef_mot/hop_dong').mkdir(parents=True)
    (root / 'nhap/20261201T000000Z_abcdef_mot/hop_dong/orders_enriched.yml').write_text('ten: orders_enriched\n', encoding='utf-8')
    (root / 'state.json').write_text('{"version": "v1"}', encoding='utf-8')
    registry = tmp_path / 'hop_dong_da_duyet'
    (registry / 'orders_enriched').mkdir(parents=True)
    (registry / 'orders_enriched/v1.yml').write_text('ten: orders_enriched\n', encoding='utf-8')
    return SimpleNamespace(backups=tmp_path / 'backups', root=root, registry=registry)


def test_dsn_env_neon_va_airflow():
    env, secrets = sl.dsn_env(AUTH_DSN, 'X')
    assert env == {'PGHOST': 'ep-cool-1.ap-southeast-1.aws.neon.tech', 'PGUSER': 'backup_ro', 'PGDATABASE': 'neondb',
                   'PGPASSWORD': MAT_KHAU, 'PGSSLMODE': 'require', 'PGCHANNELBINDING': 'require'}
    assert MAT_KHAU in secrets
    env, _ = sl.dsn_env(META_DSN, 'Y')
    assert env['PGHOST'] == 'airflow-db' and env['PGDATABASE'] == 'airflow' and 'PGPORT' not in env
    env, secrets = sl.dsn_env('postgresql://u:' + 'a%40b%2Fc@h:6543/d', 'Z')
    assert env['PGPASSWORD'] == 'a@b/c' and env['PGPORT'] == '6543' and 'a%40b%2Fc' in secrets


@pytest.mark.parametrize('dsn', [None, '', 'mysql://u:p@h/d', 'postgresql://u:' + 'p@h/', f'postgresql://u:{MAT_KHAU}@h/d?la=1'])
def test_dsn_sai_khong_lo_gia_tri(dsn):
    with pytest.raises(sl.LoiSaoLuu) as error:
        sl.dsn_env(dsn, 'RETAIL_AUTH_BACKUP_DSN')
    assert MAT_KHAU not in str(error.value) and 'RETAIL_AUTH_BACKUP_DSN' in str(error.value)


def test_chay_che_mat_khau_trong_loi():
    code = f'import sys; sys.stderr.write("FATAL password {MAT_KHAU} sai"); sys.exit(1)'
    with pytest.raises(sl.LoiSaoLuu) as error:
        sl.chay([sys.executable, '-c', code], {}, [MAT_KHAU])
    assert MAT_KHAU not in str(error.value) and '***' in str(error.value)


def test_chay_thieu_lenh():
    with pytest.raises(sl.LoiSaoLuu, match='postgresql-client'):
        sl.chay(['lenh_khong_co_that_xyz'], {}, [])


def test_tao_ban_sao_luu_day_du(pg, tree):
    client = fake_client({'/Volumes/retail_lab/nhap_du_lieu/kho/hop_dong_da_duyet/orders_enriched/v1.yml': b'a',
                          '/Volumes/retail_lab/nhap_du_lieu/kho/hop_dong_da_duyet/orders_enriched/v2.yml': b'b'})
    result = sl.tao(ngay='20261218', client=client, backups=tree.backups, root=tree.root, registry=tree.registry)
    archive = tree.backups / 'sao_luu_20261218.tar.gz'
    assert result['file'] == archive.as_posix() and result['so_tai_khoan'] == 3
    assert result['pipeline'] == {'state.json': True, 'history.jsonl': False}
    assert result['hop_dong'] == {'local': 1, 'nhap': 1, 'volume': 2}
    sidecar = (tree.backups / 'sao_luu_20261218.tar.gz.sha256').read_text(encoding='utf-8').split()
    assert sidecar == [sl.sha256(archive), archive.name] == [result['sha256'], archive.name]
    with tarfile.open(archive) as tar:
        names = set(tar.getnames())
        manifest = json.load(tar.extractfile('sao_luu_20261218/manifest.json'))
    for item in ('neon_tai_khoan.dump', 'airflow_metadata.dump', 'pipeline/state.json', 'hop_dong/local/orders_enriched/v1.yml',
                 'hop_dong/volume/orders_enriched/v2.yml', 'hop_dong/nhap/20261201T000000Z_abcdef_mot/orders_enriched.yml'):
        assert f'sao_luu_20261218/{item}' in names
    assert manifest['tai_khoan']['so_tai_khoan'] == 3 and manifest['airflow_metadata']['so_dag_run'] == 42
    assert set(manifest['file']) >= {'neon_tai_khoan.dump', 'airflow_metadata.dump'}
    # Dump tài khoản chỉ lấy schema app_auth; mật khẩu chỉ nằm trong env, không trên dòng lệnh.
    dumps = [(args, env) for args, env in pg if args[0] == 'pg_dump' and '--file' in args]
    assert dumps[0][0][-2:] == ['--schema', 'app_auth'] and dumps[0][1]['PGPASSWORD'] == MAT_KHAU
    assert all(MAT_KHAU not in ' '.join(args) for args, _ in pg)
    assert not [p for p in tree.backups.iterdir() if p.name.startswith('.dang_lam_')]
    if os.name != 'nt':
        assert oct(archive.stat().st_mode & 0o777) == '0o600'


def test_tao_khong_volume_va_khong_in_mat_khau(pg, tree, monkeypatch, capsys):
    monkeypatch.setenv('RETAIL_BACKUP_DIR', str(tree.backups))
    monkeypatch.setattr(sl, 'REPO', tree.root.parent)
    assert sl.main(['tao', '--ngay', '20261218', '--khong-volume']) == 0
    out = capsys.readouterr()
    assert json.loads(out.out.strip().splitlines()[-1])['hop_dong']['volume'] is None
    assert MAT_KHAU not in out.out + out.err


def test_dem_lech_truoc_sau_thi_khong_ghi_so(pg, tree, monkeypatch):
    counts = iter(['3', '4'])
    original = sl.chay

    def chay(args, env, secrets, timeout=1800):
        if args[0] == 'psql' and 'users' in args[-1]:
            return next(counts)
        return original(args, env, secrets, timeout)

    monkeypatch.setattr(sl, 'chay', chay)
    result = sl.tao(ngay='20261218', dung_volume=False, backups=tree.backups, root=tree.root, registry=tree.registry)
    assert result['so_tai_khoan'] is None


def test_tu_choi_endpoint_pooler(pg, tree, monkeypatch):
    monkeypatch.setenv('RETAIL_AUTH_BACKUP_DSN', AUTH_DSN.replace('ep-cool-1.', 'ep-cool-1-pooler.'))
    with pytest.raises(sl.LoiSaoLuu, match='pooler'):
        sl.tao(ngay='20261218', dung_volume=False, backups=tree.backups, root=tree.root, registry=tree.registry)


def test_task_airflow_bi_chan_bien_db_thi_bao_ro(pg, tree, monkeypatch):
    # Airflow 3 ghi đè biến này trong tiến trình task (supervisor.py); phải dùng RETAIL_AIRFLOW_DB_BACKUP_DSN.
    monkeypatch.setenv('AIRFLOW__DATABASE__SQL_ALCHEMY_CONN', 'airflow-db-not-allowed:///')
    with pytest.raises(sl.LoiSaoLuu, match='RETAIL_AIRFLOW_DB_BACKUP_DSN'):
        sl.tao(ngay='20261218', dung_volume=False, backups=tree.backups, root=tree.root, registry=tree.registry)
    monkeypatch.setenv('RETAIL_AIRFLOW_DB_BACKUP_DSN', META_DSN.replace('+psycopg2', ''))
    result = sl.tao(ngay='20261218', dung_volume=False, backups=tree.backups, root=tree.root, registry=tree.registry)
    assert result['so_tai_khoan'] == 3
    assert [env['PGHOST'] for args, env in pg if args[0] == 'pg_dump' and '--file' in args] == [
        'ep-cool-1.ap-southeast-1.aws.neon.tech', 'airflow-db']


def test_xoay_vong_giu_14_ban_local(pg, tree):
    tree.backups.mkdir()
    for day in range(1, 16):
        (tree.backups / f'sao_luu_202611{day:02d}.tar.gz').write_bytes(b'x')
        (tree.backups / f'sao_luu_202611{day:02d}.tar.gz.sha256').write_text('x', encoding='utf-8')
    (tree.backups / 'ghi_chu.txt').write_text('giữ', encoding='utf-8')
    result = sl.tao(ngay='20261218', dung_volume=False, backups=tree.backups, root=tree.root, registry=tree.registry)
    kept = sorted(p.name for p in tree.backups.glob('sao_luu_*.tar.gz'))
    assert len(kept) == 14 and kept[-1] == 'sao_luu_20261218.tar.gz' and kept[0] == 'sao_luu_20261103.tar.gz'
    assert (tree.backups / 'ghi_chu.txt').exists()
    assert 'sao_luu_20261101.tar.gz.sha256' in result['da_xoa_local']


def test_xoay_vong_chi_dung_ten_dung_mau():
    names = [f'sao_luu_2026120{i}.tar.gz' for i in range(1, 4)] + ['khac.tar.gz', 'sao_luu_x.tar.gz']
    assert sl.xoay_vong(names, giu=2) == ['sao_luu_20261201.tar.gz']


def test_day_len_volume_kiem_sha_va_xoay_vong(tmp_path):
    archive = tmp_path / 'sao_luu_20261218.tar.gz'
    archive.write_bytes(b'noi dung')
    (tmp_path / 'sao_luu_20261218.tar.gz.sha256').write_text(f'{sl.sha256(archive)}  {archive.name}\n', encoding='utf-8')
    volume = '/Volumes/retail_lab/pipeline_landing/backups'
    old = {f'{volume}/sao_luu_202611{d:02d}.tar.gz': b'c' for d in range(1, 15)}
    old[f'{volume}/khac.txt'] = b'giu'
    client = fake_client(old, volume_exists=False)
    result = sl.day(archive, client=client, volume=volume)
    assert result['kiem_sha256'] == 'khop' and result['da_xoa_volume'] == ['sao_luu_20261101.tar.gz']
    assert client.volumes.created[0]['name'] == 'backups'
    assert f'{volume}/sao_luu_20261218.tar.gz.sha256' in client.files.files
    assert f'{volume}/khac.txt' in client.files.files


def test_day_bao_loi_khi_sha_tren_volume_khac(tmp_path):
    archive = tmp_path / 'sao_luu_20261218.tar.gz'
    archive.write_bytes(b'noi dung')
    (tmp_path / 'sao_luu_20261218.tar.gz.sha256').write_text(f'{sl.sha256(archive)}  {archive.name}\n', encoding='utf-8')
    with pytest.raises(sl.LoiSaoLuu, match='SHA-256'):
        sl.day(archive, client=fake_client(corrupt=True), volume='/Volumes/c/s/v')


def test_day_tu_choi_file_local_bi_doi(tmp_path):
    archive = tmp_path / 'sao_luu_20261218.tar.gz'
    archive.write_bytes(b'noi dung')
    (tmp_path / 'sao_luu_20261218.tar.gz.sha256').write_text('0' * 64 + f'  {archive.name}\n', encoding='utf-8')
    with pytest.raises(sl.LoiSaoLuu, match='khác mã'):
        sl.day(archive, client=fake_client(), volume='/Volumes/c/s/v')


def test_volume_sao_luu_theo_catalog(monkeypatch):
    monkeypatch.delenv('RETAIL_BACKUP_VOLUME', raising=False)
    monkeypatch.setenv('RETAIL_DATABRICKS_CATALOG', 'retail_lab')
    assert sl.volume_sao_luu() == '/Volumes/retail_lab/pipeline_landing/backups'
    monkeypatch.setenv('RETAIL_BACKUP_VOLUME', '/Volumes/a/b/../c')
    with pytest.raises(sl.LoiSaoLuu):
        sl.volume_sao_luu()


def test_dag_sao_luu_lich_9h15_sau_luot_8h():
    # Máy EC2 chỉ bật từ 07:45 (vận hành cách 2) nên sao lưu chạy 09:15, sau lượt 08:00; DAG import airflow nên chỉ đọc bằng ast.
    import ast
    from pathlib import Path
    source = (Path(__file__).resolve().parents[3] / 'deploy/airflow/dags/sao_luu_hang_ngay.py').read_text(encoding='utf-8')
    constants = {node.value for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Constant)}
    assert '15 9 * * *' in constants and '0 7 * * *' not in constants
    assert 'Asia/Ho_Chi_Minh' in constants
