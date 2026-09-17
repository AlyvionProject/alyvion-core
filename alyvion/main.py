"""Точка входа Core: gRPC-приём и панель оператора в ОДНОМ процессе.

ПОЧЕМУ В ОДНОМ ПРОЦЕССЕ. В прежней .NET-версии это были два приложения
(Alyvion.Core.EventCollector и Alyvion.Core.WebConsole), связанные через
общую базу данных. Из этого следовали три проблемы:

  1. Реестр подключений жил в памяти процесса приёма данных, а панель —
     другой процесс, где реестр всегда пуст. Панель не могла отличить
     «узел отключён» от «канал открыт, но не в моём процессе».
  2. Появилась фоновая служба доставки: она раз в две секунды опрашивала
     базу и отправляла команды, потому что консоль не могла сделать это
     сама.
  3. Два писателя в одну базу давали риск блокировок.

Здесь оба сервера делят один модуль store и один реестр подключений,
поэтому всех трёх проблем просто не существует: панель видит живой канал
и отправляет команду напрямую.

ЧТО ЗАПУСКАЕТСЯ:
  * gRPC-сервер — сюда подключаются агенты;
  * uvicorn — здесь панель оператора.

Запуск:
    .venv/bin/python -m alyvion
"""

from __future__ import annotations

import logging
import signal
import sys
import threading

import uvicorn

from . import config, db, store
from .gateway import registry, serve  # noqa: F401  (registry реэкспортируется)

# ---------------------------------------------------------------------------
#  Журналирование.
#
#  Один формат на весь процесс: gRPC-приём и панель пишут в общий журнал,
#  поэтому события видно в хронологическом порядке. В .NET-версии это были
#  два независимых журнала в разных консолях.
# ---------------------------------------------------------------------------
class ColoredFormatter(logging.Formatter):
    COLORS = {
        logging.DEBUG: "\033[90m",      # Серый
        logging.INFO: "\033[32m",       # Зелёный
        logging.WARNING: "\033[33m",    # Жёлтый
        logging.ERROR: "\033[31m",      # Красный
        logging.CRITICAL: "\033[1;31m", # Ярко-красный
    }

    TIME_COLOR = "\033[36m"  # Голубой
    RESET = "\033[0m"

    def format(self, record):
        level_color = self.COLORS.get(record.levelno, "")

        time = self.formatTime(record, self.datefmt)

        return (
            f"{self.TIME_COLOR}{time}{self.RESET}  "
            f"{level_color}{record.levelname:<7}{self.RESET}  "
            f"{record.name:<14}  "
            f"{record.getMessage()}"
        )


handler = logging.StreamHandler(sys.stdout)

handler.setFormatter(
    ColoredFormatter(
        datefmt="%H:%M:%S"
    )
)

logging.basicConfig(
    level=logging.INFO,
    handlers=[handler],
)

logging.getLogger("uvicorn.access").setLevel(logging.WARNING)

log = logging.getLogger("core")


def status_monitor(stop: threading.Event) -> None:
    """Периодически пересчитывает состояние связи узлов.

    Нужно потому, что при аварийном завершении агента Core не получает
    уведомления о разрыве: TCP-соединение может «висеть» до тайм-аута.
    Состояние определяется по времени последней активности.

    Это обычный поток, а не фоновая служба с областью видимости: функция
    не хранит состояния, поэтому достаточно цикла с ожиданием.
    """
    while not stop.is_set():
        try:
            changed = store.update_agent_statuses()
            if changed:
                log.info("состояние связи пересчитано: изменений %d", changed)

            expired = store.expire_stale_commands(config.PENDING_COMMAND_TTL_SECS)
            if expired:
                log.warning("снято с очереди просроченных команд: %d", expired)

        except Exception:
            log.exception("ошибка пересчёта состояния")

        # wait вместо sleep: остановка происходит сразу, а не через интервал.
        stop.wait(config.STATUS_MONITOR_INTERVAL_SECS)


def _describe_storage() -> str:
    """Одной строкой описывает, где хранятся данные."""
    if config.DB_BACKEND == "sqlite":
        return f"SQLite, файл {config.DB_PATH}"

    # Пароль в журнал не попадает.
    safe = " ".join(
        "password=***" if token.startswith("password=") else token
        for token in config.DATABASE_URL.split()
    )
    return f"PostgreSQL, {safe}"


def main() -> int:
    # Таблицы создаются при первом запуске. Повторный запуск безопасен:
    # в схеме везде CREATE TABLE IF NOT EXISTS.
    store.init_db()

    log.info("=" * 70)
    log.info("Alyvion Core — распределённое средство защиты информации")
    log.info("  хранилище    : %s", _describe_storage())
    log.info("  gRPC (агенты): %s:%d", config.BIND_HOST, config.GRPC_PORT)
    log.info("  панель       : http://%s:%d", config.WEB_HOST, config.WEB_PORT)
    log.info("=" * 70)

    # --- gRPC-сервер в отдельном потоке ------------------------------------
    grpc_server = serve()

    # --- Служба контроля состояния ----------------------------------------
    stop = threading.Event()
    monitor = threading.Thread(
        target=status_monitor, args=(stop,), name="status-monitor", daemon=True
    )
    monitor.start()

    # --- Панель оператора (блокирует основной поток) ----------------------
    #
    # Импорт web выполняется здесь, а не в начале файла: FastAPI поднимает
    # шаблонизатор и статику, и к этому моменту база должна существовать.
    from . import web

    def shutdown(signum, frame):  # noqa: ARG001
        log.info("остановка по сигналу")
        stop.set()
        grpc_server.stop(grace=2)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    try:
        uvicorn.run(
            web.app,
            host=config.WEB_HOST,
            port=config.WEB_PORT,
            log_level="warning",
        )
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        grpc_server.stop(grace=2)
        db.close_pool()
        log.info("Core остановлен")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
