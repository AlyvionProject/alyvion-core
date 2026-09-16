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

# Корень пакета alyvion-py (alyvion-core/alyvion-py) и корень репозитория
# alyvion-core.
BASE_DIR = Path(__file__).resolve().parent.parent
CORE_DIR = BASE_DIR.parent

# Контракт лежит в ОТДЕЛЬНОМ репозитории alyvion-shared, который подключён
# к alyvion-core git-сабмодулем. Путь ОДИН и строго фиксирован.
#
# Почему путь ровно один, без поиска альтернатив. Смысл сабмодуля в том, что
# контракт берётся с ЗАКРЕПЛЁННОГО коммита — одного и того же для Core,
# агента и этого прототипа. Любой запасной путь это ломает: если рядом
# окажется рабочая копия alyvion-shared на другой ревизии, стабы молча
# сгенерируются из НЕзакреплённого контракта, и рассинхрон проявится не при
# генерации, а обрывом потока на живом узле. Именно так уже произошло:
# стабы были собраны из старой версии контракта, где в ServerAcknowledgement
# поля идут в другом порядке, — и настоящий агент рвал соединение.
#
# Если файла нет — это значит, что сабмодуль не склонирован, и чинится это
# одной командой, а не подстановкой другого файла.
PROTO_DIR = CORE_DIR / "external" / "alyvion-shared" / "proto"
PROTO_FILE = PROTO_DIR / "alyvion.proto"
OUT_DIR = BASE_DIR / "core" / "pb"


def main() -> int:
    if not PROTO_FILE.exists():
        print(
            f"не найден контракт: {PROTO_FILE}\n"
            "Он лежит в репозитории alyvion-shared, подключённом сабмодулем.\n"
            "Скорее всего сабмодуль не склонирован. Выполните в корне репозитория:\n"
            "\n    python RUN_THIS.py\n"
            "\n"
            "Он склонирует сабмодуль и поставит нужную ревизию контракта.\n"
            "Эквивалент вручную (ставит коммит ИЗ ИНДЕКСА репозитория):\n"
            "\n    git submodule update --init --recursive",
            file=sys.stderr,
        )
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
