namespace Alyvion.Core.Data.Models;

/// <summary>
/// Правило обнаружения. Движок правил (Detection Engine) появится
/// на следующем этапе; сейчас сущность хранит конфигурацию и статистику,
/// чтобы интерфейс оператора был полноценным.
/// </summary>
public class Rule
{
    public int Id { get; set; }

    /// <summary>Машинное имя, напр. "auth.bruteforce.ssh".</summary>
    public string Code { get; set; } = string.Empty;

    public string Name { get; set; } = string.Empty;
    public string Description { get; set; } = string.Empty;

    /// <summary>Категория события, к которой применяется правило.</summary>
    public string Category { get; set; } = string.Empty;

    /// <summary>
    /// Условие срабатывания в виде упрощённого выражения
    /// (полноценный разбор появится вместе с движком).
    /// </summary>
    public string Condition { get; set; } = string.Empty;

    /// <summary>Окно корреляции в секундах.</summary>
    public int WindowSeconds { get; set; } = 60;

    /// <summary>Порог срабатывания (число событий в окне).</summary>
    public int Threshold { get; set; } = 5;

    /// <summary>Уровень события, присваиваемый при срабатывании.</summary>
    public EventSeverity Severity { get; set; } = EventSeverity.Medium;

    /// <summary>Вклад в оценку риска инцидента (0..100).</summary>
    public int RiskContribution { get; set; } = 40;

    public string MitreTechnique { get; set; } = string.Empty;

    public bool Enabled { get; set; } = true;

    /// <summary>
    /// Действие реагирования, запускаемое автоматически при срабатывании.
    /// Unspecified — только создание инцидента.
    /// </summary>
    public ResponseActionType AutoResponseAction { get; set; } = ResponseActionType.Unspecified;

    /// <summary>Требуется ли подтверждение оператора перед реагированием.</summary>
    public bool RequireApproval { get; set; } = true;

    // --- Статистика ----------------------------------------------------------

    public long TriggerCount { get; set; }
    public DateTime? LastTriggeredAt { get; set; }

    /// <summary>Встроенное (поставляемое) правило — нельзя удалить.</summary>
    public bool IsBuiltIn { get; set; } = true;

    public DateTime CreatedAt { get; set; }
    public DateTime UpdatedAt { get; set; }
}
