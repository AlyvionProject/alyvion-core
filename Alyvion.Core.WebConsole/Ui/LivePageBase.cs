using Microsoft.AspNetCore.Components;
using Microsoft.Extensions.Logging;

namespace Alyvion.Core.WebConsole.Ui;

/// <summary>
/// Базовый компонент страницы с периодическим обновлением данных.
///
/// Зачем: консоль оператора должна показывать актуальное состояние узлов
/// и событий без ручного обновления страницы. Blazor Server держит постоянное
/// соединение с браузером, поэтому страница может перечитывать данные
/// по таймеру и перерисовывать только изменившиеся части.
///
/// Опрос сознательно выбран вместо push-уведомлений: он устойчив к потере
/// соединения, не требует дополнительной инфраструктуры и полностью
/// укладывается в рамки прототипа.
///
/// ВАЖНО про надёжность. Использовать System.Threading.Timer с асинхронным
/// обработчиком здесь нельзя: исключение из такого обработчика некому
/// перехватить, и оно завершает весь процесс Core. Поэтому цикл построен
/// на PeriodicTimer, все ошибки перехватываются, а отмена выполняется
/// в DisposeAsync с ожиданием завершения цикла.
/// </summary>
public abstract class LivePageBase : ComponentBase, IAsyncDisposable
{
    private CancellationTokenSource? _cts;
    private Task? _loop;
    private bool _loopStarted;

    /// <summary>Признак того, что компонент освобождён и обновляться не должен.</summary>
    protected bool IsDisposed { get; private set; }

    [Inject] protected ILogger<LivePageBase> BaseLogger { get; set; } = default!;

    /// <summary>Период обновления. По умолчанию 5 секунд.</summary>
    protected virtual TimeSpan RefreshInterval => TimeSpan.FromSeconds(5);

    /// <summary>
    /// Загружает данные страницы. Вызывается при инициализации и далее по таймеру.
    /// Реализация не обязана обрабатывать ошибки: их перехватывает базовый класс.
    /// </summary>
    protected abstract Task LoadAsync();

    protected override async Task OnInitializedAsync()
    {
        await SafeLoadAsync();
        StartRefreshLoop();
    }

    /// <summary>Запускает цикл обновления ровно один раз.</summary>
    protected void StartRefreshLoop()
    {
        if (IsDisposed || _loopStarted) return;

        _loopStarted = true;
        _cts = new CancellationTokenSource();
        _loop = RunRefreshLoopAsync(_cts.Token);
    }

    private async Task RunRefreshLoopAsync(CancellationToken ct)
    {
        using var timer = new PeriodicTimer(RefreshInterval);

        try
        {
            while (await timer.WaitForNextTickAsync(ct))
            {
                if (IsDisposed || ct.IsCancellationRequested) return;

                await SafeLoadAsync();
                await SafeStateHasChangedAsync();
            }
        }
        catch (OperationCanceledException)
        {
            // Штатное завершение при уходе со страницы.
        }
    }

    /// <summary>
    /// Загружает данные, не позволяя ошибке разрушить страницу или процесс.
    /// Область видимости DbContext живёт только во время отрисовки, поэтому
    /// обращение к освобождённому контексту — ожидаемая ситуация, а не сбой.
    /// </summary>
    protected async Task SafeLoadAsync()
    {
        if (IsDisposed) return;

        try
        {
            await LoadAsync();
        }
        catch (ObjectDisposedException)
        {
            // Контекст данных уже освобождён: страница закрывается.
        }
        catch (Exception ex)
        {
            // Ошибка обновления не должна ломать отображение уже
            // загруженных данных: показываем то, что есть.
            BaseLogger.LogError(ex, "Ошибка обновления данных страницы {Page}", GetType().Name);
        }
    }

    /// <summary>Перерисовка с защитой от обращения к завершённому соединению.</summary>
    protected async Task SafeStateHasChangedAsync()
    {
        if (IsDisposed) return;

        try
        {
            await InvokeAsync(StateHasChanged);
        }
        catch (ObjectDisposedException)
        {
        }
        catch (InvalidOperationException)
        {
            // Соединение с браузером уже разорвано.
        }
    }

    public async ValueTask DisposeAsync()
    {
        IsDisposed = true;

        if (_cts is not null)
        {
            try { await _cts.CancelAsync(); }
            catch (ObjectDisposedException) { }

            _cts.Dispose();
            _cts = null;
        }

        if (_loop is not null)
        {
            try { await _loop; }
            catch (OperationCanceledException) { }
            catch (Exception ex) { BaseLogger.LogDebug(ex, "Цикл обновления завершился с ошибкой"); }

            _loop = null;
        }
    }
}
