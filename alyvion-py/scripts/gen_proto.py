"""Генерация Python-стабов gRPC из общего proto-файла.

Запуск (из корня alyvion-py):
    .venv\\Scripts\\python.exe scripts\\gen_proto.py

ЗАЧЕМ ЭТОТ СКРИПТ, А НЕ ПРОСТО КОМАНДА protoc.

Дело в одной конкретной проблеме. `protoc` генерирует в alyvion_pb2_grpc.py
плоский импорт:

    import alyvion_pb2 as alyvion__pb2

Такой импорт работает только если каталог с файлом лежит в sys.path.
У нас стабы лежат в пакете core/pb, поэтому нужен относительный импорт:

    from . import alyvion_pb2 as alyvion__pb2

Скрипт вносит эту правку сам, иначе при каждом обновлении контракта
пришлось бы помнить про неё вручную и ловить ModuleNotFoundError.
"""

import re
import subprocess
import sys
from pathlib import Path

# Корень пакета alyvion-py и общий proto-файл в корне репозитория.
BASE_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BASE_DIR.parent
PROTO_DIR = REPO_ROOT / "proto"
PROTO_FILE = PROTO_DIR / "alyvion.proto"
OUT_DIR = BASE_DIR / "core" / "pb"


def main() -> int:
    if not PROTO_FILE.exists():
        print(f"не найден proto-файл: {PROTO_FILE}", file=sys.stderr)
        return 1

    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # Один и тот же proto компилируется для всех участников системы:
    # здесь — для Python-ядра, в alyvion-agent/build.rs — для Rust-агента.
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "grpc_tools.protoc",
            f"-I{PROTO_DIR}",
            f"--python_out={OUT_DIR}",
            f"--grpc_python_out={OUT_DIR}",
            str(PROTO_FILE),
        ],
        capture_output=True,
        text=True,
    )

    if result.returncode != 0:
        print("ошибка генерации:", file=sys.stderr)
        print(result.stderr, file=sys.stderr)
        return result.returncode

    fix_imports(OUT_DIR / "alyvion_pb2_grpc.py")

    print(f"стабы обновлены: {OUT_DIR}")
    print("  alyvion_pb2.py")
    print("  alyvion_pb2_grpc.py")
    return 0


def fix_imports(path: Path) -> None:
    """Превращает плоский импорт сгенерированного файла в относительный."""
    text = path.read_text(encoding="utf-8")

    # Заменяем только импорт модуля сообщений. Остальные импорты
    # (grpc, warnings) трогать не нужно — они разрешаются глобально.
    fixed = re.sub(
        r"^import alyvion_pb2 as alyvion__pb2$",
        "from . import alyvion_pb2 as alyvion__pb2",
        text,
        flags=re.MULTILINE,
    )

    if fixed != text:
        path.write_text(fixed, encoding="utf-8")
        print("исправлен импорт в alyvion_pb2_grpc.py (относительный)")


if __name__ == "__main__":
    raise SystemExit(main())
