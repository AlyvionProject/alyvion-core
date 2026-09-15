namespace Alyvion.Core.Data.Models;

/// <summary>Семейство операционной системы узла.</summary>
public enum OsFamily
{
    Unknown = 0,
    Linux = 1,
    Windows = 2,
    Database = 3
}

/// <summary>Текущее состояние агента с точки зрения Core.</summary>
public enum AgentStatus
{
    /// <summary>Не выходил на связь дольше порога offline.</summary>
    Offline = 0,
    Online = 1,
    /// <summary>Давно не выходил на связь, но ещё не признан потерянным.</summary>
    Degraded = 2,
    /// <summary>Оператор отозвал сертификат / приостановил агента.</summary>
    Revoked = 3
}

public enum EventSeverity
{
    Info = 0,
    Low = 1,
    Medium = 2,
    High = 3,
    Critical = 4
}

public enum IncidentStatus
{
    New = 0,
    Investigating = 1,
    Contained = 2,
    Resolved = 3,
    FalsePositive = 4
}

public enum IncidentPriority
{
    Low = 0,
    Medium = 1,
    High = 2,
    Critical = 3
}

public enum ResponseActionType
{
    Unspecified = 0,
    BlockIp = 1,
    UnblockIp = 2,
    KillProcess = 3,
    DisableUser = 4,
    EnableUser = 5,
    IsolateHost = 6,
    ReleaseHost = 7,
    CollectForensics = 8,
    QuarantineFile = 9,
    PingAction = 10
}

public enum ResponseCommandStatus
{
    Pending = 0,
    Sent = 1,
    Succeeded = 2,
    Failed = 3,
    Rejected = 4,
    TimedOut = 5,
    Cancelled = 6
}
