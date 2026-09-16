"""gRPC-сервер Core: единственная точка входа для агентов.

АРХИТЕКТУРА. Каждый агент открывает ОДИН долгоживущий двунаправленный поток:

    агент -> Core : hello, heartbeat, телеметрия, события, результат команды
    Core -> агент : подтверждение регистрации, команды реагирования, ping

Всё это живёт в ОДНОМ процессе с панелью оператора. Именно поэтому реестр
подключений (см. registry ниже) виден панели напрямую, и вопрос «узел на
связи?» решается без обращения к базе.

ПОЧЕМУ СИНХРОННЫЙ grpcio, А НЕ grpc.aio.

Двунаправленный поток на asyncio — самое запутанное место в Python-экосистеме:
нужно согласовывать жизненный цикл задач, отмену и очереди между двумя
корутинами. На потоках и queue.Queue всё остаётся линейным: один поток
читает сообщения агента, другой отдаёт ему ответы. Читается как псевдокод.

В .NET-версии тот же поток требовал:
    IAsyncStreamReader / IServerStreamWriter / ServerCallContext,
    IServiceScopeFactory для создания scope на каждое сообщение,
    Channel<CoreMessage> с настройками BoundedChannelOptions,
    WriteResponseHeadersAsync для обхода взаимной блокировки.
Здесь — 60 строк без единого DI-контейнера.
"""

import logging
import queue
import threading
import time
from concurrent import futures
from typing import Iterator

import grpc

from . import config, store
from .pb import alyvion_pb2 as pb
from .pb import alyvion_pb2_grpc as pb_grpc

log = logging.getLogger("core.gateway")


# ===========================================================================
#  Реестр активных подключений
# ===========================================================================

class Connection:
    """Одно живое подключение агента.

    outbox — очередь сообщений Core -> агент. Ограничена по размеру:
    если агент перестанет разбирать сообщения, мы не будем копить их
    в памяти бесконечно.
    """

    def __init__(self, connection_id: str) -> None:
        self.connection_id = connection_id
        self.agent_id = ""                 # уточняется после AgentHello
        self.connected_at = time.time()
        self.last_activity = time.time()
        self.handshake_done = False
        self.agent_version = ""
        self.capabilities: list[str] = []

        # maxsize=64: при переполнении новое сообщение вытесняет старое
        # (см. _put), чтобы очередь не росла.
        self.outbox: queue.Queue = queue.Queue(maxsize=64)

    def put(self, message) -> bool:
        """Кладёт сообщение в очередь, вытесняя самое старое при переполнении."""
        try:
            self.outbox.put_nowait(message)
            return True
        except queue.Full:
            try:
                self.outbox.get_nowait()   # выбрасываем самое старое
            except queue.Empty:
                pass
            try:
                self.outbox.put_nowait(message)
                return True
            except queue.Full:
                return False


class Registry:
    """Реестр подключений в памяти процесса.

    В .NET-версии этот реестр был причиной целого класса проблем: он жил
    в процессе приёма данных, а панель оператора была ДРУГИМ процессом,
    где реестр всегда пуст. Отсюда появился ResponseQueueDispatcher
    с опросом базы раз в 2 секунды и уклончивые сообщения оператору.

    Здесь панель и gRPC-сервер — один процесс, поэтому реестр общий
    и всегда актуален.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_id: dict[str, Connection] = {}
        self._by_agent: dict[str, Connection] = {}

    def register(self, connection_id: str) -> Connection:
        conn = Connection(connection_id)
        with self._lock:
            self._by_id[connection_id] = conn
        return conn

    def bind_to_agent(self, conn: Connection, agent_id: str) -> None:
        """Привязывает подключение к узлу после успешной регистрации."""
        with self._lock:
            conn.agent_id = agent_id

            # Вытесняем предыдущее подключение того же узла: агент
            # переподключился. Старое закрываем, иначе осталась бы
            # «мёртвая» запись и узел считался бы на связи дважды.
            previous = self._by_agent.get(agent_id)
            if previous is not None and previous.connection_id != conn.connection_id:
                self._by_id.pop(previous.connection_id, None)
                previous.put(None)      # сигнал завершения генератора

            self._by_agent[agent_id] = conn

    def unregister(self, conn: Connection) -> None:
        with self._lock:
            self._by_id.pop(conn.connection_id, None)
            if self._by_agent.get(conn.agent_id) is conn:
                self._by_agent.pop(conn.agent_id, None)

    def find(self, agent_id: str) -> Connection | None:
        with self._lock:
            conn = self._by_agent.get(agent_id)
            if conn is not None and conn.handshake_done:
                return conn
            return None

    def online_count(self) -> int:
        with self._lock:
            return sum(1 for c in self._by_agent.values() if c.handshake_done)


# Единственный экземпляр на процесс: его видят и gRPC-сервер, и панель.
registry = Registry()


# ===========================================================================
#  Обработчики сообщений агента
# ===========================================================================

def handle_hello(conn: Connection, hello) -> None:
    """Регистрация узла."""
    agent, accepted, reason = store.register_agent(hello)

    if accepted and agent is not None:
        registry.bind_to_agent(conn, agent["agent_id"])
        conn.handshake_done = True
        conn.agent_version = hello.agent_version
        conn.capabilities = list(hello.capabilities)

        log.info(
            "узел зарегистрирован: %s (%s), возможностей: %d",
            agent["agent_id"], hello.os_version, len(hello.capabilities),
        )
    else:
        log.warning("регистрация отклонена: %s (%s)", hello.agent_id, reason)

    # Ответ агенту. Именно это сообщение заставляет tonic завершить вызов
    # open_channel: клиент ждёт заголовков ответа.
    conn.put(pb.CoreMessage(
        hello_ack=pb.AgentHelloAck(
            accepted=accepted,
            message=(
                f"Core принял агент {hello.agent_id}. "
                f"Заданий реагирования: {len(hello.capabilities)}."
                if accepted else reason
            ),
            server_version=config.SERVER_VERSION,
            telemetry_interval_secs=config.TELEMETRY_INTERVAL_SECS,
            heartbeat_interval_secs=config.HEARTBEAT_INTERVAL_SECS,
            allow_response_actions=config.ALLOW_RESPONSE_ACTIONS,
        )
    ))


def handle_telemetry(conn: Connection, report) -> None:
    before = time.perf_counter()
    store.save_telemetry(conn.agent_id, report)
    log.debug(
        "телеметрия %s: ЦП %.1f%%, процессов %d (сохранено за %.0f мс)",
        conn.agent_id, report.cpu_usage_percent, len(report.processes),
        (time.perf_counter() - before) * 1000,
    )


def handle_events(conn: Connection, batch) -> None:
    added = store.save_events(conn.agent_id, batch)
    log.info("события %s: принято %d из %d", conn.agent_id, added, len(batch.events))

    # Подтверждение приёма. Агент его только журналирует, но наличие
    # ответа подтверждает, что поток жив в обе стороны.
    conn.put(pb.CoreMessage(
        ack=pb.ServerAcknowledgement(
            success=True,
            accepted_count=added,
            message=f"Принято событий: {added}",
        )
    ))


def handle_heartbeat(conn: Connection, heartbeat) -> None:
    store.touch_heartbeat(conn.agent_id, heartbeat)


def handle_command_result(conn: Connection, result) -> None:
    """Агент сообщил результат выполнения команды реагирования."""
    updated = store.finish_command(
        command_uid=result.command_id,
        success=result.success,
        rejected=result.rejected,
        message=result.message,
        duration_ms=result.duration_ms,
        details=dict(result.details),
    )
    if updated:
        log.info(
            "команда %s завершена: success=%s rejected=%s",
            result.command_id, result.success, result.rejected,
        )
    else:
        log.warning("результат по неизвестной команде %s", result.command_id)


# ===========================================================================
#  Сам сервис
# ===========================================================================

class AlyvionCoreServicer(pb_grpc.AlyvionCoreServicer):
    """Реализация единственного rpc контракта: OpenChannel."""

    def OpenChannel(
        self, request_iterator: Iterator, context: grpc.ServicerContext
    ) -> Iterator:
        connection_id = f"{time.time():.6f}"
        conn = registry.register(connection_id)
        log.info("канал открыт: %s (узел %s)", connection_id[:8], context.peer())

        # Отправляем заголовки ответа немедленно, не дожидаясь первого
        # сообщения. Это прямой аналог WriteResponseHeadersAsync в .NET.
        #
        # ЗАЧЕМ. Двунаправленный вызов на стороне клиента завершается только
        # после получения заголовков. Клиент (Rust-агент) ставит hello
        # в очередь ДО открытия потока — см. комментарий в main.rs, — поэтому
        # данные придут в любом случае. Но если заголовки не отправить явно,
        # порядок «заголовки после первого сообщения» делает поведение
        # зависимым от планировщика. Явная отправка убирает эту зависимость.
        try:
            context.send_initial_metadata(())
        except Exception:
            # Отдельные версии grpcio не разрешают явную отправку —
            # заголовки уйдут автоматически при первом yield.
            pass

        # Читаем сообщения агента в отдельном потоке, а основной поток
        # отдаёт ответы. Так приём и отправка не блокируют друг друга:
        # именно это и означает «двунаправленный».
        stop = threading.Event()

        def reader() -> None:
            try:
                for message in request_iterator:
                    conn.last_activity = time.time()

                    kind = message.WhichOneof("payload")
                    try:
                        if kind == "hello":
                            handle_hello(conn, message.hello)
                        elif kind == "heartbeat":
                            if conn.handshake_done:
                                handle_heartbeat(conn, message.heartbeat)
                        elif kind == "telemetry":
                            if conn.handshake_done:
                                handle_telemetry(conn, message.telemetry)
                        elif kind == "events":
                            if conn.handshake_done:
                                handle_events(conn, message.events)
                        elif kind == "command_result":
                            if conn.handshake_done:
                                handle_command_result(conn, message.command_result)
                        else:
                            log.warning("пустое сообщение от %s", conn.agent_id)
                    except Exception:
                        # Ошибка обработки одного сообщения не должна
                        # разрывать поток: агент продолжит работу.
                        log.exception("ошибка обработки сообщения (%s)", kind)
            except Exception as exc:
                log.warning("канал %s прерван при чтении: %s", connection_id[:8], exc)
            finally:
                stop.set()
                conn.put(None)      # завершаем генератор ответов

        reader_thread = threading.Thread(
            target=reader, name=f"agent-reader-{connection_id[:8]}", daemon=True
        )
        reader_thread.start()

        try:
            while True:
                message = conn.outbox.get()

                # None — сигнал завершения (агент отключился либо узел
                # переподключился и это подключение вытеснено).
                if message is None:
                    break

                yield message

        except GeneratorExit:
            # Клиент закрыл поток.
            pass
        finally:
            stop.set()
            registry.unregister(conn)
            log.info(
                "канал закрыт: %s (узел %s)",
                connection_id[:8], conn.agent_id or "не зарегистрирован",
            )


# ===========================================================================
#  Отправка команд реагирования
# ===========================================================================

def send_command(command: dict) -> tuple[bool, str]:
    """Отправляет команду реагирования агенту по живому каналу.

    Возвращает (доставлено, сообщение).

    КЛЮЧЕВОЕ ОТЛИЧИЕ ОТ .NET-ВЕРСИИ. Здесь можно честно сказать оператору,
    на связи узел или нет: реестр подключений живёт в этом же процессе.
    В .NET-версии панель была отдельным процессом, видела пустой реестр
    и была вынуждена писать уклончивое «поставлена в очередь на доставку»,
    не утверждая, что узел не на связи (см. комментарий в ResponseDispatcher).
    """
    conn = registry.find(command["agent_name"])

    if conn is None:
        return False, "Узел не на связи — команда сохранена и уйдёт при подключении"

    action_number = store.ACTION_TO_PROTO.get(command["action"], 0)
    params = command.get("parameters", {})

    message = pb.CoreMessage(
        command=pb.ResponseCommand(
            command_id=command["command_uid"],
            action=action_number,
            issued_by=command.get("issued_by", "operator"),
            incident_ref="",
            timeout_secs=command.get("timeout_secs", 30),
            issued_at_unix_ms=store.iso_to_unix_ms(command.get("issued_at")),
            param_ip=params.get("ip", ""),
            param_pid=int(params.get("pid", 0) or 0),
            param_user=params.get("user", ""),
            param_duration_secs=int(params.get("duration_secs", 0) or 0),
            param_extra=[
                f"{k}={v}" for k, v in params.items()
                if k not in ("ip", "pid", "user", "duration_secs")
            ],
        )
    )

    if not conn.put(message):
        return False, "Очередь отправки узла переполнена"

    return True, "Команда отправлена агенту"


# ===========================================================================
#  Запуск сервера
# ===========================================================================

def serve() -> grpc.Server:
    """Поднимает gRPC-сервер.

    ПРО РАЗМЕР ПУЛА ПОТОКОВ. Каждое подключённое соединение агента занимает
    один поток пула НА ВСЁ ВРЕМЯ СВЯЗИ: обработчик двунаправленного потока
    не возвращает управление, пока узел не отключится. Поэтому размер пула
    — это буквально максимальное число узлов, которое Core способен
    обслуживать одновременно.

    При 16 потоках и 50 подключённых агентах 34 из них не получили бы
    ни одного ответа: соединение установлено, телеметрия отправляется,
    а сервер молчит. Проявляется это не сразу и выглядит как «часть узлов
    не выходит на связь», то есть легко принять за проблемы сети.

    Значение задаётся настройкой и по умолчанию покрывает десятки узлов.
    """
    server = grpc.server(
        futures.ThreadPoolExecutor(max_workers=config.GRPC_MAX_WORKERS),
        # Размер сообщений: пакет телеметрии с 300 процессами объёмный.
        options=[
            ("grpc.max_receive_message_length", 16 * 1024 * 1024),
            ("grpc.max_send_message_length", 4 * 1024 * 1024),
            # Держим поток живым: соединение долгоживущее.
            ("grpc.keepalive_time_ms", 30000),
            ("grpc.keepalive_timeout_ms", 20000),
            ("grpc.keepalive_permit_without_calls", 1),
        ],
    )

    pb_grpc.add_AlyvionCoreServicer_to_server(AlyvionCoreServicer(), server)
    server.add_insecure_port(f"{config.BIND_HOST}:{config.GRPC_PORT}")
    server.start()

    log.info(
        "gRPC-сервер слушает %s:%d (потоков: %d, узлов не более %d)",
        config.BIND_HOST, config.GRPC_PORT,
        config.GRPC_MAX_WORKERS, config.GRPC_MAX_WORKERS,
    )
    return server
