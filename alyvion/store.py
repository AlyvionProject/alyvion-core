"""Слой доступа к данным: явный SQL, без ORM.

ЗДЕСЬ НЕТ ORM. Каждый запрос — это текст SQL в коде, и видно ровно то,
что уходит в базу. Не нужно догадываться, какой SQL сгенерирует
конструктор запросов и в каком порядке.

ПОЧЕМУ НЕ SQLAlchemy. SQLAlchemy устроен по образцу ORM: сессии,
отслеживание изменений, ленивая загрузка связей. Это ровно та магия,
из-за которой запрос читается тяжело. Поэтому — явный SQL.

ПРО ДВА ДВИЖКА. Запросы в этом файле пишутся один раз, с плейсхолдерами
`?`, и не знают, какая СУБД под ними. Перевод на язык конкретного движка
(`?` -> `%s`, PRAGMA, типы колонок) целиком живёт в db.py. Благодаря этому
переключение SQLite <-> PostgreSQL не требует правок здесь.

ПРО ПОТОКИ. Соединение нельзя использовать из разных потоков
одновременно. Работают два сервера (gRPC-приём и панель), поэтому
соединение берётся НА КАЖДЫЙ ВЫЗОВ (функция connect()). Для SQLite это
почти бесплатно — открыть файл, — а отсутствие разделяемого состояния
избавляет от целого класса ошибок. Для PostgreSQL соединение при этом
не открывается заново, а берётся из пула (см. db.py).
"""

import hashlib
import json
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from . import config, db
from .db import Connection

# ---------------------------------------------------------------------------
#  Отображение перечислений протокола в текст базы.
#
#  В proto значения — числа (0..10), в базе — понятные имена ('block_ip').
#  Таблицы служат единственным местом перевода.
# ---------------------------------------------------------------------------

# ResponseActionType из proto/alyvion.proto -> текст в базе.
ACTION_FROM_PROTO = {
    0: "unspecified",
    1: "block_ip",
    2: "unblock_ip",
    3: "kill_process",
    4: "disable_user",
    5: "enable_user",
    6: "isolate_host",
    7: "release_host",
    8: "collect_forensics",
    9: "quarantine_file",
    10: "ping_action",
}

ACTION_TO_PROTO = {name: num for num, name in ACTION_FROM_PROTO.items()}

# ---------------------------------------------------------------------------
#  Человекочитаемые названия действий.
#
#  ЗАЧЕМ ОТДЕЛЬНЫЙ СЛОВАРЬ, А НЕ ТЕКСТ В ШАБЛОНЕ. Раньше подписи лежали
#  прямо в templates/response.html, и там же в value стояли имена вида
#  "KillProcess". Агент же объявляет возможности в snake_case ("kill_process"),
#  и проверка в issue_command сравнивала строки напрямую — не совпадало
#  НИ ОДНО действие. Отказ уходил только в журнал, поэтому со стороны
#  оператора кнопка просто ничего не делала.
#
#  Теперь название действия в форме и подпись к нему берутся из одного
#  места рядом с таблицами перевода, поэтому разойтись они уже не могут.
# ---------------------------------------------------------------------------
ACTION_LABELS: dict[str, str] = {
    "block_ip": "Блокировать IP-адрес",
    "unblock_ip": "Разблокировать IP-адрес",
    "kill_process": "Завершить процесс",
    "disable_user": "Заблокировать пользователя",
    "enable_user": "Разблокировать пользователя",
    "isolate_host": "Изолировать узел",
    "release_host": "Снять изоляцию",
    "collect_forensics": "Собрать данные об узле",
    "quarantine_file": "Поместить файл в карантин",
    "ping_action": "Проверить доступность механизма",
}

# Какие параметры требует каждое действие. Ключ — имя действия, значение —
# подсказка для оператора. Используется страницей реагирования, чтобы
# показать только нужное поле и подписать его понятно.
ACTION_PARAMS: dict[str, str] = {
    "block_ip": "ip",
    "unblock_ip": "ip",
    "kill_process": "pid",
    "disable_user": "user",
    "enable_user": "user",
    "quarantine_file": "path",
}

# Возможности реагирования приходят в AgentHello как repeated enum, то есть
# ЧИСЛАМИ (1, 2, 3...), поэтому переводим их через ACTION_FROM_PROTO.
#
# Python protobuf отдаёт число, и попытка сопоставить число со строкой
# молча даёт пустой список возможностей — узел выглядит так, будто
# реагирование не поддерживает.
#
# Таблица ниже нужна для обратной совместимости: если узел пришлёт имя
# строкой (другой язык, другой генератор кода), оно тоже распознается.
PROTO_CAPABILITY_NAME_TO_ACTION = {
    "RESPONSE_ACTION_UNSPECIFIED": "unspecified",
    "RESPONSE_ACTION_BLOCK_IP": "block_ip",
    "RESPONSE_ACTION_UNBLOCK_IP": "unblock_ip",
    "RESPONSE_ACTION_KILL_PROCESS": "kill_process",
    "RESPONSE_ACTION_DISABLE_USER": "disable_user",
    "RESPONSE_ACTION_ENABLE_USER": "enable_user",
    "RESPONSE_ACTION_ISOLATE_HOST": "isolate_host",
    "RESPONSE_ACTION_RELEASE_HOST": "release_host",
    "RESPONSE_ACTION_COLLECT_FORENSICS": "collect_forensics",
    "RESPONSE_ACTION_QUARANTINE_FILE": "quarantine_file",
    "RESPONSE_ACTION_PING_ACTION": "ping_action",
}


def capability_to_action(value: Any) -> str:
    """Приводит одну возможность агента к имени действия в базе.

    Принимает и число (обычный случай для protobuf), и строку с именем
    (на случай иного генератора кода). Неизвестное значение даёт
    'unspecified', которое дальше отбрасывается.
    """
    # Число: так protobuf передаёт enum по умолчанию.
    if isinstance(value, int):
        return ACTION_FROM_PROTO.get(value, "unspecified")

    # Строка с именем протокола: 'RESPONSE_ACTION_BLOCK_IP'.
    if isinstance(value, str):
        name = value.strip()
        if name in PROTO_CAPABILITY_NAME_TO_ACTION:
            return PROTO_CAPABILITY_NAME_TO_ACTION[name]
        # Строка с числом — например, '1'.
        if name.isdigit():
            return ACTION_FROM_PROTO.get(int(name), "unspecified")
        # Имя в стиле CamelCase: 'BlockIp'.
        snake = _camel_to_snake(name)
        if snake in ACTION_TO_PROTO:
            return snake

    return "unspecified"


def _camel_to_snake(name: str) -> str:
    """'BlockIp' -> 'block_ip', 'CollectForensics' -> 'collect_forensics'."""
    out: list[str] = []
    for index, char in enumerate(name):
        if char.isupper() and index > 0:
            out.append("_")
        out.append(char.lower())
    return "".join(out)

# Строковое имя важности от агента -> текст базы.
SEVERITY_NAMES = {"info", "low", "medium", "high", "critical"}

# Семейства ОС.
OS_FAMILIES = {"linux", "windows", "database", "unknown"}


# ===========================================================================
#  Соединение
#
#  Открытие и настройка соединения, а также создание таблиц живут в db.py:
#  это единственное место, которое знает, SQLite под нами или PostgreSQL.
#  Здесь остаются только короткие псевдонимы, чтобы вызовы в коде читались
#  как прежде — connect() и init_db().
# ===========================================================================

connect = db.connect


def init_db() -> None:
    """Создаёт схему и поставляет встроенные правила обнаружения.

    Правила сеются после схемы, в отдельной транзакции: повторный запуск
    обновляет текст встроенных правил и не сбрасывает выключение оператором.
    """
    db.init_db()
    con = connect()
    try:
        from . import detect

        detect.seed_builtin_rules(con)
        con.commit()
    finally:
        con.close()


# ===========================================================================
#  Вспомогательные функции времени
# ===========================================================================

def now_iso() -> str:
    """Текущее время UTC в виде '2026-09-15T21:42:18Z'.

    Храним время строкой ISO-8601. Такая строка сортируется в базе
    лексикографически так же, как хронологически, поэтому ORDER BY timestamp
    работает без преобразований, а в выводе базы видно дату без декодирования.
    """
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def unix_ms_to_iso(value: int) -> str | None:
    """Переводит unix-время в миллисекундах (поле *_unix_ms из proto) в ISO."""
    if not value or value <= 0:
        return None
    dt = datetime.fromtimestamp(value / 1000.0, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_to_unix_ms(value: str | None) -> int:
    """Обратное преобразование: ISO -> unix-время в миллисекундах."""
    if not value:
        return 0
    try:
        dt = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    except ValueError:
        return 0


def iso_minus_secs(seconds: int) -> str:
    """Момент времени в прошлом: нужен для порогов «агент молчит N секунд»."""
    dt = datetime.now(timezone.utc) - timedelta(seconds=seconds)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def write_audit(
    con: Connection,
    category: str,
    action: str,
    message: str,
    target: str = "",
    actor: str = "system",
    severity: str = "info",
    details: dict[str, Any] | None = None,
) -> None:
    """Записывает строку в журнал аудита.

    Аудит пишется в ТОЙ ЖЕ транзакции, что и изменение состояния: либо
    есть и то и другое, либо ничего. Если писать журнал после фиксации
    изменения, при сбое аудита след пропадёт, а действие уже совершилось —
    для системы ИБ это дыра в целостности.
    """
    con.execute(
        """
        INSERT INTO audit_log
            (timestamp, actor, category, action, target, message, severity, details)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            now_iso(),
            actor,
            category,
            action,
            target,
            message,
            severity,
            json.dumps(details or {}, ensure_ascii=False),
        ),
    )


def _truncate(value: str | None, limit: int) -> str:
    """Обрезает длинное поле до предела колонки.

    Агент может прислать строку любой длины (например, огромную командную
    строку процесса). Обрезаем здесь, чтобы запись не раздувала базу.
    """
    if not value:
        return ""
    return value if len(value) <= limit else value[:limit]


# ===========================================================================
#  Регистрация агента (AgentHello)
# ===========================================================================

def register_agent(hello: Any) -> tuple[dict | None, bool, str]:
    """Обрабатывает регистрацию узла.

    Возвращает (агент, принят, сообщение):
      * агент    — словарь с записью узла (None, если регистрация отклонена);
      * принят   — решение Core о подключении;
      * сообщение — текст для агента и журнала.

    Неизвестный узел создаётся, известный обновляется; отозванный
    сертификат — отказ в подключении.
    """
    agent_id = (hello.agent_id or "").strip()
    if not agent_id:
        return None, False, "Не указан идентификатор агента"

    con = connect()
    try:
        now = now_iso()

        row = con.execute(
            "SELECT * FROM agents WHERE agent_id = ?", (agent_id,)
        ).fetchone()

        is_new = row is None

        if row is not None and int(row["cert_revoked"] or 0) == 1:
            return dict(row), False, "Сертификат узла отозван"

        if is_new and config.TLS_ENABLED:
            return None, False, (
                "Узел не зачислен. Создайте его в панели оператора "
                "и запустите агент с выданным токеном."
            )

        # Семейство ОС приходит строкой ('linux', 'windows') и приводится
        # к известному значению: незнакомое превращается в 'unknown',
        # чтобы в базе сразу было видно текстовое значение, а не сбой.
        os_family = (hello.os_family or "").strip().lower()
        if os_family not in OS_FAMILIES:
            os_family = "unknown"

        # Возможности реагирования агент объявляет числами (repeated enum).
        # Неизвестные и 'unspecified' отбрасываем.
        capabilities = [
            capability_to_action(value) for value in hello.capabilities
        ]
        capabilities = [c for c in capabilities if c != "unspecified"]

        collectors = list(hello.collectors)
        boot_time = unix_ms_to_iso(hello.boot_time_unix_ms)

        if is_new:
            con.execute(
                """
                INSERT INTO agents (
                    agent_id, hostname, os_family, os_version, kernel_version,
                    architecture, agent_version, ip_addresses, collectors,
                    capabilities, status, first_seen, last_seen, boot_time
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'online', ?, ?, ?)
                """,
                (
                    agent_id,
                    _truncate(hello.hostname, 256),
                    os_family,
                    _truncate(hello.os_version, 256),
                    _truncate(hello.kernel_version, 256),
                    _truncate(hello.architecture, 64),
                    _truncate(hello.agent_version, 64),
                    ", ".join(hello.ip_addresses),
                    ",".join(collectors),
                    ",".join(capabilities),
                    now,
                    now,
                    boot_time,
                ),
            )
        else:
            con.execute(
                """
                UPDATE agents SET
                    hostname = ?, os_family = ?, os_version = ?,
                    kernel_version = ?, architecture = ?, agent_version = ?,
                    ip_addresses = ?, collectors = ?, capabilities = ?,
                    status = 'online', last_seen = ?, boot_time = ?
                WHERE agent_id = ?
                """,
                (
                    _truncate(hello.hostname, 256),
                    os_family,
                    _truncate(hello.os_version, 256),
                    _truncate(hello.kernel_version, 256),
                    _truncate(hello.architecture, 64),
                    _truncate(hello.agent_version, 64),
                    ", ".join(hello.ip_addresses),
                    ",".join(collectors),
                    ",".join(capabilities),
                    now,
                    boot_time,
                    agent_id,
                ),
            )

        # Аудит и изменение состояния — в одной транзакции.
        write_audit(
            con,
            category="agent",
            action="agent.registered" if is_new else "agent.reconnected",
            message=(
                f"Зарегистрирован новый агент {agent_id} ({hello.os_version})"
                if is_new
                else f"Агент {agent_id} восстановил связь"
            ),
            target=agent_id,
            details={
                "os_family": os_family,
                "hostname": hello.hostname,
                "agent_version": hello.agent_version,
                "architecture": hello.architecture,
                "capabilities": capabilities,
            },
        )

        con.commit()

        agent = dict(con.execute(
            "SELECT * FROM agents WHERE agent_id = ?", (agent_id,)
        ).fetchone())

        return agent, True, "Подключение принято"
    finally:
        con.close()


# ===========================================================================
#  Телеметрия
# ===========================================================================

def save_telemetry(agent_id: str, report: Any) -> None:
    """Сохраняет снимок состояния узла и его процессы.

    Процессы хранятся как «последний известный срез»: старые удаляются,
    новые вставляются. Так таблица не растёт бесконечно.
    """
    con = connect()
    try:
        row = con.execute(
            "SELECT id FROM agents WHERE agent_id = ?", (agent_id,)
        ).fetchone()

        if row is None:
            # Телеметрия от узла, которого нет в базе: молча пропускаем.
            # Такое возможно, если агент переподключился к другому Core.
            return

        db_id = row["id"]
        now = now_iso()

        # Время снимка берём из самого отчёта, а не из момента получения:
        # агент мог задержать отправку, и тогда «последняя телеметрия»
        # должна отражать реальное время замера.
        telemetry_at = unix_ms_to_iso(report.timestamp_unix_ms) or now

        con.execute(
            """
            UPDATE agents SET
                last_seen = ?, status = 'online', last_telemetry_at = ?,
                cpu_usage_percent = ?, cpu_cores = ?,
                load_avg_1 = ?, load_avg_5 = ?, load_avg_15 = ?,
                memory_total_kb = ?, memory_used_kb = ?,
                swap_total_kb = ?, swap_used_kb = ?,
                disk_total_kb = ?, disk_used_kb = ?,
                net_rx_kb = ?, net_tx_kb = ?,
                uptime_secs = ?, process_count = ?
            WHERE id = ?
            """,
            (
                now,
                telemetry_at,
                round(report.cpu_usage_percent, 2),
                report.cpu_cores,
                round(report.load_avg_1, 2),
                round(report.load_avg_5, 2),
                round(report.load_avg_15, 2),
                report.memory_total_kb,
                report.memory_used_kb,
                report.swap_total_kb,
                report.swap_used_kb,
                report.disk_total_kb,
                report.disk_used_kb,
                report.net_rx_kb,
                report.net_tx_kb,
                report.uptime_secs,
                report.process_count,
                db_id,
            ),
        )

        if report.processes:
            # Сохраняем время первого обнаружения процесса: иначе снимок
            # «омолаживался» бы при каждом обновлении, и по нему нельзя
            # было бы понять, как давно процесс запущен.
            previous = {
                r["pid"]: r["first_seen"]
                for r in con.execute(
                    "SELECT pid, first_seen FROM process_records WHERE agent_id = ?",
                    (db_id,),
                ).fetchall()
            }

            con.execute("DELETE FROM process_records WHERE agent_id = ?", (db_id,))

            # Оставляем самые нагруженные процессы: интерес оператора
            # в первую очередь к ним, а таблицу нельзя растить бесконечно.
            top = sorted(
                report.processes,
                key=lambda p: (p.cpu_usage, p.memory_kb),
                reverse=True,
            )[: config.MAX_PROCESSES_PER_AGENT]

            con.executemany(
                """
                INSERT INTO process_records (
                    agent_id, pid, ppid, name, exe_path, command_line, username,
                    cpu_usage, memory_kb, status, start_time, first_seen
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        db_id,
                        p.pid,
                        p.ppid,
                        _truncate(p.name, 512),
                        _truncate(p.exe_path, 1024),
                        _truncate(p.command_line, 2048),
                        _truncate(p.user, 256),
                        round(p.cpu_usage, 2),
                        p.memory_kb,
                        _truncate(p.status, 64),
                        unix_ms_to_iso(p.start_time_unix_ms),
                        previous.get(p.pid, now),
                    )
                    for p in top
                ],
            )

        con.commit()
    finally:
        con.close()


# ===========================================================================
#  События безопасности
# ===========================================================================

def save_events(agent_id: str, batch: Any) -> int:
    """Сохраняет пакет событий. Возвращает число реально добавленных.

    Повторно присланные события отбрасываются по event_uid: gRPC-поток
    даёт доставку «как минимум один раз», поэтому дубли — норма,
    а не сбой.
    """
    if not batch.events:
        return 0

    con = connect()
    try:
        row = con.execute(
            "SELECT id FROM agents WHERE agent_id = ?", (agent_id,)
        ).fetchone()
        if row is None:
            return 0

        db_id = row["id"]
        now = now_iso()
        added = 0

        incoming = list(batch.events)[: config.MAX_EVENTS_PER_BATCH]

        # Идемпотентность: одним запросом узнаём, какие uid уже есть,
        # вместо отдельного SELECT на каждое событие.
        uids = [e.event_id for e in incoming if e.event_id]
        existing = set()
        if uids:
            placeholders = ",".join("?" * len(uids))
            existing = {
                r["event_uid"]
                for r in con.execute(
                    f"SELECT event_uid FROM events WHERE event_uid IN ({placeholders})",
                    uids,
                ).fetchall()
            }

        seen: set[str] = set()
        rows = []

        for event in incoming:
            # Событие без идентификатора получает сгенерированный:
            # так его всё равно можно различить в журнале.
            uid = event.event_id or f"{agent_id}-{now}-{len(rows)}"
            if uid in existing or uid in seen:
                continue
            seen.add(uid)

            severity = (event.severity or "").strip().lower()
            if severity not in SEVERITY_NAMES:
                severity = "info"

            rows.append((
                uid,
                db_id,
                agent_id,
                unix_ms_to_iso(event.timestamp_unix_ms) or now,
                now,
                _truncate(event.source, 64),
                _truncate(event.category, 64),
                _truncate(event.action, 128),
                severity,
                _truncate(event.outcome or "unknown", 32),
                _truncate(event.message, 2048),
                _truncate(event.user, 256),
                _truncate(event.source_ip, 64),
                _truncate(event.dest_ip, 64),
                event.pid,
                _truncate(event.process_name, 512),
                json.dumps(dict(event.raw_fields), ensure_ascii=False),
                1 if event.simulated else 0,
            ))

        if rows:
            # executemany вместо вставки по одной в цикле: одна транзакция
            # на весь пакет вместо N отдельных.
            con.executemany(
                """
                INSERT INTO events (
                    event_uid, agent_id, agent_name, timestamp, received_at,
                    source, category, action, severity, outcome, message,
                    username, source_ip, dest_ip, pid, process_name,
                    raw_fields, simulated
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            added = len(rows)

            # Обнаружение в той же транзакции: инцидент не может появиться
            # без событий и не может потеряться, если события уже записаны.
            from . import detect

            detect.evaluate_inserted(con, db_id, agent_id, [row[0] for row in rows])

        # События приходят между отчётами телеметрии, поэтому обновляем
        # признак связи: узел, который присылает события, — на связи.
        con.execute(
            "UPDATE agents SET last_seen = ?, status = 'online' WHERE id = ?",
            (now, db_id),
        )

        con.commit()
        return added
    finally:
        con.close()


# ===========================================================================
#  Heartbeat
# ===========================================================================

def touch_heartbeat(agent_id: str, heartbeat: Any) -> None:
    """Отмечает, что узел жив."""
    con = connect()
    try:
        con.execute(
            """
            UPDATE agents
            SET last_seen = ?, status = 'online', uptime_secs = ?,
                process_count = CASE WHEN ? > 0 THEN ? ELSE process_count END
            WHERE agent_id = ?
            """,
            (
                now_iso(),
                heartbeat.uptime_secs,
                heartbeat.process_count,
                heartbeat.process_count,
                agent_id,
            ),
        )
        con.commit()
    finally:
        con.close()


# ===========================================================================
#  Состояние связи
# ===========================================================================

def update_agent_statuses() -> int:
    """Переводит «замолчавшие» узлы в degraded/offline.

    Нужно потому, что при аварийном завершении агента Core не получает
    уведомления о разрыве: TCP-соединение может «висеть» до тайм-аута.
    Состояние определяется по времени последней активности и
    пересчитывается одним запросом UPDATE, без обхода всех узлов в памяти.
    """
    con = connect()
    try:
        degraded_before = iso_minus_secs(config.DEGRADED_AFTER_SECS)
        offline_before = iso_minus_secs(config.OFFLINE_AFTER_SECS)

        # Порядок важен: сначала помечаем offline (более строгий порог),
        # затем degraded. Наоборот degraded перезаписал бы offline.
        offline = con.execute(
            """
            UPDATE agents SET status = 'offline'
            WHERE status IN ('online', 'degraded') AND last_seen < ?
            """,
            (offline_before,),
        ).rowcount

        degraded = con.execute(
            """
            UPDATE agents SET status = 'degraded'
            WHERE status = 'online' AND last_seen < ? AND last_seen >= ?
            """,
            (degraded_before, offline_before),
        ).rowcount

        if offline:
            write_audit(
                con,
                category="agent",
                action="agent.offline",
                message=f"{offline} узел(ов) потеряли связь",
                severity="warning",
                details={"count": offline},
            )

        con.commit()
        return offline + degraded
    finally:
        con.close()


# ===========================================================================
#  Реагирование
# ===========================================================================

def issue_command(
    agent_id: str,
    action: str,
    target_summary: str,
    parameters: dict[str, Any] | None = None,
    issued_by: str = "operator",
    timeout_secs: int = 30,
) -> tuple[dict | None, str]:
    """Создаёт команду реагирования и сохраняет её со статусом 'pending'.

    Возвращает (команда, сообщение об ошибке). Все проверки выполняются
    ЗДЕСЬ, до отправки:

      1. реагирование вообще разрешено конфигурацией;
      2. узел объявил это действие в своих возможностях.

    Второе — принципиальный момент безопасности: Core не доверяет агенту
    слепо, но и агент не доверяет Core слепо. Команда уходит только если
    действие объявлено в AgentHello.capabilities.
    """
    con = connect()
    try:
        row = con.execute(
            "SELECT * FROM agents WHERE agent_id = ?", (agent_id,)
        ).fetchone()

        if row is None:
            return None, f"Узел {agent_id} не найден"

        if not config.ALLOW_RESPONSE_ACTIONS:
            return None, "Реагирование отключено в конфигурации Core"

        # Список возможностей пришёл при регистрации и хранится строкой.
        supported = [c for c in (row["capabilities"] or "").split(",") if c]
        if action not in supported:
            available = ", ".join(supported) if supported else "нет"
            return None, f"Агент не поддерживает действие {action}. Доступно: {available}"

        command_uid = f"{agent_id}-{int(time.time() * 1000)}-{action}"
        issued_at = now_iso()

        con.execute(
            """
            INSERT INTO response_commands (
                command_uid, agent_db_id, agent_name, action, target_summary,
                parameters, issued_by, issued_at, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending')
            """,
            (
                command_uid,
                row["id"],
                agent_id,
                action,
                _truncate(target_summary, 512),
                json.dumps(parameters or {}, ensure_ascii=False),
                issued_by,
                issued_at,
            ),
        )

        write_audit(
            con,
            category="response",
            action="response.command.issued",
            message=f"Выдана команда «{action}» на узел {agent_id}: {target_summary}",
            target=command_uid,
            actor=issued_by,
            details={"action": action, "agent": agent_id},
        )

        con.commit()

        command = dict(con.execute(
            "SELECT * FROM response_commands WHERE command_uid = ?", (command_uid,)
        ).fetchone())
        command["parameters"] = parameters or {}
        command["timeout_secs"] = timeout_secs

        return command, ""
    finally:
        con.close()


def mark_command_sent(command_uid: str) -> None:
    """Отмечает, что команда ушла агенту.

    Порядок важен: статус 'sent' сохраняется ДО помещения команды в очередь.
    Агент может ответить очень быстро (проверка канала отвечает мгновенно),
    и его ответ переведёт команду в конечный статус. Если бы мы записали
    'sent' после, то затёрли бы уже записанный результат, и команда
    навсегда осталась бы в состоянии «Отправлена», хотя выполнена.
    """
    con = connect()
    try:
        con.execute(
            """
            UPDATE response_commands
            SET status = 'sent', sent_at = ?
            WHERE command_uid = ? AND status = 'pending'
            """,
            (now_iso(), command_uid),
        )
        con.commit()
    finally:
        con.close()


def finish_command(
    command_uid: str,
    success: bool,
    rejected: bool,
    message: str,
    duration_ms: int,
    details: dict[str, Any] | None = None,
) -> bool:
    """Записывает результат выполнения команды, полученный от агента."""
    con = connect()
    try:
        row = con.execute(
            "SELECT * FROM response_commands WHERE command_uid = ?", (command_uid,)
        ).fetchone()

        if row is None:
            return False

        if rejected:
            status = "rejected"
        elif success:
            status = "succeeded"
        else:
            status = "failed"

        con.execute(
            """
            UPDATE response_commands
            SET status = ?, completed_at = ?, duration_ms = ?,
                result_message = ?, rejected = ?
            WHERE command_uid = ?
            """,
            (
                status,
                now_iso(),
                duration_ms,
                _truncate(message, 2048),
                1 if rejected else 0,
                command_uid,
            ),
        )

        write_audit(
            con,
            category="response",
            action="response.command.completed",
            message=(
                f"Команда {row['action']} на узле {row['agent_name']}: "
                f"{'успешно' if success else 'неуспешно'} — {message}"
            ),
            target=command_uid,
            actor="agent",
            severity="info" if success else "warning",
            details={
                "action": row["action"],
                "success": success,
                "rejected": rejected,
                "duration_ms": duration_ms,
                "result_details": details or {},
            },
        )

        # Аудит и результат — в одной транзакции, поэтому состояние команды
        # и запись в журнале не могут разойтись.
        con.commit()
        return True
    finally:
        con.close()


def expire_stale_commands(ttl_secs: int) -> int:
    """Снимает с очереди команды, чей узел так и не вышел на связь.

    Без этого очередь копила бы команды бесконечно, а оператор видел бы
    вечное «Ожидает».
    """
    con = connect()
    try:
        cutoff = iso_minus_secs(ttl_secs)

        result = con.execute(
            """
            UPDATE response_commands
            SET status = 'timed_out', completed_at = ?,
                result_message = 'Узел не вышел на связь — команда снята с очереди'
            WHERE status = 'pending' AND sent_at IS NULL AND issued_at < ?
            """,
            (now_iso(), cutoff),
        )

        if result.rowcount:
            write_audit(
                con,
                category="response",
                action="response.command.timed_out",
                message=f"{result.rowcount} команда(ы) сняты с очереди: узел не вышел на связь",
                severity="warning",
                details={"count": result.rowcount, "ttl_secs": ttl_secs},
            )

        con.commit()
        return result.rowcount
    finally:
        con.close()


def list_commands(limit: int = 50, agent_name: str | None = None) -> list[dict]:
    """Последние команды реагирования для страницы «Реагирование».

    agent_name нужен карточке инцидента: там показываются только команды,
    выданные по этому узлу, а не весь список.
    """
    sql = "SELECT * FROM response_commands"
    params: list[Any] = []
    if agent_name:
        sql += " WHERE agent_name = ?"
        params.append(agent_name)
    sql += " ORDER BY issued_at DESC LIMIT ?"
    params.append(limit)

    con = connect()
    try:
        return [dict(r) for r in con.execute(sql, params).fetchall()]
    finally:
        con.close()


# ===========================================================================
#  Чтение для панели оператора
#
#  Все функции ниже — только SELECT. Это единственный способ, которым
#  панель общается с базой: она ничего не пишет напрямую.
# ===========================================================================

def list_agents(limit: int | None = None) -> list[dict]:
    """Список узлов для страницы «Агенты».

    limit нужен обзору, где показываются только первые узлы; без него
    возвращается весь парк.
    """
    con = connect()
    try:
        return [
            dict(r)
            for r in con.execute(
                """
                SELECT
                    id, agent_id, hostname, os_family, os_version,
                    kernel_version, architecture, agent_version,
                    ip_addresses, collectors, capabilities, status,
                    first_seen, last_seen, last_telemetry_at, uptime_secs,
                    cpu_usage_percent, cpu_cores,
                    memory_total_kb, memory_used_kb,
                    disk_total_kb, disk_used_kb,
                    process_count
                FROM agents
                ORDER BY
                    -- Сначала на связи, затем по алфавиту.
                    CASE status
                        WHEN 'online'   THEN 0
                        WHEN 'degraded' THEN 1
                        WHEN 'offline'  THEN 2
                        ELSE 3
                    END,
                    agent_id
                """
                + (" LIMIT ?" if limit else ""),
                ((limit,) if limit else ()),
            ).fetchall()
        ]
    finally:
        con.close()


def get_agent(agent_id: str) -> dict | None:
    """Один узел по его идентификатору."""
    con = connect()
    try:
        row = con.execute(
            "SELECT * FROM agents WHERE agent_id = ?", (agent_id,)
        ).fetchone()
        return dict(row) if row else None
    finally:
        con.close()


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _new_token() -> str:
    return secrets.token_urlsafe(32)


def _slug_agent_id(hostname: str) -> str:
    base = re.sub(r"[^a-zA-Z0-9._-]+", "-", (hostname or "").strip()).strip("-")
    if not base:
        base = "node"
    return f"{base[:40]}-{secrets.token_hex(3)}"


def create_node(
    hostname: str = "",
    agent_id: str = "",
    actor: str = "operator",
) -> tuple[dict, str]:
    """Создаёт узел в реестре и одноразовый токен зачисления.

    Открытый токен возвращается один раз: в базе хранится только хеш.
    """
    hostname = (hostname or "").strip()
    agent_id = (agent_id or "").strip() or _slug_agent_id(hostname)
    token = _new_token()
    now = now_iso()

    con = connect()
    try:
        existing = con.execute(
            "SELECT agent_id FROM agents WHERE agent_id = ?", (agent_id,)
        ).fetchone()
        if existing is not None:
            raise ValueError(f"узел «{agent_id}» уже есть в реестре")

        con.execute(
            """
            INSERT INTO agents (
                agent_id, hostname, os_family, status,
                first_seen, last_seen
            ) VALUES (?, ?, 'unknown', 'pending', ?, ?)
            """,
            (agent_id, hostname, now, now),
        )
        con.execute(
            """
            INSERT INTO enrollment_tokens
                (agent_id, token_hash, token_hint, created_at, revoked)
            VALUES (?, ?, ?, ?, 0)
            """,
            (agent_id, _token_hash(token), token[-4:], now),
        )
        write_audit(
            con,
            category="agent",
            action="agent.created",
            message=f"Создан узел {agent_id} и выдан токен зачисления",
            target=agent_id,
            actor=actor,
        )
        con.commit()
        agent = dict(con.execute(
            "SELECT * FROM agents WHERE agent_id = ?", (agent_id,)
        ).fetchone())
        return agent, token
    finally:
        con.close()


def regenerate_token(agent_id: str, actor: str = "operator") -> str:
    """Отзывает неиспользованные токены узла и выпускает новый."""
    token = _new_token()
    now = now_iso()
    con = connect()
    try:
        row = con.execute(
            "SELECT * FROM agents WHERE agent_id = ?", (agent_id,)
        ).fetchone()
        if row is None:
            raise ValueError("узел не найден")
        con.execute(
            """
            UPDATE enrollment_tokens SET revoked = 1
            WHERE agent_id = ? AND used_at IS NULL
            """,
            (agent_id,),
        )
        con.execute(
            """
            INSERT INTO enrollment_tokens
                (agent_id, token_hash, token_hint, created_at, revoked)
            VALUES (?, ?, ?, ?, 0)
            """,
            (agent_id, _token_hash(token), token[-4:], now),
        )
        write_audit(
            con,
            category="agent",
            action="agent.token_regenerated",
            message=f"Перевыпущен токен зачисления узла {agent_id}",
            target=agent_id,
            actor=actor,
        )
        con.commit()
        return token
    finally:
        con.close()


def enroll_with_token(
    token: str,
    hostname: str = "",
    agent_version: str = "",
) -> tuple[bool, str, dict]:
    """Обменивает токен на клиентский сертификат.

    Токен одноразовый: повторный вызов с тем же значением отклоняется.
    """
    from . import certs

    token = (token or "").strip()
    if not token:
        return False, "Не указан токен зачисления", {}

    con = connect()
    try:
        row = con.execute(
            """
            SELECT * FROM enrollment_tokens
            WHERE token_hash = ?
            """,
            (_token_hash(token),),
        ).fetchone()
        if row is None:
            return False, "Неизвестный токен зачисления", {}
        if int(row["revoked"] or 0) == 1:
            return False, "Токен отозван", {}
        if row["used_at"]:
            return False, "Токен уже использован — выпустите новый в панели", {}

        agent_id = row["agent_id"]
        agent = con.execute(
            "SELECT * FROM agents WHERE agent_id = ?", (agent_id,)
        ).fetchone()
        if agent is None:
            return False, "Узел для этого токена удалён", {}
        if int(agent["cert_revoked"] or 0) == 1:
            return False, "Узел отозван", {}

        # При ALYVION_TLS=0 сервер не выпускает УЦ на старте, а сертификат
        # узла всё равно нужен: его отпечаток пишется в реестр.
        certs.ensure_ca()
        cert_pem, key_pem, fp, not_after = certs.issue_client_cert(agent_id)
        now = now_iso()
        con.execute(
            """
            UPDATE enrollment_tokens SET used_at = ?
            WHERE id = ?
            """,
            (now, row["id"]),
        )
        con.execute(
            """
            UPDATE agents SET
                hostname = CASE WHEN ? != '' THEN ? ELSE hostname END,
                agent_version = CASE WHEN ? != '' THEN ? ELSE agent_version END,
                cert_fingerprint = ?,
                cert_not_after = ?,
                cert_revoked = 0,
                status = CASE WHEN status = 'pending' THEN 'offline' ELSE status END
            WHERE agent_id = ?
            """,
            (
                hostname, hostname,
                agent_version, agent_version,
                fp, not_after, agent_id,
            ),
        )
        write_audit(
            con,
            category="agent",
            action="agent.enrolled",
            message=f"Узел {agent_id} получил клиентский сертификат",
            target=agent_id,
            details={"hostname": hostname, "cert_fingerprint": fp},
        )
        con.commit()
        return True, "Сертификат выдан", {
            "agent_id": agent_id,
            "ca_cert_pem": certs.ca_pem_text(),
            "client_cert_pem": cert_pem,
            "client_key_pem": key_pem,
        }
    finally:
        con.close()


def revoke_node(agent_id: str, actor: str = "operator") -> None:
    """Отзывает сертификат и неиспользованные токены. Канал надо закрыть снаружи."""
    con = connect()
    try:
        row = con.execute(
            "SELECT * FROM agents WHERE agent_id = ?", (agent_id,)
        ).fetchone()
        if row is None:
            raise ValueError("узел не найден")
        con.execute(
            """
            UPDATE agents SET cert_revoked = 1, status = 'revoked'
            WHERE agent_id = ?
            """,
            (agent_id,),
        )
        con.execute(
            "UPDATE enrollment_tokens SET revoked = 1 WHERE agent_id = ?",
            (agent_id,),
        )
        write_audit(
            con,
            category="agent",
            action="agent.revoked",
            message=f"Отозван доступ узла {agent_id}",
            target=agent_id,
            actor=actor,
            severity="warning",
        )
        con.commit()
    finally:
        con.close()


def delete_node(agent_id: str, actor: str = "operator") -> None:
    con = connect()
    try:
        row = con.execute(
            "SELECT * FROM agents WHERE agent_id = ?", (agent_id,)
        ).fetchone()
        if row is None:
            raise ValueError("узел не найден")
        con.execute("DELETE FROM agents WHERE agent_id = ?", (agent_id,))
        write_audit(
            con,
            category="agent",
            action="agent.deleted",
            message=f"Узел {agent_id} удалён из реестра",
            target=agent_id,
            actor=actor,
            severity="warning",
        )
        con.commit()
    finally:
        con.close()


def node_token_state(agent_id: str) -> dict:
    """Сводка по токенам узла для карточки (без открытого значения)."""
    con = connect()
    try:
        row = con.execute(
            """
            SELECT created_at, used_at, revoked, token_hint
            FROM enrollment_tokens
            WHERE agent_id = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (agent_id,),
        ).fetchone()
        if row is None:
            return {"has_token": False}
        return {
            "has_token": True,
            "created_at": row["created_at"],
            "used_at": row["used_at"],
            "revoked": int(row["revoked"] or 0) == 1,
            "token_hint": row["token_hint"],
            "waiting": row["used_at"] is None and int(row["revoked"] or 0) == 0,
        }
    finally:
        con.close()


def agent_summary() -> dict:
    """Счётчики для верхней панели и бокового меню.

    Один запрос вместо трёх отдельных COUNT: счётчики нужны верхней панели
    и боковому меню на каждом обновлении.
    """
    con = connect()
    try:
        row = con.execute(
            """
            SELECT
                COUNT(*)                                                AS total,
                SUM(CASE WHEN status = 'online'   THEN 1 ELSE 0 END)    AS online,
                SUM(CASE WHEN status = 'degraded' THEN 1 ELSE 0 END)    AS degraded,
                SUM(CASE WHEN status = 'offline'  THEN 1 ELSE 0 END)    AS offline
            FROM agents
            """
        ).fetchone()

        events = con.execute("SELECT COUNT(*) AS n FROM events").fetchone()
        last_hour = con.execute(
            "SELECT COUNT(*) AS n FROM events WHERE timestamp >= ?",
            (iso_minus_secs(3600),),
        ).fetchone()

        return {
            "total": row["total"] or 0,
            "online": row["online"] or 0,
            "degraded": row["degraded"] or 0,
            "offline": row["offline"] or 0,
            "events_total": events["n"] or 0,
            "events_last_hour": last_hour["n"] or 0,
        }
    finally:
        con.close()


def list_events(
    limit: int = 50,
    severity: str | None = None,
    agent_name: str | None = None,
    search: str | None = None,
) -> list[dict]:
    """Лента событий с необязательными фильтрами.

    SQL собирается из условий, которые реально запрошены: если фильтр
    не задан, соответствующего условия в запросе нет. Это позволяет
    индексам работать, а не сканировать таблицу на каждый вызов.
    """
    where: list[str] = []
    params: list[Any] = []

    if severity:
        where.append("severity = ?")
        params.append(severity)

    if agent_name:
        where.append("agent_name = ?")
        params.append(agent_name)

    if search:
        # Поиск по подстроке. Панель запрашивает события только когда
        # оператор ввёл запрос — не на каждом обновлении страницы.
        where.append("(message LIKE ? OR username LIKE ? OR source_ip LIKE ?)")
        term = f"%{search}%"
        params.extend([term, term, term])

    sql = "SELECT * FROM events"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY timestamp DESC LIMIT ?"
    params.append(limit)

    con = connect()
    try:
        return [dict(r) for r in con.execute(sql, params).fetchall()]
    finally:
        con.close()


def get_event(event_id: int) -> dict | None:
    """Одно событие по идентификатору — для панели подробностей.

    Возвращается None, если события нет. Это не ошибка: между отрисовкой
    ленты и щелчком по строке событие могло исчезнуть из базы (например,
    при очистке старых записей). Панель обязана показать понятное
    сообщение, а не сломаться.
    """
    con = connect()
    try:
        row = con.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        return dict(row) if row else None
    finally:
        con.close()


def parse_raw_fields(value: str | None) -> dict[str, str]:
    """Разбирает дополнительные поля события в упорядоченный словарь.

    Поля приходят от агента как JSON. Их состав зависит от источника:
    у события Windows это десятки подробностей (идентификатор записи,
    тип входа, список привилегий), у события journald — свои.

    Разбор намеренно мягкий. Если JSON повреждён или это вовсе не объект,
    возвращается пустой словарь: подробности — дополнение к событию,
    и их отсутствие не должно мешать оператору видеть главное.

    Значения приводятся к строкам: в JSON встречаются числа и логические
    значения, а показываются они всё равно как текст.
    """
    if not value:
        return {}

    try:
        parsed = json.loads(value)
    except (ValueError, TypeError):
        return {}

    if not isinstance(parsed, dict):
        return {}

    fields: dict[str, str] = {}
    for key, item in parsed.items():
        if item is None:
            continue
        if isinstance(item, bool):
            # True/False читаются хуже, чем «да»/«нет».
            fields[str(key)] = "да" if item else "нет"
        elif isinstance(item, (dict, list)):
            # Вложенное показываем как JSON: выдумывать формат не стоит,
            # а терять данные нельзя.
            fields[str(key)] = json.dumps(item, ensure_ascii=False)
        else:
            fields[str(key)] = str(item)

    return fields


def list_processes(agent_id: str, limit: int = 30) -> list[dict]:
    """Процессы узла: самые нагруженные сверху."""
    con = connect()
    try:
        return [
            dict(r)
            for r in con.execute(
                """
                SELECT p.*
                FROM process_records p
                JOIN agents a ON a.id = p.agent_id
                WHERE a.agent_id = ?
                ORDER BY p.cpu_usage DESC, p.memory_kb DESC
                LIMIT ?
                """,
                (agent_id, limit),
            ).fetchall()
        ]
    finally:
        con.close()


def list_audit(limit: int = 100) -> list[dict]:
    """Последние записи журнала аудита."""
    con = connect()
    try:
        return [
            dict(r)
            for r in con.execute(
                "SELECT * FROM audit_log ORDER BY timestamp DESC LIMIT ?", (limit,)
            ).fetchall()
        ]
    finally:
        con.close()


# Состояния инцидента. Ключ хранится в базе, подпись — для оператора.
INCIDENT_STATUS_LABELS = {
    "new": "новый",
    "investigating": "в расследовании",
    "contained": "локализован",
    "resolved": "решён",
    "false_positive": "ложное срабатывание",
}


# ===========================================================================
#  Инциденты, правила, операторы
#
#  Инцидент создаёт движок обнаружения (detect.py), когда пакет событий
#  удовлетворяет включённому правилу. Оператор меняет состояние инцидента
#  и при необходимости выдаёт команду реагирования сам: правило команду
#  не отправляет.
# ===========================================================================

def list_incidents(
    limit: int = 50,
    status: str | None = None,
    search: str | None = None,
) -> list[dict]:
    """Список инцидентов с необязательными фильтрами."""
    where: list[str] = []
    params: list[Any] = []

    if status:
        where.append("status = ?")
        params.append(status)

    if search:
        where.append("(title LIKE ? OR number LIKE ? OR agent_name LIKE ?)")
        term = f"%{search}%"
        params.extend([term, term, term])

    sql = "SELECT * FROM incidents"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(limit)

    con = connect()
    try:
        return [dict(r) for r in con.execute(sql, params).fetchall()]
    finally:
        con.close()


def get_incident(incident_id: int) -> dict | None:
    """Один инцидент со своей лентой развития."""
    con = connect()
    try:
        row = con.execute(
            "SELECT * FROM incidents WHERE id = ?", (incident_id,)
        ).fetchone()
        if row is None:
            return None

        incident = dict(row)
        incident["timeline"] = [
            dict(r)
            for r in con.execute(
                "SELECT * FROM incident_timeline WHERE incident_id = ? ORDER BY timestamp",
                (incident_id,),
            ).fetchall()
        ]
        incident["events"] = [
            dict(r)
            for r in con.execute(
                """
                SELECT e.*
                FROM incident_events ie
                JOIN events e ON e.id = ie.event_id
                WHERE ie.incident_id = ?
                ORDER BY e.timestamp DESC
                LIMIT 50
                """,
                (incident_id,),
            ).fetchall()
        ]
        return incident
    finally:
        con.close()


def count_incidents_by_status() -> dict:
    """Счётчики инцидентов по состояниям — для обзора и бокового меню."""
    con = connect()
    try:
        row = con.execute(
            """
            SELECT
                COUNT(*)                                                        AS total,
                SUM(CASE WHEN status = 'new'           THEN 1 ELSE 0 END)       AS new,
                SUM(CASE WHEN status = 'investigating' THEN 1 ELSE 0 END)       AS investigating,
                SUM(CASE WHEN status = 'contained'     THEN 1 ELSE 0 END)       AS contained,
                SUM(CASE WHEN status = 'resolved'      THEN 1 ELSE 0 END)       AS resolved,
                SUM(CASE WHEN status = 'false_positive' THEN 1 ELSE 0 END)      AS false_positive,
                SUM(CASE WHEN status NOT IN ('resolved', 'false_positive')
                         THEN 1 ELSE 0 END)                                     AS active,
                SUM(CASE WHEN priority = 'critical'
                          AND status NOT IN ('resolved', 'false_positive')
                         THEN 1 ELSE 0 END)                                     AS critical_active
            FROM incidents
            """
        ).fetchone()
        return {k: (row[k] or 0) for k in row.keys()}
    finally:
        con.close()


def set_incident_status(incident_id: int, status: str, actor: str = "operator") -> bool:
    """Меняет состояние инцидента и пишет это в ленту и журнал аудита.

    Закрытый инцидент (решён или ложное срабатывание) больше не
    пополняется: следующее совпадение правила откроет новый.
    Повтор той же установки ничего не пишет.
    """
    if status not in INCIDENT_STATUS_LABELS:
        return False

    con = connect()
    try:
        row = con.execute(
            "SELECT id, number, status FROM incidents WHERE id = ?",
            (incident_id,),
        ).fetchone()
        if row is None:
            return False
        if row["status"] == status:
            return True

        now = now_iso()
        resolved_at = now if status in ("resolved", "false_positive") else None
        con.execute(
            """
            UPDATE incidents
            SET status = ?, updated_at = ?, resolved_at = ?
            WHERE id = ?
            """,
            (status, now, resolved_at, incident_id),
        )
        label = INCIDENT_STATUS_LABELS[status]
        message = f"Состояние инцидента: {label}"
        con.execute(
            """
            INSERT INTO incident_timeline
                (incident_id, timestamp, entry_type, author, message, details)
            VALUES (?, ?, 'status', ?, ?, '{}')
            """,
            (incident_id, now, actor, message),
        )
        write_audit(
            con,
            "incidents",
            "status",
            f"{row['number']}: {message}",
            target=row["number"],
            actor=actor,
            severity="info",
        )
        con.commit()
        return True
    finally:
        con.close()


def get_rule(rule_id: int) -> dict | None:
    """Одно правило по идентификатору."""
    con = connect()
    try:
        row = con.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
        return dict(row) if row else None
    finally:
        con.close()


def save_rule(spec: dict, rule_id: int | None = None) -> tuple[int | None, str | None]:
    """Создаёт правило или обновляет существующее.

    Возвращает (id, None) либо (None, текст ошибки). Сохранённое правило
    помечается как настроенное оператором: следующий запуск не вернёт
    встроенный текст из кода поверх этой правки.
    """
    from .detect import validate_rule_spec

    error = validate_rule_spec(spec)
    if error:
        return None, error

    code = str(spec["code"]).strip().upper()
    name = str(spec["name"]).strip()
    description = str(spec.get("description") or "").strip()
    condition = " ".join(str(spec.get("condition") or "").split())
    window = int(spec["window_seconds"])
    threshold = int(spec["threshold"])
    severity = str(spec["severity"])
    risk = int(spec["risk_contribution"])
    mitre = str(spec.get("mitre_technique") or "").strip()[:32]
    now = now_iso()

    con = connect()
    try:
        taken = con.execute(
            "SELECT id FROM rules WHERE code = ?", (code,)
        ).fetchone()
        if rule_id is None:
            if taken is not None:
                return None, f"Код {code} уже занят."
            con.execute(
                """
                INSERT INTO rules (
                    code, name, description, category, condition,
                    window_seconds, threshold, severity, risk_contribution,
                    mitre_technique, enabled, require_approval, trigger_count,
                    is_built_in, operator_tuned, created_at, updated_at
                ) VALUES (?, ?, ?, '', ?, ?, ?, ?, ?, ?, 1, 1, 0, 0, 1, ?, ?)
                """,
                (code, name, description, condition, window, threshold,
                 severity, risk, mitre, now, now),
            )
            new_id = con.execute(
                "SELECT id FROM rules WHERE code = ?", (code,)
            ).fetchone()["id"]
            write_audit(
                con, "rules", "create",
                f"Правило {code}: порог {threshold} за {window} с",
                target=code, actor="operator", severity="info",
            )
            con.commit()
            return int(new_id), None

        current = con.execute(
            "SELECT id, code, is_built_in FROM rules WHERE id = ?",
            (rule_id,),
        ).fetchone()
        if current is None:
            return None, "Правило не найдено."
        if taken is not None and int(taken["id"]) != int(rule_id):
            return None, f"Код {code} уже занят."
        if current["is_built_in"] and code != current["code"]:
            return None, "Код встроенного правила не меняется."
        con.execute(
            """
            UPDATE rules
            SET code = ?, name = ?, description = ?, condition = ?,
                window_seconds = ?, threshold = ?, severity = ?,
                risk_contribution = ?, mitre_technique = ?,
                operator_tuned = 1, updated_at = ?
            WHERE id = ?
            """,
            (code, name, description, condition, window, threshold,
             severity, risk, mitre, now, rule_id),
        )
        write_audit(
            con, "rules", "update",
            f"Правило {code}: порог {threshold} за {window} с",
            target=code, actor="operator", severity="info",
        )
        con.commit()
        return int(rule_id), None
    finally:
        con.close()


def delete_rule(rule_id: int) -> str | None:
    """Удаляет правило оператора. Встроенное только выключается.

    None — удалено. Иначе причина отказа.
    """
    con = connect()
    try:
        row = con.execute(
            "SELECT id, code, is_built_in FROM rules WHERE id = ?",
            (rule_id,),
        ).fetchone()
        if row is None:
            return "Правило не найдено."
        if row["is_built_in"]:
            return "Встроенное правило не удаляется. Его можно выключить."
        con.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
        write_audit(
            con, "rules", "delete",
            f"Правило {row['code']} удалено",
            target=row["code"], actor="operator", severity="info",
        )
        con.commit()
        return None
    finally:
        con.close()


def list_rules(limit: int = 100) -> list[dict]:
    """Список правил обнаружения."""
    con = connect()
    try:
        return [
            dict(r)
            for r in con.execute(
                "SELECT * FROM rules ORDER BY category, code LIMIT ?", (limit,)
            ).fetchall()
        ]
    finally:
        con.close()


def set_rule_enabled(rule_id: int, enabled: bool) -> bool:
    """Включает или выключает правило.

    Возвращает False, если правила с таким идентификатором нет, — чтобы
    панель могла отличить «переключили» от «нечего переключать», а не
    молча показать успех.
    """
    con = connect()
    try:
        cur = con.execute(
            "UPDATE rules SET enabled = ?, updated_at = ? WHERE id = ?",
            (1 if enabled else 0, now_iso(), rule_id),
        )
        con.commit()
        return cur.rowcount > 0
    finally:
        con.close()


def count_rules() -> dict:
    """Сколько правил всего и сколько включено."""
    con = connect()
    try:
        row = con.execute(
            """
            SELECT
                COUNT(*)                                              AS total,
                SUM(CASE WHEN enabled = 1 THEN 1 ELSE 0 END)          AS enabled,
                SUM(trigger_count)                                    AS triggers
            FROM rules
            """
        ).fetchone()
        return {
            "total": row["total"] or 0,
            "enabled": row["enabled"] or 0,
            "triggers": row["triggers"] or 0,
        }
    finally:
        con.close()


def list_operators() -> list[dict]:
    """Учётные записи операторов.

    Аутентификация не реализована, поэтому список, скорее всего, пуст:
    заводить операторов негде. Раздел «Параметры» показывает это явно.
    """
    con = connect()
    try:
        return [
            dict(r)
            for r in con.execute(
                "SELECT * FROM operators ORDER BY username"
            ).fetchall()
        ]
    finally:
        con.close()


def events_by_severity(limit_secs: int = 86400) -> dict:
    """Распределение событий по серьёзности за период.

    Нужно обзору: одно число «событий за сутки» ничего не говорит
    о том, были ли среди них критические.
    """
    con = connect()
    try:
        rows = con.execute(
            """
            SELECT severity, COUNT(*) AS n
            FROM events
            WHERE timestamp >= ?
            GROUP BY severity
            """,
            (iso_minus_secs(limit_secs),),
        ).fetchall()
        return {r["severity"]: r["n"] for r in rows}
    finally:
        con.close()


def events_recent_series(hours: int = 24) -> list[dict]:
    """Почасовая гистограмма событий за период — для обзора.

    Группировка по часу выполняется в Python, а не в SQL: функции работы
    со временем у SQLite и PostgreSQL называются по-разному и ведут себя
    по-разному (strftime против date_trunc), и запрос пришлось бы писать
    дважды. Событий за сутки на стенде немного, поэтому разбор строки
    дешевле, чем поддержка двух вариантов запроса.
    """
    con = connect()
    try:
        rows = con.execute(
            "SELECT timestamp FROM events WHERE timestamp >= ? ORDER BY timestamp",
            (iso_minus_secs(hours * 3600),),
        ).fetchall()
    finally:
        con.close()

    buckets: dict[str, int] = {}
    for r in rows:
        # '2026-09-15T21:42:18Z' -> '2026-09-15T21'
        key = r["timestamp"][:13]
        buckets[key] = buckets.get(key, 0) + 1

    return [{"hour": k, "count": v} for k, v in sorted(buckets.items())]


def commands_stats() -> dict:
    """Итоги по командам реагирования."""
    con = connect()
    try:
        row = con.execute(
            """
            SELECT
                COUNT(*)                                                     AS total,
                SUM(CASE WHEN status = 'succeeded' THEN 1 ELSE 0 END)         AS succeeded,
                SUM(CASE WHEN status = 'failed'    THEN 1 ELSE 0 END)         AS failed,
                SUM(CASE WHEN status = 'pending'   THEN 1 ELSE 0 END)         AS pending,
                SUM(CASE WHEN status = 'rejected'  THEN 1 ELSE 0 END)         AS rejected,
                SUM(CASE WHEN status = 'timed_out' THEN 1 ELSE 0 END)         AS timed_out
            FROM response_commands
            """
        ).fetchone()
        return {k: (row[k] or 0) for k in row.keys()}
    finally:
        con.close()


def get_agent_by_db_id(db_id: int) -> dict | None:
    """Узел по внутреннему идентификатору (для карточки инцидента)."""
    con = connect()
    try:
        row = con.execute("SELECT * FROM agents WHERE id = ?", (db_id,)).fetchone()
        return dict(row) if row else None
    finally:
        con.close()
