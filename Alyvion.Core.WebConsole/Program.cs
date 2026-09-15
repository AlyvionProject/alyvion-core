using Alyvion.Core.Server;
using Alyvion.Core.WebConsole.Components;

var builder = WebApplication.CreateBuilder(args);

// ---------------------------------------------------------------------------
//  WebConsole — консоль оператора (Blazor Server).
//
//  Работает ВНУТРИ процесса Core и использует ту же библиотеку Alyvion.Core.Server,
//  что и gRPC-сервер EventCollector: одни модели, одна база, одна логика
//  реагирования. Отдельный слой REST API для этого не требуется — вызовы
//  к данным выполняются напрямую, без сетевой передачи.
//
//  Blazor Server выбран потому, что даёт интерактивный интерфейс с постоянным
//  соединением (обновление показателей без перезагрузки страницы) и при этом
//  не требует отдельного фронтенд-проекта и сборки JS.
// ---------------------------------------------------------------------------

builder.Services.AddRazorComponents()
    .AddInteractiveServerComponents();

// ---------------------------------------------------------------------------
//  Статические ресурсы при запуске собранной сборки.
//
//  Стили и скрипт Blazor (`_framework/blazor.web.js`) описываются
//  манифестом статических ресурсов, а не копируются в каталог сборки.
//  Средство запуска `dotnet run` подключает их само, а прямой запуск
//  (`dotnet Alyvion.Core.WebConsole.dll`) — нет.
//
//  Без вызова ниже консоль отдавала бы страницы без оформления: файл
//  стилей и скрипт Blazor отвечали бы 404, интерфейс не оживал, а в
//  журнал сыпались бы исключения FileNotFoundException. Именно так
//  работает запуск через scripts/run.sh.
//
//  Для опубликованного приложения манифеста нет, и подключение
//  ресурсов просто ничего не меняет.
// ---------------------------------------------------------------------------
builder.WebHost.UseStaticWebAssets();

builder.Services.AddAlyvionCore(builder.Configuration, builder.Environment);

// Консоль оператора работает со справочными данными, объём которых невелик.
// Отключаем отслеживание изменений там, где оно не нужно, — это ускоряет
// отрисовку длинных списков (события, процессы).
builder.Services.AddSignalR(options =>
{
    options.MaximumReceiveMessageSize = 512 * 1024;
});

var app = builder.Build();

if (!app.Environment.IsDevelopment())
{
    app.UseExceptionHandler("/Error", createScopeForErrors: true);
    app.UseHsts();
}

app.UseStatusCodePagesWithReExecute("/not-found", createScopeForStatusCodePages: true);

// Перенаправление на HTTPS отключено: стенд демонстрируется по HTTP,
// а защита канала агент—Core обеспечивается отдельно (gRPC + mTLS).

app.UseAntiforgery();

app.MapStaticAssets();

app.MapRazorComponents<App>()
    .AddInteractiveServerRenderMode();

// Миграции и демонстрационные данные — до открытия интерфейса.
await DatabaseInitializer.InitializeAsync(
    app.Services,
    app.Services.GetRequiredService<ILoggerFactory>().CreateLogger("Startup"));

var urls = app.Configuration["ASPNETCORE_URLS"] ?? "http://localhost:5080";
app.Logger.LogInformation("Консоль оператора Alyvion доступна по адресу: {Urls}", urls);

app.Run();
