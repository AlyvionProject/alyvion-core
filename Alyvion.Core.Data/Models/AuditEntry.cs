namespace Alyvion.Core.Data.Models;

/// <summary>
/// Запись журнала аудита. Фиксирует значимые действия операторов и системы:
/// вход, изменение правил, ручной запуск реагирования, изменение статуса инцидента.
/// Журнал только дополняется (append-only).
/// </summary>
public class AuditEntry
{
    public long Id { get; set; }

    public DateTime Timestamp { get; set; }

    /// <summary>Кто выполнил действие: имя оператора либо "system".</summary>
    public string Actor { get; set; } = "system";

    /// <summary>
    /// Категория: auth | incident | rule | response | agent | config.
    /// </summary>
    public string Category { get; set; } = string.Empty;

    /// <summary>Машинное имя действия, напр. "response.command.issued".</summary>
    public string Action { get; set; } = string.Empty;

    /// <summary>Объект, к которому применено действие, напр. "INC-2026-0007".</summary>
    public string Target { get; set; } = string.Empty;

    public string Message { get; set; } = string.Empty;

    /// <summary>info | warning | critical</summary>
    public string Severity { get; set; } = "info";

    public string SourceIp { get; set; } = string.Empty;

    /// <summary>Дополнительные сведения в виде JSON.</summary>
    public string DetailsJson { get; set; } = "{}";
}

/// <summary>Учётная запись оператора системы.</summary>
public class Operator
{
    public int Id { get; set; }

    public string Username { get; set; } = string.Empty;
    public string DisplayName { get; set; } = string.Empty;
    public string Role { get; set; } = "analyst";   // admin | analyst | viewer

    public bool Enabled { get; set; } = true;

    public DateTime CreatedAt { get; set; }
    public DateTime? LastLoginAt { get; set; }
}
