"""Проверка движка обнаружения: порог, группа, риск, закрытие инцидента.

Запуск:
    .venv/bin/python scripts/test_detect.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

if os.environ.get("ALYVION_DB_BACKEND", "sqlite") == "sqlite":
    os.environ.setdefault(
        "ALYVION_DATA_DIR", tempfile.mkdtemp(prefix="alyvion-detect-")
    )

from alyvion import store  # noqa: E402

failures: list[str] = []
_seq = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    if condition:
        print(f"  [OK]   {name}")
    else:
        print(f"  [ОШИБКА] {name} {detail}")
        failures.append(name)


def event(action: str, *, category: str, outcome: str = "success",
          user: str = "", source_ip: str = "", severity: str = "medium",
          source: str = "test", dest_ip: str = "", message: str = "") -> SimpleNamespace:
    global _seq
    _seq += 1
    return SimpleNamespace(
        event_id=f"det-{_seq}",
        timestamp_unix_ms=int(time.time() * 1000),
        source=source,
        category=category,
        action=action,
        severity=severity,
        outcome=outcome,
        message=message or f"{action} {_seq}",
        user=user,
        source_ip=source_ip,
        dest_ip=dest_ip,
        pid=0,
        process_name="",
        raw_fields={},
        simulated=False,
    )


def send(*events: SimpleNamespace) -> None:
    added = store.save_events("det-node", SimpleNamespace(events=list(events)))
    if added != len(events):
        failures.append(f"принято {added} из {len(events)}")
        print(f"  [ОШИБКА] принято {added} из {len(events)}")


def incidents() -> list[dict]:
    return store.list_incidents(limit=50)


def rule(code: str) -> dict:
    found = [item for item in store.list_rules() if item["code"] == code]
    if not found:
        raise SystemExit(f"нет правила {code}")
    return found[0]


def main() -> int:
    store.init_db()
    now = store.now_iso()
    con = store.connect()
    try:
        con.execute(
            """
            INSERT INTO agents (agent_id, hostname, first_seen, last_seen, status)
            VALUES ('det-node', 'det-host', ?, ?, 'online')
            """,
            (now, now),
        )
        con.commit()
    finally:
        con.close()

    print("1. Встроенные правила")
    codes = {item["code"] for item in store.list_rules()}
    check("правило подбора пароля есть", "AUTH-FAIL-BURST" in codes)
    check("правило очистки журнала есть", "AUDIT-LOG-CLEARED" in codes)

    print("\n2. Порог и группа по адресу")
    send(*(
        event("login", category="authentication", outcome="failure",
              user="root", source_ip="203.0.113.10")
        for _ in range(4)
    ))
    send(*(
        event("login", category="authentication", outcome="failure",
              user="root", source_ip="203.0.113.11")
        for _ in range(4)
    ))
    check("четыре и четыре с разных адресов — ещё не инцидент",
          len(incidents()) == 0, f"инцидентов {len(incidents())}")

    send(event(
        "login", category="authentication", outcome="failure",
        user="root", source_ip="203.0.113.10",
    ))
    opened = incidents()
    check("пятое событие с первого адреса открывает один инцидент",
          len(opened) == 1, f"инцидентов {len(opened)}")
    if opened:
        item = store.get_incident(opened[0]["id"])
        check("в инциденте пять событий", item["event_count"] == 5,
              f"событий {item['event_count']}")
        check("риск не ниже порога high", item["risk_score"] >= 65,
              f"балл {item['risk_score']}")
        check("приоритет high или critical", item["priority"] in ("high", "critical"),
              item["priority"])
        check("лента обнаружения есть", any(t["entry_type"] == "detection" for t in item["timeline"]))
        check("события привязаны", len(item["events"]) == 5, f"{len(item['events'])}")
        check("номер узла — имя хоста", item["agent_name"] == "det-host", item["agent_name"])
        check("техника из правила", item["mitre_technique"] == "T1110", item["mitre_technique"])

    fired = rule("AUTH-FAIL-BURST")["trigger_count"]
    check("счётчик правила увеличился", fired >= 1, f"срабатываний {fired}")

    send(event(
        "login", category="authentication", outcome="failure",
        user="alice", source_ip="203.0.113.10",
    ))
    grown = incidents()
    check("следующее событие того же адреса не плодит второй инцидент",
          len(grown) == 1)
    if grown:
        check("событий стало шесть",
              store.get_incident(grown[0]["id"])["event_count"] == 6)

    print("\n3. Закрытие и новое открытие")
    if grown:
        check("состояние сохраняется",
              store.set_incident_status(grown[0]["id"], "resolved"))
        check("неизвестное состояние отклоняется",
              not store.set_incident_status(grown[0]["id"], "nope"))
        closed = store.get_incident(grown[0]["id"])
        check("инцидент решён", closed["status"] == "resolved")

    send(*(
        event("login", category="authentication", outcome="failure",
              user="root", source_ip="203.0.113.10")
        for _ in range(5)
    ))
    check("после закрытия та же серия открывает новый инцидент",
          len(incidents()) == 2, f"инцидентов {len(incidents())}")

    print("\n4. Выключенное правило молчит")
    brute = rule("AUTH-FAIL-BURST")
    store.set_rule_enabled(brute["id"], False)
    send(*(
        event("login", category="authentication", outcome="failure",
              user="root", source_ip="203.0.113.10")
        for _ in range(5)
    ))
    check("выключенное правило не открывает инцидент",
          len(incidents()) == 2, f"инцидентов {len(incidents())}")
    store.set_rule_enabled(brute["id"], True)

    print("\n5. Одиночные правила")
    send(event("log_cleared", category="system", outcome="success", severity="high"))
    cleared = [i for i in incidents() if i["rule_name"] == "Очистка журнала аудита"]
    check("очистка журнала открывает инцидент", len(cleared) == 1)
    if cleared:
        full = store.get_incident(cleared[0]["id"])
        check("балл критический", full["risk_score"] >= 85, f"{full['risk_score']}")
        check("приоритет critical", full["priority"] == "critical", full["priority"])

    send(event(
        "user_add", category="configuration", outcome="success",
        user="svc-backup", severity="medium",
    ))
    created = [i for i in incidents() if "Создание учётной записи" in i["title"]]
    check("создание учётки (действие Linux) открывает инцидент", len(created) == 1)
    if created:
        check("группа по имени пользователя",
              "svc-backup" in created[0]["title"], created[0]["title"])

    print("\n6. Своё правило и разбор")
    from alyvion.detect import explain_incident

    new_id, error = store.save_rule({
        "code": "LAB-SUDO",
        "name": "Вызов sudo",
        "description": "Проверка настройки порога",
        "condition": "category=privilege action=sudo",
        "window_seconds": 60,
        "threshold": 2,
        "severity": "medium",
        "risk_contribution": 40,
        "mitre_technique": "",
    })
    check("своё правило сохраняется", new_id is not None and not error, str(error))
    before = len(incidents())
    send(event("sudo", category="privilege", outcome="success", user="deploy"))
    check("одно событие ниже порога своего правила",
          len(incidents()) == before, f"инцидентов {len(incidents())}")
    send(event("sudo", category="privilege", outcome="success", user="deploy"))
    custom = [i for i in incidents() if i["rule_name"] == "Вызов sudo"]
    check("второе событие открывает инцидент по своему правилу", len(custom) == 1, str(len(custom)))

    brute = [i for i in incidents() if "Подбор пароля" in i["title"]]
    if brute:
        report = explain_incident(store.get_incident(brute[0]["id"]))
        text = " ".join(report["facts"])
        check("разбор называет адрес серии", "203.0.113.10" in text, text)
        check("разбор не выдаёт команду сам", "не уходит" in report["advice"], report["advice"])

    _, rejected = store.save_rule({
        "code": "BAD",
        "name": "битое",
        "condition": "foo=bar",
        "window_seconds": 60,
        "threshold": 1,
        "severity": "low",
        "risk_contribution": 10,
    })
    check("неизвестное поле в условии отклоняется", bool(rejected), str(rejected))

    print()
    if failures:
        print(f"ПРОВАЛЕНО ПРОВЕРОК: {len(failures)}")
        return 1
    print("ВСЁ ПРОШЛО")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
