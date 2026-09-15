using System.Collections.Concurrent;

namespace Alyvion.Core.Server.Services;

/// <summary>
/// Реестр активных подключений агентов (в памяти процесса Core).
///
/// Агент подключается к Core ОДНИМ двунаправленным gRPC-потоком и держит его
/// открытым. Через этот поток Core может в любой момент отправить агенту
/// команду реагирования, даже если агент находится за NAT.
///
/// Записи живут только в оперативной памяти: после перезапуска Core агенты
/// переподключаются самостоятельно.
/// </summary>
public class AgentConnectionRegistry
{
    /// <summary>Очередь исходящих сообщений конкретного подключения.</summary>
    public sealed class Connection : IAsyncDisposable
    {
        private readonly CancellationTokenSource _cts = new();

        public Connection(string connectionId, string agentId)
        {
            ConnectionId = connectionId;
            AgentId = agentId;
        }

        public string ConnectionId { get; }

        /// <summary>Идентификатор агента. Уточняется после AgentHello.</summary>
        public string AgentId { get; set; }

        public DateTime ConnectedAt { get; } = DateTime.UtcNow;
        public DateTime LastActivityAt { get; set; } = DateTime.UtcNow;

        /// <summary>Версия протокола/агента, полученная при регистрации.</summary>
        public string AgentVersion { get; set; } = string.Empty;

        public IReadOnlyList<string> Capabilities { get; set; } = Array.Empty<string>();

        public bool HandshakeCompleted { get; set; }

        public CancellationToken Token => _cts.Token;

        /// <summary>
        /// Очередь Core -> Agent. Ограничена по ёмкости: если агент не
        /// разбирает сообщения, мы не копим их бесконечно.
        /// </summary>
        public System.Threading.Channels.Channel<Alyvion.Core.Grpc.CoreMessage> Outbound { get; } =
            System.Threading.Channels.Channel.CreateBounded<Alyvion.Core.Grpc.CoreMessage>(
                new System.Threading.Channels.BoundedChannelOptions(64)
                {
                    FullMode = System.Threading.Channels.BoundedChannelFullMode.DropOldest,
                    SingleReader = true,
                    SingleWriter = false
                });

        public ValueTask DisposeAsync()
        {
            _cts.Cancel();
            _cts.Dispose();
            return ValueTask.CompletedTask;
        }
    }

    private readonly ConcurrentDictionary<string, Connection> _byConnection = new(StringComparer.Ordinal);
    private readonly ConcurrentDictionary<string, string> _agentToConnection = new(StringComparer.Ordinal);

    public int Count => _byConnection.Count;

    public Connection Register(string connectionId)
    {
        var connection = new Connection(connectionId, string.Empty);
        _byConnection[connectionId] = connection;
        return connection;
    }

    /// <summary>Привязывает подключение к агенту после успешного AgentHello.</summary>
    public void BindToAgent(Connection connection, string agentId)
    {
        connection.AgentId = agentId;

        // Вытесняем предыдущее подключение того же агента: узел переподключился
        // (например, после перезапуска агента или обрыва сети).
        if (_agentToConnection.TryGetValue(agentId, out var previousId) &&
            previousId != connection.ConnectionId &&
            _byConnection.TryGetValue(previousId, out var previous))
        {
            previous.Outbound.Writer.TryComplete();
            _ = previous.DisposeAsync();
            _byConnection.TryRemove(previousId, out _);
        }

        _agentToConnection[agentId] = connection.ConnectionId;
    }

    public void Unregister(Connection connection)
    {
        _byConnection.TryRemove(connection.ConnectionId, out _);

        if (!string.IsNullOrEmpty(connection.AgentId) &&
            _agentToConnection.TryGetValue(connection.AgentId, out var currentId) &&
            currentId == connection.ConnectionId)
        {
            _agentToConnection.TryRemove(connection.AgentId, out _);
        }
    }

    public IEnumerable<Connection> All => _byConnection.Values;

    public bool IsOnline(string agentId) =>
        !string.IsNullOrEmpty(agentId) &&
        _agentToConnection.TryGetValue(agentId, out var connId) &&
        _byConnection.ContainsKey(connId);

    public Connection? FindByAgent(string agentId)
    {
        if (string.IsNullOrEmpty(agentId)) return null;
        return _agentToConnection.TryGetValue(agentId, out var connId) &&
               _byConnection.TryGetValue(connId, out var conn)
            ? conn
            : null;
    }
}
