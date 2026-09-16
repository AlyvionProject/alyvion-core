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
    ("/events", "события"),
    ("/response", "реагирование"),
    ("/incidents", "инциденты"),
    ("/rules", "правила"),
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
]

# Несуществующие объекты должны давать 404, а не 500.
NOT_FOUND = [
    ("/agents/нет-такого-узла", "карточка несуществующего узла"),
    ("/incidents/999999", "карточка несуществующего инцидента"),
]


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

    # Проверяем, что базовый каркас действительно подставился: без этого
    # страница отдавала бы 200, но была бы пустой оболочкой.
    print("\nСодержимое каркаса")
    page = client.get("/").text
    for needle, title in (
        ("ALYVION", "фирменный знак"),
        ("alvion.css", "таблица стилей"),
        ("htmx.min.js", "библиотека htmx"),
        ("app-sidebar", "боковое меню"),
        ("app-topbar", "верхняя панель"),
    ):
        if needle in page:
            print(f"  [OK]   {title}")
        else:
            bad += 1
            print(f"  [ОШИБКА] {title}: не найдено {needle!r}")

    print()
    if bad:
        print(f"ПРОБЛЕМ: {bad}")
        return 1
    print("ВСЁ ПРОШЛО")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
