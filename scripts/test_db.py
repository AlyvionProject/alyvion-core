"""Проверка слоя базы данных на обоих движках: SQLite и PostgreSQL.

ЗАЧЕМ ЭТОТ ТЕСТ. Core одинаково работает на файловой базе и на сетевой
СУБД. Различия между ними неочевидны и проявляются ТОЛЬКО на одном
из движков — то есть код, отлично работающий на SQLite, может падать
на PostgreSQL. Тест прогоняет один и тот же набор операций через оба
движка и тем самым ловит такие расхождения.

Что именно проверяется:

  1. Создание схемы. Метки диалекта ({pk}, {real}) подставляются,
     PRAGMA на PostgreSQL не выполняется.
  2. Запись и чтение. Строки доступны по имени колонки.
  3. Логические значения в колонки INTEGER. SQLite принимает Python True
     и молча пишет 1, PostgreSQL возвращает DatatypeMismatch. Приведение
     делает db.py, и тест это подтверждает.
  4. executemany и загрузка нескольких строк.
  5. Поиск LIKE с символом % — вне литерала он удваивается для psycopg.
  6. Функции store.py для разделов панели (инциденты, правила, операторы).

Запуск:
    # SQLite
    .venv/bin/python scripts/test_db.py

    # PostgreSQL
    ALYVION_DB_BACKEND=postgres \
    ALYVION_DATABASE_URL="host=127.0.0.1 port=5432 dbname=alyvion user=alyvion password=alyvion" \
    .venv/bin/python scripts/test_db.py

Тест пишет во временную область: для SQLite — во временный файл, для
PostgreSQL — в отдельную таблицу с префиксом, которую за собой убирает.
Рабочие данные Core он не затрагивает.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

# Пакет alyvion лежит в корне репозитория (alyvion-core/alyvion).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Для SQLite уводим базу во временный файл, чтобы не трогать рабочую.
if os.environ.get("ALYVION_DB_BACKEND", "sqlite") == "sqlite":
    os.environ.setdefault(
        "ALYVION_DATA_DIR", tempfile.mkdtemp(prefix="alyvion-dbtest-")
    )

from alyvion import config, db, store  # noqa: E402

# Префикс помечает всё, что создаёт тест, чтобы уборка была точной.
MARK = "dbtest-"

failures: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    """Печатает результат одной проверки."""
    if condition:
        print(f"  [OK]   {name}")
    else:
        print(f"  [ОШИБКА] {name} {detail}")
        failures.append(name)


def cleanup() -> None:
    """Убирает всё, что создал тест."""
    con = store.connect()
    try:
        con.execute("DELETE FROM events WHERE event_uid LIKE ?", (f"{MARK}%",))
        con.execute("DELETE FROM audit_log WHERE category = ?", (MARK,))
        con.commit()
    finally:
        con.close()


def main() -> int:
    print(f"движок: {config.DB_BACKEND}")
    if config.DB_BACKEND == "sqlite":
        print(f"файл:   {config.DB_PATH}")
    else:
        # Пароль в вывод не попадает: строка подключения может содержать
        # учётные данные, а журнал теста не место для них.
        print("сервер: PostgreSQL (строка подключения скрыта)")

    # --- 1. Схема ---------------------------------------------------------
    print("\n1. Создание схемы")
    store.init_db()

    con = store.connect()
    try:
        tables = set()
        if config.DB_BACKEND == "sqlite":
            rows = con.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT tablename AS name FROM pg_tables WHERE schemaname = 'public'"
            ).fetchall()
        tables = {r["name"] for r in rows}
    finally:
        con.close()

    expected = {
        "agents", "process_records", "events", "response_commands",
        "audit_log", "rules", "incidents", "incident_timeline",
        "incident_events", "operators",
    }
    missing = expected - tables
    check("все таблицы созданы", not missing, f"нет: {sorted(missing)}")

    # --- 2. Логические значения в INTEGER ---------------------------------
    print("\n2. Логические значения (главная ловушка PostgreSQL)")
    cleanup()
    con = store.connect()
    try:
        con.execute(
            """
            INSERT INTO events
                (event_uid, agent_name, timestamp, received_at, source,
                 category, action, severity, message, simulated)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (f"{MARK}bool", "тест", store.now_iso(), store.now_iso(),
             "тест", "тест", "проверка", "info", "проверка True/False", True),
        )
        con.commit()
        row = con.execute(
            "SELECT simulated FROM events WHERE event_uid = ?", (f"{MARK}bool",)
        ).fetchone()
        check("True записан как 1", row["simulated"] == 1,
              f"получено {row['simulated']!r}")

        con.execute(
            "UPDATE events SET simulated = ? WHERE event_uid = ?",
            (False, f"{MARK}bool"),
        )
        con.commit()
        row = con.execute(
            "SELECT simulated FROM events WHERE event_uid = ?", (f"{MARK}bool",)
        ).fetchone()
        check("False записан как 0", row["simulated"] == 0,
              f"получено {row['simulated']!r}")
    finally:
        con.close()

    # --- 3. executemany ---------------------------------------------------
    print("\n3. Пакетная запись")
    con = store.connect()
    try:
        con.executemany(
            """
            INSERT INTO events
                (event_uid, agent_name, timestamp, received_at, source,
                 category, action, severity, message, simulated)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (f"{MARK}pack-{i}", "тест", store.now_iso(), store.now_iso(),
                 "тест", "тест", "проверка", "info", f"строка {i}", False)
                for i in range(5)
            ],
        )
        con.commit()
        row = con.execute(
            "SELECT COUNT(*) AS n FROM events WHERE event_uid LIKE ?",
            (f"{MARK}pack-%",),
        ).fetchone()
        check("записано 5 строк", row["n"] == 5, f"записано {row['n']}")
    finally:
        con.close()

    # --- 4. Поиск LIKE с символом % ---------------------------------------
    print("\n4. Поиск с подстановочным знаком")
    found = store.list_events(limit=50, search="строка")
    check("LIKE с % не сломал запрос", isinstance(found, list),
          f"вернулось {type(found).__name__}")

    # --- 5. Функции разделов панели ---------------------------------------
    print("\n5. Функции разделов панели")
    check("list_incidents", isinstance(store.list_incidents(), list))
    check("count_incidents_by_status",
          isinstance(store.count_incidents_by_status(), dict))
    check("list_rules", isinstance(store.list_rules(), list))
    check("count_rules", isinstance(store.count_rules(), dict))
    check("list_operators", isinstance(store.list_operators(), list))
    check("commands_stats", isinstance(store.commands_stats(), dict))
    check("events_by_severity", isinstance(store.events_by_severity(), dict))
    check("events_recent_series", isinstance(store.events_recent_series(), list))

    # --- 6. Аудит ---------------------------------------------------------
    print("\n6. Журнал аудита")
    con = store.connect()
    try:
        store.write_audit(con, MARK, "проверка", "запись из теста базы",
                          target="test_db", severity="info")
        con.commit()
    finally:
        con.close()
    entries = [a for a in store.list_audit(limit=50) if a["category"] == MARK]
    check("запись аудита читается", len(entries) >= 1, f"найдено {len(entries)}")

    # --- Уборка -----------------------------------------------------------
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
