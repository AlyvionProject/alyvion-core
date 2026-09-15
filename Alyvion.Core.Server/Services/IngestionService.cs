using Microsoft.Extensions.Logging;
using Alyvion.Core.Data;
using Alyvion.Core.Data.Models;
using Alyvion.Core.Grpc;
using Alyvion.Core.Server.Configuration;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Options;

// Пространство имён Alyvion.Core.Grpc (типы из proto/alyvion.proto) частично
// совпадает по именам с доменными моделями: SecurityEvent, ResponseActionType.
// Разводим их явными псевдонимами — протокольные типы используются только
// на входе, дальше работаем с моделями БД.
using DbSecurityEvent = Alyvion.Core.Data.Models.SecurityEvent;

namespace Alyvion.Core.Server.Services;

/// <summary>
/// Приём и сохранение данных от агентов: регистрация, телеметрия,
/// события безопасности, результаты реагирования.
///
/// ВАЖНО: здесь намеренно НЕТ математики и анализа. Слой только приводит
/// входные данные к внутренней модели и сохраняет их. Движки нормализации,
/// корреляции, обнаружения и ML появятся отдельным этапом и будут читать
/// уже сохранённые события.
/// </summary>
public class IngestionService
{
    private readonly AlyvionDbContext _db;
    private readonly AgentConnectionRegistry _registry;
    private readonly IAuditService _audit;
    private readonly AlyvionOptions _options;
    private readonly ILogger<IngestionService> _logger;

    public IngestionService(
        AlyvionDbContext db,
        AgentConnectionRegistry registry,
        IAuditService audit,
        IOptions<AlyvionOptions> options,
        ILogger<IngestionService> logger)
    {
        _db = db;
        _registry = registry;
        _audit = audit;
        _options = options.Value;
        _logger = logger;
    }

    // =========================================================================
    //  Регистрация агента
    // =========================================================================

    /// <summary>
    /// Обрабатывает AgentHello: создаёт или обновляет запись агента,
    /// сохраняет его возможности и возвращает решение о подключении.
    /// </summary>
    public async Task<(Agent agent, bool accepted, string message)> RegisterAgentAsync(
        AgentHello hello, CancellationToken ct)
    {
        var now = DateTime.UtcNow;

        if (string.IsNullOrWhiteSpace(hello.AgentId))
            return (new Agent(), false, "Не указан идентификатор агента");

        var agent = await _db.Agents.FirstOrDefaultAsync(a => a.AgentId == hello.AgentId, ct);

        var isNew = agent is null;
        if (agent is null)
        {
            agent = new Agent
            {
                AgentId = hello.AgentId,
                FirstSeen = now
            };
            _db.Agents.Add(agent);
        }
        else if (agent.CertificateRevoked)
        {
            // Отозванный сертификат: подключение отклоняется.
            // (В целевой конфигурации отзыв проверяется ещё на этапе mTLS.)
            agent.LastSeen = now;
            await _db.SaveChangesAsync(ct);

            _logger.LogWarning("Отклонено подключение отозванного агента {AgentId}", hello.AgentId);
            return (agent, false, "Сертификат агента отозван. Обратитесь к администратору Core.");
        }

        agent.Hostname = hello.Hostname;
        agent.OsFamily = ParseOsFamily(hello.OsFamily);
        agent.OsVersion = hello.OsVersion;
        agent.KernelVersion = hello.KernelVersion;
        agent.Architecture = hello.Architecture;
        agent.AgentVersion = hello.AgentVersion;
        agent.IpAddresses = string.Join(", ", hello.IpAddresses);
        agent.Collectors = string.Join(",", hello.Collectors);
        agent.Capabilities = string.Join(",", hello.Capabilities.Select(a => a.ToString()));
        agent.BootTime = hello.BootTimeUnixMs > 0
            ? DateTimeOffset.FromUnixTimeMilliseconds(hello.BootTimeUnixMs).UtcDateTime
            : null;

        agent.LastSeen = now;
        agent.Status = AgentStatus.Online;

        await _db.SaveChangesAsync(ct);

        await _audit.WriteAsync(
            category: "agent",
            action: isNew ? "agent.registered" : "agent.reconnected",
            message: isNew
                ? $"Зарегистрирован новый агент {agent.AgentId} ({agent.OsVersion})"
                : $"Агент {agent.AgentId} восстановил связь",
            target: agent.AgentId,
            severity: "info",
            details: new
            {
                OsFamily = agent.OsFamily.ToString(),
                agent.Hostname,
                agent.AgentVersion,
                agent.Architecture,
                collectCount = hello.Collectors.Count,
                actions = hello.Capabilities.Select(c => c.ToString()).ToArray()
            },
            ct: ct);

        _logger.LogInformation(
            "Агент {AgentId} зарегистрирован: {Os} / {Host}, возможностей реагирования: {Count}",
            agent.AgentId, agent.OsVersion, agent.Hostname, hello.Capabilities.Count);

        return (agent, true, "Подключение принято");
    }

    // =========================================================================
    //  Телеметрия
    // =========================================================================

    /// <summary>
    /// Сохраняет снимок состояния узла. Процессы хранятся как «последний
    /// известный срез»: старые записи удаляются, новые добавляются.
    /// </summary>
    public async Task IngestTelemetryAsync(string agentId, TelemetryReport report, CancellationToken ct)
    {
        var agent = await _db.Agents
            .Include(a => a.Processes)
            .FirstOrDefaultAsync(a => a.AgentId == agentId, ct);

        if (agent is null)
        {
            _logger.LogWarning("Телеметрия от неизвестного агента {AgentId} — пропущена", agentId);
            return;
        }

        var now = DateTime.UtcNow;
        agent.LastSeen = now;
        agent.Status = AgentStatus.Online;
        agent.LastTelemetryAt = report.TimestampUnixMs > 0
            ? DateTimeOffset.FromUnixTimeMilliseconds(report.TimestampUnixMs).UtcDateTime
            : now;

        agent.CpuUsagePercent = Math.Round(report.CpuUsagePercent, 2);
        agent.CpuCores = (int)report.CpuCores;
        agent.LoadAvg1 = Math.Round(report.LoadAvg1, 2);
        agent.LoadAvg5 = Math.Round(report.LoadAvg5, 2);
        agent.LoadAvg15 = Math.Round(report.LoadAvg15, 2);

        agent.MemoryTotalKb = (long)report.MemoryTotalKb;
        agent.MemoryUsedKb = (long)report.MemoryUsedKb;
        agent.SwapTotalKb = (long)report.SwapTotalKb;
        agent.SwapUsedKb = (long)report.SwapUsedKb;

        agent.DiskTotalKb = (long)report.DiskTotalKb;
        agent.DiskUsedKb = (long)report.DiskUsedKb;

        agent.NetRxKb = (long)report.NetRxKb;
        agent.NetTxKb = (long)report.NetTxKb;

        agent.UptimeSecs = report.UptimeSecs;
        agent.ProcessCount = (int)report.ProcessCount;

        // --- Снимок процессов -------------------------------------------------
        if (report.Processes.Count > 0)
        {
            var previousFirstSeen = agent.Processes
                .GroupBy(p => p.Pid)
                .ToDictionary(g => g.Key, g => g.Min(p => p.FirstSeen));

            _db.ProcessRecords.RemoveRange(agent.Processes);
            agent.Processes.Clear();

            var processes = report.Processes
                .OrderByDescending(p => p.CpuUsage)
                .ThenByDescending(p => p.MemoryKb)
                .Take(_options.MaxProcessesPerAgent);

            foreach (var p in processes)
            {
                agent.Processes.Add(new ProcessRecord
                {
                    Pid = p.Pid,
                    Ppid = p.Ppid,
                    Name = Truncate(p.Name, 512),
                    ExePath = Truncate(p.ExePath, 1024),
                    CommandLine = Truncate(p.CommandLine, 2048),
                    User = Truncate(p.User, 256),
                    CpuUsage = Math.Round(p.CpuUsage, 2),
                    MemoryKb = p.MemoryKb,
                    Status = Truncate(p.Status, 64),
                    StartTime = p.StartTimeUnixMs > 0
                        ? DateTimeOffset.FromUnixTimeMilliseconds(p.StartTimeUnixMs).UtcDateTime
                        : null,
                    // Сохраняем исходное время первого обнаружения процесса,
                    // чтобы снимок не «омолаживался» при каждом обновлении.
                    FirstSeen = previousFirstSeen.TryGetValue(p.Pid, out var first) ? first : now
                });
            }
        }

        await _db.SaveChangesAsync(ct);
    }

    // =========================================================================
    //  События безопасности
    // =========================================================================

    /// <summary>
    /// Сохраняет пакет событий безопасности.
    /// Повторно присланные события (по EventUid) отбрасываются.
    /// </summary>
    public async Task<int> IngestEventsAsync(string agentId, SecurityEventBatch batch, CancellationToken ct)
    {
        if (batch.Events.Count == 0) return 0;

        var agent = await _db.Agents.FirstOrDefaultAsync(a => a.AgentId == agentId, ct);
        if (agent is null)
        {
            _logger.LogWarning("События от неизвестного агента {AgentId} — пропущены", agentId);
            return 0;
        }

        var incoming = batch.Events.Take(_options.MaxEventsPerBatch).ToList();
        var uids = incoming.Select(e => e.EventId).Where(id => !string.IsNullOrEmpty(id)).ToList();

        // Идемпотентность: какие из пришедших событий уже сохранены.
        var existing = await _db.Events
            .Where(e => uids.Contains(e.EventUid))
            .Select(e => e.EventUid)
            .ToListAsync(ct);

        var existingSet = existing.ToHashSet(StringComparer.Ordinal);
        var now = DateTime.UtcNow;
        var added = 0;

        foreach (var e in incoming)
        {
            var uid = string.IsNullOrEmpty(e.EventId) ? Guid.NewGuid().ToString() : e.EventId;
            if (!existingSet.Add(uid)) continue;

            _db.Events.Add(new DbSecurityEvent
            {
                EventUid = uid,
                AgentId = agent.Id,
                AgentName = agent.AgentId,
                Timestamp = e.TimestampUnixMs > 0
                    ? DateTimeOffset.FromUnixTimeMilliseconds(e.TimestampUnixMs).UtcDateTime
                    : now,
                ReceivedAt = now,
                Source = Truncate(e.Source, 64),
                Category = Truncate(e.Category, 64),
                Action = Truncate(e.Action, 128),
                Severity = ParseSeverity(e.Severity),
                Outcome = Truncate(string.IsNullOrEmpty(e.Outcome) ? "unknown" : e.Outcome, 32),
                Message = Truncate(e.Message, 2048),
                User = Truncate(e.User, 256),
                SourceIp = Truncate(e.SourceIp, 64),
                DestIp = Truncate(e.DestIp, 64),
                Pid = e.Pid,
                ProcessName = Truncate(e.ProcessName, 512),
                RawFieldsJson = e.RawFields.Count == 0
                    ? "{}"
                    : System.Text.Json.JsonSerializer.Serialize(e.RawFields),
                Simulated = e.Simulated
            });
            added++;
        }

        // Обновляем heartbeat-поля: агент присылает события между телеметрией.
        agent.LastSeen = now;
        agent.Status = AgentStatus.Online;

        if (added > 0)
            await _db.SaveChangesAsync(ct);

        _logger.LogInformation(
            "Агент {AgentId}: принято {Added} из {Total} событий",
            agentId, added, incoming.Count);

        return added;
    }

    // =========================================================================
    //  Результаты реагирования
    // =========================================================================

    /// <summary>Обновляет команду реагирования по результату, полученному от агента.</summary>
    public async Task IngestCommandResultAsync(string agentId, ResponseCommandResult result, CancellationToken ct)
    {
        var command = await _db.ResponseCommands
            .FirstOrDefaultAsync(c => c.CommandUid == result.CommandId, ct);

        if (command is null)
        {
            _logger.LogWarning(
                "Результат по неизвестной команде {CommandId} от агента {AgentId}",
                result.CommandId, agentId);
            return;
        }

        var now = DateTime.UtcNow;
        command.CompletedAt = now;
        command.DurationMs = (int)result.DurationMs;
        command.ResultMessage = Truncate(result.Message, 2048);
        command.Rejected = result.Rejected;
        command.ResultDetailsJson = result.Details.Count == 0
            ? "{}"
            : System.Text.Json.JsonSerializer.Serialize(result.Details);

        command.Status = result.Rejected
            ? ResponseCommandStatus.Rejected
            : result.Success
                ? ResponseCommandStatus.Succeeded
                : ResponseCommandStatus.Failed;

        // --- Обновляем инцидент-основание ------------------------------------
        if (command.IncidentId is { } incidentId)
        {
            var incident = await _db.Incidents.FirstOrDefaultAsync(i => i.Id == incidentId, ct);
            if (incident is not null)
            {
                incident.UpdatedAt = now;
                incident.ResponseCount++;
                incident.Timeline.Add(new IncidentTimelineEntry
                {
                    Timestamp = now,
                    Kind = "command",
                    Author = "agent",
                    Message = $"Реагирование «{command.Action}» на {command.AgentName}: " +
                              $"{(result.Success ? "выполнено" : result.Rejected ? "отклонено" : "ошибка")} — {result.Message}"
                });
            }
        }

        await _db.SaveChangesAsync(ct);

        await _audit.WriteAsync(
            category: "response",
            action: "response.command.completed",
            message: $"Команда {command.Action} на узле {command.AgentName}: " +
                     $"{(result.Success ? "успешно" : "неуспешно")} — {result.Message}",
            target: command.CommandUid,
            actor: "agent",
            severity: result.Success ? "info" : "warning",
            details: new
            {
                Action = command.Action.ToString(),
                result.Success,
                result.Rejected,
                durationMs = result.DurationMs
            },
            ct: ct);

        _logger.LogInformation(
            "Команда {CommandId} ({Action}) завершена: success={Success}, rejected={Rejected}",
            result.CommandId, command.Action, result.Success, result.Rejected);
    }

    // =========================================================================
    //  Heartbeat
    // =========================================================================

    public async Task TouchHeartbeatAsync(string agentId, AgentHeartbeat heartbeat, CancellationToken ct)
    {
        var agent = await _db.Agents.FirstOrDefaultAsync(a => a.AgentId == agentId, ct);
        if (agent is null) return;

        agent.LastSeen = DateTime.UtcNow;
        agent.Status = AgentStatus.Online;
        agent.UptimeSecs = heartbeat.UptimeSecs;
        if (heartbeat.ProcessCount > 0)
            agent.ProcessCount = (int)heartbeat.ProcessCount;

        await _db.SaveChangesAsync(ct);
    }

    // =========================================================================
    //  Фоновая служба: перевод «замолчавших» агентов в Offline
    // =========================================================================

    /// <summary>
    /// Периодически помечает агентов без связи как Degraded/Offline.
    /// Нужна, чтобы состояние в интерфейсе отражало реальность, даже если
    /// агент аварийно завершился (в этом случае Core не получит уведомления).
    /// </summary>
    public async Task<int> UpdateAgentStatusesAsync(CancellationToken ct)
    {
        var now = DateTime.UtcNow;
        var degradedAfter = TimeSpan.FromSeconds(_options.AgentDegradedAfterSecs);
        var offlineAfter = TimeSpan.FromSeconds(_options.AgentOfflineAfterSecs);

        // Отозванные агенты не участвуют в пересчёте.
        var agents = await _db.Agents
            .Where(a => a.Status != AgentStatus.Revoked)
            .ToListAsync(ct);

        var changed = 0;

        foreach (var agent in agents)
        {
            var idle = now - agent.LastSeen;

            var newStatus = idle >= offlineAfter
                ? AgentStatus.Offline
                : idle >= degradedAfter
                    ? AgentStatus.Degraded
                    : AgentStatus.Online;

            if (agent.Status == newStatus) continue;

            var wasOnline = agent.Status is AgentStatus.Online or AgentStatus.Degraded;
            agent.Status = newStatus;
            changed++;

            if (wasOnline && newStatus == AgentStatus.Offline)
            {
                _logger.LogWarning("Агент {AgentId} потерял связь (молчит {Secs:F0} с)",
                    agent.AgentId, idle.TotalSeconds);

                await _audit.WriteAsync(
                    category: "agent",
                    action: "agent.offline",
                    message: $"Агент {agent.AgentId} не выходит на связь ({idle.TotalSeconds:F0} с)",
                    target: agent.AgentId,
                    severity: "warning",
                    ct: ct);
            }
        }

        if (changed > 0)
            await _db.SaveChangesAsync(ct);

        return changed;
    }

    // =========================================================================
    //  Вспомогательные методы
    // =========================================================================

    private static OsFamily ParseOsFamily(string value) => value?.ToLowerInvariant() switch
    {
        "linux" => OsFamily.Linux,
        "windows" => OsFamily.Windows,
        "database" or "db" => OsFamily.Database,
        _ => OsFamily.Unknown
    };

    private static EventSeverity ParseSeverity(string value) => value?.ToLowerInvariant() switch
    {
        "critical" => EventSeverity.Critical,
        "high" => EventSeverity.High,
        "medium" => EventSeverity.Medium,
        "low" => EventSeverity.Low,
        _ => EventSeverity.Info
    };

    private static string Truncate(string? value, int max) =>
        string.IsNullOrEmpty(value) ? string.Empty
        : value.Length <= max ? value
        : value[..max];
}
