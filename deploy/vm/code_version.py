"""In code_version() của một cây code mà không cần cài thư viện của pipeline (chạy được bằng python3 trần trên VM).

  python3 deploy/vm/code_version.py <thư mục gốc của code>

Không chép lại công thức: đọc đúng hàm code_version trong scripts/pipeline/cli.py của chính cây đó bằng ast rồi chạy,
vì import cả module sẽ kéo pandas/duckdb/dbt chưa có trên VM trước khi dựng image.
"""
import ast
import hashlib
from pathlib import Path
import sys


def code_version(root):
    root = Path(root).resolve()
    source = (root / 'scripts/pipeline/cli.py').read_text(encoding='utf-8')
    functions = [node for node in ast.parse(source).body
                 if isinstance(node, ast.FunctionDef) and node.name == 'code_version']
    if len(functions) != 1:
        raise SystemExit('Không thấy đúng một hàm code_version trong scripts/pipeline/cli.py')
    namespace = {'hashlib': hashlib, 'Path': Path, 'ROOT': root}
    exec(compile(ast.Module(body=functions, type_ignores=[]), str(root / 'scripts/pipeline/cli.py'), 'exec'), namespace)
    return namespace['code_version']()


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Cách dùng: python3 deploy/vm/code_version.py <thư mục gốc của code>')
    print(code_version(sys.argv[1]))
