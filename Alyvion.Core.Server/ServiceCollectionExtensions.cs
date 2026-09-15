using Alyvion.Core.Data;
using Alyvion.Core.Server.Configuration;
using Alyvion.Core.Server.Hosting;
using Alyvion.Core.Server.Services;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Options;

namespace Alyvion.Core.Server;

/// <summary>Регистрация всех служб Core в DI-контейнере.</summary>
public static class ServiceCollectionExtensions
{
    /// <summary>
    /// Подключает хранилище, приём данных от агентов и службы Core.
    /// Используется и gRPC-сервером (EventCollector), и Web-консолью: они
    /// работают с одной базой и одной бизнес-логикой.
    /// </summary>
    public static IServiceCollection AddAlyvionCore(
        this IServiceCollection services,
        IConfiguration configuration,
        IHostEnvironment environment)
    {
        services.Configure<AlyvionOptions>(configuration.GetSection(AlyvionOptions.SectionName));

        var connectionString = ResolveConnectionString(configuration, environment);

        services.AddDbContext<AlyvionDbContext>(options => options.UseSqlite(connectionString));

        // Реестр подключений — разделяемое состояние процесса Core.
        services.AddSingleton<AgentConnectionRegistry>();

        // Приём данных и диспетчер реагирования создаются на каждый запрос:
        // оба работают с DbContext, который не должен жить долго.
        services.AddScoped<IngestionService>();
        services.AddScoped<IAuditService, AuditService>();
        services.AddScoped<ResponseDispatcher>();

        services.AddHostedService<AgentStatusMonitor>();

        return services;
    }

    /// <summary>
    /// Приводит строку подключения к абсолютному пути к общей базе данных.
    ///
    /// Зачем: gRPC-сервер (EventCollector) и Web-консоль — РАЗНЫЕ процессы
    /// с разными рабочими каталогами, но им нужна ОДНА база. Поэтому путь
    /// с относительным именем файла разрешается от корня решения, а не от
    /// каталога конкретного приложения.
    /// </summary>
    public static string ResolveConnectionString(IConfiguration configuration, IHostEnvironment environment)
    {
        const string prefix = "Data Source=";

        var connectionString = configuration.GetConnectionString("Alyvion") ?? "Data Source=alyvion.db";

        var index = connectionString.IndexOf(prefix, StringComparison.OrdinalIgnoreCase);
        if (index < 0) return connectionString;

        var fileName = connectionString[(index + prefix.Length)..].Split(';')[0].Trim();
        if (string.IsNullOrEmpty(fileName)) return connectionString;

        // Абсолютный путь — используем как есть.
        if (Path.IsPathRooted(fileName)) return connectionString;

        var root = FindSolutionRoot(environment.ContentRootPath)
                   ?? environment.ContentRootPath;

        var dataDirectory = Path.Combine(root, "data");
        Directory.CreateDirectory(dataDirectory);

        var absolute = Path.Combine(dataDirectory, Path.GetFileName(fileName));

        return $"{prefix}{absolute}";
    }

    /// <summary>Поднимается вверх по каталогам в поисках файла решения.</summary>
    private static string? FindSolutionRoot(string startDirectory)
    {
        var directory = new DirectoryInfo(startDirectory);

        while (directory is not null)
        {
            if (directory.EnumerateFiles("AlyvionCore.sln").Any())
                return directory.FullName;

            directory = directory.Parent;
        }

        return null;
    }
}

/// <summary>
/// Применение миграций и первичное наполнение базы.
/// Вызывается при старте и gRPC-сервера, и Web-консоли: миграции идемпотентны,
/// а наполнение выполняется ровно один раз (проверяется наличие правил).
/// </summary>
public static class DatabaseInitializer
{
    public static async Task InitializeAsync(IServiceProvider services, ILogger logger, CancellationToken ct = default)
    {
        using var scope = services.CreateScope();
        var db = scope.ServiceProvider.GetRequiredService<AlyvionDbContext>();
        var options = scope.ServiceProvider.GetRequiredService<IOptions<AlyvionOptions>>().Value;

        if (options.AutoMigrate)
        {
            try
            {
                await db.Database.MigrateAsync(ct);
                logger.LogInformation("Миграции базы данных применены");
            }
            catch (Exception ex)
            {
                logger.LogError(ex, "Не удалось применить миграции базы данных");
                throw;
            }
        }

        // Наполнение базы демонстрационными данными УДАЛЕНО намеренно.
        //
        // Инциденты, правила обнаружения и команды реагирования в прототипе
        // никем не вычисляются, поэтому показывать их как результат работы
        // системы было бы подлогом: интерфейс выглядел бы работающим там,
        // где ничего не происходит.
        //
        // Теперь база наполняется ТОЛЬКО реальными данными от агентов:
        // узлы, телеметрия, процессы и события информационной безопасности.
        // Разделы, ожидающие движков анализа, показывают пустое состояние
        // с пояснением, что подсистема в разработке.
    }
}
