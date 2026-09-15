// =============================================================================
//  Вспомогательные функции консоли Alyvion.
//
//  Файл подключается в App.razor обычным <script> и намеренно не использует
//  модульную систему: часть функций нужна ещё до готовности Blazor, а
//  зависимостей у консоли нет — это упрощает развёртывание.
// =============================================================================

window.alyvion = (function () {
    'use strict';

    /**
     * Копирует текст в буфер обмена.
     *
     * Сначала пробуем современный асинхронный способ. Он требует
     * защищённого контекста (https или localhost) — консоль стенда
     * работает по http, поэтому предусмотрен запасной путь через
     * скрытое поле и document.execCommand('copy').
     *
     * @returns {Promise<boolean>} удалось ли скопировать
     */
    async function copyText(text) {
        if (text === null || text === undefined) return false;
        text = String(text);
        if (text.length === 0) return false;

        try {
            if (navigator.clipboard && window.isSecureContext) {
                await navigator.clipboard.writeText(text);
                return true;
            }
        } catch (e) {
            // Переходим к запасному способу.
        }

        try {
            const area = document.createElement('textarea');
            area.value = text;
            // Поле вне экрана: иначе страница «прыгнет» при фокусе.
            area.setAttribute('readonly', '');
            area.style.position = 'fixed';
            area.style.top = '-1000px';
            area.style.opacity = '0';
            document.body.appendChild(area);
            area.select();
            area.setSelectionRange(0, text.length);
            const ok = document.execCommand('copy');
            document.body.removeChild(area);
            return ok;
        } catch (e) {
            return false;
        }
    }

    /**
     * Сохраняет текст в файл — удобно для выгрузки события или команды.
     */
    function downloadText(fileName, text) {
        try {
            const blob = new Blob([text], { type: 'text/plain;charset=utf-8' });
            const url = URL.createObjectURL(blob);
            const link = document.createElement('a');
            link.href = url;
            link.download = fileName || 'alyvion.txt';
            document.body.appendChild(link);
            link.click();
            document.body.removeChild(link);
            // Освобождаем память после начала загрузки.
            setTimeout(() => URL.revokeObjectURL(url), 1000);
            return true;
        } catch (e) {
            return false;
        }
    }

    /**
     * Плавно прокручивает страницу к элементу по идентификатору.
     * Используется при переходе к событию из карточки инцидента.
     */
    function scrollToId(id) {
        const el = document.getElementById(id);
        if (!el) return false;
        el.scrollIntoView({ behavior: 'smooth', block: 'center' });
        return true;
    }

    return { copyText, downloadText, scrollToId };
})();
