using Microsoft.EntityFrameworkCore;
using Alyvion.Core.Data.Models;

namespace Alyvion.Core.Data;

public class AlyvionDbContext : DbContext
{
    public AlyvionDbContext(DbContextOptions<AlyvionDbContext> options) : base(options) { }

    public DbSet<Agent> Agents => Set<Agent>();
    public DbSet<ProcessRecord> ProcessRecords => Set<ProcessRecord>();

    protected override void OnModelCreating(ModelBuilder modelBuilder)
    {
        modelBuilder.Entity<Agent>()
            .HasIndex(a => a.AgentId)
            .IsUnique();

        modelBuilder.Entity<ProcessRecord>()
            .HasOne(p => p.Agent)
            .WithMany(a => a.Processes)
            .HasForeignKey(p => p.AgentId)
            .OnDelete(DeleteBehavior.Cascade);
    }
}
