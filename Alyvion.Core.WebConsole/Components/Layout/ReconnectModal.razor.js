// Кнопки окна переподключения к Core.
//
// Само окно — обычный div, его видимость целиком задаёт CSS по классам
// состояний (components-reconnect-show и прочие), которые ставит Blazor.
// Здесь только обработчики кнопок: показ окна сценарием не управляется.
//
// Так сделано намеренно: если этот файл не загрузится, окно всё равно
// появится (его показывает CSS), просто кнопки не сработают. Обратный
// подход — показывать окно из сценария — при сбое загрузки оставил бы
// оператора без всякого уведомления об обрыве связи.

const reconnectModal = document.getElementById("components-reconnect-modal");

if (reconnectModal) {
    const retryButton = document.getElementById("components-reconnect-button");
    const resumeButton = document.getElementById("components-resume-button");
    const reloadButton = document.getElementById("components-reload-button");

    // Повторное подключение к тому же сеансу.
    async function retry() {
        document.removeEventListener("visibilitychange", retryWhenDocumentBecomesVisible);

        try {
            // Blazor.reconnect() возвращает:
            //   true  — подключение восстановлено;
            //   false — сервер доступен, но сеанс уже не существует;
            //   исключение — сервер недоступен.
            const reconnected = await Blazor.reconnect();

            if (!reconnected) {
                // Сеанса больше нет: пробуем возобновить его, иначе
                // перезагружаем страницу, чтобы оператор мог продолжить.
                const resumed = await Blazor.resumeCircuit();
                if (!resumed) {
                    location.reload();
                }
            }
        } catch {
            // Сервер недоступен — повторим, когда оператор вернётся
            // на вкладку.
            document.addEventListener("visibilitychange", retryWhenDocumentBecomesVisible);
        }
    }

    // Возобновление приостановленного сеанса.
    async function resume() {
        try {
            const resumed = await Blazor.resumeCircuit();
            if (!resumed) {
                location.reload();
            }
        } catch {
            location.reload();
        }
    }

    async function retryWhenDocumentBecomesVisible() {
        if (document.visibilityState === "visible") {
            await retry();
        }
    }

    retryButton?.addEventListener("click", retry);
    resumeButton?.addEventListener("click", resume);
    reloadButton?.addEventListener("click", () => location.reload());

    // Blazor ставит классы состояний сам. Событие слушаем только для того,
    // чтобы при отказе повторять попытку при возврате на вкладку.
    reconnectModal.addEventListener("components-reconnect-state-changed", (event) => {
        const state = event.detail?.state;

        if (state === "failed" || state === "resume-failed") {
            document.addEventListener("visibilitychange", retryWhenDocumentBecomesVisible);
        } else {
            document.removeEventListener("visibilitychange", retryWhenDocumentBecomesVisible);
        }
    });
}
