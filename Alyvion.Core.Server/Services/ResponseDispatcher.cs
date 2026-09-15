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

        // --- Проверка 2: агент поддерживает это действие ----------------------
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

        // --- Постановка в очередь ---------------------------------------------
        // Команда сохраняется в базе со статусом «Ожидает» и отправляется
        // агенту, если канал сейчас открыт. Если узел не на связи, команда
        // ОСТАЁТСЯ в очереди: служба доставки в процессе приёма данных
        // отправит её, как только агент подключится.
        //
        // Почему именно так. Консоль оператора и процесс приёма данных — это
        // РАЗНЫЕ процессы, а реестр подключений живёт в памяти процесса.
        // В консоли он всегда пуст, поэтому попытка «отправить сейчас»
        // из консоли не могла сработать в принципе: узел, который на самом
        // деле на связи, получал отказ «узел не на связи».
        await _db.SaveChangesAsync(ct);

        var dispatched = await TryDeliverAsync(command, agent, request, ct);

        // --- Отметка в ленте инцидента ----------------------------------------
        // Записывается ДО ветвления по результату доставки: оператор, ведущий
        // инцидент, должен видеть факт выдачи команды независимо от того,
        // ушла она сразу или встала в очередь.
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
                              $"на узел {agent.AgentId}: {request.TargetSummary}" +
                              (dispatched ? string.Empty : " (поставлена в очередь: узел не на связи)")
                });
                await _db.SaveChangesAsync(ct);
            }
        }

        if (!dispatched)
        {
            // Формулировка НАМЕРЕННО не утверждает, что узел не на связи.
            //
            // Этот код выполняется и в процессе консоли, где реестр подключений
            // всегда пуст: консоль физически не может отличить «узел отключён»
            // от «канал открыт, но не в моём процессе». Утверждение «узел не на
            // связи» было бы ложью для работающего узла, поэтому сообщение
            // говорит только о постановке в очередь.
            await _audit.WriteAsync("response", "response.command.queued",
                $"Команда {DescribeAction(request.Action)} для агента {agent.AgentId} " +
                "поставлена в очередь на доставку",
                target: commandUid, actor: request.IssuedBy, severity: "info",
                details: new { action = request.Action.ToString(), agent = agent.AgentId }, ct: ct);

            _logger.LogInformation(
                "Команда {CommandId} ({Action}) для {AgentId} поставлена в очередь на доставку",
                commandUid, request.Action, agent.AgentId);

            return new ResponseIssueResult(true,
                "Команда принята и поставлена в очередь на доставку. " +
                "Итог появится после ответа узла.", command);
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

    /// <summary>
    /// Пытается отправить команду по уже открытому каналу узла.
    ///
    /// Возвращает <c>false</c>, если узел не на связи или очередь переполнена —
    /// тогда команда остаётся в статусе «Ожидает» и будет отправлена службой
    /// доставки при подключении узла.
    ///
    /// Вызывать только из процесса приёма данных (EventCollector): реестр
    /// подключений существует лишь в том процессе, к которому подключены агенты.
    /// </summary>
    public async Task<bool> TryDeliverAsync(
        ResponseCommand command, Agent agent, ResponseRequest request, CancellationToken ct = default)
    {
        var connection = _registry.FindByAgent(agent.AgentId);

        if (connection is null || !connection.HandshakeCompleted)
        {
            _logger.LogInformation(
                "Узел {AgentId} не на связи — команда {CommandId} остаётся в очереди",
                agent.AgentId, command.CommandUid);
            return false;
        }

        var message = new GrpcCoreMessage
        {
            Command = BuildCommandMessage(command, request.Parameters ?? new Dictionary<string, string>(), agent)
        };

        // ВАЖЕН ПОРЯДОК: статус «Отправлена» сохраняется ДО помещения команды
        // в канал.
        //
        // Почему. Агент может ответить очень быстро (например, на проверку
        // канала — мгновенно). Ответ обрабатывается в другой области DI и
        // переводит команду в конечный статус «Выполнена». Если бы мы после
        // этого сохранили свой статус «Отправлена», то затёрли бы уже
        // записанный результат, и команда навсегда осталась бы в состоянии
        // «Отправлена», хотя фактически выполнена.
        command.Status = ResponseCommandStatus.Sent;
        command.SentAt = DateTime.UtcNow;
        await _db.SaveChangesAsync(ct);

        if (!connection.Outbound.Writer.TryWrite(message))
        {
            command.Status = ResponseCommandStatus.Failed;
            command.ResultMessage = "Очередь отправки агента переполнена";
            command.CompletedAt = DateTime.UtcNow;
            await _db.SaveChangesAsync(ct);
            return false;
        }

        _logger.LogInformation("Команда {CommandId} отправлена агенту {AgentId}",
            command.CommandUid, agent.AgentId);

        return true;
    }

    /// <summary>Отправляет произвольное служебное сообщение агенту (ping, ack).</summary>
    public bool TrySend(string agentId, GrpcCoreMessage message)
    {
        var connection = _registry.FindByAgent(agentId);
        return connection is not null && connection.Outbound.Writer.TryWrite(message);
    }

    /// <summary>
    /// Собирает сообщение протокола по команде, СОХРАНЁННОЙ В БАЗЕ.
    ///
    /// Нужно службе доставки: она работает в другом процессе и не имеет
    /// исходного <see cref="ResponseRequest"/>, поэтому все поля берутся
    /// из самой записи команды.
    /// </summary>
    public static GrpcCoreMessage BuildStoredMessage(ResponseCommand command, Agent agent) =>
        new() { Command = BuildCommandMessage(command, ParseParameters(command), agent) };

    /// <summary>Разбирает параметры действия из JSON, сохранённого в базе.</summary>
    public static Dictionary<string, string> ParseParameters(ResponseCommand command)
    {
        if (string.IsNullOrWhiteSpace(command.ParametersJson)) return new Dictionary<string, string>();

        try
        {
            return JsonSerializer.Deserialize<Dictionary<string, string>>(command.ParametersJson)
                   ?? new Dictionary<string, string>();
        }
        catch (JsonException)
        {
            // Повреждённый JSON не должен блокировать реагирование:
            // действие выполнится без дополнительных параметров и вернёт
            // понятную ошибку на уровне агента.
            return new Dictionary<string, string>();
        }
    }

    private static GrpcCommand BuildCommandMessage(
        ResponseCommand command, Dictionary<string, string> parameters, Agent agent)
    {
        var p = parameters;

        var message = new GrpcCommand
        {
            CommandId = command.CommandUid,
            // Числовые значения перечислений Core и протокола совпадают
            // (см. proto/alyvion.proto и Models/Enums.cs).
            Action = (GrpcAction)(int)command.Action,
            IssuedBy = command.IssuedBy,
            IncidentRef = command.IncidentId?.ToString() ?? string.Empty,
            TimeoutSecs = command.TimeoutSecs,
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
