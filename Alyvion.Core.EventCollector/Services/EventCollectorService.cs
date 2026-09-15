using Grpc.Core;
using Microsoft.EntityFrameworkCore;
using Alyvion;
using Alyvion.Core.Data;
using Alyvion.Core.Data.Models;

namespace Alyvion.Core.EventCollector.Services;

public class EventCollectorService : Alyvion.EventCollector.EventCollectorBase
{
    private readonly ILogger<EventCollectorService> _logger;
    private readonly AlyvionDbContext _db;

    public EventCollectorService(ILogger<EventCollectorService> logger, AlyvionDbContext db)
    {
        _logger = logger;
        _db = db;
    }

    public override async Task<EventAck> SendEvents(EventBatch request, ServerCallContext context)
    {
        var now = DateTime.UtcNow;

        var agent = await _db.Agents
            .Include(a => a.Processes)
            .FirstOrDefaultAsync(a => a.AgentId == request.AgentId);

        if (agent is null)
        {
            agent = new Agent
            {
                AgentId = request.AgentId,
                Os = request.Os,
                FirstSeen = now,
                LastSeen = now
            };
            _db.Agents.Add(agent);
        }
        else
        {
            agent.Os = request.Os;
            agent.LastSeen = now;
            // «последний снимок»: чистим старые процессы
            _db.ProcessRecords.RemoveRange(agent.Processes);
        }

        foreach (var p in request.Processes)
        {
            agent.Processes.Add(new ProcessRecord
            {
                Pid = p.Pid,
                Name = p.Name,
                ExePath = p.ExePath,
                CpuUsage = p.CpuUsage,
                MemoryKb = p.MemoryKb
            });
        }

        await _db.SaveChangesAsync();

        _logger.LogInformation(
            "Agent={AgentId} OS={Os}: сохранено {Count} процессов",
            request.AgentId, request.Os, request.Processes.Count);

        return new EventAck
        {
            Success = true,
            Message = $"Принято {request.Processes.Count} событий"
        };
    }
}
