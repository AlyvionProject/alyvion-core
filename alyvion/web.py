"""Панель оператора: FastAPI + Jinja2 + htmx.

ПОЧЕМУ ШАБЛОНЫ, А НЕ КЛИЕНТСКИЙ ФРЕЙМВОРК. Панель — это таблицы и формы,
которые надо обновлять по таймеру. htmx даёт ровно это: сервер отдаёт
готовый фрагмент HTML, браузер подставляет его в нужное место. Ни сборки,
ни пакетного менеджера, ни состояния на клиенте.

ПРО ОБНОВЛЕНИЕ. Фрагменты (маршруты с префиксом /partial) — это те же
шаблоны, что рисуют полную страницу; отдельный REST-слой не нужен. Так
исключается ситуация, когда таблица на странице и та же таблица,
приходящая по API, рисуются разным кодом и постепенно начинают
показывать разное.

ПРО ТЯЖЁЛЫЕ ОБРАБОТЧИКИ. Все маршруты объявлены обычными функциями
(`def`), а не `async def`. Это не упущение: FastAPI выполняет обычные
функции в пуле потоков, поэтому блокирующие вызовы базы данных не
останавливают цикл обработки событий. Если объявить их как `async def`,
панель зависнет на первом же запросе к базе.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import config, gateway, store
from .detect import RULE_SEVERITIES, explain_incident

log = logging.getLogger("core.web")

BASE_DIR = Path(__file__).resolve().parent.parent

app = FastAPI(title="Alyvion Core — консоль оператора")

app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> FileResponse:
    """Отдаёт значок по адресу, который браузер запрашивает сам.

    ЗАЧЕМ ОТДЕЛЬНЫЙ МАРШРУТ. В разметке объявлен только /static/favicon.svg.
    Но браузеры независимо от разметки запрашивают /favicon.ico из корня —
    это унаследованное поведение, и заодно так поступают вкладки, закладки
    и ярлыки на рабочем столе. Без этого маршрута в журнале сервера
    постоянно висела ошибка 404, а значок в закладках не появлялся.

    Отдаётся .ico, а не .svg: этот адрес запрашивают в том числе старые
    оболочки Windows, которые SVG не понимают.
    """
    return FileResponse(BASE_DIR / "static" / "favicon.ico")

templates = Jinja2Templates(directory=BASE_DIR / "templates")

# Общий контекст для всех шаблонов: боковое меню показывает счётчики
# и подсвечивает активный пункт, поэтому эти данные нужны везде.
templates.env.globals["app_version"] = config.SERVER_VERSION


def badge_class(value: str | None) -> str:
    """Превращает значение состояния в имя класса оформления.

    Значения в базе записаны с подчёркиванием ('timed_out',
    'false_positive'), а классы в таблице стилей — без него
    ('badge-timedout', 'badge-falsepositive'). Подстановка «в лоб»
    дала бы несуществующий класс и серый бейдж без цвета, причём
    заметить это можно было бы только глазами в браузере.

    Неизвестное значение безопасно превращается в 'badge-info'.
    """
    if not value:
        return "badge-info"

    known = {
        # состояние узла
        "online", "offline", "degraded", "revoked", "pending",
        # серьёзность события
        "info", "low", "medium", "high", "critical",
        # состояние команды
        "pending", "sent", "succeeded", "failed", "rejected", "timed_out",
        # состояние инцидента
        "new", "investigating", "contained", "resolved", "false_positive",
    }
    if value not in known:
        return "badge-info"

    return "badge-" + value.replace("_", "")


templates.env.globals["badge_class"] = badge_class

# Подпись действия для таблиц. В базе хранится техническое имя
# ('kill_process'), а оператору понятнее «Завершить процесс». Если имя
# неизвестно (например, команда пришла от старой версии Core), оно
# показывается как есть — лучше техническое имя, чем пустая ячейка.
templates.env.globals["action_label"] = lambda name: store.ACTION_LABELS.get(name, name or "—")
templates.env.globals["incident_status_label"] = (
    lambda value: store.INCIDENT_STATUS_LABELS.get(value or "", value or "—")
)


def fmt_moment(value: str | None) -> str:
    """ISO-время из базы в вид, который читается в таблице оператора.

    В хранилище метки лежат как '2026-09-21T15:05:59Z'. Для глаза это
    хуже, чем '21.09.2026 15:05:59': буква T и суффикс Z — шум протокола,
    а не данные. Пустое значение даёт тире, чтобы ячейка не схлопывалась.
    """
    if not value:
        return "—"
    raw = str(value).replace("T", " ").replace("Z", "").strip()[:19]
    try:
        return datetime.strptime(raw, "%Y-%m-%d %H:%M:%S").strftime("%d.%m.%Y %H:%M:%S")
    except ValueError:
        return raw


templates.env.filters["moment"] = fmt_moment


def now_clock() -> str:
    """Текущее время в виде ЧЧ:ММ:СС для отметки «данные обновлены».

    ЗАЧЕМ. При автообновлении фрагмента оператору нужно видеть, что данные
    действительно свежие. Без отметки непонятно, обновилась страница или
    на ней по-прежнему старый снимок: числа выглядят одинаково.
    """
    return datetime.now().strftime("%H:%M:%S")


def _base_context(request: Request, active: str) -> dict:
    """Данные, нужные каркасу страницы (меню и счётчики)."""
    return {
        "request": request,
        "active": active,
        "summary": store.agent_summary(),
        "incident_counts": store.count_incidents_by_status(),
        "online_now": gateway.registry.online_count(),
    }


def _render(request: Request, name: str, active: str, status_code: int = 200, **extra):
    """Рисует страницу, дополняя общий контекст частным.

    status_code нужен странице «не найдено»: она должна отдавать 404,
    а не 200. С кодом 200 отсутствующий объект выглядел бы для браузера,
    поисковых систем и систем мониторинга как успешно открытая страница,
    и автоматика не заметила бы битую ссылку.
    """
    context = _base_context(request, active)
    context.update(extra)
    return templates.TemplateResponse(
        request=request, name=name, context=context, status_code=status_code
    )


# ===========================================================================
#  Обзор
# ===========================================================================

@app.get("/", response_class=HTMLResponse)
def page_overview(request: Request):
    """Обзор: состояние парка узлов, события и итоги реагирования."""
    return _render(
        request,
        "overview.html",
        "overview",
        **_overview_data(),
    )


def _overview_data() -> dict:
    """Данные обзора — общие для страницы и её динамического фрагмента.

    Вынесено отдельной функцией: страница и её фрагмент обязаны показывать
    одно и то же, а два независимых набора запросов рано или поздно
    разошлись бы — например, при добавлении плитки забыли бы про фрагмент.
    """
    return {
        "events": store.list_events(limit=8),
        "agents": store.list_agents(limit=8),
        "commands": store.list_commands(limit=5),
        "severity_counts": store.events_by_severity(limit_secs=86400),
        "commands_stats": store.commands_stats(),
        "rules_stats": store.count_rules(),
        "series": store.events_recent_series(hours=24),
    }


@app.get("/partial/overview", response_class=HTMLResponse)
def partial_overview(request: Request):
    """Динамическая часть обзора для автообновления через htmx.

    Контекст тот же, что у страницы обзора: базовые данные каркаса
    (summary, incident_counts, online_now) плюс собственные запросы.
    Без incident_counts шаблон падал бы с UndefinedError — это и выявила
    проверка страниц.
    """
    context = _base_context(request, "overview")
    context.update(_overview_data())
    return templates.TemplateResponse(
        request=request, name="_overview_live.html", context=context
    )


# ===========================================================================
#  Узлы
# ===========================================================================

@app.get("/agents", response_class=HTMLResponse)
def page_agents(request: Request):
    """Реестр защищаемых узлов."""
    return _render(
        request,
        "agents.html",
        "agents",
        agents=store.list_agents(),
        connected_ids=gateway.registry.connected_ids(),
    )


def _enroll_command(token: str, request: Request) -> str:
    host = (request.headers.get("host") or "127.0.0.1").split(":")[0]
    return (
        f"alyvion-agent --core https://{host}:{config.GRPC_PORT} "
        f"--token {token} --ca alyvion-ca.pem"
    )


@app.get("/agents/new", response_class=HTMLResponse)
def page_new_agent(request: Request):
    return _render(request, "agent_new.html", "agents")


@app.post("/agents/new", response_class=HTMLResponse)
def create_agent(
    request: Request,
    hostname: str = Form(""),
    agent_id: str = Form(""),
):
    try:
        agent, token = store.create_node(hostname=hostname, agent_id=agent_id)
    except ValueError as exc:
        return _render(
            request, "agent_new.html", "agents",
            error=str(exc), hostname=hostname, agent_id=agent_id,
        )
    return _render(
        request,
        "agent_enroll.html",
        "agents",
        agent=agent,
        token=token,
        command=_enroll_command(token, request),
        fresh=True,
    )


@app.post("/agents/{agent_id}/token", response_class=HTMLResponse)
def regenerate_agent_token(request: Request, agent_id: str):
    agent = store.get_agent(agent_id)
    if agent is None:
        return _render(request, "not_found.html", "agents",
                       status_code=404, what=f"Узел {agent_id}")
    token = store.regenerate_token(agent_id)
    return _render(
        request,
        "agent_enroll.html",
        "agents",
        agent=agent,
        token=token,
        command=_enroll_command(token, request),
        fresh=True,
        regenerated=True,
    )


@app.post("/agents/{agent_id}/revoke")
def revoke_agent(agent_id: str):
    try:
        store.revoke_node(agent_id)
    except ValueError:
        return RedirectResponse("/agents", status_code=303)
    gateway.registry.drop(agent_id)
    return RedirectResponse(f"/agents/{quote(agent_id)}", status_code=303)


@app.post("/agents/{agent_id}/delete")
def delete_agent(agent_id: str):
    gateway.registry.drop(agent_id)
    try:
        store.delete_node(agent_id)
    except ValueError:
        pass
    return RedirectResponse("/agents", status_code=303)


@app.get("/ca.pem")
def download_ca():
    from . import certs

    certs.ensure_ca()
    return Response(
        content=certs.bootstrap_bundle_text(),
        media_type="application/x-pem-file",
        headers={
            "Content-Disposition": 'attachment; filename="alyvion-ca.pem"',
        },
    )


@app.get("/agents/{agent_id}", response_class=HTMLResponse)
def page_agent_detail(request: Request, agent_id: str):
    """Карточка узла: ресурсы, процессы, последние события."""
    agent = store.get_agent(agent_id)
    if agent is None:
        return _render(
            request, "not_found.html", "agents",
            status_code=404, what=f"Узел {agent_id}",
        )

    return _render(
        request,
        "agent_detail.html",
        "agents",
        agent=agent,
        processes=store.list_processes(agent_id, limit=50),
        events=[
            e for e in store.list_events(limit=300)
            if e["agent_name"] == agent_id
        ][:10],
        # Реестр подключений живёт в этом же процессе, поэтому здесь
        # видно, открыт ли канал ПРЯМО СЕЙЧАС, а не только «когда-то
        # выходил на связь».
        connected=gateway.registry.find(agent_id) is not None,
        token_state=store.node_token_state(agent_id),
        tls_enabled=config.TLS_ENABLED,
        now=now_clock(),
    )


@app.get("/partial/agent/{agent_id}", response_class=HTMLResponse)
def partial_agent(request: Request, agent_id: str):
    """Динамическая часть карточки узла: ресурсы, сведения, процессы.

    Отдельный маршрут нужен потому, что эти данные меняются постоянно.
    Через htmx обновляется только этот фрагмент: страница целиком
    не перерисовывается, поэтому прокрутка и выделение текста
    не сбрасываются.
    """
    agent = store.get_agent(agent_id)
    if agent is None:
        # Узел мог быть удалён, пока страница была открыта. Отвечаем
        # разметкой, а не ошибкой: htmx подставит её вместо содержимого,
        # и оператор увидит причину, а не пустое место.
        return HTMLResponse(
            '<div class="notice notice-warn mt-3">'
            '<span class="notice-icon">!</span>'
            "<div><strong>Узел больше не зарегистрирован.</strong> "
            "Он был удалён из реестра, пока страница оставалась открытой. "
            '<a href="/agents">Вернуться к списку узлов</a>.</div>'
            "</div>"
        )

    return templates.TemplateResponse(
        request=request,
        name="_agent_live.html",
        context={
            "agent": agent,
            "processes": store.list_processes(agent_id, limit=50),
            "events": [
                e for e in store.list_events(limit=300)
                if e["agent_name"] == agent_id
            ][:10],
            "now": now_clock(),
        },
    )


# ===========================================================================
#  События
# ===========================================================================

@app.get("/events", response_class=HTMLResponse)
def page_events(
    request: Request,
    severity: str = "",
    agent: str = "",
    search: str = "",
):
    """Лента событий информационной безопасности с фильтрами."""
    return _render(
        request,
        "events.html",
        "events",
        events=store.list_events(
            limit=200,
            severity=severity or None,
            agent_name=agent or None,
            search=search or None,
        ),
        severity=severity,
        agent=agent,
        search=search,
        agents=store.list_agents(),
        severity_counts=store.events_by_severity(limit_secs=86400),
    )


# ===========================================================================
#  Реагирование
# ===========================================================================

@app.get("/response", response_class=HTMLResponse)
def page_response(
    request: Request,
    error: str = "",
    ok: str = "",
    agent: str = "",
    ip: str = "",
    user: str = "",
    path: str = "",
):
    """Реагирование: список команд и форма выдачи новой.

    Параметры error/ok приходят в адресе после перенаправления. Так
    результат выдачи команды виден оператору: раньше отказ уходил только
    в журнал, а страница открывалась заново как ни в чём не бывало —
    со стороны выглядело, будто кнопка не работает.

    Параметры agent/ip/user/path приходят из панели подробностей события:
    оператор нажал «Блокировать адрес» рядом с событием, и форма должна
    открыться с уже подставленными значениями. Без этого кнопка вела бы
    на пустую форму, и адрес пришлось бы копировать вручную — то есть
    кнопка не делала бы ничего полезного.
    """
    return _render(
        request,
        "response.html",
        "response",
        commands=store.list_commands(limit=100),
        agents=store.list_agents(),
        commands_stats=store.commands_stats(),
        # Пары (имя действия, подпись) — из того же словаря, по которому
        # проверяются возможности узла.
        actions=sorted(
            store.ACTION_LABELS.items(), key=lambda kv: store.ACTION_TO_PROTO.get(kv[0], 99)
        ),
        error=error,
        ok=ok,
        preset_agent=agent,
        preset_ip=ip,
        preset_user=user,
        preset_path=path,
        # Какое действие выбрано заранее. Если оператор пришёл из события
        # с адресом — это блокировка, если с учётной записью — отключение.
        preset_action="block_ip" if ip else ("disable_user" if user else ""),
    )


# ===========================================================================
#  Инциденты
#
#  Создаёт их движок обнаружения при записи событий. Здесь инцидент
#  только показывают и переводят по состояниям. Команду реагирования
#  оператор выдаёт отдельно, в разделе «Команды».
# ===========================================================================

@app.get("/incidents", response_class=HTMLResponse)
def page_incidents(request: Request, status: str = "", search: str = ""):
    """Список инцидентов информационной безопасности."""
    return _render(
        request,
        "incidents.html",
        "incidents",
        incidents=store.list_incidents(
            limit=100,
            status=status or None,
            search=search or None,
        ),
        status=status,
        search=search,
    )


@app.get("/incidents/{incident_id}", response_class=HTMLResponse)
def page_incident_detail(request: Request, incident_id: int):
    """Карточка инцидента с лентой развития."""
    incident = store.get_incident(incident_id)
    if incident is None:
        return _render(
            request, "not_found.html", "incidents",
            status_code=404, what=f"Инцидент №{incident_id}",
        )

    return _render(
        request,
        "incident_detail.html",
        "incidents",
        incident=incident,
        agent=(
            store.get_agent_by_db_id(incident["agent_db_id"])
            if incident.get("agent_db_id") else None
        ),
        commands=store.list_commands(limit=100, agent_name=incident.get("agent_name")),
        incident_statuses=list(store.INCIDENT_STATUS_LABELS.items()),
        analysis=explain_incident(incident),
    )


@app.post("/incidents/{incident_id}/status")
def update_incident_status(request: Request, incident_id: int, status: str = Form("")):
    """Переводит инцидент в другое состояние."""
    if not store.set_incident_status(incident_id, status):
        return _render(
            request, "not_found.html", "incidents",
            status_code=404, what=f"Инцидент №{incident_id}",
        )
    return RedirectResponse(url=f"/incidents/{incident_id}", status_code=303)


# ===========================================================================
#  Правила
#
#  Список поставляет Core. Включение и выключение меняет то, будет ли
#  движок проверять правило на следующих событиях. Уже открытый инцидент
#  от выключения не закрывается.
# ===========================================================================

@app.get("/rules", response_class=HTMLResponse)
def page_rules(request: Request):
    """Правила обнаружения."""
    return _render(
        request, "rules.html", "rules",
        rules=store.list_rules(),
        rules_stats=store.count_rules(),
    )


@app.post("/rules/{rule_id}/toggle")
def toggle_rule(rule_id: int, enabled: str = Form("1")):
    """Включает или выключает правило."""
    turned_on = enabled == "1"
    changed = store.set_rule_enabled(rule_id, turned_on)

    con = store.connect()
    try:
        store.write_audit(
            con,
            "rules",
            "toggle",
            f"Правило №{rule_id}: {'включено' if turned_on else 'выключено'}"
            if changed else f"Правило №{rule_id} не найдено",
            target=f"rule:{rule_id}",
            severity="info" if changed else "warning",
        )
        con.commit()
    finally:
        con.close()

    return RedirectResponse(url="/rules", status_code=303)


def _blank_rule() -> dict:
    return {
        "code": "",
        "name": "",
        "description": "",
        "condition": "",
        "window_seconds": 300,
        "threshold": 5,
        "severity": "medium",
        "risk_contribution": 40,
        "mitre_technique": "",
        "is_built_in": 0,
    }


def _rule_spec(
    code: str, name: str, description: str, condition: str,
    window_seconds: str, threshold: str, severity: str,
    risk_contribution: str, mitre_technique: str,
) -> dict:
    return {
        "code": code,
        "name": name,
        "description": description,
        "condition": condition,
        "window_seconds": window_seconds,
        "threshold": threshold,
        "severity": severity,
        "risk_contribution": risk_contribution,
        "mitre_technique": mitre_technique,
    }


@app.get("/rules/new", response_class=HTMLResponse)
def page_rule_new(request: Request):
    """Форма своего правила."""
    return _render(
        request, "rule_form.html", "rules",
        rule=_blank_rule(), error="", severities=RULE_SEVERITIES,
    )


@app.post("/rules/new", response_class=HTMLResponse)
def create_rule(
    request: Request,
    code: str = Form(""),
    name: str = Form(""),
    description: str = Form(""),
    condition: str = Form(""),
    window_seconds: str = Form("300"),
    threshold: str = Form("5"),
    severity: str = Form("medium"),
    risk_contribution: str = Form("40"),
    mitre_technique: str = Form(""),
):
    """Сохраняет правило оператора."""
    spec = _rule_spec(
        code, name, description, condition, window_seconds, threshold,
        severity, risk_contribution, mitre_technique,
    )
    new_id, error = store.save_rule(spec)
    if error:
        draft = _blank_rule()
        draft.update(spec)
        return _render(
            request, "rule_form.html", "rules", status_code=400,
            rule=draft, error=error, severities=RULE_SEVERITIES,
        )
    return RedirectResponse(url=f"/rules/{new_id}", status_code=303)


@app.get("/rules/{rule_id}", response_class=HTMLResponse)
def page_rule_edit(request: Request, rule_id: int):
    """Правка порога, окна и условия."""
    rule = store.get_rule(rule_id)
    if rule is None:
        return _render(
            request, "not_found.html", "rules",
            status_code=404, what=f"Правило №{rule_id}",
        )
    return _render(
        request, "rule_form.html", "rules",
        rule=rule, error="", severities=RULE_SEVERITIES,
    )


@app.post("/rules/{rule_id}", response_class=HTMLResponse)
def update_rule(
    request: Request,
    rule_id: int,
    code: str = Form(""),
    name: str = Form(""),
    description: str = Form(""),
    condition: str = Form(""),
    window_seconds: str = Form("300"),
    threshold: str = Form("5"),
    severity: str = Form("medium"),
    risk_contribution: str = Form("40"),
    mitre_technique: str = Form(""),
):
    """Записывает правку и помечает правило как настроенное оператором."""
    current = store.get_rule(rule_id)
    if current is None:
        return _render(
            request, "not_found.html", "rules",
            status_code=404, what=f"Правило №{rule_id}",
        )
    spec = _rule_spec(
        code, name, description, condition, window_seconds, threshold,
        severity, risk_contribution, mitre_technique,
    )
    _, error = store.save_rule(spec, rule_id)
    if error:
        draft = dict(current)
        draft.update(spec)
        return _render(
            request, "rule_form.html", "rules", status_code=400,
            rule=draft, error=error, severities=RULE_SEVERITIES,
        )
    return RedirectResponse(url=f"/rules/{rule_id}", status_code=303)


@app.post("/rules/{rule_id}/delete")
def remove_rule(request: Request, rule_id: int):
    """Удаляет правило, заведённое оператором."""
    error = store.delete_rule(rule_id)
    if error:
        rule = store.get_rule(rule_id)
        if rule is None:
            return RedirectResponse(url="/rules", status_code=303)
        return _render(
            request, "rule_form.html", "rules", status_code=400,
            rule=rule, error=error, severities=RULE_SEVERITIES,
        )
    return RedirectResponse(url="/rules", status_code=303)

@app.get("/settings", response_class=HTMLResponse)
def page_settings(request: Request):
    """Параметры Core и состояние подсистем."""
    components = [
        {
            "name": "Приём данных от агентов (gRPC)",
            "description": "Регистрация узлов, телеметрия, события ИБ",
            "ready": True,
        },
        {
            "name": "Нормализация событий",
            "description": "Приведение событий к единой схеме",
            "ready": True,
        },
        {
            "name": "Реагирование",
            "description": "Выдача команд и контроль результата",
            "ready": True,
        },
        {
            "name": "Журнал аудита",
            "description": "Неотчуждаемый журнал значимых действий",
            "ready": True,
        },
        {
            "name": "Движок корреляции",
            "description": "Объединение событий одного узла и правила в инцидент",
            "ready": True,
        },
        {
            "name": "Движок правил",
            "description": "Проверка событий по порогу и окну времени",
            "ready": True,
        },
        {
            "name": "Оценка риска",
            "description": "Расчёт риск-балла инцидента",
            "ready": True,
        },
        {
            "name": "Разбор инцидента",
            "description": "Карточка показывает, какие события склеены и что проверить оператору",
            "ready": True,
        },
    ]

    # Сведения о хранилище. Пароль в интерфейс не выводится.
    if config.DB_BACKEND == "sqlite":
        storage = {
            "backend": "SQLite",
            "location": str(config.DB_PATH),
            "note": "Файловая база. Подходит для стенда и разработки.",
        }
    else:
        storage = {
            "backend": "PostgreSQL",
            "location": _safe_dsn(config.DATABASE_URL),
            "note": "Сетевая СУБД. Пул соединений до "
                    f"{config.DB_POOL_MAX} подключений.",
        }

    return _render(
        request,
        "settings.html",
        "settings",
        components=components,
        storage=storage,
        operators=store.list_operators(),
        ports={"grpc": config.GRPC_PORT, "web": config.WEB_PORT},
        intervals={
            "telemetry": config.TELEMETRY_INTERVAL_SECS,
            "heartbeat": config.HEARTBEAT_INTERVAL_SECS,
            "degraded": config.DEGRADED_AFTER_SECS,
            "offline": config.OFFLINE_AFTER_SECS,
        },
        limits={
            "processes": config.MAX_PROCESSES_PER_AGENT,
            "events_batch": config.MAX_EVENTS_PER_BATCH,
            "command_ttl": config.PENDING_COMMAND_TTL_SECS,
            "workers": config.GRPC_MAX_WORKERS,
        },
    )


def _safe_dsn(dsn: str) -> str:
    """Убирает пароль из строки подключения для показа в интерфейсе."""
    parts = []
    for token in dsn.split():
        if token.startswith("password="):
            parts.append("password=***")
        else:
            parts.append(token)
    return " ".join(parts)


# ===========================================================================
#  Аудит
# ===========================================================================

@app.get("/audit", response_class=HTMLResponse)
def page_audit(request: Request, category: str = ""):
    """Журнал значимых действий."""
    entries = store.list_audit(limit=300)
    if category:
        entries = [e for e in entries if e["category"] == category]

    categories = sorted({e["category"] for e in store.list_audit(limit=300)})

    return _render(
        request, "audit.html", "audit",
        entries=entries,
        category=category,
        categories=categories,
    )


@app.get("/not-found", response_class=HTMLResponse)
def page_not_found(request: Request):
    return _render(request, "not_found.html", "", what="Страница")


# ===========================================================================
#  Фрагменты для htmx
# ===========================================================================

@app.get("/partial/agents", response_class=HTMLResponse)
def partial_agents(request: Request):
    """Таблица узлов — обновляется по таймеру."""
    return templates.TemplateResponse(
        request=request,
        name="_agents_table.html",
        context={
            "agents": store.list_agents(),
            "online_now": gateway.registry.online_count(),
            "connected_ids": gateway.registry.connected_ids(),
        },
    )


@app.get("/partial/summary", response_class=HTMLResponse)
def partial_summary(request: Request):
    """Счётчики в подвале меню — обновляются по таймеру."""
    return templates.TemplateResponse(
        request=request,
        name="_summary.html",
        context={
            "summary": store.agent_summary(),
            "online_now": gateway.registry.online_count(),
            "incident_counts": store.count_incidents_by_status(),
        },
    )


@app.get("/partial/commands", response_class=HTMLResponse)
def partial_commands(request: Request):
    """Список команд реагирования."""
    return templates.TemplateResponse(
        request=request,
        name="_commands_table.html",
        context={"commands": store.list_commands(limit=100)},
    )


@app.get("/partial/events", response_class=HTMLResponse)
def partial_events(request: Request):
    """Лента событий — обновляется по таймеру."""
    return templates.TemplateResponse(
        request=request,
        name="_events_table.html",
        context={"events": store.list_events(limit=200)},
    )


# ===========================================================================
#  Подробности события
# ===========================================================================

# КАКИЕ ЗНАЧЕНИЯ ИСТОЧНИКА РАСШИФРОВЫВАЮТСЯ.
#
# Агент передаёт данные как есть, кодами: LogonType = 3, а не «вход по сети».
# Так и должно быть: в базе хранятся исходные сведения, а толкование —
# задача панели. Благодаря этому расшифровку можно улучшать, не пересобирая
# агентов на узлах.
#
# ВСЕ ЗНАЧЕНИЯ ВЗЯТЫ ИЗ ДОКУМЕНТАЦИИ MICROSOFT, а не додуманы:
#   * LogonType — таблица со страницы события 4624/4634;
#   * TokenElevationType — описания %%1936/%%1937/%%1938 со страницы 4688;
#   * MandatoryLabel — таблица уровней целостности S-1-16-* со страницы 4688;
#   * ElevatedToken — «Yes/No flag», %%1842 = да;
#   * VirtualAccount — «Yes/No flag», %%1843 = да.
#
# Значение, которого нет в таблице, показывается КАК ЕСТЬ. Это осознанно:
# неверная расшифровка опаснее её отсутствия — оператор принял бы решение
# по выдуманным данным. Например, значение 6 для LogonType в документации
# отсутствует, и трактовать его нельзя.

LOGON_TYPES: dict[str, str] = {
    "0": "Система (учётная запись SYSTEM)",
    "2": "Локальный вход за компьютером",
    "3": "Вход по сети",
    "4": "Пакетный вход",
    "5": "Служба",
    "7": "Разблокировка рабочей станции",
    "8": "Сетевой вход с открытым паролем",
    "9": "Новые учётные данные (runas /netonly)",
    "10": "Удалённый вход (RDP)",
    "11": "Вход по кэшированным данным",
    "12": "Удалённый вход по кэшированным данным",
    "13": "Разблокировка по кэшированным данным",
}

TOKEN_ELEVATION_TYPES: dict[str, str] = {
    "%%1936": "Полный токен (UAC отключён либо встроенный администратор)",
    "%%1937": "Повышенный токен (запуск от имени администратора)",
    "%%1938": "Ограниченный токен (обычный запуск при включённом UAC)",
}

# Уровни целостности процесса. RID — последняя часть SID вида S-1-16-8192.
INTEGRITY_LEVELS: dict[str, str] = {
    "0": "Не вызывает доверия",
    "4096": "Низкий",
    "8192": "Средний",
    "8448": "Средний повышенный",
    "12288": "Высокий",
    "16384": "Системный",
    "20480": "Защищённый процесс",
}

# Уровень из элемента <Level> журнала Windows.
# 0 — LogAlways, 1 — Critical, 2 — Error, 3 — Warning, 4 — Information, 5 — Verbose.
WINDOWS_LEVELS: dict[str, str] = {
    "0": "всегда",
    "1": "критический",
    "2": "ошибка",
    "3": "предупреждение",
    "4": "сведение",
    "5": "подробности",
}

# Поля-флаги: «да»/«нет». Ключ — имя поля, значение — что означает «да».
FLAG_FIELDS: dict[str, str] = {
    "ElevatedToken": "Сессия повышена",
    "VirtualAccount": "Виртуальная учётная запись службы",
    "RestrictedAdminMode": "Ограниченный административный режим",
}

# Поля, в которых значение — SID целостности.
INTEGRITY_FIELDS = ("MandatoryLabel",)

# Подписи полей источника. Панель показывает не «LogonType», а «Тип входа»:
# оператору нужен смысл, а не имя переменной из XML. Поля, которых нет
# в словаре, показываются под своим именем — их состав зависит от источника.
FIELD_LABELS: dict[str, str] = {
    "LogonType": "Тип входа",
    "TokenElevationType": "Тип токена",
    "MandatoryLabel": "Уровень целостности",
    "windows_event_id": "Код события Windows",
    "windows_level": "Уровень журнала Windows",
    "windows_channel": "Канал журнала",
    "shutdown_type": "Тип завершения",
    "shutdown_reason": "Причина завершения",
    "windows_provider": "Поставщик события",
    "RecordID": "Номер записи в журнале",
    "SubjectUserName": "Учётная запись инициатора",
    "SubjectDomainName": "Домен инициатора",
    "SubjectLogonId": "Идентификатор входа инициатора",
    "TargetUserName": "Учётная запись",
    "TargetDomainName": "Домен учётной записи",
    "TargetUserSid": "Идентификатор безопасности",
    "TargetLogonId": "Идентификатор сеанса",
    "IpAddress": "Адрес источника",
    "IpPort": "Порт источника",
    "WorkstationName": "Имя рабочей станции",
    "LogonProcessName": "Процесс проверки подлинности",
    "AuthenticationPackageName": "Пакет проверки подлинности",
    "ImpersonationLevel": "Уровень олицетворения",
    "PrivilegeList": "Список привилегий",
    "NewProcessId": "Идентификатор нового процесса",
    "NewProcessName": "Новый процесс",
    "ProcessName": "Процесс",
    "ParentProcessName": "Родительский процесс",
    "CommandLine": "Командная строка",
    "command_line": "Командная строка",
    "command": "Команда",
    "ScriptBlockText": "Текст сценария PowerShell",
    "ScriptBlockId": "Идентификатор блока сценария",
    "Status": "Код состояния",
    "SubStatus": "Дополнительный код состояния",
    "FailureReason": "Причина отказа",
    "ServiceName": "Имя службы",
    "ImagePath": "Путь к образу",
    "TaskName": "Имя задачи",
    "TargetInfo": "Цель",
    "TargetServerName": "Сервер",
}


def decode_logon_type(value: str) -> str:
    """Тип входа: код источника превращает в понятный текст."""
    return LOGON_TYPES.get(value.strip(), value)


def decode_integrity(sid: str) -> str:
    """Уровень целостности: из SID берётся последняя часть.

    Значение приходит как `S-1-16-16384`. Читается последнее число после
    дефиса — оно и есть уровень. Неизвестный код возвращается как есть.
    """
    text = sid.strip()
    rid = text.rsplit("-", 1)[-1] if text.upper().startswith("S-1-16-") else text
    return INTEGRITY_LEVELS.get(rid, text)


def decode_flag(value: str) -> str:
    """Флаг источника: `%%1842` — это «да», всё остальное — «нет».

    В событиях Windows флаги приходят либо как `%%1842`/`%%1843` («да»),
    либо как строка `-` («нет»). Подтверждено документацией: `ElevatedToken`
    и `VirtualAccount` описаны как «Yes or No flag».
    """
    return "да" if value.strip() in ("%%1842", "%%1843", "Yes", "Да") else "нет"


def decode_fields(raw: dict[str, str]) -> list[tuple[str, dict[str, str]]]:
    """Разбирает поля источника на понятные человеку пары.

    Возвращает список пар «подпись — значение». Каждое значение — словарь
    с ключами `text` (что показывать) и `is_code` (оформлять ли как код:
    идентификаторы, пути и коды читаются моноширинно).

    Поля, которые не удалось истолковать, сюда НЕ попадают: они остаются
    в разделе «Исходные данные» в неизменном виде. Так оператор всегда
    может увидеть первоисточник, но не получает выдуманных трактовок.
    """
    decoded: list[tuple[str, dict[str, str]]] = []

    for key, value in raw.items():
        label = FIELD_LABELS.get(key, key)
        item: dict[str, str] | None = None

        if key == "LogonType":
            item = {"text": decode_logon_type(value), "is_code": False}
        elif key == "TokenElevationType":
            item = {
                "text": TOKEN_ELEVATION_TYPES.get(value.strip(), value),
                "is_code": False,
            }
        elif key in INTEGRITY_FIELDS:
            item = {"text": decode_integrity(value), "is_code": False}
        elif key in FLAG_FIELDS:
            answer = decode_flag(value)
            item = {
                "text": f"{FLAG_FIELDS[key]}: {answer}",
                "is_code": False,
            }
        elif key == "windows_level":
            item = {
                "text": WINDOWS_LEVELS.get(value.strip(), value),
                "is_code": False,
            }
        elif key == "PrivilegeList":
            # Список привилегий приходит с переводами строк и отступами
            # из XML. Схлопываем их в одну строку через запятую, иначе
            # в панели остаётся рваный столбец.
            names = [p.strip() for p in value.replace("\r", "").split("\n") if p.strip()]
            if names:
                item = {"text": ", ".join(names), "is_code": False}

        if item and item["text"]:
            decoded.append((label, item))

    return decoded


@app.get("/partial/event/{event_id}", response_class=HTMLResponse)
def partial_event_detail(request: Request, event_id: int):
    """Панель подробностей одного события.

    Отдаётся фрагментом, а не страницей: панель открывается поверх текущей
    страницы, и переход по адресу сбросил бы фильтры ленты.

    Если события нет, ответ всё равно 200 — панель покажет понятное
    сообщение. Ошибка 404 здесь была бы неверна: для htmx это сбой
    подстановки, и он оставил бы панель пустой без объяснения.
    """
    event = store.get_event(event_id)

    return templates.TemplateResponse(
        request=request,
        name="_event_detail.html",
        context={
            "event": event,
            "fields": list(store.parse_raw_fields(event["raw_fields"]).items())
            if event
            else [],
            "decoded": decode_fields(store.parse_raw_fields(event["raw_fields"]))
            if event
            else [],
        },
    )


# ===========================================================================
#  Действия оператора
# ===========================================================================

@app.post("/response/issue")
def issue_command(
    agent_id: str = Form(...),
    action: str = Form(...),
    target: str = Form(""),
    param_ip: str = Form(""),
    param_pid: str = Form(""),
    param_user: str = Form(""),
    param_path: str = Form(""),
):
    """Выдаёт команду реагирования выбранному узлу.

    Проверки выполняет store.issue_command: реагирование разрешено
    конфигурацией и действие объявлено в возможностях узла.
    Затем команда отправляется по живому каналу, если узел на связи.

    Результат возвращается в адресе (error/ok), чтобы оператор увидел
    причину отказа на странице, а не искал её в журнале Core.
    """
    parameters: dict[str, Any] = {}

    # PID проверяется здесь, а не в момент отправки. Драйвер канала
    # приводит его через int(), и нечисловое значение — например, имя
    # процесса вместо номера — обернулось бы ошибкой 500 уже после того,
    # как команда записана в базу.
    if param_pid:
        pid_text = param_pid.strip()
        if not pid_text.isdigit():
            message = (
                f"Идентификатор процесса должен быть числом, а получено «{param_pid}». "
                "Номер процесса указан в карточке узла в списке процессов."
            )
            log.warning("команда не выдана: %s", message)
            return RedirectResponse(
                url=f"/response?error={quote(message)}", status_code=303
            )
        parameters["pid"] = int(pid_text)

    if param_ip:
        parameters["ip"] = param_ip.strip()
    if param_user:
        parameters["user"] = param_user.strip()

    # Путь к файлу для карантина. Проверяем здесь, что он абсолютный:
    # агент отклонит относительный путь, но отказ придёт уже после записи
    # команды в базу, и оператор увидит невнятную ошибку вместо подсказки.
    #
    # Разбор пути на стороне Core намеренно поверхностный: правил два —
    # путь Windows (C:\...) либо путь Linux (/...). Полноценная проверка
    # всё равно возможна только на самом узле, потому что там известны
    # и платформа, и состояние файловой системы.
    if param_path:
        path_text = param_path.strip()
        looks_windows = len(path_text) > 2 and path_text[1] == ":" and path_text[2] in "\\/"
        looks_unix = path_text.startswith("/")
        if not (looks_windows or looks_unix):
            message = (
                f"Путь к файлу должен быть абсолютным, а получено «{param_path}». "
                "Пример для Windows: C:\\Users\\admin\\Downloads\\bad.exe. "
                "Пример для Linux: /tmp/bad.bin."
            )
            log.warning("команда не выдана: %s", message)
            return RedirectResponse(
                url=f"/response?error={quote(message)}", status_code=303
            )
        parameters["path"] = path_text

    command, error = store.issue_command(
        agent_id=agent_id,
        action=action,
        target_summary=target or "(без описания)",
        parameters=parameters,
    )

    if error:
        log.warning("команда отклонена: %s", error)
        return RedirectResponse(
            url=f"/response?error={quote(error)}", status_code=303
        )

    # Пытаемся доставить немедленно. Если узел не на связи, команда
    # остаётся в статусе 'pending' и уйдёт при подключении —
    # отдельная служба доставки для этого не нужна, потому что
    # реестр подключений и приём данных живут в одном процессе.
    delivered, message = gateway.send_command(command)

    if delivered:
        store.mark_command_sent(command["command_uid"])
        log.info("команда %s отправлена узлу %s", command["command_uid"], agent_id)
        outcome = (
            f"Команда «{store.ACTION_LABELS.get(action, action)}» "
            f"отправлена узлу {agent_id}."
        )
    else:
        log.info("команда %s ожидает узла: %s", command["command_uid"], message)
        outcome = (
            f"Команда «{store.ACTION_LABELS.get(action, action)}» сохранена. "
            f"{message}"
        )

    return RedirectResponse(url=f"/response?ok={quote(outcome)}", status_code=303)
