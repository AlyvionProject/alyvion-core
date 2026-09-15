using Alyvion.Core.Data;
using Alyvion.Core.Data.Models;
using Alyvion.Core.Server.Configuration;
using Alyvion.Core.Server.Services;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Options;

namespace Alyvion.Core.Server.Hosting;

/// <summary>
/// Фоновая служба Core: доставляет агенту команды, лежащие в очереди.
///
/// Зачем нужна. Консоль оператора и процесс приёма данных — это РАЗНЫЕ
/// процессы. Реестр подключений (<c>AgentConnectionRegistry</c>) хранит живые
/// каналы В ПАМЯТИ, поэтому в процессе консоли он всегда пуст. Из-за этого
/// команда, выданная оператором, не могла быть отправлена: консоль видела
/// «узел не на связи» даже когда узел был на связи, и реагирование не
/// работало никогда.
///
/// Как решено. Консоль только СОХРАНЯЕТ команду в общую базу со статусом
/// «Ожидает». Эта служба работает в процессе приёма данных, где реестр
/// действительно наполнен, и отправляет такие команды по живому каналу.
/// Дополнительная выгода: команда, выданная при отключённом узле, не теряется,
/// а уходит автоматически сразу после переподключения.
/// </summary>
public class ResponseQueueDispatcher : BackgroundService
{
    /// <summary>
    /// Период проверки очереди. Небольшой, чтобы команда уходила оператору
    /// «сразу»: задержка доставки не должна быть заметна в интерфейсе.
    /// </summary>
    private static readonly TimeSpan Interval = TimeSpan.FromSeconds(2);

    private readonly IServiceScopeFactory _scopeFactory;
    private readonly AgentConnectionRegistry _registry;
    private readonly ILogger<ResponseQueueDispatcher> _logger;

    public ResponseQueueDispatcher(
        IServiceScopeFactory scopeFactory,
        AgentConnectionRegistry registry,
        ILogger<ResponseQueueDispatcher> logger)
    {
        _scopeFactory = scopeFactory;
        _registry = registry;
        _logger = logger;
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        _logger.LogInformation("Служба доставки очереди реагирования запущена (интервал {Interval})", Interval);

        try { await Task.Delay(TimeSpan.FromSeconds(3), stoppingToken); }
        catch (OperationCanceledException) { return; }

        while (!stoppingToken.IsCancellationRequested)
        {
            try
            {
                await DeliverPendingAsync(stoppingToken);
            }
            catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested)
            {
                break;
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Ошибка при доставке очереди реагирования");
            }

            try { await Task.Delay(Interval, stoppingToken); }
            catch (OperationCanceledException) { break; }
        }

        _logger.LogInformation("Служба доставки очереди реагирования остановлена");
    }

    /// <summary>
    /// Одна попытка доставки: забирает ожидающие команды и отправляет те,
    /// чьи узлы сейчас на связи. Помечает просроченные как «Тайм-аут».
    /// </summary>
    public async Task<int> DeliverPendingAsync(CancellationToken ct)
    {
        using var scope = _scopeFactory.CreateScope();
        var db = scope.ServiceProvider.GetRequiredService<AlyvionDbContext>();
        var dispatcher = scope.ServiceProvider.GetRequiredService<ResponseDispatcher>();
        var options = scope.ServiceProvider.GetRequiredService<IOptions<AlyvionOptions>>().Value;

        var delivered = 0;

        // ---------------------------------------------------------------------
        //  1. Просроченные команды: узел так и не вышел на связь.
        //     Без этого очередь копила бы команды бесконечно, а оператор
        //     видел бы вечное «Ожидает».
        // ---------------------------------------------------------------------
        var now = DateTime.UtcNow;
        var expired = await db.ResponseCommands
            .Where(c => c.Status == ResponseCommandStatus.Pending
                        && c.SentAt == null
                        && c.CompletedAt == null)
            .ToListAsync(ct);

        var maxWait = TimeSpan.FromSeconds(Math.Max(options.PendingCommandTtlSecs, 30));

        foreach (var command in expired.Where(c => now - c.IssuedAt >= maxWait))
        {
            command.Status = ResponseCommandStatus.TimedOut;
            command.CompletedAt = now;
            command.ResultMessage =
                $"Узел не вышел на связь в течение {maxWait.TotalSeconds:F0} с — команда снята с очереди";
            _logger.LogWarning(
                "Команда {CommandId} снята с очереди: узел не появился за {Seconds} с",
                command.CommandUid, maxWait.TotalSeconds);
        }

        // ---------------------------------------------------------------------
        //  2. Доставка ожидающих команд узлам, которые сейчас на связи.
        // ---------------------------------------------------------------------
        var pending = expired.Where(c => c.Status == ResponseCommandStatus.Pending).ToList();

        if (pending.Count == 0)
        {
            if (db.ChangeTracker.HasChanges()) await db.SaveChangesAsync(ct);
            return 0;
        }

        // Команды группируем по узлу: канал ищется один раз на узел.
        foreach (var group in pending.GroupBy(c => c.AgentName))
        {
            var connection = _registry.FindByAgent(group.Key);
            if (connection is null || !connection.HandshakeCompleted) continue;

            var agent = await db.Agents.FirstOrDefaultAsync(a => a.AgentId == group.Key, ct);
            if (agent is null) continue;

            foreach (var command in group)
            {
                // Ответственность за доставку и статусы лежит на диспетчере:
                // он же используется при выдаче команды из консоли.
                var ok = await dispatcher.TryDeliverAsync(
                    command, agent, BuildRequest(command), ct);

                if (!ok) break; // канал закрылся — остальное оставляем в очереди

                delivered++;

                await scope.ServiceProvider.GetRequiredService<IAuditService>().WriteAsync(
                    "response", "response.command.delivered",
                    $"Команда {ResponseDispatcher.DescribeAction(command.Action)} доставлена агенту " +
                    $"{agent.AgentId} из очереди",
                    target: command.CommandUid, actor: "auto-response", severity: "info",
                    details: new { action = command.Action.ToString(), agent = agent.AgentId }, ct: ct);

                _logger.LogInformation(
                    "Команда {CommandId} доставлена агенту {AgentId} из очереди",
                    command.CommandUid, agent.AgentId);
            }
        }

        // Изменения по просроченным командам сохраняем всегда.
        await db.SaveChangesAsync(ct);

        return delivered;
    }

    /// <summary>
    /// Восстанавливает запрос по записи команды из базы.
    /// Нужно, чтобы повторно использовать проверки диспетчера.
    /// </summary>
    private static ResponseRequest BuildRequest(ResponseCommand command) =>
        new(
            AgentDbId: command.AgentId ?? 0,
            Action: command.Action,
            TargetSummary: command.TargetSummary,
            Parameters: ResponseDispatcher.ParseParameters(command),
            IssuedBy: command.IssuedBy,
            IncidentId: command.IncidentId,
            Automatic: command.Automatic,
            RequiresApproval: command.RequiresApproval,
            TimeoutSecs: command.TimeoutSecs);
}
