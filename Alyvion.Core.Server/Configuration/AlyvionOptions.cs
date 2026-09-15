namespace Alyvion.Core.Server.Configuration;

/// <summary>Настройки Core (секция "Alyvion" в appsettings.json).</summary>
public class AlyvionOptions
{
    public const string SectionName = "Alyvion";

    /// <summary>Интервал отправки телеметрии, навязываемый агентам, сек.</summary>
    public int TelemetryIntervalSecs { get; set; } = 10;

    /// <summary>Интервал heartbeat, навязываемый агентам, сек.</summary>
    public int HeartbeatIntervalSecs { get; set; } = 15;

    /// <summary>
    /// Через сколько секунд без связи агент считается Offline.
    /// Должно быть больше heartbeat-интервала.
    /// </summary>
    public int AgentOfflineAfterSecs { get; set; } = 45;

    /// <summary>Через сколько секунд без связи агент помечается Degraded.</summary>
    public int AgentDegradedAfterSecs { get; set; } = 25;

    /// <summary>Разрешить Core отправлять команды реагирования агентам.</summary>
    public bool AllowResponseActions { get; set; } = true;

    /// <summary>Сколько последних процессов хранить на агента (защита от разрастания БД).</summary>
    /// <summary>
    /// Сколько секунд ожидающая команда реагирования ждёт выхода узла на связь.
    /// По истечении срока команда помечается как «Тайм-аут», чтобы очередь
    /// не росла бесконечно при долго отключённом узле.
    /// </summary>
    public int PendingCommandTtlSecs { get; set; } = 300;

    public int MaxProcessesPerAgent { get; set; } = 300;

    /// <summary>Сколько событий принимать в одном пакете от агента.</summary>
    public int MaxEventsPerBatch { get; set; } = 500;

    /// <summary>Автоматически применять миграции БД при старте.</summary>
    public bool AutoMigrate { get; set; } = true;


    /// <summary>Публичный URL стенда (для документации/интерфейса).</summary>
    public string PublicUrl { get; set; } = "http://localhost:5080";
}
