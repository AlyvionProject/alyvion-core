using Alyvion.Core.Data;
using Alyvion.Core.EventCollector.Services;
using Microsoft.EntityFrameworkCore;

var builder = WebApplication.CreateBuilder(args);

builder.Services.AddGrpc();
builder.Services.AddDbContext<AlyvionDbContext>(options =>
    options.UseSqlite(builder.Configuration.GetConnectionString("Alyvion")));

builder.WebHost.ConfigureKestrel(options =>
{
    options.ListenAnyIP(5050, o =>
        o.Protocols = Microsoft.AspNetCore.Server.Kestrel.Core.HttpProtocols.Http2);
});

var app = builder.Build();

app.MapGrpcService<EventCollectorService>();
app.MapGet("/", () => "Alyvion EventCollector работает");

app.Run();
