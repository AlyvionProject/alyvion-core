namespace Alyvion.Core.Data.Models;

/// <summary>
/// Инцидент — результат работы движков корреляции/обнаружения:
/// объединяет группу событий и историю реагирования в одну сущность.
/// </summary>
public class Incident
{
    public int Id { get; set; }

    /// <summary>Человекочитаемый номер, напр. INC-2026-0007.</summary>
    public string Number { get; set; } = string.Empty;

    public string Title { get; set; } = string.Empty;
    public string Description { get; set; } = string.Empty;

    public IncidentStatus Status { get; set; } = IncidentStatus.New;
    public IncidentPriority Priority { get; set; } = IncidentPriority.Medium;

    /// <summary>Оценка риска 0..100.</summary>
    public int RiskScore { get; set; }

    // --- Привязка ------------------------------------------------------------

    public int? AgentId { get; set; }
    public Agent? Agent { get; set; }

    public string AgentName { get; set; } = string.Empty;

    public int? RuleId { get; set; }
    public Rule? Rule { get; set; }

    public string RuleName { get; set; } = string.Empty;

    /// <summary>Техника MITRE ATT&CK, напр. T1110 (Brute Force).</summary>
    public string MitreTechnique { get; set; } = string.Empty;

    public string Tags { get; set; } = string.Empty;

    // --- Метрики -------------------------------------------------------------

    public int EventCount { get; set; }
    public int ResponseCount { get; set; }

    /// <summary>Инцидент создан автоматически движком, а не оператором.</summary>
    public bool AutoCreated { get; set; } = true;

    /// <summary>
    /// Демонстрационные данные (созданы сидером, а не реальным движком).
    /// В интерфейсе помечаются явным образом.
    /// </summary>
    public bool IsDemo { get; set; }

    /// <summary>Оператор, взявший инцидент в работу.</summary>
    public string AssignedTo { get; set; } = string.Empty;

    public DateTime CreatedAt { get; set; }
    public DateTime UpdatedAt { get; set; }
    public DateTime? AcknowledgedAt { get; set; }
    public DateTime? ResolvedAt { get; set; }

    public ICollection<IncidentTimelineEntry> Timeline { get; set; } = new List<IncidentTimelineEntry>();
    public ICollection<ResponseCommand> Commands { get; set; } = new List<ResponseCommand>();

    public IReadOnlyList<string> TagList =>
        string.IsNullOrWhiteSpace(Tags)
            ? Array.Empty<string>()
            : Tags.Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
}

/// <summary>Запись в ленте развития инцидента.</summary>
public class IncidentTimelineEntry
{
    public long Id { get; set; }
    public int IncidentId { get; set; }
    public Incident? Incident { get; set; }

    public DateTime Timestamp { get; set; }

    /// <summary>detection | event | command | status | note</summary>
    public string Kind { get; set; } = "note";

    public string Message { get; set; } = string.Empty;
    public string Author { get; set; } = "system";
}
