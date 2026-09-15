using Alyvion.Core.Data;
using Alyvion.Core.Data.Models;
using Microsoft.EntityFrameworkCore;

namespace Alyvion.Core.WebConsole.Ui;

/// <summary>
/// Определение состояния связи с узлами для консоли оператора.
///
/// Почему не реестр подключений. Реестр <c>AgentConnectionRegistry</c> хранит
/// живые каналы В ПАМЯТИ ПРОЦЕССА. Агенты подключаются к процессу приёма
/// данных (EventCollector), а консоль оператора — ДРУГОЙ процесс. Поэтому
/// в консоли этот реестр всегда пуст, и опираться на него нельзя:
/// узел, от которого только что пришла телеметрия, выглядел бы как offline.
///
/// Признак состояния связи хранится в базе (поле <c>Agent.Status</c>) и
/// обновляется службой контроля состояния в процессе приёма данных по
/// времени последнего контакта. Эту запись видят оба процесса, потому что
/// база у них общая, — значит, именно она и является достоверным источником.
/// </summary>
public static class OnlineStatus
{
    /// <summary>Узел на связи: приходит телеметрия или признак жизни.</summary>
    public static async Task<HashSet<string>> GetOnlineIdsAsync(
        AlyvionDbContext db, CancellationToken ct = default)
    {
        var ids = await db.Agents
            .Where(a => a.Status == AgentStatus.Online)
            .Select(a => a.AgentId)
            .ToListAsync(ct);

        return new HashSet<string>(ids, StringComparer.OrdinalIgnoreCase);
    }

    public static bool IsOnline(ISet<string> onlineIds, string? agentId) =>
        !string.IsNullOrEmpty(agentId) && onlineIds.Contains(agentId);
}
