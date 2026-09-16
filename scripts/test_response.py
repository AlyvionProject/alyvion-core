"""Сквозная проверка реагирования: агент и оператор в одном скрипте.

ЗАЧЕМ ОТДЕЛЬНЫЙ ТЕСТ. Поток команд реагирования — самая важная часть
системы, и проверить его надо целиком: выдача команды, доставка по живому
каналу, возврат результата, запись в аудит.

Скрипт играет сразу две роли:
    1) агент — открывает канал и ждёт команду;
    2) оператор — выдаёт команду через те же функции, что вызывает панель.

Запуск:
    .venv\\Scripts\\python.exe scripts\\test_response.py

Ожидаемый результат:
    команда доставлена, статус 'succeeded', в аудите две записи
    (выдача и завершение).

ВНИМАНИЕ. Тест работает с ЖИВЫМ ядром и пишет в его базу. Чтобы не
засорять рабочий стенд, запускайте его на отдельном экземпляре Core:

    ALYVION_GRPC_PORT=5061 ALYVION_WEB_PORT=5060 \
    ALYVION_DATA_DIR=/tmp/alv-check ALYVION_DB_BACKEND=sqlite \
    .venv/bin/python scripts/test_response.py

Тест удаляет только собственные записи (узел resp-test-node), но сам факт
регистрации тестового узла в рабочей базе нежелателен.
"""

import os
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

import grpc

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from alyvion import store    # noqa: E402
from alyvion.pb import alyvion_pb2 as pb           # noqa: E402
from alyvion.pb import alyvion_pb2_grpc as pb_grpc  # noqa: E402

AGENT_ID = "resp-test-node"

# ============================================================================
#  ВАЖНО: ЭТОТ ТЕСТ ПИШЕТ В РЕАЛЬНУЮ БАЗУ И ОБЩАЕТСЯ С ЖИВЫМ ЯДРОМ.
#
#  Он проверяет сквозной поток реагирования, поэтому поднимает настоящий
#  канал к Core и отправляет форму в настоящую панель. Из этого следуют
#  два правила, которые РАНЬШЕ НАРУШАЛИСЬ:
#
#  1. Адреса берутся из переменных окружения. Раньше порты 5050 и 5080
#     были вписаны в код жёстко, поэтому тест всегда бил по рабочему стенду.
#     Теперь можно направить его на отдельный экземпляр Core:
#         ALYVION_GRPC_PORT=5061 ALYVION_WEB_PORT=5060 \
#         ALYVION_DATA_DIR=/tmp/alv-check \
#             .venv/bin/python scripts/test_response.py
#
#  2. Тест удаляет ТОЛЬКО СВОИ записи. Раньше здесь стояло
#     `DELETE FROM audit_log` — то есть прогон теста стирал журнал аудита
#     ЦЕЛИКОМ, включая историю реальных действий оператора. Это уже
#     приводило к безвозвратной потере данных: журнал аудита — это
#     доказательная запись, и удалять её тестом недопустимо.
# ============================================================================

GRPC_PORT = int(os.environ.get("ALYVION_GRPC_PORT", "5050"))
WEB_PORT = int(os.environ.get("ALYVION_WEB_PORT", "5080"))

results: dict = {}


def http_post_form(url: str, data: dict) -> tuple[int, str]:
    """Отправляет форму на панель — так же, как это делает браузер оператора."""
    encoded = urllib.parse.urlencode(data).encode()
    request = urllib.request.Request(url, data=encoded, method="POST")

    # Редирект после отправки формы — ожидаемое поведение, поэтому
    # не позволяем urllib следовать за ним автоматически.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(request, timeout=15) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def run_agent() -> None:
    """Агент: регистрируется, ждёт команду, отвечает результатом."""
    channel = grpc.insecure_channel(f"127.0.0.1:{GRPC_PORT}")
    stub = pb_grpc.AlyvionCoreStub(channel)

    outbox: list = []
    ready = threading.Event()

    def outbound():
        yield pb.AgentMessage(hello=pb.AgentHello(
            agent_id=AGENT_ID,
            hostname="resp-host",
            os_family="linux",
            os_version="Test Linux",
            agent_version="test",
            ip_addresses=["10.0.0.1"],
            capabilities=[10],          # только ping_action
        ))
        ready.set()
        while True:
            if outbox:
                yield outbox.pop(0)
            else:
                time.sleep(0.05)

    responses = stub.OpenChannel(outbound())

    for message in responses:
        kind = message.WhichOneof("payload")
        if kind == "hello_ack":
            print(f"  <- hello_ack accepted={message.hello_ack.accepted}")
        elif kind == "command":
            command = message.command
            print(f"  <- КОМАНДА получена: action={command.action} "
                  f"id={command.command_id[:24]}")
            results["action"] = command.action
            results["command_id"] = command.command_id
            outbox.append(pb.AgentMessage(command_result=pb.ResponseCommandResult(
                command_id=command.command_id,
                success=True,
                rejected=False,
                message="проверка канала: механизм реагирования доступен",
                duration_ms=5,
                details={"test": "ok"},
            )))
            print("  -> результат отправлен")
            time.sleep(2)
            return


def main() -> int:
    store.init_db()

    # Убираем следы ПРЕДЫДУЩИХ ПРОГОНОВ ЭТОГО ТЕСТА, и только их.
    #
    # Удаляется строго по идентификатору тестового узла. Журнал аудита
    # целиком не очищается никогда: там лежат записи о реальных действиях
    # оператора, и тест не вправе их трогать.
    con = store.connect()
    con.execute("DELETE FROM agents WHERE agent_id = ?", (AGENT_ID,))
    con.execute("DELETE FROM response_commands WHERE agent_name = ?", (AGENT_ID,))
    con.execute(
        "DELETE FROM audit_log WHERE message LIKE ?", (f"%{AGENT_ID}%",)
    )
    con.commit()
    con.close()

    agent_thread = threading.Thread(target=run_agent, daemon=True)
    agent_thread.start()

    # Ждём, пока агент зарегистрируется.
    for _ in range(50):
        if store.get_agent(AGENT_ID) is not None:
            break
        time.sleep(0.1)
    else:
        print("!! агент не зарегистрировался", file=sys.stderr)
        return 1

    print(f"  агент {AGENT_ID} зарегистрирован")
    time.sleep(1.0)

    # --- Шаг 1: команда, которую узел НЕ поддерживает --------------------
    print("\n[1] проверка отказа для неподдерживаемого действия")
    command, error = store.issue_command(AGENT_ID, "kill_process", "не поддерживается")
    if error:
        print(f"  OK: команда отклонена — {error}")
    else:
        print("  ОШИБКА: команда не должна была пройти")
        return 1

    # --- Шаг 2: поддерживаемая команда -----------------------------------
    #
    # ВАЖНО: команда выдаётся ЧЕРЕЗ ПАНЕЛЬ (HTTP), а не вызовом
    # gateway.send_command напрямую.
    #
    # Причина поучительна. Реестр подключений живёт в памяти процесса Core,
    # а этот скрипт — ДРУГОЙ процесс. Если вызвать gateway.send_command
    # здесь, мы получим собственный пустой реестр и решим, что узел
    # не на связи, — хотя канал открыт.
    #
    # Это в точности та ловушка, из-за которой в .NET-версии появился
    # ResponseQueueDispatcher: панель была отдельным процессом и не видела
    # реестр. Разница в том, что там проблема была в архитектуре продукта,
    # а здесь — только в тесте: панель работает в одном процессе с приёмом
    # данных, поэтому HTTP-запрос попадает в тот же реестр.
    print("\n[2] выдача поддерживаемой команды ping_action через панель")
    status, body = http_post_form(
        f"http://127.0.0.1:{WEB_PORT}/response/issue",
        {
            "agent_id": AGENT_ID,
            "action": "ping_action",
            "target": "проверка канала реагирования",
            "param_ip": "",
            "param_pid": "",
            "param_user": "",
        },
    )
    print(f"  POST /response/issue -> {status}")
    if status not in (200, 303):
        print(f"  ОШИБКА: панель ответила {status}", file=sys.stderr)
        return 1

    # Находим выданную команду в базе.
    con = store.connect()
    command = con.execute(
        "SELECT * FROM response_commands WHERE agent_name = ? "
        "ORDER BY issued_at DESC LIMIT 1",
        (AGENT_ID,),
    ).fetchone()
    con.close()

    if command is None:
        print("  ОШИБКА: команда не найдена в базе", file=sys.stderr)
        return 1

    command_uid = command["command_uid"]
    print(f"  команда создана: {command_uid}")
    print(f"  статус сразу после выдачи: {command['status']}")

    # --- Шаг 3: ждём результат -------------------------------------------
    print("\n[3] ожидание результата от агента")
    row = None
    for _ in range(75):
        con = store.connect()
        row = con.execute(
            "SELECT status, result_message, duration_ms FROM response_commands "
            "WHERE command_uid = ?",
            (command_uid,),
        ).fetchone()
        con.close()
        if row and row["status"] in ("succeeded", "failed", "rejected", "timed_out"):
            break
        time.sleep(0.2)

    print(f"  статус: {row['status']}")
    print(f"  результат: {row['result_message']}")
    print(f"  длительность: {row['duration_ms']} мс")

    # --- Шаг 4: аудит ------------------------------------------------------
    print("\n[4] записи в журнале аудита")
    for entry in store.list_audit(limit=10):
        print(f"  {entry['action']:32} {entry['message'][:48]}")

    ok = row["status"] == "succeeded"
    print("\n" + ("ИТОГ: сквозной поток реагирования РАБОТАЕТ" if ok
                  else "ИТОГ: поток НЕ завершился успешно"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
