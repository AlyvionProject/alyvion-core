namespace Alyvion.Core.Data.Models;

/// <summary>
/// Нормализованное событие информационной безопасности, полученное от агента.
/// Это «сырьё» для движков корреляции, обнаружения и ML-анализа.
/// </summary>
public class SecurityEvent
{
    public long Id { get; set; }

    /// <summary>Идентификатор события от агента (UUID). Обеспечивает идемпотентность.</summary>
    public string EventUid { get; set; } = string.Empty;

    public int? AgentId { get; set; }
    public Agent? Agent { get; set; }

    /// <summary>Узел-источник (денормализовано для быстрых выборок).</summary>
    public string AgentName { get; set; } = string.Empty;

    public DateTime Timestamp { get; set; }
    public DateTime ReceivedAt { get; set; }

    /// <summary>auth.log | journald | auditd | sysmon | wineventlog | agent</summary>
    public string Source { get; set; } = string.Empty;

    /// <summary>authentication | process | network | privilege | file | system | configuration</summary>
    public string Category { get; set; } = string.Empty;

    /// <summary>login | logout | sudo | process_start | connect | ...</summary>
    public string Action { get; set; } = string.Empty;

    public EventSeverity Severity { get; set; } = EventSeverity.Info;

    /// <summary>success | failure | unknown</summary>
    public string Outcome { get; set; } = "unknown";

    public string Message { get; set; } = string.Empty;
    public string User { get; set; } = string.Empty;
    public string SourceIp { get; set; } = string.Empty;
    public string DestIp { get; set; } = string.Empty;
    public uint Pid { get; set; }
    public string ProcessName { get; set; } = string.Empty;

    /// <summary>Ненормализованные поля источника, JSON.</summary>
    public string RawFieldsJson { get; set; } = "{}";

    /// <summary>Событие сгенерировано встроенным симулятором агента.</summary>
    public bool Simulated { get; set; }
}
