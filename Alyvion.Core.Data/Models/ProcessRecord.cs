namespace Alyvion.Core.Data.Models;

public class ProcessRecord
{
    public int Id { get; set; }
    public int AgentId { get; set; }
    public Agent? Agent { get; set; }

    public uint Pid { get; set; }
    public string Name { get; set; } = string.Empty;
    public string ExePath { get; set; } = string.Empty;
    public double CpuUsage { get; set; }
    public ulong MemoryKb { get; set; }
}
