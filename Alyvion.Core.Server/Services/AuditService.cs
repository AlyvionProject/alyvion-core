using Microsoft.Extensions.Logging;
using System.Text.Json;
using Alyvion.Core.Data;
using Alyvion.Core.Data.Models;

namespace Alyvion.Core.Server.Services;

/// <summary>
/// Журнал аудита. Единая точка записи значимых действий:
/// регистрация агентов, ручной запуск реагирования, изменение правил и статусов.
/// </summary>
public interface IAuditService
{
    Task WriteAsync(
        string category,
        string action,
        string message,
        string target = "",
        string actor = "system",
        string severity = "info",
        object? details = null,
        CancellationToken ct = default);
}

public class AuditService : IAuditService
{
    private readonly AlyvionDbContext _db;
    private readonly ILogger<AuditService> _logger;

    public AuditService(AlyvionDbContext db, ILogger<AuditService> logger)
    {
        _db = db;
        _logger = logger;
    }

    public async Task WriteAsync(
        string category,
        string action,
        string message,
        string target = "",
        string actor = "system",
        string severity = "info",
        object? details = null,
        CancellationToken ct = default)
    {
        _db.AuditLog.Add(new AuditEntry
        {
            Timestamp = DateTime.UtcNow,
            Actor = actor,
            Category = category,
            Action = action,
            Target = target,
            Message = message,
            Severity = severity,
            DetailsJson = details is null ? "{}" : JsonSerializer.Serialize(details)
        });

        try
        {
            await _db.SaveChangesAsync(ct);
        }
        catch (Exception ex)
        {
            // Аудит не должен ломать основной сценарий обработки события.
            _logger.LogError(ex, "Не удалось записать запись аудита {Action}", action);
        }
    }
}
