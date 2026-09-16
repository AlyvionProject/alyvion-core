"""Тестовый агент: проверяет прототип Core без участия Rust-агента.

ЗАЧЕМ ОН НУЖЕН. Настоящий Rust-агент собирается и работает (проверено:
полный цикл «команда -> исполнение -> результат» проходит). Но для проверки
Core удобно иметь управляемый узел, который:

  * моделирует ЛЮБОЙ набор возможностей реагирования — чтобы проверить,
    как Core отказывает в действии, которого узел не объявлял;
  * не зависит от прав доступа стенда (journald, /var/log/secure) и
    присылает предсказуемые телеметрию и события;
  * позволяет воспроизвести редкий сценарий без ожидания реального события.

Этот скрипт говорит на том же протоколе и позволяет проверить полный цикл:
    регистрация -> телеметрия -> события -> команда реагирования -> результат

Запуск:
    .venv\\bin\\python scripts/probe_agent.py

Порядок действий намеренно повторяет Rust-агент: регистрация ставится
в очередь ДО открытия потока, иначе обе стороны ждут вечно
(см. комментарий в alyvion-agent/src/main.rs).
"""

import argparse
import queue
import sys
import threading
import time
from pathlib import Path

import grpc

# Пакет core лежит рядом со скриптом.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from pb import alyvion_pb2 as pb           # noqa: E402
from pb import alyvion_pb2_grpc as pb_grpc  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="127.0.0.1:5051")
    parser.add_argument("--agent-id", default="probe-node")
    parser.add_argument("--seconds", type=int, default=40)
    args = parser.parse_args()

    channel = grpc.insecure_channel(args.url)
    # Имена в Python-стабах отличаются от Rust: клиент называется
    # AlyvionCoreStub, а метод сохраняет регистр из proto — OpenChannel
    # (в Rust tonic генерирует open_channel по snake_case).
    stub = pb_grpc.AlyvionCoreStub(channel)

    outbox: queue.Queue = queue.Queue()

    def outbound():
        """Генератор исходящих сообщений: отдаёт их в поток по мере появления."""
        while True:
            message = outbox.get()
            if message is None:
                return
            yield message

    # --- Регистрация ставится в очередь ДО открытия потока ---------------
    outbox.put(pb.AgentMessage(hello=pb.AgentHello(
        agent_id=args.agent_id,
        hostname="probe-host",
        os_family="linux",
        os_version="Probe Linux 1.0",
        kernel_version="6.1.0-probe",
        architecture="x86_64",
        agent_version="0.1.0-probe",
        ip_addresses=["10.0.0.99"],
        boot_time_unix_ms=int((time.time() - 3600) * 1000),
        # Возможности объявляются ЧИСЛАМИ: repeated enum в protobuf.
        capabilities=[1, 3, 10],       # block_ip, kill_process, ping_action
        collectors=["probe"],
    )))

    print(f"-> подключение к Core {args.url} как {args.agent_id}")

    responses = stub.OpenChannel(outbound())

    # --- Отправка данных после регистрации -------------------------------
    def produce() -> None:
        time.sleep(1.5)

        # Телеметрия: небольшая, но с процессами — проверяем снимок.
        outbox.put(pb.AgentMessage(telemetry=pb.TelemetryReport(
            timestamp_unix_ms=int(time.time() * 1000),
            cpu_usage_percent=12.5,
            cpu_cores=4,
            load_avg_1=0.4, load_avg_5=0.3, load_avg_15=0.2,
            memory_total_kb=8 * 1024 * 1024,
            memory_used_kb=3 * 1024 * 1024,
            swap_total_kb=2 * 1024 * 1024,
            swap_used_kb=128 * 1024,
            disk_total_kb=100 * 1024 * 1024,
            disk_used_kb=42 * 1024 * 1024,
            net_rx_kb=1024, net_tx_kb=512,
            uptime_secs=3600,
            process_count=3,
            processes=[
                pb.ProcessInfo(pid=101, ppid=1, name="sshd", user="root",
                               cpu_usage=0.5, memory_kb=12000, status="running"),
                pb.ProcessInfo(pid=202, ppid=1, name="nginx", user="www-data",
                               cpu_usage=2.5, memory_kb=45000, status="running"),
                pb.ProcessInfo(pid=303, ppid=1, name="python", user="probe",
                               cpu_usage=9.5, memory_kb=88000, status="running"),
            ],
        )))
        print("-> телеметрия отправлена (3 процесса)")
        time.sleep(1.0)

        # События: одна и та же пара uid отправляется ДВАЖДЫ, чтобы проверить
        # защиту от дублей. Второй пакет целиком повторяет первый.
        def batch(marker: str):
            return pb.AgentMessage(events=pb.SecurityEventBatch(events=[
                pb.SecurityEvent(
                    event_id="probe-evt-1",
                    timestamp_unix_ms=int(time.time() * 1000),
                    source="auth", category="authentication",
                    action="login_failed", severity="high", outcome="failure",
                    message=f"Неудачный вход root ({marker})",
                    user="root", source_ip="203.0.113.5", pid=0,
                    process_name="sshd",
                    raw_fields={"attempt": "1"},
                ),
                pb.SecurityEvent(
                    event_id="probe-evt-2",
                    timestamp_unix_ms=int(time.time() * 1000),
                    source="audit", category="process",
                    action="exec", severity="medium", outcome="success",
                    message="Запуск подозрительного процесса",
                    user="probe", source_ip="", pid=303,
                    process_name="python", raw_fields={},
                ),
            ]))

        outbox.put(batch("пакет 1"))
        print("-> пакет событий 1 отправлен (2 события)")
        time.sleep(2.0)

        # Повтор: Core должен отбросить оба события как уже известные.
        outbox.put(batch("пакет 2"))
        print("-> пакет событий 2 отправлен (дубли — ожидается 0 принятых)")

    threading.Thread(target=produce, daemon=True).start()

    # --- Чтение ответов Core ---------------------------------------------
    deadline = time.time() + args.seconds
    commands_seen = 0

    try:
        for message in responses:
            if time.time() > deadline:
                break

            kind = message.WhichOneof("payload")

            if kind == "hello_ack":
                ack = message.hello_ack
                print(f"<- hello_ack: accepted={ack.accepted} '{ack.message}'")
                if not ack.accepted:
                    return 2

            elif kind == "ack":
                print(f"<- ack: принято событий {message.ack.accepted_count}")

            elif kind == "command":
                command = message.command
                commands_seen += 1
                print(f"<- команда {command.command_id}: action={command.action} "
                      f"param_ip='{command.param_ip}' param_pid={command.param_pid} "
                      f"param_user='{command.param_user}' extra={list(command.param_extra)}")

                # Отвечаем результатом — так же, как это делает Rust-агент.
                outbox.put(pb.AgentMessage(command_result=pb.ResponseCommandResult(
                    command_id=command.command_id,
                    success=True,
                    rejected=False,
                    message="проверка канала: механизм реагирования доступен",
                    duration_ms=7,
                    details={"probe": "ok"},
                )))
                print("-> результат команды отправлен")

            elif kind == "ping":
                pass

    except grpc.RpcError as exc:
        print(f"!! поток прерван: {exc.code()} {exc.details()}", file=sys.stderr)

    outbox.put(None)
    print(f"-> завершение (команд получено: {commands_seen})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
