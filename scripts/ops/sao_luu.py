"""Sao lưu hằng ngày cho DAG sao_luu_hang_ngay (phiếu d2, P2). Chạy trong container Airflow, cwd /opt/retail.

  python -m scripts.ops.sao_luu tao [--khong-volume]   # dump + chép file → backups/sao_luu_<yyyymmdd>.tar.gz
  python -m scripts.ops.sao_luu day --file <đường dẫn> # đẩy lên Volume, kiểm SHA-256, giữ 14 bản

Bản sao lưu gồm:
- pg_dump (định dạng custom) schema tài khoản trên Neon, chuỗi kết nối lấy từ RETAIL_AUTH_BACKUP_DSN;
- pg_dump DB metadata Airflow (RETAIL_AIRFLOW_DB_BACKUP_DSN; trong task Airflow 3 biến gốc
  AIRFLOW__DATABASE__SQL_ALCHEMY_CONN bị thay bằng giá trị chặn, chỉ dùng khi chạy tay);
- state.json, history.jsonl của root pipeline warehouse/pipeline/docker (target databricks giữ sổ thật ở
  retail_control trên cloud; file local có thì chép, không có thì ghi vào manifest);
- sổ hợp đồng: bản local warehouse/ui_nhap/hop_dong_da_duyet (scripts/ingest/contract_registry.py), bản trên Volume
  <RETAIL_NHAP_VOLUME>/hop_dong_da_duyet (KhoHopDong, đường đợt cloud) và hop_dong/ của từng yêu cầu trong nhap/.

Không bao giờ in mật khẩu: mật khẩu đi qua biến PGPASSWORD của tiến trình con, không nằm trên dòng lệnh; lỗi của
pg_dump/psql được che mọi giá trị secret trước khi in. Dòng cuối stdout là JSON cho DAG đọc.
Không DEEP CLONE bảng Databricks (quota 500 bảng); bản dữ liệu đã có snapshot bất biến, release và time travel.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
from urllib.parse import parse_qsl, unquote, urlsplit
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parents[2]
GIU = 14
TZ = ZoneInfo('Asia/Ho_Chi_Minh')
TEN = re.compile(r'^sao_luu_(\d{8})\.tar\.gz$')
TEN_SHA = re.compile(r'^sao_luu_(\d{8})\.tar\.gz\.sha256$')
# Tham số query của chuỗi kết nối → biến môi trường libpq. Tham số lạ thì dừng, không đoán.
_QUERY_ENV = {'sslmode': 'PGSSLMODE', 'channel_binding': 'PGCHANNELBINDING', 'connect_timeout': 'PGCONNECT_TIMEOUT',
              'application_name': 'PGAPPNAME', 'sslrootcert': 'PGSSLROOTCERT', 'options': 'PGOPTIONS',
              'target_session_attrs': 'PGTARGETSESSIONATTRS'}


class LoiSaoLuu(RuntimeError):
    """Lỗi đã được che secret, in ra log được."""


def _thu_muc_sao_luu():
    return Path(os.getenv('RETAIL_BACKUP_DIR') or REPO / 'backups')


def dsn_env(dsn, ten):
    """Chuỗi kết nối → (biến môi trường PG*, các giá trị cần che). Thông báo lỗi chỉ nêu tên biến, không nêu giá trị."""
    if not dsn:
        raise LoiSaoLuu(f'Thiếu {ten}')
    parts = urlsplit(dsn.strip())
    scheme = parts.scheme.split('+', 1)[0]   # postgresql+psycopg2 của Airflow → postgresql
    if scheme not in ('postgres', 'postgresql') or not parts.hostname:
        raise LoiSaoLuu(f'{ten} không phải chuỗi kết nối postgresql://user:<mật khẩu>@host/db')
    database = unquote(parts.path.lstrip('/'))
    if not parts.username or not database:
        raise LoiSaoLuu(f'{ten} thiếu user hoặc tên database')
    env = {'PGHOST': parts.hostname, 'PGUSER': unquote(parts.username), 'PGDATABASE': database}
    if parts.port:
        env['PGPORT'] = str(parts.port)
    password = unquote(parts.password) if parts.password else None
    if password:
        env['PGPASSWORD'] = password
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        if key not in _QUERY_ENV:
            raise LoiSaoLuu(f'{ten} có tham số {key} chưa hỗ trợ')
        env[_QUERY_ENV[key]] = value
    secrets = [s for s in (password, dsn.strip(), parts.password) if s]
    return env, secrets


def che(text, secrets):
    for secret in sorted(set(secrets), key=len, reverse=True):
        text = text.replace(secret, '***')
    return text


def chay(args, env, secrets, timeout=1800):
    """Chạy pg_dump/psql với biến PG*; lỗi thì ném LoiSaoLuu đã che. Không in dòng lệnh (dòng lệnh không chứa secret)."""
    full = {k: v for k, v in os.environ.items() if not k.startswith('PG')}
    full.update(env)
    try:
        result = subprocess.run(args, env=full, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError as error:
        raise LoiSaoLuu(f'Không có lệnh {args[0]} trong image (deploy/airflow/Dockerfile cài postgresql-client)') from error
    except subprocess.TimeoutExpired as error:
        raise LoiSaoLuu(f'{args[0]} quá {timeout} giây') from error
    if result.returncode:
        raise LoiSaoLuu(f'{args[0]} lỗi, exit={result.returncode}: {che(result.stderr.strip(), secrets)[-2000:]}')
    return result.stdout


def psql_mot_gia_tri(env, secrets, query):
    return chay(['psql', '-w', '-X', '-A', '-t', '-v', 'ON_ERROR_STOP=1', '-c', query], env, secrets, 300).strip()


def dump(env, secrets, out, schema=None):
    args = ['pg_dump', '-w', '--format=custom', '--file', str(out)]
    if schema:
        args += ['--schema', schema]
    chay(args, env, secrets)


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def _chep_neu_co(source, target):
    if not source.exists():
        return 0
    if source.is_dir():
        shutil.copytree(source, target)
        return sum(1 for p in target.rglob('*') if p.is_file())
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    return 1


def tai_thu_muc_volume(files, root, target):
    """Tải đệ quy một thư mục Volume qua Files API. Thư mục chưa có thì trả 0."""
    from databricks.sdk.errors import NotFound
    count = 0
    try:
        entries = list(files.list_directory_contents(root))
    except NotFound:
        return 0
    for entry in entries:
        name = entry.path.rstrip('/').rsplit('/', 1)[-1]
        if not re.fullmatch(r'[A-Za-z0-9._-]+', name) or name in ('.', '..'):
            raise LoiSaoLuu('Tên file lạ trong sổ hợp đồng trên Volume')
        if entry.is_directory:
            count += tai_thu_muc_volume(files, entry.path.rstrip('/'), target / name)
        else:
            response = files.download(entry.path)
            try:
                data = response.contents.read()
            finally:
                response.contents.close()
            target.mkdir(parents=True, exist_ok=True)
            (target / name).write_bytes(data)
            count += 1
    return count


def workspace_client():
    required = ('DATABRICKS_HOST', 'RETAIL_PIPELINE_CLIENT_ID', 'RETAIL_PIPELINE_CLIENT_SECRET')
    missing = [key for key in required if not os.getenv(key)]
    if missing:
        raise LoiSaoLuu('Thiếu ' + ', '.join(missing) + ' để đọc/ghi Volume')
    from databricks.sdk import WorkspaceClient
    return WorkspaceClient(host=os.environ['DATABRICKS_HOST'], client_id=os.environ['RETAIL_PIPELINE_CLIENT_ID'],
                           client_secret=os.environ['RETAIL_PIPELINE_CLIENT_SECRET'], auth_type='oauth-m2m')


def volume_sao_luu():
    path = os.getenv('RETAIL_BACKUP_VOLUME') or f"/Volumes/{os.getenv('RETAIL_DATABRICKS_CATALOG') or 'retail_lab'}/pipeline_landing/backups"
    path = path.rstrip('/')
    if not re.fullmatch(r'/Volumes/[A-Za-z0-9_]+/[A-Za-z0-9_]+/[A-Za-z0-9_]+', path):
        raise LoiSaoLuu('RETAIL_BACKUP_VOLUME phải có dạng /Volumes/<catalog>/<schema>/<volume>')
    return path


def xoay_vong(names, giu=GIU):
    """Từ danh sách tên file, trả các tên cần xóa: chỉ đụng file đúng mẫu sao_luu_<yyyymmdd>.tar.gz(.sha256)."""
    days = sorted({m[1] for n in names if (m := TEN.match(n) or TEN_SHA.match(n))}, reverse=True)
    keep = set(days[:giu])
    return sorted(n for n in names if (m := TEN.match(n) or TEN_SHA.match(n)) and m[1] not in keep)


def tao(*, ngay=None, dung_volume=True, client=None, backups=None, root=None, registry=None, now=None):
    """Dựng bản sao lưu local; trả dict mô tả (không chứa secret)."""
    now = now or dt.datetime.now(TZ)
    ngay = ngay or now.strftime('%Y%m%d')
    if not re.fullmatch(r'\d{8}', ngay):
        raise LoiSaoLuu('ngày phải có dạng yyyymmdd')
    backups = Path(backups or _thu_muc_sao_luu())
    root = Path(root or REPO / 'warehouse/pipeline/docker')
    registry = Path(registry or REPO / 'warehouse/ui_nhap/hop_dong_da_duyet')
    backups.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(backups, 0o700)
    except PermissionError:   # thư mục mount thuộc user khác (Docker Desktop); file vẫn 600 bên dưới
        pass
    name = f'sao_luu_{ngay}'
    schema = os.getenv('RETAIL_AUTH_BACKUP_SCHEMA', 'app_auth')
    if not re.fullmatch(r'[a-z_][a-z0-9_]*', schema):
        raise LoiSaoLuu('RETAIL_AUTH_BACKUP_SCHEMA không hợp lệ')

    auth_env, auth_secrets = dsn_env(os.getenv('RETAIL_AUTH_BACKUP_DSN'), 'RETAIL_AUTH_BACKUP_DSN')
    if '-pooler.' in auth_env['PGHOST']:
        raise LoiSaoLuu('RETAIL_AUTH_BACKUP_DSN đang trỏ endpoint pooler của Neon; pg_dump cần endpoint trực tiếp '
                        '(bỏ "-pooler" khỏi tên host)')
    # Trong task Airflow 3, AIRFLOW__DATABASE__SQL_ALCHEMY_CONN bị supervisor ghi đè thành airflow-db-not-allowed:///,
    # nên compose đặt biến riêng RETAIL_AIRFLOW_DB_BACKUP_DSN. Biến gốc chỉ dùng khi chạy tay bằng docker exec.
    airflow_dsn = os.getenv('RETAIL_AIRFLOW_DB_BACKUP_DSN') or os.getenv('AIRFLOW__DATABASE__SQL_ALCHEMY_CONN') or ''
    if airflow_dsn.startswith('airflow-db-not-allowed'):
        raise LoiSaoLuu('Thiếu RETAIL_AIRFLOW_DB_BACKUP_DSN: trong task Airflow không đọc được AIRFLOW__DATABASE__SQL_ALCHEMY_CONN '
                        '(docker-compose.airflow.yml đặt biến này từ AIRFLOW_DB_PASSWORD)')
    meta_env, meta_secrets = dsn_env(airflow_dsn, 'RETAIL_AIRFLOW_DB_BACKUP_DSN')

    with tempfile.TemporaryDirectory(dir=backups, prefix='.dang_lam_') as work:
        folder = Path(work) / name
        folder.mkdir()
        manifest = {'ten': name, 'tao_luc': now.isoformat(timespec='seconds'), 'may': socket.gethostname(),
                    'pg_dump': chay(['pg_dump', '--version'], {}, []).strip()}

        # Đếm trước và sau dump: có người tạo tài khoản giữa chừng thì không ghi số, tránh báo lệch giả khi khôi phục thử.
        count_sql = f'select count(*) from {schema}.users'
        before = int(psql_mot_gia_tri(auth_env, auth_secrets, count_sql))
        dump(auth_env, auth_secrets, folder / 'neon_tai_khoan.dump', schema)
        after = int(psql_mot_gia_tri(auth_env, auth_secrets, count_sql))
        manifest['tai_khoan'] = {'schema': schema, 'so_tai_khoan': before if before == after else None,
                                 'dem_truoc_sau': [before, after],
                                 'server_version': psql_mot_gia_tri(auth_env, auth_secrets, 'show server_version')}
        dump(meta_env, meta_secrets, folder / 'airflow_metadata.dump')
        manifest['airflow_metadata'] = {
            'server_version': psql_mot_gia_tri(meta_env, meta_secrets, 'show server_version'),
            'so_dag_run': int(psql_mot_gia_tri(meta_env, meta_secrets, 'select count(*) from dag_run'))}

        manifest['pipeline'] = {f: bool(_chep_neu_co(root / f, folder / 'pipeline' / f))
                                for f in ('state.json', 'history.jsonl')}
        manifest['hop_dong'] = {'local': _chep_neu_co(registry, folder / 'hop_dong/local')}
        nhap = 0
        for contract_dir in sorted((root / 'nhap').glob('*/hop_dong')) if (root / 'nhap').exists() else []:
            nhap += _chep_neu_co(contract_dir, folder / 'hop_dong/nhap' / contract_dir.parent.name)
        manifest['hop_dong']['nhap'] = nhap
        if dung_volume:
            client = client or workspace_client()
            kho = (os.getenv('RETAIL_NHAP_VOLUME') or '/Volumes/retail_lab/nhap_du_lieu/kho').rstrip('/')
            manifest['hop_dong']['volume'] = tai_thu_muc_volume(client.files, kho + '/hop_dong_da_duyet',
                                                                folder / 'hop_dong/volume')
        else:
            manifest['hop_dong']['volume'] = None

        manifest['file'] = {p.relative_to(folder).as_posix(): sha256(p)
                            for p in sorted(folder.rglob('*')) if p.is_file()}
        (folder / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')

        temporary = Path(work) / (name + '.tar.gz')
        with tarfile.open(temporary, 'w:gz') as tar:
            tar.add(folder, arcname=name)
        os.chmod(temporary, 0o600)
        digest = sha256(temporary)
        target = backups / (name + '.tar.gz')
        os.replace(temporary, target)
        sidecar = backups / (name + '.tar.gz.sha256')
        sidecar.write_text(f'{digest}  {target.name}\n', encoding='utf-8')
        os.chmod(sidecar, 0o600)

    removed = xoay_vong([p.name for p in backups.iterdir() if p.is_file()])
    for item in removed:
        (backups / item).unlink()
    return {'file': target.as_posix(), 'sha256': digest, 'kich_thuoc': target.stat().st_size,
            'so_tai_khoan': manifest['tai_khoan']['so_tai_khoan'], 'pipeline': manifest['pipeline'],
            'hop_dong': manifest['hop_dong'], 'da_xoa_local': removed}


def dam_bao_volume(client, path):
    from databricks.sdk.errors import NotFound
    _, _, catalog, schema, volume = path.split('/')
    try:
        client.volumes.read(f'{catalog}.{schema}.{volume}')
    except NotFound:
        from databricks.sdk.service.catalog import VolumeType
        client.volumes.create(catalog_name=catalog, schema_name=schema, name=volume, volume_type=VolumeType.MANAGED)


def day(file, *, client=None, volume=None):
    """Đẩy bản sao lưu và file .sha256 lên Volume, tải lại để kiểm SHA-256, giữ 14 bản trên Volume."""
    file = Path(file)
    if not TEN.match(file.name) or not file.exists():
        raise LoiSaoLuu('File sao lưu không đúng tên sao_luu_<yyyymmdd>.tar.gz hoặc không có')
    sidecar = file.with_name(file.name + '.sha256')
    expected = sidecar.read_text(encoding='utf-8').split()[0]
    if sha256(file) != expected:
        raise LoiSaoLuu('File local đã khác mã SHA-256 lúc tạo; không đẩy')
    client = client or workspace_client()
    volume = volume or volume_sao_luu()
    dam_bao_volume(client, volume)
    for item in (file, sidecar):
        with open(item, 'rb') as stream:
            client.files.upload(f'{volume}/{item.name}', stream, overwrite=True)
    response = client.files.download(f'{volume}/{file.name}')
    h = hashlib.sha256()
    try:
        for block in iter(lambda: response.contents.read(1 << 20), b''):
            h.update(block)
    finally:
        response.contents.close()
    if h.hexdigest() != expected:
        raise LoiSaoLuu('SHA-256 của bản trên Volume khác bản local')
    names = [entry.path.rstrip('/').rsplit('/', 1)[-1] for entry in client.files.list_directory_contents(volume)
             if not entry.is_directory]
    removed = xoay_vong(names)
    for item in removed:
        client.files.delete(f'{volume}/{item}')
    return {'volume': f'{volume}/{file.name}', 'sha256': expected, 'kiem_sha256': 'khop', 'da_xoa_volume': removed}


def main(argv=None):
    parser = argparse.ArgumentParser(description='Sao lưu hằng ngày (DAG sao_luu_hang_ngay).')
    sub = parser.add_subparsers(dest='lenh', required=True)
    p_tao = sub.add_parser('tao')
    p_tao.add_argument('--ngay', help='yyyymmdd, mặc định hôm nay giờ Việt Nam')
    p_tao.add_argument('--khong-volume', action='store_true', help='không tải sổ hợp đồng trên Volume (chạy thử local)')
    p_day = sub.add_parser('day')
    p_day.add_argument('--file', required=True)
    args = parser.parse_args(argv)
    try:
        result = (tao(ngay=args.ngay, dung_volume=not args.khong_volume) if args.lenh == 'tao' else day(args.file))
    except LoiSaoLuu as error:
        print(f'KHÔNG ĐẠT: {error}', file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
