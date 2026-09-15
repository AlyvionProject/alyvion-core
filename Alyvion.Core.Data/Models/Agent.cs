namespace Alyvion.Core.Data.Models;

public class Agent
{
    public int Id { get; set; }
    public string AgentId { get; set; } = string.Empty;
    public string Os { get; set; } = string.Empty;
    public DateTime FirstSeen { get; set; }
    public DateTime LastSeen { get; set; }

    public ICollection<ProcessRecord> Processes { get; set; } = new List<ProcessRecord>();
}
