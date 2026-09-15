using Microsoft.EntityFrameworkCore;
using Alyvion.Core.Data.Models;

namespace Alyvion.Core.Data;

public class AlyvionDbContext : DbContext
{
    public AlyvionDbContext(DbContextOptions<AlyvionDbContext> options) : base(options) { }

    // --- Ядро мониторинга ----------------------------------------------------
    public DbSet<Agent> Agents => Set<Agent>();
    public DbSet<ProcessRecord> ProcessRecords => Set<ProcessRecord>();
    public DbSet<SecurityEvent> Events => Set<SecurityEvent>();

    // --- Обнаружение и реагирование -----------------------------------------
    public DbSet<Incident> Incidents => Set<Incident>();
    public DbSet<IncidentTimelineEntry> IncidentTimeline => Set<IncidentTimelineEntry>();
    public DbSet<Rule> Rules => Set<Rule>();
    public DbSet<ResponseCommand> ResponseCommands => Set<ResponseCommand>();

    // --- Служебные -----------------------------------------------------------
    public DbSet<AuditEntry> AuditLog => Set<AuditEntry>();
    public DbSet<Operator> Operators => Set<Operator>();

    protected override void OnModelCreating(ModelBuilder modelBuilder)
    {
        // ---------------------------------------------------------------------
        //  Agent
        // ---------------------------------------------------------------------
        modelBuilder.Entity<Agent>(e =>
        {
            e.HasIndex(a => a.AgentId).IsUnique();
            e.HasIndex(a => a.LastSeen);
            e.HasIndex(a => a.Status);

            e.Property(a => a.AgentId).HasMaxLength(128).IsRequired();
            e.Property(a => a.Hostname).HasMaxLength(256);
            e.Property(a => a.OsVersion).HasMaxLength(256);
            e.Property(a => a.KernelVersion).HasMaxLength(256);
            e.Property(a => a.Architecture).HasMaxLength(64);
            e.Property(a => a.AgentVersion).HasMaxLength(64);
            e.Property(a => a.IpAddresses).HasMaxLength(512);
            e.Property(a => a.Collectors).HasMaxLength(512);
            e.Property(a => a.Capabilities).HasMaxLength(512);
            e.Property(a => a.CertificateThumbprint).HasMaxLength(128);
            e.Property(a => a.Note).HasMaxLength(1024);

            e.Ignore(a => a.MemoryUsedPercent);
            e.Ignore(a => a.DiskUsedPercent);
            e.Ignore(a => a.CapabilityList);
            e.Ignore(a => a.CollectorList);
            e.Ignore(a => a.IpList);
        });

        // ---------------------------------------------------------------------
        //  ProcessRecord — «последний известный снимок» процессов узла
        // ---------------------------------------------------------------------
        modelBuilder.Entity<ProcessRecord>(e =>
        {
            e.HasOne(p => p.Agent)
                .WithMany(a => a.Processes)
                .HasForeignKey(p => p.AgentId)
                .OnDelete(DeleteBehavior.Cascade);

            e.HasIndex(p => p.AgentId);
            e.HasIndex(p => new { p.AgentId, p.Pid });

            e.Property(p => p.Name).HasMaxLength(512);
            e.Property(p => p.ExePath).HasMaxLength(1024);
            e.Property(p => p.CommandLine).HasMaxLength(2048);
            e.Property(p => p.User).HasMaxLength(256);
            e.Property(p => p.Status).HasMaxLength(64);
        });

        // ---------------------------------------------------------------------
        //  SecurityEvent — нормализованные события
        // ---------------------------------------------------------------------
        modelBuilder.Entity<SecurityEvent>(e =>
        {
            // Уникальный идентификатор события от агента — защита от дублей
            // при повторной отправке (at-least-once доставка в gRPC-потоке).
            e.HasIndex(ev => ev.EventUid).IsUnique();

            // Основной индекс для ленты событий: свежие сверху.
            e.HasIndex(ev => ev.Timestamp).IsDescending();
            e.HasIndex(ev => new { ev.AgentId, ev.Timestamp });
            e.HasIndex(ev => new { ev.Severity, ev.Timestamp });
            e.HasIndex(ev => new { ev.Category, ev.Timestamp });

            e.HasOne(ev => ev.Agent)
                .WithMany(a => a.Events)
                .HasForeignKey(ev => ev.AgentId)
                .OnDelete(DeleteBehavior.SetNull);

            e.Property(ev => ev.EventUid).HasMaxLength(64).IsRequired();
            e.Property(ev => ev.AgentName).HasMaxLength(256);
            e.Property(ev => ev.Source).HasMaxLength(64);
            e.Property(ev => ev.Category).HasMaxLength(64);
            e.Property(ev => ev.Action).HasMaxLength(128);
            e.Property(ev => ev.Outcome).HasMaxLength(32);
            e.Property(ev => ev.Message).HasMaxLength(2048);
            e.Property(ev => ev.User).HasMaxLength(256);
            e.Property(ev => ev.SourceIp).HasMaxLength(64);
            e.Property(ev => ev.DestIp).HasMaxLength(64);
            e.Property(ev => ev.ProcessName).HasMaxLength(512);
        });

        // ---------------------------------------------------------------------
        //  Incident
        // ---------------------------------------------------------------------
        modelBuilder.Entity<Incident>(e =>
        {
            e.HasIndex(i => i.Number).IsUnique();
            e.HasIndex(i => i.CreatedAt).IsDescending();
            e.HasIndex(i => i.Status);
            e.HasIndex(i => i.Priority);

            e.HasOne(i => i.Agent)
                .WithMany(a => a.Incidents)
                .HasForeignKey(i => i.AgentId)
                .OnDelete(DeleteBehavior.SetNull);

            e.HasOne(i => i.Rule)
                .WithMany()
                .HasForeignKey(i => i.RuleId)
                .OnDelete(DeleteBehavior.SetNull);

            e.Property(i => i.Number).HasMaxLength(32).IsRequired();
            e.Property(i => i.Title).HasMaxLength(512);
            e.Property(i => i.Description).HasMaxLength(4096);
            e.Property(i => i.AgentName).HasMaxLength(256);
            e.Property(i => i.RuleName).HasMaxLength(256);
            e.Property(i => i.MitreTechnique).HasMaxLength(32);
            e.Property(i => i.Tags).HasMaxLength(512);
            e.Property(i => i.AssignedTo).HasMaxLength(128);

            e.Ignore(i => i.TagList);
        });

        // ---------------------------------------------------------------------
        //  IncidentTimelineEntry
        // ---------------------------------------------------------------------
        modelBuilder.Entity<IncidentTimelineEntry>(e =>
        {
            e.HasOne(t => t.Incident)
                .WithMany(i => i.Timeline)
                .HasForeignKey(t => t.IncidentId)
                .OnDelete(DeleteBehavior.Cascade);

            e.HasIndex(t => new { t.IncidentId, t.Timestamp });

            e.Property(t => t.Kind).HasMaxLength(32);
            e.Property(t => t.Message).HasMaxLength(2048);
            e.Property(t => t.Author).HasMaxLength(128);
        });

        // ---------------------------------------------------------------------
        //  Rule
        // ---------------------------------------------------------------------
        modelBuilder.Entity<Rule>(e =>
        {
            e.HasIndex(r => r.Code).IsUnique();
            e.HasIndex(r => r.Enabled);

            e.Property(r => r.Code).HasMaxLength(128).IsRequired();
            e.Property(r => r.Name).HasMaxLength(256);
            e.Property(r => r.Description).HasMaxLength(2048);
            e.Property(r => r.Category).HasMaxLength(64);
            e.Property(r => r.Condition).HasMaxLength(1024);
            e.Property(r => r.MitreTechnique).HasMaxLength(32);
        });

        // ---------------------------------------------------------------------
        //  ResponseCommand
        // ---------------------------------------------------------------------
        modelBuilder.Entity<ResponseCommand>(e =>
        {
            e.HasIndex(c => c.CommandUid).IsUnique();
            e.HasIndex(c => c.IssuedAt).IsDescending();
            e.HasIndex(c => c.Status);

            e.HasOne(c => c.Agent)
                .WithMany(a => a.Commands)
                .HasForeignKey(c => c.AgentId)
                .OnDelete(DeleteBehavior.SetNull);

            e.HasOne(c => c.Incident)
                .WithMany(i => i.Commands)
                .HasForeignKey(c => c.IncidentId)
                .OnDelete(DeleteBehavior.SetNull);

            e.Property(c => c.CommandUid).HasMaxLength(64).IsRequired();
            e.Property(c => c.AgentName).HasMaxLength(256);
            e.Property(c => c.TargetSummary).HasMaxLength(512);
            e.Property(c => c.IssuedBy).HasMaxLength(128);
            e.Property(c => c.ApprovedBy).HasMaxLength(128);
            e.Property(c => c.ResultMessage).HasMaxLength(2048);
        });

        // ---------------------------------------------------------------------
        //  AuditEntry
        // ---------------------------------------------------------------------
        modelBuilder.Entity<AuditEntry>(e =>
        {
            e.HasIndex(a => a.Timestamp).IsDescending();
            e.HasIndex(a => a.Category);

            e.Property(a => a.Actor).HasMaxLength(128);
            e.Property(a => a.Category).HasMaxLength(64);
            e.Property(a => a.Action).HasMaxLength(128);
            e.Property(a => a.Target).HasMaxLength(256);
            e.Property(a => a.Message).HasMaxLength(2048);
            e.Property(a => a.Severity).HasMaxLength(32);
            e.Property(a => a.SourceIp).HasMaxLength(64);
        });

        // ---------------------------------------------------------------------
        //  Operator
        // ---------------------------------------------------------------------
        modelBuilder.Entity<Operator>(e =>
        {
            e.HasIndex(o => o.Username).IsUnique();
            e.Property(o => o.Username).HasMaxLength(128).IsRequired();
            e.Property(o => o.DisplayName).HasMaxLength(256);
            e.Property(o => o.Role).HasMaxLength(64);
        });
    }
}
