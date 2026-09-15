namespace Alyvion.Core.Data.Models;

/// <summary>
/// Процесс в последнем известном снимке узла.
/// Хранится «срез» (snapshot): при получении новой телеметрии
/// записи агента перезаписываются.
/// </summary>
public class ProcessRecord
{
    public int Id { get; set; }
    public int AgentId { get; set; }
    public Agent? Agent { get; set; }

    public uint Pid { get; set; }
    public uint Ppid { get; set; }
    public string Name { get; set; } = string.Empty;
    public string ExePath { get; set; } = string.Empty;
    public string CommandLine { get; set; } = string.Empty;
    public string User { get; set; } = string.Empty;
    public double CpuUsage { get; set; }
    public ulong MemoryKb { get; set; }

    /// <summary>Run | Sleep | Zombie | ...</summary>
    public string Status { get; set; } = string.Empty;

    public DateTime? StartTime { get; set; }

    /// <summary>Первый раз, когда Core увидел этот процесс.</summary>
    public DateTime FirstSeen { get; set; }
}
