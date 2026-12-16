"""Движок обнаружения: правила, корреляция событий и оценка риска.

Событие к этому моменту уже нормализовано агентом: категория, действие,
результат, пользователь, адрес. Правило не разбирает сырой текст журнала.
Оно говорит, какие поля должны совпасть, сколько таких событий нужно
и за какое окно. Это один и тот же механизм для Linux и Windows, потому
что агент приводит оба журнала к одной схеме.

Корреляция здесь сознательно узкая. Открытый инцидент по паре
«узел + правило + группа» поглощает новые совпадения, пока оператор
его не закроет. Группа — это адрес источника, иначе учётная запись,
иначе узел целиком. Два разных адреса не склеиваются в один подбор
пароля, и один адрес не плодит инцидент на каждое событие.

Риск считается из серьёзности правила и числа событий сверх порога.
Потолок — 100. Команду реагирования движок не отправляет: поле
require_approval у правила как раз про это, решение остаётся за оператором.
"""

from __future__ import annotations

import logging
import re
from typing import Any

log = logging.getLogger("core.detect")

# Поля события, которые разрешено упоминать в условии. Имя попадает в SQL
# как идентификатор колонки, поэтому список закрытый: произвольный текст
# правила не должен становиться частью запроса.
_FIELDS = {
    "category",
    "action",
    "outcome",
    "severity",
    "source",
    "username",
    "process_name",
    "source_ip",
}

# Нижняя граница балла по серьёзности правила. Вклад правила может быть
# выше, но не ниже: правило «critical» не должно открывать инцидент
# с баллом уровня «info» только потому, что вклад забыли поднять.
_SEVERITY_FLOOR = {
    "critical": 85,
    "high": 65,
    "medium": 40,
    "low": 20,
    "info": 10,
}

# Встроенные правила. Коды стабильны: по ним правило узнаётся при
# повторном запуске, и выключение оператором не затирается.
# Действия взяты из агента (events.rs, winevent.rs), а не из текста
# журнала: «login» + outcome=failure — это и SSH, и событие Windows 4625.
BUILTIN_RULES: tuple[dict[str, Any], ...] = (
    {
        "code": "AUTH-FAIL-BURST",
        "name": "Подбор пароля",
        "description": (
            "Несколько неудачных входов с одного адреса или одной "
            "учётной записи за короткое окно."
        ),
        "category": "authentication",
        "condition": "category=authentication action=login outcome=failure",
        "window_seconds": 300,
        "threshold": 5,
        "severity": "high",
        "risk_contribution": 70,
        "mitre_technique": "T1110",
    },
    {
        "code": "ACCOUNT-LOCKED",
        "name": "Блокировка учётной записи",
        "description": "Учётная запись заблокирована после неудачных попыток входа.",
        "category": "authentication",
        "condition": "category=authentication action=account_locked",
        "window_seconds": 300,
        "threshold": 1,
        "severity": "high",
        "risk_contribution": 75,
        "mitre_technique": "T1110",
    },
    {
        "code": "ACCOUNT-CREATED",
        "name": "Создание учётной записи",
        "description": "На узле создана учётная запись.",
        "category": "configuration",
        "condition": "category=configuration action=user_created,user_add",
        "window_seconds": 60,
        "threshold": 1,
        "severity": "high",
        "risk_contribution": 60,
        "mitre_technique": "T1136",
    },
    {
        "code": "ACCOUNT-DELETED",
        "name": "Удаление учётной записи",
        "description": "На узле удалена учётная запись.",
        "category": "configuration",
        "condition": "category=configuration action=user_deleted,user_delete",
        "window_seconds": 60,
        "threshold": 1,
        "severity": "medium",
        "risk_contribution": 45,
        "mitre_technique": "T1531",
    },
    {
        "code": "GROUP-MEMBER-ADDED",
        "name": "Добавление в группу",
        "description": "Учётная запись добавлена в локальную группу.",
        "category": "privilege",
        "condition": "category=privilege action=group_member_added",
        "window_seconds": 60,
        "threshold": 1,
        "severity": "high",
        "risk_contribution": 65,
        "mitre_technique": "T1098",
    },
    {
        "code": "AUDIT-LOG-CLEARED",
        "name": "Очистка журнала аудита",
        "description": "Журнал безопасности очищен. Так часто скрывают следы.",
        "category": "system",
        "condition": "category=system action=log_cleared",
        "window_seconds": 60,
        "threshold": 1,
        "severity": "critical",
        "risk_contribution": 90,
        "mitre_technique": "T1070.001",
    },
    {
        "code": "MALWARE-DETECTED",
        "name": "Обнаружен вредоносный код",
        "description": "Средство защиты узла сообщило об угрозе.",
        "category": "system",
        "condition": "action=malware_detected",
        "window_seconds": 300,
        "threshold": 1,
        "severity": "critical",
        "risk_contribution": 95,
        "mitre_technique": "",
    },
)


def parse_condition(text: str) -> list[tuple[str, tuple[str, ...]]]:
    """Разбирает условие правила в список пар «поле, допустимые значения».

    Формат нарочно плоский: `category=authentication action=login outcome=failure`.
    Несколько значений одного поля пишутся через запятую и означают «или»:
    `action=user_created,user_add`. Между полями — «и».

    Неизвестное поле пропускается. Пустой результат значит «никогда
    не совпадёт»: правило с пустым или битым условием не должно
    срабатывать на все события подряд.
    """
    clauses: list[tuple[str, tuple[str, ...]]] = []
    for token in (text or "").split():
        if "=" not in token:
            continue
        field, raw = token.split("=", 1)
        field = field.strip().lower()
        if field not in _FIELDS:
            continue
        values = tuple(
            part.strip().lower() for part in raw.split(",") if part.strip()
        )
        if values:
            clauses.append((field, values))
    return clauses


_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_-]{1,31}$")
RULE_SEVERITIES = ("info", "low", "medium", "high", "critical")


def condition_error(text: str) -> str | None:
    """Проверяет условие так, как его напишет оператор.

    Неизвестное поле не отбрасывается молча: иначе правило выглядело бы
    сохранённым, а совпадало бы не с тем, что человек имел в виду.
    """
    tokens = (text or "").split()
    if not tokens:
        return (
            "Условие пустое. Пример: "
            "category=authentication action=login outcome=failure"
        )
    fields = ", ".join(sorted(_FIELDS))
    for token in tokens:
        if "=" not in token:
            return f"Фрагмент «{token}» должен быть вида поле=значение."
        field, raw = token.split("=", 1)
        field = field.strip().lower()
        if field not in _FIELDS:
            return f"Поле «{field}» в условии не используется. Допустимы: {fields}."
        values = [part.strip() for part in raw.split(",") if part.strip()]
        if not values:
            return f"У поля {field} нет значения."
    return None


def validate_rule_spec(spec: dict) -> str | None:
    """None, если правило можно сохранить. Иначе текст ошибки для панели."""
    code = str(spec.get("code") or "").strip().upper()
    if not _CODE_RE.match(code):
        return (
            "Код правила: от 2 до 32 символов, латиница, цифры, дефис "
            "и подчёркивание, начинается с буквы."
        )
    name = str(spec.get("name") or "").strip()
    if not name or len(name) > 120:
        return "Название обязательно и не длиннее 120 символов."
    error = condition_error(str(spec.get("condition") or ""))
    if error:
        return error
    try:
        window = int(spec.get("window_seconds"))
        threshold = int(spec.get("threshold"))
        risk = int(spec.get("risk_contribution"))
    except (TypeError, ValueError):
        return "Порог, окно и вклад в риск должны быть целыми числами."
    if not 10 <= window <= 86_400:
        return "Окно — от 10 секунд до суток."
    if not 1 <= threshold <= 10_000:
        return "Порог — от 1 до 10000 событий."
    if not 0 <= risk <= 100:
        return "Вклад в риск — от 0 до 100."
    if str(spec.get("severity") or "") not in RULE_SEVERITIES:
        return "Серьёзность: info, low, medium, high или critical."
    return None


def event_matches(event: dict, clauses: list[tuple[str, tuple[str, ...]]]) -> bool:
    """Совпадает ли событие с уже разобранным условием."""
    if not clauses:
        return False
    for field, values in clauses:
        actual = str(event.get(field) or "").strip().lower()
        if actual not in values:
            return False
    return True


def risk_score(rule: dict, event_count: int) -> tuple[int, str]:
    """Балл 0..100 и приоритет инцидента.

    Основа — большее из двух: пол серьёзности и вклад правила.
    Каждое событие сверх порога добавляет 3 балла, но не больше 15:
    длинная серия поднимает уже открытый инцидент, а не упирается
    в потолок на шестом событии и не раздувает балл без предела.
    """
    floor = _SEVERITY_FLOOR.get(str(rule.get("severity") or ""), 40)
    base = max(floor, int(rule.get("risk_contribution") or 0))
    threshold = max(1, int(rule.get("threshold") or 1))
    extra = max(0, int(event_count) - threshold)
    score = min(100, base + min(15, extra * 3))
    if score >= 85:
        priority = "critical"
    elif score >= 65:
        priority = "high"
    elif score >= 40:
        priority = "medium"
    else:
        priority = "low"
    return score, priority


def explain_incident(incident: dict) -> dict[str, Any]:
    """Разбор уже открытого инцидента по привязанным событиям.

    Текст выводится из того, что лежит в базе. Команду реагирования
    разбор не предлагает как уже выполненную.
    """
    events = sorted(
        incident.get("events") or [],
        key=lambda item: str(item.get("timestamp") or ""),
    )
    rule_name = str(incident.get("rule_name") or "—")
    if not events:
        return {
            "lead": (
                f"Инцидент открыт правилом «{rule_name}», "
                "но события к нему ещё не привязаны."
            ),
            "facts": [],
            "advice": (
                "Дождитесь новых совпадений правила или проверьте, "
                "что агент присылает события."
            ),
        }

    def unique(key: str) -> list[str]:
        seen: list[str] = []
        for item in events:
            value = str(item.get(key) or "").strip()
            if value and value not in seen:
                seen.append(value)
        return seen

    start = str(events[0].get("timestamp") or "—")
    end = str(events[-1].get("timestamp") or "—")
    facts = [
        f"Событий в разборе: {len(events)}. Первое {start}, последнее {end}."
    ]
    sources = unique("source")
    if sources:
        facts.append("Источники: " + ", ".join(sources) + ".")
    addresses = unique("source_ip")
    if addresses:
        facts.append("Адреса источников: " + ", ".join(addresses) + ".")
    destinations = unique("dest_ip")
    if destinations:
        facts.append("Адреса назначения: " + ", ".join(destinations) + ".")
    users = unique("username")
    if users:
        facts.append("Учётные записи: " + ", ".join(users) + ".")
    actions = unique("action")
    if actions:
        facts.append("Действия: " + ", ".join(actions) + ".")

    group = str(incident.get("group_key") or "")
    if group.startswith("ip:"):
        facts.append(
            f"Корреляция свела события по адресу {group[3:]}. "
            "Другие адреса в этот инцидент не входят."
        )
    elif group.startswith("user:"):
        facts.append(
            f"Корреляция свела события по учётной записи {group[5:]}."
        )
    else:
        facts.append(
            "Отдельного адреса или учётной записи в группе нет: "
            "инцидент относится к узлу целиком."
        )

    if "login" in actions:
        advice = (
            "Проверьте, был ли после серии успешный вход с того же адреса. "
            "Блокировку оператор выдаёт отдельно, автоматически она не уходит."
        )
    elif any(item.startswith(("user_", "group_")) for item in actions) or "log_cleared" in actions:
        advice = (
            "Сверьте изменение с тем, что должно было произойти на узле. "
            "Отключение учётной записи — отдельная команда оператора."
        )
    else:
        advice = (
            "Решение о команде реагирования остаётся за оператором. "
            "Движок команду не отправляет."
        )

    return {
        "lead": (
            f"Инцидент открыт правилом «{rule_name}». "
            "Балл риска уже посчитан движком и здесь не пересматривается."
        ),
        "facts": facts,
        "advice": advice,
    }


def seed_builtin_rules(con) -> None:
    """Вставляет встроенные правила, если их ещё нет, и обновляет текст.

    Повторный запуск не включает правило, которое оператор выключил,
    и не обнуляет счётчик срабатываний. Обновляются только поля,
    которые описывают само правило: иначе правка условия в коде
    не доехала бы до уже созданной базы.
    """
    from .store import now_iso

    now = now_iso()
    for rule in BUILTIN_RULES:
        existing = con.execute(
            "SELECT id, is_built_in, operator_tuned FROM rules WHERE code = ?",
            (rule["code"],),
        ).fetchone()
        if existing is None:
            con.execute(
                """
                INSERT INTO rules (
                    code, name, description, category, condition,
                    window_seconds, threshold, severity, risk_contribution,
                    mitre_technique, enabled, require_approval, trigger_count,
                    is_built_in, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 1, 0, 1, ?, ?)
                """,
                (
                    rule["code"],
                    rule["name"],
                    rule["description"],
                    rule["category"],
                    rule["condition"],
                    rule["window_seconds"],
                    rule["threshold"],
                    rule["severity"],
                    rule["risk_contribution"],
                    rule["mitre_technique"],
                    now,
                    now,
                ),
            )
            continue

        if not existing["is_built_in"] or existing["operator_tuned"]:
            # Правило оператора или уже поправленное им не переписываем:
            # иначе следующий запуск вернул бы порог и условие из кода.
            continue

        con.execute(
            """
            UPDATE rules
            SET name = ?, description = ?, category = ?, condition = ?,
                window_seconds = ?, threshold = ?, severity = ?,
                risk_contribution = ?, mitre_technique = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                rule["name"],
                rule["description"],
                rule["category"],
                rule["condition"],
                rule["window_seconds"],
                rule["threshold"],
                rule["severity"],
                rule["risk_contribution"],
                rule["mitre_technique"],
                now,
                existing["id"],
            ),
        )


def evaluate_inserted(con, agent_db_id: int, agent_key: str, event_uids: list[str]) -> int:
    """Проверяет только что записанные события и открывает или пополняет инциденты.

    Вызывается из той же транзакции, что и вставка событий: инцидент
    либо появляется вместе с событиями, либо не появляется вовсе.
    Возвращает число инцидентов, которые были созданы или пополнены.
    """
    if not event_uids:
        return 0

    marks = ",".join("?" * len(event_uids))
    fresh = [
        dict(row)
        for row in con.execute(
            f"SELECT * FROM events WHERE event_uid IN ({marks})",
            event_uids,
        ).fetchall()
    ]
    if not fresh:
        return 0

    host = con.execute(
        "SELECT hostname FROM agents WHERE id = ?",
        (agent_db_id,),
    ).fetchone()
    agent_name = ((host["hostname"] if host else "") or agent_key).strip() or agent_key

    rules = [
        dict(row)
        for row in con.execute(
            "SELECT * FROM rules WHERE enabled = 1"
        ).fetchall()
    ]

    touched = 0
    for rule in rules:
        clauses = parse_condition(rule.get("condition") or "")
        matched = [event for event in fresh if event_matches(event, clauses)]
        if not matched:
            continue

        groups: dict[tuple, list[dict]] = {}
        for event in matched:
            groups.setdefault(_group_of(event), []).append(event)

        changed = False
        for (group_key, field, value), _members in groups.items():
            if _apply_group(
                con, rule, clauses, agent_db_id, agent_name,
                group_key, field, value,
            ):
                changed = True
        if changed:
            touched += 1
            _mark_rule_fired(con, rule)
    return touched


def _group_of(event: dict) -> tuple[str, str | None, str | None]:
    """Ключ корреляции и фильтр, которым его же события ищутся в окне.

    Адрес важнее учётной записи: подбор пароля по одному адресу
    перебирает разные имена, и группировка по имени размазала бы серию.
    """
    ip = str(event.get("source_ip") or "").strip()
    user = str(event.get("username") or "").strip().lower()
    if ip:
        return f"ip:{ip}", "source_ip", ip
    if user:
        return f"user:{user}", "username", user
    return "agent", None, None


def _apply_group(
    con,
    rule: dict,
    clauses: list[tuple[str, tuple[str, ...]]],
    agent_db_id: int,
    agent_name: str,
    group_key: str,
    field: str | None,
    value: str | None,
) -> bool:
    """Открывает или пополняет один инцидент для одной группы. True, если что-то изменилось."""
    from .store import iso_minus_secs, now_iso, write_audit

    window = max(1, int(rule.get("window_seconds") or 60))
    threshold = max(1, int(rule.get("threshold") or 1))
    peers = _peers_in_window(
        con, agent_db_id, clauses, iso_minus_secs(window), field, value,
    )
    if len(peers) < threshold:
        return False

    linked = _linked_ids(con, [row["id"] for row in peers])
    unlinked = [row["id"] for row in peers if row["id"] not in linked]
    if not unlinked:
        return False

    now = now_iso()
    open_row = con.execute(
        """
        SELECT id, number FROM incidents
        WHERE agent_db_id = ? AND rule_id = ? AND group_key = ?
          AND status NOT IN ('resolved', 'false_positive')
        ORDER BY id DESC
        LIMIT 1
        """,
        (agent_db_id, rule["id"], group_key),
    ).fetchone()

    created = False
    if open_row is None:
        incident_id, number = _open_incident(
            con, rule, agent_db_id, agent_name, group_key, now,
        )
        created = True
    else:
        incident_id = open_row["id"]
        number = open_row["number"]

    attached = _attach(con, incident_id, unlinked)
    if attached == 0 and not created:
        return False

    total = con.execute(
        "SELECT COUNT(*) AS n FROM incident_events WHERE incident_id = ?",
        (incident_id,),
    ).fetchone()["n"]
    score, priority = risk_score(rule, total)
    con.execute(
        """
        UPDATE incidents
        SET event_count = ?, risk_score = ?, priority = ?, updated_at = ?
        WHERE id = ?
        """,
        (total, score, priority, now, incident_id),
    )

    if created:
        message = (
            f"Правило {rule['code']}: совпадений {len(peers)} за {window} с "
            f"(порог {threshold}). Открыт инцидент, событий в нём {total}. "
            f"Риск-балл {score}."
        )
        entry_type = "detection"
        audit_action = "incident_opened"
    else:
        message = (
            f"Правило {rule['code']}: добавлено событий {attached}. "
            f"Всего в инциденте {total}. Риск-балл {score}."
        )
        entry_type = "event"
        audit_action = "incident_updated"

    con.execute(
        """
        INSERT INTO incident_timeline
            (incident_id, timestamp, entry_type, author, message, details)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            incident_id,
            now,
            entry_type,
            "движок",
            message,
            "{}",
        ),
    )
    write_audit(
        con,
        "detection",
        audit_action,
        message,
        target=number,
        actor="system",
        severity=rule.get("severity") or "medium",
        details={
            "rule": rule["code"],
            "agent": agent_name,
            "group": group_key,
            "risk_score": score,
            "events": total,
        },
    )
    log.info("%s %s", number, message)
    return True


def _peers_in_window(
    con,
    agent_db_id: int,
    clauses: list[tuple[str, tuple[str, ...]]],
    since: str,
    field: str | None,
    value: str | None,
) -> list[dict]:
    """События узла за окно, подходящие под условие и группу."""
    where = ["agent_id = ?", "timestamp >= ?"]
    params: list[Any] = [agent_db_id, since]
    for clause_field, values in clauses:
        if clause_field not in _FIELDS:
            continue
        if len(values) == 1:
            where.append(f"LOWER({clause_field}) = ?")
            params.append(values[0])
        else:
            marks = ",".join("?" * len(values))
            where.append(f"LOWER({clause_field}) IN ({marks})")
            params.extend(values)
    if field in _FIELDS and value is not None:
        where.append(f"LOWER({field}) = ?")
        params.append(value.lower())

    sql = (
        "SELECT id, timestamp FROM events WHERE "
        + " AND ".join(where)
        + " ORDER BY timestamp"
    )
    return [dict(row) for row in con.execute(sql, params).fetchall()]


def _linked_ids(con, event_ids: list[int]) -> set[int]:
    """События, которые уже входят в какой-либо инцидент."""
    if not event_ids:
        return set()
    marks = ",".join("?" * len(event_ids))
    rows = con.execute(
        f"SELECT event_id FROM incident_events WHERE event_id IN ({marks})",
        event_ids,
    ).fetchall()
    return {row["event_id"] for row in rows}


def _attach(con, incident_id: int, event_ids: list[int]) -> int:
    """Приписывает события инциденту. Уже приписанные пропускает."""
    attached = 0
    for event_id in event_ids:
        cur = con.execute(
            """
            INSERT INTO incident_events (incident_id, event_id)
            SELECT ?, ?
            WHERE NOT EXISTS (
                SELECT 1 FROM incident_events
                WHERE incident_id = ? AND event_id = ?
            )
            """,
            (incident_id, event_id, incident_id, event_id),
        )
        if cur.rowcount:
            attached += 1
    return attached


def _open_incident(
    con,
    rule: dict,
    agent_db_id: int,
    agent_name: str,
    group_key: str,
    now: str,
) -> tuple[int, str]:
    number = _next_number(con)
    title = rule["name"]
    if group_key.startswith("ip:"):
        title = f"{title}: {group_key[3:]}"
    elif group_key.startswith("user:"):
        title = f"{title}: {group_key[5:]}"

    # Балл пересчитается сразу после привязки событий. Здесь нужен
    # осмысленный приоритет на случай, если привязка не добавит строк.
    score, priority = risk_score(rule, int(rule.get("threshold") or 1))
    con.execute(
        """
        INSERT INTO incidents (
            number, title, description, status, priority, risk_score,
            agent_db_id, agent_name, rule_id, rule_name, mitre_technique,
            tags, group_key, event_count, response_count, auto_created,
            is_demo, assigned_to, created_at, updated_at
        ) VALUES (
            ?, ?, ?, 'new', ?, ?,
            ?, ?, ?, ?, ?,
            '', ?, 0, 0, 1,
            0, '', ?, ?
        )
        """,
        (
            number,
            title,
            rule.get("description") or "",
            priority,
            score,
            agent_db_id,
            agent_name,
            rule["id"],
            rule["name"],
            rule.get("mitre_technique") or "",
            group_key,
            now,
            now,
        ),
    )
    row = con.execute(
        "SELECT id FROM incidents WHERE number = ?",
        (number,),
    ).fetchone()
    return row["id"], number


def _next_number(con) -> str:
    """Следующий номер вида INC-000001.

    Номер считается внутри транзакции записи событий. На SQLite писатель
    один до commit, на PostgreSQL уникальный индекс не даст двум
    транзакциям занять один номер: при коллизии берётся следующий.
    """
    row = con.execute("SELECT COUNT(*) AS n FROM incidents").fetchone()
    n = int(row["n"] or 0) + 1
    while True:
        number = f"INC-{n:06d}"
        taken = con.execute(
            "SELECT 1 AS ok FROM incidents WHERE number = ?",
            (number,),
        ).fetchone()
        if taken is None:
            return number
        n += 1


def _mark_rule_fired(con, rule: dict) -> None:
    from .store import now_iso

    con.execute(
        """
        UPDATE rules
        SET trigger_count = trigger_count + 1, last_triggered_at = ?, updated_at = ?
        WHERE id = ?
        """,
        (now_iso(), now_iso(), rule["id"]),
    )
