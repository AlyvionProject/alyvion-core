namespace Alyvion.Core.Data.Models;

/// <summary>
/// Команда реагирования, выданная Core агенту.
/// Хранит полный жизненный цикл: постановка -> отправка -> результат.
/// </summary>
public class ResponseCommand
{
    public int Id { get; set; }

    /// <summary>UUID команды, совпадает с command_id в gRPC-сообщении.</summary>
    public string CommandUid { get; set; } = string.Empty;

    public int? AgentId { get; set; }
    public Agent? Agent { get; set; }

    public string AgentName { get; set; } = string.Empty;

    public int? IncidentId { get; set; }
    public Incident? Incident { get; set; }

    public ResponseActionType Action { get; set; }

    /// <summary>Параметры действия в виде JSON (ip, pid, user, ...).</summary>
    public string ParametersJson { get; set; } = "{}";

    /// <summary>Человекочитаемое описание действия для журнала и интерфейса.</summary>
    public string TargetSummary { get; set; } = string.Empty;

    public ResponseCommandStatus Status { get; set; } = ResponseCommandStatus.Pending;

    /// <summary>Оператор или "auto-response".</summary>
    public string IssuedBy { get; set; } = string.Empty;

    public bool Automatic { get; set; }

    /// <summary>Требуется подтверждение второго оператора.</summary>
    public bool RequiresApproval { get; set; }

    public string? ApprovedBy { get; set; }
    public DateTime? ApprovedAt { get; set; }

    public DateTime IssuedAt { get; set; }
    public DateTime? SentAt { get; set; }
    public DateTime? CompletedAt { get; set; }

    public int DurationMs { get; set; }

    public string ResultMessage { get; set; } = string.Empty;
    public string ResultDetailsJson { get; set; } = "{}";

    /// <summary>Команда отклонена агентом (действие не поддержано/не разрешено).</summary>
    public bool Rejected { get; set; }

    /// <summary>Тайм-аут ожидания результата, секунды.</summary>
    public int TimeoutSecs { get; set; } = 30;
}
