namespace Alyvion.Core.Data.Models;

/// <summary>
/// Зарегистрированный на Core агент (конечный узел, на котором работает
/// сборщик событий Alyvion Agent).
/// </summary>
public class Agent
{
    public int Id { get; set; }

    /// <summary>Стабильный идентификатор узла, приходит от агента.</summary>
    public string AgentId { get; set; } = string.Empty;

    public string Hostname { get; set; } = string.Empty;

    public OsFamily OsFamily { get; set; } = OsFamily.Unknown;

    /// <summary>Человекочитаемая версия ОС, напр. "Fedora Linux 44".</summary>
    public string OsVersion { get; set; } = string.Empty;

    public string KernelVersion { get; set; } = string.Empty;
    public string Architecture { get; set; } = string.Empty;
    public string AgentVersion { get; set; } = string.Empty;

    /// <summary>IP-адреса узла через запятую.</summary>
    public string IpAddresses { get; set; } = string.Empty;

    /// <summary>Источники событий, активные у агента (journald, auth.log, ...).</summary>
    public string Collectors { get; set; } = string.Empty;

    /// <summary>
    /// Действия реагирования, которые агент объявил поддерживаемыми.
    /// Core не имеет права отправить действие вне этого списка.
    /// </summary>
    public string Capabilities { get; set; } = string.Empty;

    // --- Состояние связи -----------------------------------------------------

    public AgentStatus Status { get; set; } = AgentStatus.Offline;

    public DateTime FirstSeen { get; set; }
    public DateTime LastSeen { get; set; }
    public DateTime? BootTime { get; set; }

    /// <summary>Время последнего полученного снимка телеметрии.</summary>
    public DateTime? LastTelemetryAt { get; set; }

    public long UptimeSecs { get; set; }

    // --- Идентичность --------------------------------------------------------

    /// <summary>Отпечаток (thumbprint) клиентского сертификата агента.</summary>
    public string? CertificateThumbprint { get; set; }

    public DateTime? CertificateIssuedAt { get; set; }
    public DateTime? CertificateExpiresAt { get; set; }
    public bool CertificateRevoked { get; set; }

    // --- Последний снимок ресурсов ------------------------------------------

    public double CpuUsagePercent { get; set; }
    public int CpuCores { get; set; }
    public double LoadAvg1 { get; set; }
    public double LoadAvg5 { get; set; }
    public double LoadAvg15 { get; set; }

    public long MemoryTotalKb { get; set; }
    public long MemoryUsedKb { get; set; }
    public long SwapTotalKb { get; set; }
    public long SwapUsedKb { get; set; }

    public long DiskTotalKb { get; set; }
    public long DiskUsedKb { get; set; }

    public long NetRxKb { get; set; }
    public long NetTxKb { get; set; }

    public int ProcessCount { get; set; }

    /// <summary>Заметка оператора об узле.</summary>
    public string? Note { get; set; }

    /// <summary>
    /// Демонстрационный узел, созданный сидером (а не реально подключившийся агент).
    /// В интерфейсе помечается явным образом, чтобы демо-данные нельзя было
    /// спутать с настоящей телеметрией.
    /// </summary>
    public bool IsDemo { get; set; }

    // --- Навигация -----------------------------------------------------------

    public ICollection<ProcessRecord> Processes { get; set; } = new List<ProcessRecord>();
    public ICollection<SecurityEvent> Events { get; set; } = new List<SecurityEvent>();
    public ICollection<Incident> Incidents { get; set; } = new List<Incident>();
    public ICollection<ResponseCommand> Commands { get; set; } = new List<ResponseCommand>();

    // --- Вычисляемые (не отображаются в БД) ---------------------------------

    public double MemoryUsedPercent =>
        MemoryTotalKb > 0 ? (double)MemoryUsedKb / MemoryTotalKb * 100.0 : 0;

    public double DiskUsedPercent =>
        DiskTotalKb > 0 ? (double)DiskUsedKb / DiskTotalKb * 100.0 : 0;

    public IReadOnlyList<string> CapabilityList =>
        string.IsNullOrWhiteSpace(Capabilities)
            ? Array.Empty<string>()
            : Capabilities.Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);

    public IReadOnlyList<string> CollectorList =>
        string.IsNullOrWhiteSpace(Collectors)
            ? Array.Empty<string>()
            : Collectors.Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);

    public IReadOnlyList<string> IpList =>
        string.IsNullOrWhiteSpace(IpAddresses)
            ? Array.Empty<string>()
            : IpAddresses.Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
}
