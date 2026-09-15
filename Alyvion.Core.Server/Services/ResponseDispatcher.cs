using Microsoft.Extensions.Logging;
using System.Text.Json;
using Alyvion.Core.Data;
using Alyvion.Core.Data.Models;
using Alyvion.Core.Server.Configuration;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Options;

// Протокольные типы и доменные модели частично совпадают по именам —
// разводим их псевдонимами (см. комментарий в IngestionService).
using GrpcAction = Alyvion.Core.Grpc.ResponseActionType;
using DbAction = Alyvion.Core.Data.Models.ResponseActionType;
using GrpcCommand = Alyvion.Core.Grpc.ResponseCommand;
using GrpcCoreMessage = Alyvion.Core.Grpc.CoreMessage;

namespace Alyvion.Core.Server.Services;

/// <summary>Запрос на выполнение действия реагирования.</summary>
public record ResponseRequest(
    int AgentDbId,
    DbAction Action,
    string TargetSummary,
    Dictionary<string, string>? Parameters = null,
    string IssuedBy = "operator",
    int? IncidentId = null,
    bool Automatic = false,
    bool RequiresApproval = false,
    int TimeoutSecs = 30);

/// <summary>Результат постановки команды реагирования.</summary>
public record ResponseIssueResult(bool Dispatched, string Message, ResponseCommand Command);

/// <summary>
/// Response Manager: формирует команды реагирования, проверяет их допустимость
/// и отправляет агенту по уже открытому gRPC-потоку.
///
/// Ключевой принцип безопасности: Core НЕ доверяет агенту слепо и агент
/// НЕ доверяет Core слепо. Команда отправляется только если действие
/// объявлено в списке возможностей агента (AgentHello.capabilities).
/// </summary>
public class ResponseDispatcher
{
    private readonly AlyvionDbContext _db;
    private readonly AgentConnectionRegistry _registry;
    private readonly IAuditService _audit;
    private readonly AlyvionOptions _options;
    private readonly ILogger<ResponseDispatcher> _logger;

    public ResponseDispatcher(
        AlyvionDbContext db,
        AgentConnectionRegistry registry,
        IAuditService audit,
        IOptions<AlyvionOptions> options,
        ILogger<ResponseDispatcher> logger)
    {
        _db = db;
        _registry = registry;
        _audit = audit;
        _options = options.Value;
        _logger = logger;
    }

    /// <summary>Список действий, доступных для отправки конкретному агенту.</summary>
    public static IReadOnlyList<DbAction> SupportedActions(Agent agent) =>
        agent.CapabilityList
            .Select(name => Enum.TryParse<DbAction>(name, ignoreCase: true, out var action)
                ? action
                : (DbAction?)null)
            .Where(a => a is not null)
            .Select(a => a!.Value)
            .Where(a => a != DbAction.Unspecified)
            .ToList();

    public async Task<ResponseIssueResult> IssueAsync(ResponseRequest request, CancellationToken ct = default)
    {
        var agent = await _db.Agents.FirstOrDefaultAsync(a => a.Id == request.AgentDbId, ct)
            ?? throw new InvalidOperationException($"Агент Id={request.AgentDbId} не найден");

        var commandUid = Guid.NewGuid().ToString();
        var now = DateTime.UtcNow;

        var command = new ResponseCommand
        {
            CommandUid = commandUid,
            AgentId = agent.Id,
            AgentName = agent.AgentId,
            IncidentId = request.IncidentId,
            Action = request.Action,
            TargetSummary = request.TargetSummary,
            ParametersJson = JsonSerializer.Serialize(request.Parameters ?? new Dictionary<string, string>()),
            IssuedBy = request.IssuedBy,
            Automatic = request.Automatic,
            RequiresApproval = request.RequiresApproval,
            IssuedAt = now,
            TimeoutSecs = request.TimeoutSecs,
            Status = ResponseCommandStatus.Pending
        };

        _db.ResponseCommands.Add(command);

        // --- Проверка 1: реагирование вообще разрешено конфигурацией ----------
        if (!_options.AllowResponseActions)
        {
            command.Status = ResponseCommandStatus.Rejected;
            command.ResultMessage = "Реагирование отключено в конфигурации Core";
            command.CompletedAt = now;
            await _db.SaveChangesAsync(ct);

            _logger.LogWarning("Команда {Action} отклонена: реагирование отключено", request.Action);
            return new ResponseIssueResult(false, command.ResultMessage, command);
        }

        // --- Проверка 2: узел на связи ----------------------------------------
        var connection = _registry.FindByAgent(agent.AgentId);
        if (connection is null || !connection.HandshakeCompleted)
        {
            command.Status = ResponseCommandStatus.Failed;
            command.ResultMessage = "Агент не на связи — команда не может быть доставлена";
            command.CompletedAt = now;
            await _db.SaveChangesAsync(ct);

            await _audit.WriteAsync("response", "response.command.undeliverable",
                $"Не удалось доставить команду {request.Action} агенту {agent.AgentId}: узел не на связи",
                target: commandUid, actor: request.IssuedBy, severity: "warning",
                details: new { action = request.Action.ToString(), agent = agent.AgentId }, ct: ct);

            return new ResponseIssueResult(false, command.ResultMessage, command);
        }

        // --- Проверка 3: агент поддерживает это действие ----------------------
        var supported = SupportedActions(agent);
        if (!supported.Contains(request.Action))
        {
            command.Status = ResponseCommandStatus.Rejected;
            command.Rejected = true;
            command.ResultMessage =
                $"Агент не поддерживает действие {request.Action}. " +
                $"Доступно: {(supported.Count == 0 ? "нет" : string.Join(", ", supported))}";
            command.CompletedAt = now;
            await _db.SaveChangesAsync(ct);

            await _audit.WriteAsync("response", "response.command.rejected",
                $"Действие {request.Action} отклонено: не поддерживается агентом {agent.AgentId}",
                target: commandUid, actor: request.IssuedBy, severity: "warning",
                details: new
                {
                    action = request.Action.ToString(),
                    agent = agent.AgentId,
                    supported = supported.Select(s => s.ToString()).ToArray()
                }, ct: ct);

            return new ResponseIssueResult(false, command.ResultMessage, command);
        }

        // --- Постановка в очередь отправки ------------------------------------
        // Команда оборачивается в CoreMessage: очередь хранит сообщения
        // протокола целиком, а не отдельные полезные нагрузки.
        var message = new GrpcCoreMessage
        {
            Command = BuildCommandMessage(command, request, agent)
        };

        if (!connection.Outbound.Writer.TryWrite(message))
        {
            command.Status = ResponseCommandStatus.Failed;
            command.ResultMessage = "Очередь отправки агента переполнена";
            command.CompletedAt = now;
            await _db.SaveChangesAsync(ct);
            return new ResponseIssueResult(false, command.ResultMessage, command);
        }

        command.Status = ResponseCommandStatus.Sent;
        command.SentAt = now;
        await _db.SaveChangesAsync(ct);

        // --- Отметка в ленте инцидента ----------------------------------------
        if (request.IncidentId is { } incidentId)
        {
            var incident = await _db.Incidents.FirstOrDefaultAsync(i => i.Id == incidentId, ct);
            if (incident is not null)
            {
                incident.UpdatedAt = now;
                incident.Timeline.Add(new IncidentTimelineEntry
                {
                    Timestamp = now,
                    Kind = "command",
                    Author = request.IssuedBy,
                    Message = $"Выдана команда реагирования «{DescribeAction(request.Action)}» " +
                              $"на узел {agent.AgentId}: {request.TargetSummary}"
                });
                await _db.SaveChangesAsync(ct);
            }
        }

        await _audit.WriteAsync("response", "response.command.issued",
            $"Команда {DescribeAction(request.Action)} отправлена агенту {agent.AgentId}: {request.TargetSummary}",
            target: commandUid, actor: request.IssuedBy, severity: "info",
            details: new
            {
                action = request.Action.ToString(),
                agent = agent.AgentId,
                automatic = request.Automatic,
                command.TargetSummary
            }, ct: ct);

        _logger.LogInformation("Команда {CommandId} ({Action}) отправлена агенту {AgentId}",
            commandUid, request.Action, agent.AgentId);

        return new ResponseIssueResult(true, "Команда отправлена агенту", command);
    }

    /// <summary>Отправляет произвольное служебное сообщение агенту (ping, ack).</summary>
    public bool TrySend(string agentId, GrpcCoreMessage message)
    {
        var connection = _registry.FindByAgent(agentId);
        return connection is not null && connection.Outbound.Writer.TryWrite(message);
    }

    private static GrpcCommand BuildCommandMessage(ResponseCommand command, ResponseRequest request, Agent agent)
    {
        var p = request.Parameters ?? new Dictionary<string, string>();

        var message = new GrpcCommand
        {
            CommandId = command.CommandUid,
            // Числовые значения перечислений Core и протокола совпадают
            // (см. proto/alyvion.proto и Models/Enums.cs).
            Action = (GrpcAction)(int)request.Action,
            IssuedBy = request.IssuedBy,
            IncidentRef = request.IncidentId?.ToString() ?? string.Empty,
            TimeoutSecs = request.TimeoutSecs,
            IssuedAtUnixMs = new DateTimeOffset(command.IssuedAt, TimeSpan.Zero).ToUnixTimeMilliseconds()
        };

        if (p.TryGetValue("ip", out var ip)) message.ParamIp = ip;
        if (p.TryGetValue("pid", out var pid) && uint.TryParse(pid, out var pidValue)) message.ParamPid = pidValue;
        if (p.TryGetValue("user", out var user)) message.ParamUser = user;
        if (p.TryGetValue("duration_secs", out var dur) && int.TryParse(dur, out var durValue))
            message.ParamDurationSecs = durValue;

        // Дополнительные параметры (например, targets для сбора информации).
        foreach (var (key, value) in p)
        {
            if (key is "ip" or "pid" or "user" or "duration_secs") continue;
            message.ParamExtra.Add($"{key}={value}");
        }

        return message;
    }

    /// <summary>Человекочитаемое описание действия для журналов и интерфейса.</summary>
    public static string DescribeAction(DbAction action) => action switch
    {
        DbAction.BlockIp => "Блокировка IP-адреса",
        DbAction.UnblockIp => "Снятие блокировки IP-адреса",
        DbAction.KillProcess => "Завершение процесса",
        DbAction.DisableUser => "Блокировка учётной записи",
        DbAction.EnableUser => "Разблокировка учётной записи",
        DbAction.IsolateHost => "Изоляция узла от сети",
        DbAction.ReleaseHost => "Снятие изоляции узла",
        DbAction.CollectForensics => "Сбор дополнительной информации",
        DbAction.QuarantineFile => "Карантин файла",
        DbAction.PingAction => "Проверка канала реагирования",
        _ => action.ToString()
    };
}
