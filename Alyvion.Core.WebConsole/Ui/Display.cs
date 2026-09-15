using Alyvion.Core.Data.Models;

namespace Alyvion.Core.WebConsole.Ui;

/// <summary>
/// Единые правила отображения данных в интерфейсе: человекочитаемые подписи,
/// форматирование размеров и времени, CSS-классы для значков состояний.
///
/// Смысл: одни и те же значения должны выглядеть одинаково на всех страницах.
/// </summary>
public static class Display
{
    // =========================================================================
    //  Подписи состояний
    // =========================================================================

    public static string SeverityLabel(EventSeverity severity) => severity switch
    {
        EventSeverity.Critical => "Критично",
        EventSeverity.High => "Высокая",
        EventSeverity.Medium => "Средняя",
        EventSeverity.Low => "Низкая",
        _ => "Инфо"
    };

    public static string SeverityClass(EventSeverity severity) => severity switch
    {
        EventSeverity.Critical => "badge-critical",
        EventSeverity.High => "badge-high",
        EventSeverity.Medium => "badge-medium",
        EventSeverity.Low => "badge-low",
        _ => "badge-info"
    };

    public static string AgentStatusLabel(AgentStatus status) => status switch
    {
        AgentStatus.Online => "на связи",
        AgentStatus.Degraded => "нестабильно",
        AgentStatus.Offline => "нет связи",
        AgentStatus.Revoked => "отозван",
        _ => "неизвестно"
    };

    public static string AgentStatusClass(AgentStatus status) => status switch
    {
        AgentStatus.Online => "badge-online",
        AgentStatus.Degraded => "badge-degraded",
        AgentStatus.Offline => "badge-offline",
        AgentStatus.Revoked => "badge-revoked",
        _ => "badge-info"
    };

    public static string IncidentStatusLabel(IncidentStatus status) => status switch
    {
        IncidentStatus.New => "Новый",
        IncidentStatus.Investigating => "В работе",
        IncidentStatus.Contained => "Локализован",
        IncidentStatus.Resolved => "Устранён",
        IncidentStatus.FalsePositive => "Ложное срабатывание",
        _ => "—"
    };

    public static string IncidentStatusClass(IncidentStatus status) => status switch
    {
        IncidentStatus.New => "badge-new",
        IncidentStatus.Investigating => "badge-investigating",
        IncidentStatus.Contained => "badge-contained",
        IncidentStatus.Resolved => "badge-resolved",
        IncidentStatus.FalsePositive => "badge-falsepositive",
        _ => "badge-info"
    };

    public static string PriorityLabel(IncidentPriority priority) => priority switch
    {
        IncidentPriority.Critical => "Критический",
        IncidentPriority.High => "Высокий",
        IncidentPriority.Medium => "Средний",
        IncidentPriority.Low => "Низкий",
        _ => "—"
    };

    public static string PriorityClass(IncidentPriority priority) => priority switch
    {
        IncidentPriority.Critical => "badge-critical",
        IncidentPriority.High => "badge-high",
        IncidentPriority.Medium => "badge-medium",
        IncidentPriority.Low => "badge-low",
        _ => "badge-info"
    };

    public static string CommandStatusLabel(ResponseCommandStatus status) => status switch
    {
        ResponseCommandStatus.Pending => "Ожидает",
        ResponseCommandStatus.Sent => "Отправлена",
        ResponseCommandStatus.Succeeded => "Выполнена",
        ResponseCommandStatus.Failed => "Ошибка",
        ResponseCommandStatus.Rejected => "Отклонена",
        ResponseCommandStatus.TimedOut => "Тайм-аут",
        ResponseCommandStatus.Cancelled => "Отменена",
        _ => "—"
    };

    public static string CommandStatusClass(ResponseCommandStatus status) => status switch
    {
        ResponseCommandStatus.Pending => "badge-pending",
        ResponseCommandStatus.Sent => "badge-sent",
        ResponseCommandStatus.Succeeded => "badge-succeeded",
        ResponseCommandStatus.Failed => "badge-failed",
        ResponseCommandStatus.Rejected => "badge-rejected",
        ResponseCommandStatus.TimedOut => "badge-timedout",
        ResponseCommandStatus.Cancelled => "badge-cancelled",
        _ => "badge-info"
    };

    public static string OsFamilyLabel(OsFamily family) => family switch
    {
        OsFamily.Linux => "Linux",
        OsFamily.Windows => "Windows",
        OsFamily.Database => "СУБД",
        _ => "Неизвестно"
    };

    public static string OsFamilyIcon(OsFamily family) => family switch
    {
        OsFamily.Database => "database",
        _ => "server"
    };

    /// <summary>Цвет акцента плитки/строки для уровня серьёзности.</summary>
    public static string SeverityColor(EventSeverity severity) => severity switch
    {
        EventSeverity.Critical => "var(--sev-critical)",
        EventSeverity.High => "var(--sev-high)",
        EventSeverity.Medium => "var(--sev-medium)",
        EventSeverity.Low => "var(--sev-low)",
        _ => "var(--sev-info)"
    };

    // =========================================================================
    //  Действия реагирования
    // =========================================================================

    public static string ActionLabel(ResponseActionType action) => action switch
    {
        ResponseActionType.BlockIp => "Блокировка IP-адреса",
        ResponseActionType.UnblockIp => "Снятие блокировки IP",
        ResponseActionType.KillProcess => "Завершение процесса",
        ResponseActionType.DisableUser => "Блокировка учётной записи",
        ResponseActionType.EnableUser => "Разблокировка учётной записи",
        ResponseActionType.IsolateHost => "Изоляция узла",
        ResponseActionType.ReleaseHost => "Снятие изоляции",
        ResponseActionType.CollectForensics => "Сбор информации",
        ResponseActionType.QuarantineFile => "Карантин файла",
        ResponseActionType.PingAction => "Проверка канала",
        _ => "Не указано"
    };

    public static string ActionShortLabel(ResponseActionType action) => action switch
    {
        ResponseActionType.BlockIp => "Блокировка IP",
        ResponseActionType.UnblockIp => "Разблокировка IP",
        ResponseActionType.KillProcess => "Завершение процесса",
        ResponseActionType.DisableUser => "Блокировка учётной записи",
        ResponseActionType.EnableUser => "Разблокировка учётной записи",
        ResponseActionType.IsolateHost => "Изоляция узла",
        ResponseActionType.ReleaseHost => "Снятие изоляции",
        ResponseActionType.CollectForensics => "Сбор информации",
        ResponseActionType.QuarantineFile => "Карантин файла",
        ResponseActionType.PingAction => "Проверка канала",
        _ => "Не указано"
    };

    public static string ActionIcon(ResponseActionType action) => action switch
    {
        ResponseActionType.BlockIp => "ban",
        ResponseActionType.UnblockIp => "check-circle",
        ResponseActionType.KillProcess => "scissors",
        ResponseActionType.DisableUser => "user-x",
        ResponseActionType.EnableUser => "user",
        ResponseActionType.IsolateHost => "wifi-off",
        ResponseActionType.ReleaseHost => "network",
        ResponseActionType.CollectForensics => "inbox",
        ResponseActionType.QuarantineFile => "lock",
        ResponseActionType.PingAction => "radio",
        _ => "zap-off"
    };

    /// <summary>
    /// Действие требует сетевого адреса в качестве параметра.
    /// Используется для динамического построения формы реагирования.
    /// </summary>
    public static bool ActionNeedsIp(ResponseActionType action) =>
        action is ResponseActionType.BlockIp or ResponseActionType.UnblockIp;

    public static bool ActionNeedsPid(ResponseActionType action) =>
        action is ResponseActionType.KillProcess;

    public static bool ActionNeedsUser(ResponseActionType action) =>
        action is ResponseActionType.DisableUser or ResponseActionType.EnableUser;

    public static bool ActionNeedsPath(ResponseActionType action) =>
        action is ResponseActionType.QuarantineFile;

    // =========================================================================
    //  Форматирование значений
    // =========================================================================

    /// <summary>Размер в килобайтах в удобочитаемый вид.</summary>
    public static string Size(long kilobytes)
    {
        if (kilobytes <= 0) return "—";

        double value = kilobytes;
        string[] units = ["КБ", "МБ", "ГБ", "ТБ", "ПБ"];
        var unit = 0;

        while (value >= 1024 && unit < units.Length - 1)
        {
            value /= 1024;
            unit++;
        }

        return value >= 100
            ? $"{value:F0} {units[unit]}"
            : value >= 10
                ? $"{value:F1} {units[unit]}"
                : $"{value:F2} {units[unit]}";
    }

    /// <summary>Длительность в секундах в компактный вид («3 д 4 ч», «12 мин»).</summary>
    public static string Uptime(long seconds)
    {
        if (seconds <= 0) return "—";

        var span = TimeSpan.FromSeconds(seconds);

        if (span.TotalDays >= 1) return $"{(int)span.TotalDays} д {span.Hours} ч";
        if (span.TotalHours >= 1) return $"{(int)span.TotalHours} ч {span.Minutes} мин";
        if (span.TotalMinutes >= 1) return $"{(int)span.TotalMinutes} мин";

        return $"{(int)span.TotalSeconds} с";
    }

    /// <summary>Длительность в миллисекундах в удобочитаемый вид.</summary>
    public static string Duration(int milliseconds)
    {
        if (milliseconds <= 0) return "—";
        if (milliseconds < 1000) return $"{milliseconds} мс";
        if (milliseconds < 60_000) return $"{milliseconds / 1000.0:F1} с";

        return TimeSpan.FromMilliseconds(milliseconds).ToString(@"mm\:ss");
    }

    /// <summary>«Только что», «5 мин назад», «2 ч назад», «3 дн назад».</summary>
    public static string Ago(DateTime utc)
    {
        var delta = DateTime.UtcNow - utc;

        // Небольшое расхождение часов не должно давать «из будущего».
        if (delta < TimeSpan.Zero) delta = TimeSpan.Zero;

        if (delta.TotalSeconds < 45) return "только что";
        if (delta.TotalMinutes < 60) return $"{(int)delta.TotalMinutes} мин назад";
        if (delta.TotalHours < 24) return $"{(int)delta.TotalHours} ч назад";
        if (delta.TotalDays < 30) return $"{(int)delta.TotalDays} дн назад";
        if (delta.TotalDays < 365) return $"{(int)(delta.TotalDays / 30)} мес назад";

        return $"{(int)(delta.TotalDays / 365)} г назад";
    }

    /// <summary>Короткая метка времени в местном времени: «15.09 16:42».</summary>
    public static string ShortTime(DateTime utc) =>
        utc.ToLocalTime().ToString("dd.MM HH:mm:ss");

    /// <summary>Полная метка времени в местном времени.</summary>
    public static string FullTime(DateTime utc) =>
        utc.ToLocalTime().ToString("dd.MM.yyyy HH:mm:ss");

    /// <summary>Дата без времени.</summary>
    public static string Date(DateTime utc) =>
        utc.ToLocalTime().ToString("dd.MM.yyyy");

    /// <summary>Дата и время без секунд.</summary>
    public static string DateTimeShort(DateTime utc) =>
        utc.ToLocalTime().ToString("dd.MM.yyyy HH:mm");

    /// <summary>Класс метра заполнения по проценту загрузки.</summary>
    public static string MeterClass(double percent) =>
        percent >= 90 ? "crit" : percent >= 70 ? "warn" : "ok";

    /// <summary>Сколько времени прошло с последнего контакта (для карточек агентов).</summary>
    public static string LastSeen(DateTime lastSeenUtc, AgentStatus status) =>
        status == AgentStatus.Online
            ? Ago(lastSeenUtc)
            : $"молчит {Ago(lastSeenUtc)}";

    /// <summary>Обрезает длинную строку по границе слова.</summary>
    public static string Truncate(string? value, int max)
    {
        if (string.IsNullOrEmpty(value)) return "—";
        if (value.Length <= max) return value;

        var cut = value.LastIndexOf(' ', Math.Min(max, value.Length - 1));
        if (cut < max / 2) cut = max;

        return value[..cut].TrimEnd() + "…";
    }
}
