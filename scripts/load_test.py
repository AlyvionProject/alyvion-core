"""Нагрузочная проверка прототипа Core на Python.

ЗАЧЕМ. Вопрос «на сколько просядет производительность на 20–50 агентах»
нельзя решить чтением кода: у Python и .NET разная цена на поток, на
сериализацию proto и на запись в SQLite. Нужны измерения.

ЧТО ДЕЛАЕТ. Поднимает N подключений к Core и на каждом ведёт себя как
настоящий агент:

    hello -> (heartbeat, телеметрия, события) по кругу

Телеметрия и события формируются как у реального агента: ~300 процессов
и пакет событий, чтобы нагрузка была сопоставимой, а не «пустой поток».

ЗАПУСК:

    .venv/bin/python scripts/load_test.py --agents 20 --seconds 30
    .venv/bin/python scripts/load_test.py --agents 50 --seconds 30

ПЕЧАТАЕТ: сколько подключений реально установилось, сколько сообщений
прошло, задержку сохранения и потребление памяти процессом Core.
"""

import argparse
import os
import statistics
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "core"))

import grpc  # noqa: E402

from pb import alyvion_pb2 as pb  # noqa: E402
from pb import alyvion_pb2_grpc as pb_grpc  # noqa: E402

# Сколько процессов класть в один отчёт телеметрии — как у живого агента.
PROCESSES_PER_REPORT = 300

# Сколько событий в пакете.
EVENTS_PER_BATCH = 20


def make_hello(index: int) -> pb.AgentMessage:
    agent_id = f"load-{index:03d}"
    return pb.AgentMessage(
        hello=pb.AgentHello(
            agent_id=agent_id,
            hostname=agent_id,
            os_family="linux",
            os_version="Fedora Linux 44 (нагрузочный тест)",
            kernel_version="6.11.0-load",
            architecture="x86_64",
            agent_version="0.1.0-load",
            ip_addresses=["10.0.0.%d" % (index % 250 + 1)],
            capabilities=[pb.RESPONSE_ACTION_PING_ACTION],
            collectors=["journald"],
        )
    )


def make_telemetry(index: int, tick: int) -> pb.AgentMessage:
    """Отчёт телеметрии, по объёму близкий к настоящему."""
    processes = [
        pb.ProcessInfo(
            pid=1000 + i,
            ppid=1,
            name=f"process-{i}",
            exe_path=f"/usr/bin/process-{i}",
            command_line=f"/usr/bin/process-{i} --worker {i} --tick {tick}",
            user="root" if i % 7 == 0 else "svc",
            cpu_usage=float(i % 100) / 10.0,
            memory_kb=1024 * (i % 500 + 1),
            status="running",
            start_time_unix_ms=int(time.time() * 1000) - i * 1000,
        )
        for i in range(PROCESSES_PER_REPORT)
    ]

    return pb.AgentMessage(
        telemetry=pb.TelemetryReport(
            timestamp_unix_ms=int(time.time() * 1000),
            cpu_usage_percent=12.5 + (index % 10),
            cpu_cores=8,
            load_avg_1=0.5,
            load_avg_5=0.4,
            load_avg_15=0.3,
            memory_total_kb=16 * 1024 * 1024,
            memory_used_kb=8 * 1024 * 1024,
            swap_total_kb=2 * 1024 * 1024,
            swap_used_kb=1024,
            disk_total_kb=500 * 1024 * 1024,
            disk_used_kb=200 * 1024 * 1024,
            net_rx_kb=1024,
            net_tx_kb=2048,
            uptime_secs=100000 + tick,
            process_count=len(processes),
            processes=processes,
        )
    )


def make_events(index: int, tick: int) -> pb.AgentMessage:
    events = [
        pb.SecurityEvent(
            event_id=f"load-{index:03d}-{tick}-{i}",
            timestamp_unix_ms=int(time.time() * 1000) - i * 100,
            source="journald",
            category="authentication",
            action="ssh_login",
            severity="medium",
            outcome="failure",
            message=f"Failed password for user{i} from 10.0.0.{i} port 22 ssh2",
            user=f"user{i}",
            source_ip=f"10.0.0.{i}",
            pid=2000 + i,
            process_name="sshd",
        )
        for i in range(EVENTS_PER_BATCH)
    ]

    return pb.AgentMessage(
        events=pb.SecurityEventBatch(events=events)
    )


class AgentSim:
    """Одно подключение, ведущее себя как агент."""

    def __init__(self, index: int, target: str, telemetry_interval: float) -> None:
        self.index = index
        self.target = target
        self.telemetry_interval = telemetry_interval

        self.connected = False
        self.hello_ack = False
        self.sent_messages = 0
        self.ticks = 0
        self.error = ""
        self.stop = threading.Event()
        self.first_response_at = 0.0

    def run(self) -> None:
        try:
            channel = grpc.insecure_channel(
                self.target,
                options=[
                    ("grpc.max_receive_message_length", 16 * 1024 * 1024),
                    ("grpc.max_send_message_length", 16 * 1024 * 1024),
                ],
            )
            stub = pb_grpc.AlyvionCoreStub(channel)

            # Очередь исходящих: hello кладём ДО открытия потока — ровно
            # как настоящий агент (иначе tonic не завершит вызов).
            outbox: list = [make_hello(self.index)]

            def outgoing():
                # Первым всегда уходит hello, дальше — по мере накопления.
                yield outbox.pop(0)
                tick = 0
                while not self.stop.is_set():
                    tick += 1
                    self.ticks = tick
                    # Телеметрия и события идут вперемешку, как у агента.
                    yield make_telemetry(self.index, tick)
                    yield make_events(self.index, tick)
                    self.stop.wait(self.telemetry_interval)

            responses = stub.OpenChannel(outgoing())
            self.connected = True

            for message in responses:
                if message.WhichOneof("payload") == "hello_ack":
                    self.hello_ack = message.hello_ack.accepted
                    self.first_response_at = time.perf_counter()
                self.sent_messages += 1
                if self.stop.is_set():
                    break

        except Exception as exc:  # noqa: BLE001
            self.error = f"{type(exc).__name__}: {exc}"
        finally:
            self.connected = False


def read_core_rss_kb(pid: int) -> int:
    """Память процесса Core (RSS) в килобайтах."""
    try:
        with open(f"/proc/{pid}/status", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except OSError:
        pass
    return 0


def find_core_pid() -> int:
    """Ищет процесс core/main.py, поднятый отдельно."""
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/cmdline", "rb") as fh:
                cmd = fh.read().decode("utf-8", "replace")
        except OSError:
            continue
        if "core/main.py" in cmd or ("main.py" in cmd and "alyvion-py" in cmd):
            return int(entry)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Нагрузочная проверка alyvion-py")
    parser.add_argument("--agents", type=int, default=20)
    parser.add_argument("--seconds", type=int, default=30)
    parser.add_argument("--target", default="127.0.0.1:5051")
    parser.add_argument("--interval", type=float, default=1.0,
                        help="период телеметрии; 1 с вместо 10 — чтобы ускорить проверку")
    args = parser.parse_args()

    core_pid = find_core_pid()
    rss_before = read_core_rss_kb(core_pid) if core_pid else 0

    print(f"подключаю агентов: {args.agents}, длительность: {args.seconds} с")
    print(f"период телеметрии: {args.interval} с "
          f"(у реального агента 10 с — здесь ускорено для замера)")
    if core_pid:
        print(f"процесс Core: PID {core_pid}, память до теста: "
              f"{rss_before / 1024:.1f} МБ")
    print()

    sims = [AgentSim(i, args.target, args.interval) for i in range(args.agents)]
    threads = [
        threading.Thread(target=s.run, name=f"agent-{i}", daemon=True)
        for i, s in enumerate(sims)
    ]

    started = time.perf_counter()
    for t in threads:
        t.start()

    # Ждём установления соединений, затем измеряем.
    deadline = time.perf_counter() + args.seconds
    max_rss = rss_before
    samples = 0

    while time.perf_counter() < deadline:
        time.sleep(1.0)
        samples += 1
        if core_pid:
            max_rss = max(max_rss, read_core_rss_kb(core_pid))

    elapsed = time.perf_counter() - started

    for s in sims:
        s.stop.set()
    for t in threads:
        t.join(timeout=3)

    connected = sum(1 for s in sims if s.connected or s.hello_ack)
    acked = sum(1 for s in sims if s.hello_ack)
    total_responses = sum(s.sent_messages for s in sims)
    errors = [s.error for s in sims if s.error]

    print("=" * 66)
    print(" РЕЗУЛЬТАТ")
    print("=" * 66)
    print(f"  запрошено агентов          : {args.agents}")
    print(f"  принято Core (hello_ack)   : {acked}")
    print(f"  соединений установлено     : {connected}")
    print(f"  ответов получено           : {total_responses}")
    print(f"  прошло времени             : {elapsed:.1f} с")
    if core_pid:
        print(f"  память Core до теста       : {rss_before / 1024:.1f} МБ")
        print(f"  память Core в пике         : {max_rss / 1024:.1f} МБ")
        print(f"  прирост на агента          : "
              f"{max(0, max_rss - rss_before) / 1024 / max(1, acked):.2f} МБ")
    # --- Распределение по агентам -----------------------------------------
    # Если каналы обслуживаются равномерно, у всех агентов близкие числа.
    # Резкий разрыв означает, что часть каналов голодает.
    print()
    print("  РАСПРЕДЕЛЕНИЕ ПО АГЕНТАМ (тиков отправлено / ответов получено)")
    ticks_sorted = sorted((s.ticks for s in sims), reverse=True)
    resp_sorted = sorted((s.sent_messages for s in sims), reverse=True)
    if ticks_sorted:
        print(f"    тиков:  максимум {ticks_sorted[0]}, "
              f"медиана {statistics.median(ticks_sorted):.0f}, "
              f"минимум {ticks_sorted[-1]}")
        print(f"    ответов: максимум {resp_sorted[0]}, "
              f"медиана {statistics.median(resp_sorted):.0f}, "
              f"минимум {resp_sorted[-1]}")

    # Сколько агентов вообще не получило ни одного ответа после hello_ack.
    starved = [s for s in sims if s.hello_ack and s.sent_messages <= 1]
    barely = [s for s in sims if s.sent_messages <= 2]
    print(f"    агентов без ответов (кроме hello_ack): {len(starved)}")
    print(f"    агентов с <=2 ответами               : {len(barely)}")
    print(f"    гистограмма ответов: "
          f"{sorted((s.sent_messages for s in sims), reverse=True)[:50]}")

    if errors:
        print()
        print(f"  ОШИБКИ ({len(errors)}):")
        # Одинаковые ошибки показываем один раз — иначе список забивает вывод.
        seen: dict[str, int] = {}
        for e in errors:
            seen[e] = seen.get(e, 0) + 1
        for e, count in sorted(seen.items(), key=lambda kv: -kv[1])[:5]:
            print(f"    [{count}x] {e[:110]}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
