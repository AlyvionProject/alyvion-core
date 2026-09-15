using Alyvion.Core.Server.Services;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;

namespace Alyvion.Core.Server.Hosting;

/// <summary>
/// Фоновая служба Core: периодически пересчитывает состояние связи агентов.
///
/// Нужна потому, что при аварийном завершении агента Core не получает
/// уведомления о разрыве — TCP-соединение может «висеть» до тайм-аута.
/// Поэтому состояние определяется по времени последней активности.
/// </summary>
public class AgentStatusMonitor : BackgroundService
{
    private static readonly TimeSpan Interval = TimeSpan.FromSeconds(10);

    private readonly IServiceScopeFactory _scopeFactory;
    private readonly ILogger<AgentStatusMonitor> _logger;

    public AgentStatusMonitor(IServiceScopeFactory scopeFactory, ILogger<AgentStatusMonitor> logger)
    {
        _scopeFactory = scopeFactory;
        _logger = logger;
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        _logger.LogInformation("Служба контроля состояния агентов запущена (интервал {Interval})", Interval);

        // Небольшая задержка на старте, чтобы БД успела примениться.
        try { await Task.Delay(TimeSpan.FromSeconds(5), stoppingToken); }
        catch (OperationCanceledException) { return; }

        while (!stoppingToken.IsCancellationRequested)
        {
            try
            {
                using var scope = _scopeFactory.CreateScope();
                var ingestion = scope.ServiceProvider.GetRequiredService<IngestionService>();
                await ingestion.UpdateAgentStatusesAsync(stoppingToken);
            }
            catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested)
            {
                break;
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Ошибка при пересчёте состояния агентов");
            }

            try { await Task.Delay(Interval, stoppingToken); }
            catch (OperationCanceledException) { break; }
        }

        _logger.LogInformation("Служба контроля состояния агентов остановлена");
    }
}
