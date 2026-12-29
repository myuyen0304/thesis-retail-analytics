"""Quét secret trong các file git đang theo dõi (chỉ đọc).

Chạy từ root: python -X utf8 scripts/ops/kiem_secret.py [--root THU_MUC]

Có kết quả thì in `file:dòng: loại` và thoát mã 1; không bao giờ in giá trị tìm thấy. Sạch thì thoát 0; lỗi git thì 2.
Mẫu: token Databricks (PAT `dapi…`, secret OAuth `dose…`), `client_secret` gán chuỗi hằng, khóa `sk-…` (DeepSeek/OpenAI),
chuỗi kết nối Postgres có mật khẩu thật, khóa riêng PEM. Docs: docs/quan_ly_secret.md §3.
"""
import argparse
from pathlib import Path
import re
import subprocess
import sys

# Mật khẩu/giá trị rõ ràng là chỗ giữ chỗ hoặc lấy từ biến, không phải secret thật.
_GIU_CHO = re.compile(r'(?i)^(?:\$|\{|<|\*+$|x{3,}|\.{3}|…|changeme|example|your[_-]|placeholder|password$|pass$|secret$|matkhau)')

# Ngoại lệ đã xét, theo (file, loại), mỗi cái kèm lý do. Không thêm mục mới cho secret thật: thay secret rồi xóa khỏi file.
CHO_PHEP = {
    ('scripts/ops/tong_duyet.compose.yml', 'postgres_co_mat_khau'):
        'Postgres metadata của bộ Airflow thử tổng duyệt, chỉ trong mạng Docker trên máy PM, không mở cổng; '
        'không dùng trên VM',
}

MAU = (
    ('token_databricks', re.compile(r'\bdapi[0-9a-f]{32}\b')),
    ('secret_oauth_databricks', re.compile(r'\bdose[0-9a-f]{32,}\b')),
    ('khoa_sk', re.compile(r'\bsk-[A-Za-z0-9]{32,}\b')),
    ('khoa_rieng_pem', re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH |DSA |ENCRYPTED )?PRIVATE KEY-----')),
)
# client_secret gán một chuỗi hằng (không phải biến/os.environ). Nhóm 1 là giá trị.
_CLIENT_SECRET = re.compile(r'''(?i)client_secret['"]?\s*[:=]\s*['"]?([A-Za-z0-9_\-./+=~]{16,})''')
# postgres://user:<mật khẩu>@host. Nhóm 1 là mật khẩu.
_POSTGRES = re.compile(r'''postgres(?:ql)?(?:\+\w+)?://[^\s:/@'"]+:([^\s@'"/]+)@''')


def _la_gia_tri_that(value):
    return not _GIU_CHO.search(value)


def quet_dong(line):
    """Trả về danh sách loại secret có trên một dòng (không trả giá trị)."""
    found = [name for name, pattern in MAU if pattern.search(line)]
    for match in _CLIENT_SECRET.finditer(line):
        value = match.group(1)
        # client_secret=os.environ / values[2] / getenv: dấu chấm hoặc ngoặc ngay sau tên biến, không phải giá trị
        if _la_gia_tri_that(value) and not re.match(r'(?i)(?:os\.|self\.|values|config|getenv|env\b)', value):
            found.append('client_secret')
            break
    for match in _POSTGRES.finditer(line):
        if _la_gia_tri_that(match.group(1)):
            found.append('postgres_co_mat_khau')
            break
    return found


def quet_file(path):
    """Danh sách (số dòng, loại). File nhị phân bỏ qua."""
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return []
    if b'\0' in raw[:8192]:
        return []
    text = raw.decode('utf-8', errors='replace')
    return [(number, kind) for number, line in enumerate(text.splitlines(), 1) for kind in quet_dong(line)]


def file_dang_theo_doi(root):
    result = subprocess.run(['git', '-C', str(root), 'ls-files', '-z'], capture_output=True)
    if result.returncode:
        raise RuntimeError('git ls-files lỗi: ' + result.stderr.decode('utf-8', errors='replace').strip())
    return [name for name in result.stdout.decode('utf-8').split('\0') if name]


def quet(root):
    """Trả về (chỗ vi phạm, chỗ thuộc ngoại lệ CHO_PHEP); mỗi chỗ là (file, dòng, loại)."""
    root = Path(root)
    hits, allowed = [], []
    for name in file_dang_theo_doi(root):
        for number, kind in quet_file(root / name):
            (allowed if (name, kind) in CHO_PHEP else hits).append((name, number, kind))
    return hits, allowed


def main(argv=None):
    parser = argparse.ArgumentParser(description='Quét secret trong file git đang theo dõi; không in giá trị.')
    parser.add_argument('--root', default='.', help='thư mục repo (mặc định thư mục hiện tại)')
    args = parser.parse_args(argv)
    try:
        hits, allowed = quet(args.root)
    except RuntimeError as error:
        print(error, file=sys.stderr)
        return 2
    for name, number, kind in allowed:
        print(f'bỏ qua {name}:{number}: {kind} ({CHO_PHEP[(name, kind)]})')
    for name, number, kind in hits:
        print(f'{name}:{number}: {kind}')
    if hits:
        print(f'KHÔNG ĐẠT: {len(hits)} chỗ nghi là secret (chỉ in vị trí, không in giá trị).', file=sys.stderr)
        return 1
    print('SẠCH: không thấy secret trong file git đang theo dõi.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
