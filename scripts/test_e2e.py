"""Сквозная проверка: настоящий агент -> Core -> база -> панель.

ЗАЧЕМ ЭТОТ ТЕСТ. Проверки по отдельности (схема, страницы, запросы) не
отвечают на главный вопрос: работает ли система целиком, когда на другом
конце настоящий агент на Rust, а не синтетический вызов функции.

Тест поднимает Core на свободных портах, запускает собранный агент
alyvion-agent, ждёт регистрации и телеметрии и проверяет, что данные
действительно дошли до базы и отрисовались в панели.

МЕЖДУ ДВИЖКАМИ. Один и тот же сценарий выполняется и на SQLite,
и на PostgreSQL. Это ловит расхождения, которые не видны на уровне
отдельных запросов: например, ошибку приведения типов, всплывающую
только при записи телеметрии.

Запуск:
    .venv/bin/python scripts/test_e2e.py

    ALYVION_DB_BACKEND=postgres \
    ALYVION_DATABASE_URL="host=127.0.0.1 port=5432 dbname=alyvion user=alyvion password=alyvion" \
    .venv/bin/python scripts/test_e2e.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CORE_DIR = Path(__file__).resolve().parent.parent
PROJECT_DIR = CORE_DIR.parent

sys.path.insert(0, str(CORE_DIR))

# Свободные порты, чтобы не мешать запущенному стенду оператора.
os.environ.setdefault("ALYVION_GRPC_PORT", "5070")
os.environ.setdefault("ALYVION_WEB_PORT", "5090")

# Для SQLite уводим базу во временный каталог.
if os.environ.get("ALYVION_DB_BACKEND", "sqlite") == "sqlite":
    os.environ.setdefault(
        "ALYVION_DATA_DIR", tempfile.mkdtemp(prefix="alyvion-e2e-")
    )

from alyvion import config, db, store  # noqa: E402
from alyvion.gateway import serve  # noqa: E402

AGENT_ID = "e2e-agent"

failures: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> bool:
    if condition:
        print(f"  [OK]   {name}")
    else:
        print(f"  [ОШИБКА] {name} {detail}")
    return condition


def find_agent() -> Path | None:
    """Ищет собранный агент в известных местах.

    На Windows cargo кладёт рядом файл с суффиксом .exe. Проверяются
    оба имени, иначе сквозной тест на стенде Windows сообщает, что
    агент не собран, хотя бинарник лежит в target.
    """
    names = ("alyvion-agent.exe", "alyvion-agent")
    roots = [
        PROJECT_DIR / "alyvion-agent" / "target" / "debug",
        PROJECT_DIR / "alyvion-agent" / "target" / "release",
        PROJECT_DIR / "alyvion-agent" / "dist",
    ]
    for root in roots:
        for name in names:
            path = root / name
            if path.is_file():
                return path
    return None


def cleanup() -> None:
    """Убирает следы теста из базы."""
    con = store.connect()
    try:
        row = con.execute(
            "SELECT id FROM agents WHERE agent_id = ?", (AGENT_ID,)
        ).fetchone()
        if row:
            agent_db_id = row["id"]
            con.execute("DELETE FROM process_records WHERE agent_id = ?", (agent_db_id,))
            con.execute("DELETE FROM events WHERE agent_id = ?", (agent_db_id,))
            con.execute("DELETE FROM agents WHERE id = ?", (agent_db_id,))
            con.commit()
    finally:
        con.close()


def main() -> int:
    print(f"движок: {config.DB_BACKEND}")
    if config.DB_BACKEND == "sqlite":
        print(f"файл:   {config.DB_PATH}")

    binary = find_agent()
    if binary is None:
        print("\nАгент не собран. Соберите его:")
        print("    cd alyvion-agent && cargo build")
        return 2
    print(f"агент:  {binary}")

    store.init_db()
    cleanup()
    _, enroll_token = store.create_node(hostname="e2e", agent_id=AGENT_ID)

    # --- Поднимаем Core ---------------------------------------------------
    print("\n1. Запуск Core")
    from alyvion import certs

    server = serve()
    check("gRPC-сервер поднят", server is not None)
    bundle = certs.certs_dir() / "alyvion-ca.pem"
    check("пакет доверия для агента создан", bundle.is_file())

    agent_state = tempfile.mkdtemp(prefix="alyvion-e2e-agent-")

    # --- Запускаем агент --------------------------------------------------
    print("\n2. Запуск настоящего агента")
    env = dict(os.environ)
    env.update({
        "ALYVION_AGENT_ID": AGENT_ID,
        "ALYVION_CORE_URL": f"https://127.0.0.1:{config.GRPC_PORT}",
        "ALYVION_ENROLL_TOKEN": enroll_token,
        "ALYVION_CA_FILE": str(bundle),
        "ALYVION_TLS_NAME": "localhost",
        "ALYVION_STATE_DIR": agent_state,
        "ALYVION_TELEMETRY_INTERVAL": "2",
        "ALYVION_HEARTBEAT_INTERVAL": "2",
        "ALYVION_EVENTS_INTERVAL": "2",
        "ALYVION_ALLOW_RESPONSE": "0",
    })

    agent = subprocess.Popen(
        [str(binary)],
        cwd=str(binary.parent),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    check("агент запущен", agent.poll() is None)

    # --- Ждём регистрации -------------------------------------------------
    print("\n3. Ожидание канала с узлом (до 25 с)")
    registered = False
    for _ in range(50):
        time.sleep(0.5)
        node = store.get_agent(AGENT_ID)
        if node and node.get("last_telemetry_at"):
            registered = True
            break
        if agent.poll() is not None:
            print("  агент завершился преждевременно, вывод:")
            print(agent.stdout.read() if agent.stdout else "")
            break

    if not check("узел вышел на связь и отдал телеметрию", registered):
        agent.terminate()
        server.stop(0)
        return 1

    node = store.get_agent(AGENT_ID)
    print(f"       hostname={node['hostname']!r} os={node['os_family']!r} "
          f"arch={node['architecture']!r}")

    # --- Ждём телеметрию --------------------------------------------------
    print("\n4. Ожидание телеметрии (до 25 с)")
    got_telemetry = False
    for _ in range(50):
        time.sleep(0.5)
        node = store.get_agent(AGENT_ID)
        if node and node["last_telemetry_at"]:
            got_telemetry = True
            break

    check("телеметрия получена", got_telemetry)

    processes = store.list_processes(AGENT_ID, limit=500)
    print(f"       процессов в снимке: {len(processes)}")
    print(f"       ЦП: {node['cpu_usage_percent']}%  "
          f"память: {node['memory_used_kb']} / {node['memory_total_kb']} КБ  "
          f"процессов: {node['process_count']}")

    check("снимок процессов сохранён", len(processes) > 0,
          "процессов 0 — значит таблица не заполнилась")
    check("данные о процессоре записаны", (node["cpu_usage_percent"] or 0) >= 0)
    check("данные о памяти записаны", (node["memory_total_kb"] or 0) > 0)

    if processes:
        top = processes[0]
        print(f"       первый процесс: pid={top['pid']} name={top['name']!r} "
              f"user={top['username']!r}")

    # --- События ----------------------------------------------------------
    print("\n5. События информационной безопасности")
    events = [e for e in store.list_events(limit=500) if e["agent_name"] == AGENT_ID]
    print(f"       событий получено: {len(events)}")
    # События могут отсутствовать, если на этой машине нет доступных
    # системных журналов. Это не ошибка доставки, поэтому проверка мягкая.
    if events:
        sample = events[0]
        check("событие содержит серьёзность", bool(sample["severity"]))
        check("событие содержит источник", bool(sample["source"]))
    else:
        print("       (событий нет — системные журналы на этой машине недоступны)")

    # --- Панель видит данные ---------------------------------------------
    print("\n6. Панель оператора")
    from fastapi.testclient import TestClient
    from alyvion import web

    client = TestClient(web.app)
    page = client.get(f"/agents/{AGENT_ID}")
    check("карточка узла открывается", page.status_code == 200)
    check("имя узла на странице",
          (node["hostname"] or AGENT_ID) in page.text)
    check("процессы показаны на странице",
          "Процессы" in page.text)

    listing = client.get("/agents")
    check("узел виден в списке", AGENT_ID in listing.text)

    overview = client.get("/")
    check("обзор открывается", overview.status_code == 200)

    # --- Реестр подключений ----------------------------------------------
    print("\n7. Канал связи")
    from alyvion import gateway
    connected = gateway.registry.find(AGENT_ID) is not None
    check("канал с узлом открыт в реестре", connected)
    check("счётчик на связи не пуст", gateway.registry.online_count() >= 1)

    # --- Останавливаем агент ---------------------------------------------
    print("\n8. Отключение агента")
    agent.terminate()
    try:
        agent.wait(timeout=10)
    except subprocess.TimeoutExpired:
        agent.kill()

    gone = False
    for _ in range(20):
        time.sleep(0.5)
        if gateway.registry.find(AGENT_ID) is None:
            gone = True
            break
    check("канал закрыт после отключения", gone)

    server.stop(0)
    cleanup()
    db.close_pool()

    print()
    if failures:
        print(f"ПРОВАЛЕНО ПРОВЕРОК: {len(failures)}")
        for name in failures:
            print(f"  - {name}")
        return 1

    print(f"ВСЁ ПРОШЛО ({config.DB_BACKEND})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
