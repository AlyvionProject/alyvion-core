using Alyvion.Core.Grpc;
using Alyvion.Core.Server.Configuration;
using Alyvion.Core.Server.Services;
using Grpc.Core;
using Microsoft.AspNetCore.Http;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Options;

namespace Alyvion.Core.Server.Gateway;

/// <summary>
/// Единственная точка входа для агентов.
///
/// Каждый агент открывает ОДИН долгоживущий двунаправленный поток:
///   Agent -> Core : hello, heartbeat, телеметрия, события, результаты команд
///   Core  -> Agent: подтверждение подключения, команды реагирования, ping
///
/// Долгоживущий поток выбран намеренно вместо периодических унарных вызовов:
///  1) Core может инициировать реагирование в любой момент, не дожидаясь
///     следующего опроса (важно для времени реакции);
///  2) агент может работать за NAT и не иметь входящих портов;
///  3) наличие живой сессии — естественный и точный индикатор «агент на связи».
/// </summary>
public class AgentGatewayService : AlyvionCore.AlyvionCoreBase
{
    private readonly IngestionService _ingestion;
    private readonly AgentConnectionRegistry _registry;
    private readonly ResponseDispatcher _dispatcher;
    private readonly AlyvionOptions _options;
    private readonly ILogger<AgentGatewayService> _logger;

    public AgentGatewayService(
        IngestionService ingestion,
        AgentConnectionRegistry registry,
        ResponseDispatcher dispatcher,
        IOptions<AlyvionOptions> options,
        ILogger<AgentGatewayService> logger)
    {
        _ingestion = ingestion;
        _registry = registry;
        _dispatcher = dispatcher;
        _options = options.Value;
        _logger = logger;
    }

    public override async Task OpenChannel(
        IAsyncStreamReader<AgentMessage> requestStream,
        IServerStreamWriter<CoreMessage> responseStream,
        ServerCallContext context)
    {
        var connectionId = Guid.NewGuid().ToString("N");
        var connection = _registry.Register(connectionId);

        // Идентификатор агента неизвестен до AgentHello. Это влияет только на
        // журналирование: все обращения к БД идут через собственные scope.
        var displayId = connectionId[..8];

        _logger.LogInformation("Открыт канал {ConnectionId} (удалённый узел {Peer})",
            displayId, context.Peer);

        // Заголовки ответа отправляются сразу, не дожидаясь первого
        // сообщения от агента.
        //
        // Причина: вызов двунаправленного потока на стороне клиента
        // завершается только после получения заголовков ответа. Клиент
        // должен поставить регистрацию в очередь ДО открытия потока,
        // но если он этого не сделает, без принудительной отправки
        // заголовков обе стороны будут ждать вечно.
        await context.WriteResponseHeadersAsync(new Metadata());

        // Отправка сообщений из очереди в поток клиента.
        var writerTask = WriteLoopAsync(connection, responseStream, context.CancellationToken);

        try
        {
            await foreach (var message in requestStream.ReadAllAsync(context.CancellationToken))
            {
                connection.LastActivityAt = DateTime.UtcNow;
                await HandleMessageAsync(connection, message, context);
                displayId = connection.AgentId.Length > 0 ? connection.AgentId : displayId;
            }
        }
        catch (OperationCanceledException)
        {
            // Штатное завершение: клиент закрыл поток.
        }
        catch (IOException ex)
        {
            _logger.LogWarning("Канал {ConnectionId} разорван: {Message}", displayId, ex.Message);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Ошибка обработки канала {ConnectionId}", displayId);
        }
        finally
        {
            connection.Outbound.Writer.TryComplete();
            _registry.Unregister(connection);
            await connection.DisposeAsync();

            try { await writerTask; } catch { /* поток уже закрыт */ }

            _logger.LogInformation("Канал {ConnectionId} закрыт", displayId);
        }
    }

    /// <summary>Перекладывает сообщения из очереди подключения в gRPC-поток.</summary>
    private static async Task WriteLoopAsync(
        AgentConnectionRegistry.Connection connection,
        IServerStreamWriter<CoreMessage> responseStream,
        CancellationToken ct)
    {
        try
        {
            await foreach (var message in connection.Outbound.Reader.ReadAllAsync(ct))
            {
                await responseStream.WriteAsync(message, ct);
            }
        }
        catch (OperationCanceledException) { }
        catch (IOException) { }
        catch (InvalidOperationException) { }
    }

    private async Task HandleMessageAsync(
        AgentConnectionRegistry.Connection connection,
        AgentMessage message,
        ServerCallContext context)
    {
        var ct = context.CancellationToken;

        switch (message.PayloadCase)
        {
            // ---------------------------------------------------------------
            //  Регистрация
            // ---------------------------------------------------------------
            case AgentMessage.PayloadOneofCase.Hello:
            {
                var hello = message.Hello;

                // Каждая обработка получает собственный DI-scope: соединение
                // живёт долго, а DbContext должен быть короткоживущим.
                using var scope = context.GetHttpContext().RequestServices.CreateScope();
                var ingestion = scope.ServiceProvider.GetRequiredService<IngestionService>();

                var (agent, accepted, reason) = await ingestion.RegisterAgentAsync(hello, ct);

                if (accepted)
                {
                    _registry.BindToAgent(connection, agent.AgentId);
                    connection.HandshakeCompleted = true;
                    connection.AgentVersion = hello.AgentVersion;
                    connection.Capabilities = hello.Capabilities.Select(c => c.ToString()).ToList();
                }

                await connection.Outbound.Writer.WriteAsync(new CoreMessage
                {
                    HelloAck = new AgentHelloAck
                    {
                        Accepted = accepted,
                        ServerVersion = "alyvion-core/0.2",
                        Message = accepted
                            ? $"Core принял агент {agent.AgentId}. Заданий реагирования: {hello.Capabilities.Count}."
                            : reason,
                        TelemetryIntervalSecs = _options.TelemetryIntervalSecs,
                        HeartbeatIntervalSecs = _options.HeartbeatIntervalSecs,
                        AllowResponseActions = _options.AllowResponseActions
                    }
                }, ct);

                _logger.LogInformation("Регистрация агента {AgentId}: {Result}",
                    hello.AgentId, accepted ? "принята" : $"отклонена ({reason})");
                break;
            }

            // ---------------------------------------------------------------
            //  Heartbeat
            // ---------------------------------------------------------------
            case AgentMessage.PayloadOneofCase.Heartbeat:
            {
                if (!connection.HandshakeCompleted) break;

                using var scope = context.GetHttpContext().RequestServices.CreateScope();
                var ingestion = scope.ServiceProvider.GetRequiredService<IngestionService>();
                await ingestion.TouchHeartbeatAsync(connection.AgentId, message.Heartbeat, ct);
                break;
            }

            // ---------------------------------------------------------------
            //  Телеметрия
            // ---------------------------------------------------------------
            case AgentMessage.PayloadOneofCase.Telemetry:
            {
                if (!connection.HandshakeCompleted) break;

                using var scope = context.GetHttpContext().RequestServices.CreateScope();
                var ingestion = scope.ServiceProvider.GetRequiredService<IngestionService>();
                await ingestion.IngestTelemetryAsync(connection.AgentId, message.Telemetry, ct);
                break;
            }

            // ---------------------------------------------------------------
            //  События безопасности
            // ---------------------------------------------------------------
            case AgentMessage.PayloadOneofCase.Events:
            {
                if (!connection.HandshakeCompleted) break;

                using var scope = context.GetHttpContext().RequestServices.CreateScope();
                var ingestion = scope.ServiceProvider.GetRequiredService<IngestionService>();
                var accepted = await ingestion.IngestEventsAsync(connection.AgentId, message.Events, ct);

                await connection.Outbound.Writer.WriteAsync(new CoreMessage
                {
                    Ack = new ServerAcknowledgement
                    {
                        Success = true,
                        AcceptedCount = (uint)accepted,
                        Message = $"Принято событий: {accepted}"
                    }
                }, ct);
                break;
            }

            // ---------------------------------------------------------------
            //  Результат выполнения команды реагирования
            // ---------------------------------------------------------------
            case AgentMessage.PayloadOneofCase.CommandResult:
            {
                if (!connection.HandshakeCompleted) break;

                using var scope = context.GetHttpContext().RequestServices.CreateScope();
                var ingestion = scope.ServiceProvider.GetRequiredService<IngestionService>();
                await ingestion.IngestCommandResultAsync(connection.AgentId, message.CommandResult, ct);
                break;
            }

            case AgentMessage.PayloadOneofCase.None:
            default:
                _logger.LogWarning("Получено пустое сообщение от {AgentId}", connection.AgentId);
                break;
        }
    }
}
