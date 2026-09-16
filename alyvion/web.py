"""Панель оператора на FastAPI + htmx.

ГЛАВНОЕ РЕШЕНИЕ: никакого JavaScript-фреймворка и никакой сборки.

Живое обновление делается атрибутом htmx в разметке:

    <div hx-get="/partial/agents" hx-trigger="every 5s" hx-swap="outerHTML">

Браузер сам раз в 5 секунд запрашивает фрагмент HTML и подменяет его.
Не нужен ни WebSocket, ни клиентский роутер, ни npm, ни сборщик.

СРАВНИТЕ С BLAZOR SERVER. Там живое обновление требовало:
  * постоянного circuit-соединения с браузером;
  * понимания, что scoped-сервисы живут столько же, сколько открыта вкладка
    (из-за этого DbContext в панели жил всю сессию оператора);
  * StateHasChanged и InvokeAsync для перерисовки;
  * PeriodicTimer в базовом классе страницы.

Здесь ничего этого нет: сервер отдаёт HTML, htmx его подставляет.

ПОЧЕМУ ОБРАБОТЧИКИ — ОБЫЧНЫЕ def, А НЕ async def.
FastAPI выполняет синхронные обработчики в пуле потоков, поэтому
блокирующие вызовы sqlite3 не останавливают event loop. Если объявить их
как async def с обычным sqlite3, панель зависнет на первом же запросе.
"""

import logging
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

import config
import gateway
import store

log = logging.getLogger("core.web")

BASE_DIR = Path(__file__).resolve().parent.parent

app = FastAPI(title="Alyvion Core (прототип на Python)")

# Статика: локальная копия htmx, чтобы панель работала без интернета.
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")

templates = Jinja2Templates(directory=BASE_DIR / "templates")


# ===========================================================================
#  Полные страницы
# ===========================================================================

@app.get("/", response_class=HTMLResponse)
def page_overview(request: Request):
    """Обзор: сводка по узлам и событиям."""
    return templates.TemplateResponse(
        request=request,
        name="overview.html",
        context={
            "summary": store.agent_summary(),
            "agents": store.list_agents()[:5],
            "events": store.list_events(limit=10),
            "actions": store.list_commands(limit=5),
        },
    )


@app.get("/agents", response_class=HTMLResponse)
def page_agents(request: Request):
    """Реестр узлов."""
    return templates.TemplateResponse(
        request=request,
        name="agents.html",
        context={"agents": store.list_agents(), "summary": store.agent_summary()},
    )


@app.get("/agents/{agent_id}", response_class=HTMLResponse)
def page_agent_detail(request: Request, agent_id: str):
    """Карточка узла: ресурсы, процессы, последние события."""
    agent = store.get_agent(agent_id)
    if agent is None:
        return templates.TemplateResponse(
            request=request,
            name="not_found.html",
            context={"what": f"Узел {agent_id}"},
            status_code=404,
        )

    return templates.TemplateResponse(
        request=request,
        name="agent_detail.html",
        context={
            "agent": agent,
            "processes": store.list_processes(agent_id, limit=25),
            "events": [
                e for e in store.list_events(limit=200)
                if e["agent_name"] == agent_id
            ][:10],
            "summary": store.agent_summary(),
            "online": gateway.registry.find(agent_id) is not None,
        },
    )


@app.get("/events", response_class=HTMLResponse)
def page_events(
    request: Request,
    severity: str = "",
    agent: str = "",
    search: str = "",
):
    """Лента событий с фильтрами."""
    return templates.TemplateResponse(
        request=request,
        name="events.html",
        context={
            "events": store.list_events(
                limit=100,
                severity=severity or None,
                agent_name=agent or None,
                search=search or None,
            ),
            "severity": severity,
            "agent": agent,
            "search": search,
            "summary": store.agent_summary(),
        },
    )


@app.get("/audit", response_class=HTMLResponse)
def page_audit(request: Request):
    """Журнал аудита."""
    return templates.TemplateResponse(
        request=request,
        name="audit.html",
        context={"entries": store.list_audit(limit=100), "summary": store.agent_summary()},
    )


@app.get("/response", response_class=HTMLResponse)
def page_response(request: Request):
    """Реагирование: список команд и форма выдачи новой."""
    return templates.TemplateResponse(
        request=request,
        name="response.html",
        context={
            "commands": store.list_commands(limit=50),
            "agents": store.list_agents(),
            "summary": store.agent_summary(),
        },
    )


@app.get("/not-found", response_class=HTMLResponse)
def page_not_found(request: Request):
    return templates.TemplateResponse(
        request=request, name="not_found.html", context={"what": "Страница"}
    )


# ===========================================================================
#  Фрагменты для htmx
#
#  Это не отдельный API: те же шаблоны, что рисуют полную страницу,
#  возвращают только таблицу или карточку. Отдельный слой REST не нужен.
# ===========================================================================

@app.get("/partial/agents", response_class=HTMLResponse)
def partial_agents(request: Request):
    """Таблица узлов — обновляется каждые 5 секунд."""
    return templates.TemplateResponse(
        request=request,
        name="_agents_table.html",
        context={"agents": store.list_agents()},
    )


@app.get("/partial/summary", response_class=HTMLResponse)
def partial_summary(request: Request):
    """Счётчики верхней панели — обновляются каждые 5 секунд."""
    return templates.TemplateResponse(
        request=request,
        name="_summary.html",
        context={"summary": store.agent_summary(), "online": gateway.registry.online_count()},
    )


@app.get("/partial/commands", response_class=HTMLResponse)
def partial_commands(request: Request):
    """Список команд реагирования."""
    return templates.TemplateResponse(
        request=request,
        name="_commands_table.html",
        context={"commands": store.list_commands(limit=50)},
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
):
    """Выдаёт команду реагирования выбранному узлу.

    Проверки выполняет store.issue_command: реагирование разрешено
    конфигурацией и действие объявлено в возможностях узла.
    Затем команда отправляется по живому каналу, если узел на связи.
    """
    parameters = {}
    if param_ip:
        parameters["ip"] = param_ip
    if param_pid:
        parameters["pid"] = param_pid
    if param_user:
        parameters["user"] = param_user

    command, error = store.issue_command(
        agent_id=agent_id,
        action=action,
        target_summary=target or "(без описания)",
        parameters=parameters,
    )

    if error:
        log.warning("команда отклонена: %s", error)
    else:
        # Пытаемся доставить немедленно. Если узел не на связи, команда
        # остаётся в статусе 'pending' и уйдёт при подключении —
        # отдельная служба доставки для этого не нужна, потому что
        # реестр и приём данных живут в одном процессе.
        delivered, message = gateway.send_command(command)

        if delivered:
            store.mark_command_sent(command["command_uid"])
            log.info("команда %s отправлена узлу %s", command["command_uid"], agent_id)
        else:
            log.info("команда %s ожидает узла: %s", command["command_uid"], message)

    # Возврат на страницу: htmx не используется, это обычная отправка формы.
    return RedirectResponse(url="/response", status_code=303)
