using Alyvion.Core.Server;
using Alyvion.Core.Server.Gateway;
using Microsoft.AspNetCore.Server.Kestrel.Core;

var builder = WebApplication.CreateBuilder(args);

// ---------------------------------------------------------------------------
//  EventCollector — gRPC-сервер Core.
//
//  Роль в архитектуре: единственная точка, куда агенты отправляют данные.
//  Вся логика приёма живёт в библиотеке Alyvion.Core.Server, поэтому Web-консоль
//  использует ровно те же сервисы (проверка возможностей агента, реагирование).
// ---------------------------------------------------------------------------
builder.Services.AddAlyvionCore(builder.Configuration, builder.Environment);

// Доставка очереди реагирования — ТОЛЬКО здесь.
//
// Агенты подключаются к этому процессу, и лишь у него наполнен реестр
// подключений. В процессе консоли реестр всегда пуст, поэтому запускать
// там эту службу бессмысленно: она не смогла бы ничего отправить.
builder.Services.AddHostedService<Alyvion.Core.Server.Hosting.ResponseQueueDispatcher>();

builder.Services.AddGrpc(options =>
{
    // Пакет событий от узла с большим числом процессов может быть объёмным.
    options.MaxReceiveMessageSize = 16 * 1024 * 1024;
    options.MaxSendMessageSize = 4 * 1024 * 1024;
    // Подробные ошибки полезны при отладке взаимодействия с агентом.
    options.EnableDetailedErrors = builder.Environment.IsDevelopment();
});

// gRPC требует HTTP/2. Отдельный порт слушает h2c (без TLS):
// в этой конфигурации шифрование и взаимная аутентификация обеспечиваются
// на уровне транспорта (mTLS) при развёртывании; для учебного стенда
// используется незашифрованный HTTP/2 внутри доверенного сегмента.
builder.WebHost.ConfigureKestrel(options =>
{
    var grpcPort = builder.Configuration.GetValue("Alyvion:GrpcPort", 5050);

    options.ListenAnyIP(grpcPort, listen =>
    {
        listen.Protocols = HttpProtocols.Http2;
    });
});

var app = builder.Build();

// Миграции и демонстрационные данные — до начала приёма подключений.
await DatabaseInitializer.InitializeAsync(
    app.Services,
    app.Services.GetRequiredService<ILoggerFactory>().CreateLogger("Startup"));

app.MapGrpcService<AgentGatewayService>();

app.MapGet("/", () => Results.Json(new
{
    service = "Alyvion Core EventCollector",
    status = "работает",
    protocol = "gRPC (HTTP/2), единый двунаправленный поток на агента",
    contract = "proto/alyvion.proto",
    note = "Это gRPC-эндпоинт. Интерфейс оператора — в Alyvion.Core.WebConsole."
}));

app.Logger.LogInformation(
    "EventCollector запущен. gRPC-эндпоинт: http://0.0.0.0:{Port}",
    builder.Configuration.GetValue("Alyvion:GrpcPort", 5050));

app.Run();
