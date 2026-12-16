"""Проверка страниц панели оператора: все маршруты должны рисоваться.

ЗАЧЕМ. Шаблон ломается не при сборке, а в момент отрисовки: опечатка
в имени переменной или незакрытый блок приводят к ошибке 500 только тогда,
когда страницу откроет оператор. Этот тест открывает все страницы сразу
и сообщает, какая именно не рисуется.

Проверяются и полные страницы, и фрагменты для htmx: фрагмент с ошибкой
не виден при обычном обходе, потому что подставляется скриптом.

Запуск:
    .venv/bin/python scripts/test_web.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

CORE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_DIR))

if os.environ.get("ALYVION_DB_BACKEND", "sqlite") == "sqlite":
    os.environ.setdefault(
        "ALYVION_DATA_DIR", tempfile.mkdtemp(prefix="alyvion-webtest-")
    )

from fastapi.testclient import TestClient  # noqa: E402

from alyvion import store, web  # noqa: E402

# Полные страницы оператора.
PAGES = [
    ("/", "обзор"),
    ("/agents", "список узлов"),
    ("/agents/new", "зачисление узла"),
    ("/events", "события"),
    ("/response", "реагирование"),
    ("/incidents", "инциденты"),
    ("/rules", "правила"),
    ("/rules/new", "новое правило"),
    ("/settings", "параметры"),
    ("/audit", "журнал аудита"),
]

# Фильтры и параметры, которые оператор может задать вручную.
VARIANTS = [
    ("/events?severity=critical", "события: фильтр по серьёзности"),
    ("/events?search=тест", "события: поиск"),
    ("/incidents?status=new", "инциденты: фильтр по состоянию"),
    ("/incidents?search=x", "инциденты: поиск"),
    ("/audit?category=system", "аудит: фильтр по категории"),
    ("/not-found", "страница «не найдено»"),
]

# Фрагменты, которые htmx подставляет по таймеру.
FRAGMENTS = [
    ("/partial/agents", "фрагмент: таблица узлов"),
    ("/partial/summary", "фрагмент: счётчики"),
    ("/partial/commands", "фрагмент: команды"),
    ("/partial/events", "фрагмент: события"),
    ("/partial/overview", "фрагмент: обзор (автообновление)"),
    # Карточка узла для несуществующего узла должна отвечать 200 с
    # пояснением, а не ошибкой: страница могла быть открыта до удаления узла.
    ("/partial/agent/нет-такого", "фрагмент: карточка исчезнувшего узла"),
    # Панель подробностей для отсутствующего события: 200 с объяснением,
    # а не 404 — иначе htmx оставил бы панель пустой без пояснения.
    ("/partial/event/999999", "фрагмент: панель исчезнувшего события"),
]

# Несуществующие объекты должны давать 404, а не 500.
NOT_FOUND = [
    ("/agents/нет-такого-узла", "карточка несуществующего узла"),
    ("/incidents/999999", "карточка несуществующего инцидента"),
]


def _seed_sample_event() -> int:
    """Кладёт одно событие, похожее на присланное агентом Windows.

    ЗАЧЕМ. Панель подробностей и кликабельные строки ленты проверяются
    на данных: при пустой базе таблица рисует «Событий нет», и проверка
    «строка открывает панель» прошла бы вхолостую, ничего не проверив.

    Поля взяты из настоящего события 4624, каким его присылает агент:
    значения-коды (LogonType, MandatoryLabel) нужны, чтобы убедиться,
    что расшифровка работает.
    """
    import json

    from alyvion import db

    stamp = "2026-09-16T14:05:47Z"
    con = db.connect()
    try:
        con.execute(
            """
            INSERT INTO agents (agent_id, hostname, os_family, status,
                                first_seen, last_seen)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("Win10-VM", "DESKTOP-7L02U4E", "windows", "online", stamp, stamp),
        )
        raw = json.dumps(
            {
                "windows_event_id": "4624",
                "windows_level": "1",
                "windows_channel": "Security",
                "LogonType": "10",
                "MandatoryLabel": "S-1-16-16384",
                "ElevatedToken": "%%1842",
                "TokenElevationType": "%%1938",
                "IpAddress": "192.168.10.5",
                "TargetUserName": "admin",
                "PrivilegeList": "SeTcbPrivilege\r\n\t\tSeDebugPrivilege",
            },
            ensure_ascii=False,
        )
        con.execute(
            """
            INSERT INTO events (event_uid, agent_name, timestamp, received_at,
                                source, category, action, severity, outcome,
                                message, username, source_ip, raw_fields)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "тест-uid-1",
                "Win10-VM",
                stamp,
                stamp,
                "wineventlog",
                "authentication",
                "login",
                "high",
                "success",
                "Удалённый вход в систему; учётная запись: admin",
                "admin",
                "192.168.10.5",
                raw,
            ),
        )
        con.commit()
        return int(con.execute("SELECT id FROM events WHERE event_uid = ?",
                               ("тест-uid-1",)).fetchone()["id"])
    finally:
        con.close()


def check_event_drawer(client, bad: int) -> int:
    """Проверяет панель подробностей события и связанные с ней страницы."""
    print("\nПанель подробностей события")

    event_id = _seed_sample_event()

    # 1. Лента: строка должна быть кликабельной и доступной с клавиатуры.
    page = client.get("/events").text
    for needle, title in (
        ("row-openable", "строка открывает панель"),
        ('tabindex="0"', "строка доступна с клавиатуры"),
        ('role="button"', "строка объявлена кнопкой"),
        ("openEventDrawer", "сценарий открытия"),
        ("closeEventDrawer", "сценарий закрытия"),
        ("shiftEvent", "переход к соседнему событию"),
        ("table-scroll", "лента прокручивается отдельно"),
        ('data-event-id="', "строка помечена идентификатором"),
    ):
        if needle in page:
            print(f"  [OK]   {title}")
        else:
            bad += 1
            print(f"  [ОШИБКА] {title}: не найдено {needle!r}")

    # 2. Панель обязана быть ВНЕ перерисовываемого блока: иначе лента,
    #    обновляясь каждые 3 секунды, закрывала бы её.
    table_at = page.find('id="events-table"')
    drawer_at = page.find('id="event-drawer"')
    if 0 < table_at < drawer_at:
        print("  [OK]   панель вне блока автообновления ленты")
    else:
        bad += 1
        print("  [ОШИБКА] панель внутри перерисовываемого блока — "
              "она будет закрываться при каждом обновлении")

    # 3. Содержимое панели: расшифровка значений источника.
    detail = client.get(f"/partial/event/{event_id}")
    if detail.status_code != 200:
        bad += 1
        print(f"  [ОШИБКА] панель события: получен {detail.status_code}")
    else:
        for needle, title in (
            ("Уровень журнала Windows", "подпись уровня Windows"),
            ("критический", "расшифровка Level=1"),
            ("Тип входа", "подпись поля вместо имени переменной"),
            ("Удалённый вход (RDP)", "расшифровка LogonType=10"),
            ("Системный", "расшифровка уровня целостности"),
            ("Сессия повышена: да", "расшифровка флага ElevatedToken"),
            ("SeTcbPrivilege, SeDebugPrivilege",
             "список привилегий схлопнут в строку"),
            ("Исходные данные", "раздел исходных полей агента"),
        ):
            if needle in detail.text:
                print(f"  [OK]   {title}")
            else:
                bad += 1
                print(f"  [ОШИБКА] {title}: не найдено {needle!r}")

    # 4. Исчезнувшее событие: панель показывает объяснение, а не ошибку.
    missing = client.get("/partial/event/999999")
    if missing.status_code == 200 and "Запись отсутствует" in missing.text:
        print("  [OK]   исчезнувшее событие: понятное объяснение")
    else:
        bad += 1
        print(f"  [ОШИБКА] исчезнувшее событие: получен {missing.status_code}")

    # 5. Кнопки панели должны вести на ЗАПОЛНЕННУЮ форму реагирования,
    #    иначе они бесполезны: адрес пришлось бы копировать вручную.
    prefilled = client.get(
        "/response?agent=Win10-VM&ip=192.168.10.5&user=admin"
    ).text
    for needle, title in (
        ('value="192.168.10.5"', "адрес подставлен в форму"),
        ('value="admin"', "учётная запись подставлена в форму"),
        ('value="Win10-VM"', "узел подставлен в форму"),
    ):
        if needle in prefilled:
            print(f"  [OK]   {title}")
        else:
            bad += 1
            print(f"  [ОШИБКА] {title}: не найдено {needle!r}")

    # 6. Повреждённые дополнительные поля не должны ломать панель.
    from alyvion import store as _store

    damaged_ok = True
    for damaged in ("", None, "не json", "[1, 2, 3]"):
        if _store.parse_raw_fields(damaged) != {}:
            damaged_ok = False
            bad += 1
            print(f"  [ОШИБКА] повреждённые поля {damaged!r} разобраны неверно")
    if damaged_ok:
        print("  [OK]   повреждённые дополнительные поля не ломают панель")

    return bad


def check_response_form(client, bad: int) -> int:
    """Проверяет форму реагирования: поля параметров и проверку пути."""
    print("\nФорма реагирования")

    page = client.get("/response").text

    # Форма скрыта, пока нет ни одного узла: выдавать команду некому.
    # Это не ошибка, а осмысленное состояние, поэтому проверяем отдельно.
    if "Ни один узел не зарегистрирован" in page:
        print("  [OK]   без узлов форма скрыта и объяснено почему")
        return bad

    for needle, title in (
        ('name="param_path"', "поле пути к файлу для карантина"),
        ("карантинный каталог", "пояснение, что файл не удаляется"),
    ):
        if needle in page:
            print(f"  [OK]   {title}")
        else:
            bad += 1
            print(f"  [ОШИБКА] {title}: не найдено {needle!r}")

    # Путь, подставленный из панели события, должен попасть в поле.
    prefilled = client.get(
        "/response?agent=x&path=C:\\Users\\admin\\bad.exe"
    ).text
    if 'value="C:\\Users\\admin\\bad.exe"' in prefilled:
        print("  [OK]   путь подставлен в форму из панели события")
    else:
        bad += 1
        print("  [ОШИБКА] путь не подставлен в форму")

    # Относительный путь отклоняется с подсказкой, а не уходит агенту.
    response = client.post(
        "/response/issue",
        data={"agent_id": "x", "action": "quarantine_file",
              "param_path": "bad.exe"},
        follow_redirects=False,
    )
    location = response.headers.get("location", "")
    reason = urllib.parse.unquote(location)
    if "error=" in location and "абсолютным" in reason and "bad.exe" in reason:
        print("  [OK]   относительный путь отклонён с объяснением")
    else:
        bad += 1
        print(f"  [ОШИБКА] относительный путь не отклонён: {reason[:100]}")

    return bad


def check_favicon(client, bad: int) -> int:
    """Проверяет значок сайта.

    Отдельная проверка нужна потому, что обе поломки значка НЕ видны
    по коду ответа: сервер отдавал файлы с кодом 200 и в обоих случаях
    браузер иконку не показывал.

        1) favicon.svg не разбирался как XML (двойной дефис в комментарии),
           поэтому браузер отбрасывал его целиком;
        2) /favicon.ico отвечал 404, хотя браузеры запрашивают его сами.
    """
    print("\nЗначок сайта")

    svg_path = Path(__file__).resolve().parent.parent / "static" / "favicon.svg"
    try:
        ET.parse(svg_path)
        print("  [OK]   favicon.svg — корректный XML")
    except ET.ParseError as exc:
        bad += 1
        print(f"  [ОШИБКА] favicon.svg не разбирается как XML: {exc}")

    for path in ("/static/favicon.svg", "/favicon.ico"):
        response = client.get(path)
        if response.status_code == 200:
            print(f"  [OK]   {path} отдаётся ({len(response.content)} байт)")
        else:
            bad += 1
            print(f"  [ОШИБКА] {path}: получен {response.status_code}")

    return bad


def main() -> int:
    store.init_db()
    client = TestClient(web.app)
    bad = 0

    for group, items, expected in (
        ("Страницы", PAGES, 200),
        ("Фильтры", VARIANTS, 200),
        ("Фрагменты", FRAGMENTS, 200),
        ("Отсутствующие объекты", NOT_FOUND, 404),
    ):
        print(f"\n{group}")
        for path, title in items:
            try:
                response = client.get(path)
            except Exception as exc:  # noqa: BLE001
                bad += 1
                print(f"  [ОШИБКА] {title}: {type(exc).__name__}: {str(exc)[:200]}")
                continue

            if response.status_code != expected:
                bad += 1
                print(f"  [ОШИБКА] {title}: получен {response.status_code}, "
                      f"ожидался {expected}")
                continue

            size = len(response.text)
            if size < 200:
                bad += 1
                print(f"  [ОШИБКА] {title}: подозрительно малый ответ ({size} байт)")
                continue

            print(f"  [OK]   {title} ({size} байт)")

    bad = check_event_drawer(client, bad)
    bad = check_response_form(client, bad)
    bad = check_favicon(client, bad)

    # Проверяем, что базовый каркас действительно подставился: без этого
    # страница отдавала бы 200, но была бы пустой оболочкой.
    print("\nДвижок обнаружения в интерфейсе")
    rules_page = client.get("/rules").text
    incidents_page = client.get("/incidents").text
    settings_page = client.get("/settings").text
    for needle, title, page in (
        ("AUTH-FAIL-BURST", "встроенное правило на странице правил", rules_page),
        ("Подбор пароля", "название правила", rules_page),
        ("Новое правило", "кнопка своего правила", rules_page),
    ):
        if needle in page:
            print(f"  [OK]   {title}")
        else:
            bad += 1
            print(f"  [ОШИБКА] {title}: не найдено {needle!r}")
    created = client.post(
        "/rules/new",
        data={
            "code": "LAB-SUDO",
            "name": "Вызов sudo",
            "description": "",
            "condition": "category=privilege action=sudo",
            "window_seconds": "60",
            "threshold": "2",
            "severity": "medium",
            "risk_contribution": "40",
            "mitre_technique": "",
        },
        follow_redirects=False,
    )
    location = created.headers.get("location", "")
    if created.status_code == 303 and location.startswith("/rules/"):
        print("  [OK]   своё правило сохраняется")
    else:
        bad += 1
        print(f"  [ОШИБКА] своё правило не сохранилось: {created.status_code} {location}")
    broken = client.post(
        "/rules/new",
        data={
            "code": "BAD-FIELD",
            "name": "битое",
            "description": "",
            "condition": "foo=bar",
            "window_seconds": "60",
            "threshold": "1",
            "severity": "low",
            "risk_contribution": "10",
            "mitre_technique": "",
        },
        follow_redirects=False,
    )
    if broken.status_code == 400 and "не используется" in broken.text:
        print("  [OK]   неизвестное поле условия отклоняется")
    else:
        bad += 1
        print(f"  [ОШИБКА] битое условие принято: {broken.status_code}")
    for page, title in (
        (rules_page, "правила"),
        (incidents_page, "инциденты"),
        (settings_page, "параметры"),
    ):
        if "находится в разработке" in page or "движок не запущен" in page:
            bad += 1
            print(f"  [ОШИБКА] {title}: страница всё ещё говорит, что движка нет")
        else:
            print(f"  [OK]   {title}: подсистема не помечена как незавершённая")

    print("\nСодержимое каркаса")
    page = client.get("/").text
    for needle, title in (
        ("ALYVION", "фирменный знак"),
        ("alyvion.css", "таблица стилей"),
        ("htmx.min.js", "библиотека htmx"),
        ("app-sidebar", "боковое меню"),
        ("app-topbar", "верхняя панель"),
    ):
        if needle in page:
            print(f"  [OK]   {title}")
        else:
            bad += 1
            print(f"  [ОШИБКА] {title}: не найдено {needle!r}")

    css = client.get("/static/alyvion.css")
    if css.status_code == 200 and "IBM Plex Sans" in css.text:
        print("  [OK]   шрифт IBM Plex Sans")
    else:
        bad += 1
        print("  [ОШИБКА] в таблице стилей нет IBM Plex Sans")

    print()
    if bad:
        print(f"ПРОБЛЕМ: {bad}")
        return 1
    print("ВСЁ ПРОШЛО")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
