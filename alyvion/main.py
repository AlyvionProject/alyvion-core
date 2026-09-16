"""Точка входа Core: gRPC-приём и панель оператора в ОДНОМ процессе.

ЗАЧЕМ В ОДНОМ ПРОЦЕССЕ. В .NET-версии это были два приложения
(Alyvion.Core.EventCollector и Alyvion.Core.WebConsole), связанные через
общую базу данных SQLite. Из этого следовали три проблемы:

  1. Реестр подключений жил в памяти процесса приёма данных, а панель —
     другой процесс, где реестр всегда пуст. Панель не могла отличить
     «узел отключён» от «канал открыт, но не в моём процессе».
  2. Появился ResponseQueueDispatcher: фоновая служба, которая раз в
     2 секунды опрашивала базу и доставляла команды, потому что консоль
     не могла отправить их сама.
  3. Два писателя в SQLite (телеметрия и действия оператора) давали
     риск блокировок.

Здесь оба сервера делят один модуль store и один реестр registry,
поэтому всех трёх проблем просто не существует.

ЧТО ЗАПУСКАЕТСЯ:
  * gRPC-сервер на порту 5051 — сюда подключаются агенты;
  * uvicorn на порту 5081 — здесь панель оператора.

Порты соседние с .NET-версией (5050/5080), чтобы обе системы можно было
запустить одновременно и сравнить на одном и том же агенте.
"""

import logging
import signal
import sys
import threading

import uvicorn

import config
import store
from gateway import registry, serve

# ---------------------------------------------------------------------------
#  Журналирование.
#
#  Один формат на весь процесс: и gRPC-приём, и панель пишут в общий журнал,
#  поэтому события видно в хронологическом порядке. В .NET-версии это были
#  два независимых журнала в разных консолях.
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(name)-14s  %(message)s",
    datefmt="%H:%M:%S",
    stream=sys.stdout,
)

# Убираем шум от служебных журналов uvicorn: важны только предупреждения.
logging.getLogger("uvicorn.access").setLevel(logging.WARNING)

log = logging.getLogger("core")


def status_monitor(stop: threading.Event) -> None:
    """Периодически пересчитывает состояние связи узлов.

    Нужно потому, что при аварийном завершении агента Core не получает
    уведомления о разрыве: TCP-соединение может «висеть» до тайм-аута.
    Состояние определяется по времени последней активности.

    Это обычный поток, а не BackgroundService с IServiceScopeFactory:
    функция без состояния, поэтому достаточно цикла с ожиданием.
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


def main() -> int:
    # Таблицы создаются при первом запуске. Повторный запуск безопасен:
    # в schema.sql везде CREATE TABLE IF NOT EXISTS.
    store.init_db()

    log.info("=" * 68)
    log.info("Alyvion Core (прототип на Python)")
    log.info("  база данных : %s", config.DB_PATH)
    log.info("  gRPC (агенты): порт %d", config.GRPC_PORT)
    log.info("  панель       : http://127.0.0.1:%d", config.WEB_PORT)
    log.info("=" * 68)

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
    import web

    def shutdown(signum, frame):  # noqa: ARG001
        log.info("остановка по сигналу")
        stop.set()
        grpc_server.stop(grace=2)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    try:
        uvicorn.run(
            web.app,
            host="127.0.0.1",
            port=config.WEB_PORT,
            log_level="warning",
        )
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        grpc_server.stop(grace=2)
        log.info("Core остановлен")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
