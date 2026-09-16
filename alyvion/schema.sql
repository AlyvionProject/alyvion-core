-- ===========================================================================
--  Схема базы данных Alyvion Core (прототип на Python).
--
--  Отличия от схемы EF Core — намеренные и все ради читаемости:
--
--  1. Имена в snake_case, а не в PascalCase. В SQL это норма, и запрос
--     читается как фраза: SELECT agent_id, hostname FROM agents.
--
--  2. Перечисления хранятся ТЕКСТОМ ('linux', 'critical', 'online'),
--     а не числами (1, 4, 1). В базе видно смысл без сверки с enum:
--         SELECT * FROM events WHERE severity = 'critical';
--     В .NET-версии это выглядело как WHERE Severity = 4, и чтобы понять
--     запрос, приходилось открывать Models/Enums.cs.
--
--  3. Времена — ISO-8601 UTC строкой ('2026-09-15T21:42:18Z').
--     Сортируется лексикографически так же, как хронологически, читается
--     глазами и не требует преобразования при выводе.
--
--  Внешние ключи и индексы повторяют исходные, чтобы поведение совпадало.
-- ===========================================================================

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------------------
--  agents — защищаемые узлы
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS agents (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id           TEXT    NOT NULL UNIQUE,
    hostname           TEXT    NOT NULL DEFAULT '',
    os_family          TEXT    NOT NULL DEFAULT 'unknown',
    os_version         TEXT    NOT NULL DEFAULT '',
    kernel_version     TEXT    NOT NULL DEFAULT '',
    architecture       TEXT    NOT NULL DEFAULT '',
    agent_version      TEXT    NOT NULL DEFAULT '',
    ip_addresses       TEXT    NOT NULL DEFAULT '',
    collectors         TEXT    NOT NULL DEFAULT '',
    capabilities       TEXT    NOT NULL DEFAULT '',

    -- 'online' | 'degraded' | 'offline' | 'revoked'
    status             TEXT    NOT NULL DEFAULT 'online',

    first_seen         TEXT    NOT NULL,
    last_seen          TEXT    NOT NULL,
    boot_time          TEXT,
    last_telemetry_at  TEXT,
    uptime_secs        INTEGER NOT NULL DEFAULT 0,

    -- последняя известная телеметрия (обновляется целиком на каждый отчёт)
    cpu_usage_percent  REAL    NOT NULL DEFAULT 0,
    cpu_cores          INTEGER NOT NULL DEFAULT 0,
    load_avg_1         REAL    NOT NULL DEFAULT 0,
    load_avg_5         REAL    NOT NULL DEFAULT 0,
    load_avg_15        REAL    NOT NULL DEFAULT 0,
    memory_total_kb    INTEGER NOT NULL DEFAULT 0,
    memory_used_kb     INTEGER NOT NULL DEFAULT 0,
    swap_total_kb      INTEGER NOT NULL DEFAULT 0,
    swap_used_kb       INTEGER NOT NULL DEFAULT 0,
    disk_total_kb      INTEGER NOT NULL DEFAULT 0,
    disk_used_kb       INTEGER NOT NULL DEFAULT 0,
    net_rx_kb          INTEGER NOT NULL DEFAULT 0,
    net_tx_kb          INTEGER NOT NULL DEFAULT 0,
    process_count      INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_agents_status    ON agents (status);
CREATE INDEX IF NOT EXISTS idx_agents_last_seen ON agents (last_seen);

-- ---------------------------------------------------------------------------
--  process_records — последний известный снимок процессов узла.
--  Старые записи удаляются при получении новой телеметрии, поэтому таблица
--  не растёт бесконечно: на узел хранится один срез.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS process_records (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id      INTEGER NOT NULL REFERENCES agents (id) ON DELETE CASCADE,
    pid           INTEGER NOT NULL,
    ppid          INTEGER NOT NULL DEFAULT 0,
    name          TEXT    NOT NULL DEFAULT '',
    exe_path      TEXT    NOT NULL DEFAULT '',
    command_line  TEXT    NOT NULL DEFAULT '',
    username      TEXT    NOT NULL DEFAULT '',
    cpu_usage     REAL    NOT NULL DEFAULT 0,
    memory_kb     INTEGER NOT NULL DEFAULT 0,
    status        TEXT    NOT NULL DEFAULT '',
    start_time    TEXT,
    first_seen    TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_processes_agent    ON process_records (agent_id);
CREATE INDEX IF NOT EXISTS idx_processes_agent_pid ON process_records (agent_id, pid);

-- ---------------------------------------------------------------------------
--  events — нормализованные события информационной безопасности.
--  event_uid уникален: защита от дублей при повторной отправке.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS events (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    event_uid      TEXT    NOT NULL UNIQUE,
    agent_id       INTEGER REFERENCES agents (id) ON DELETE SET NULL,
    agent_name     TEXT    NOT NULL DEFAULT '',
    timestamp      TEXT    NOT NULL,
    received_at    TEXT    NOT NULL,
    source         TEXT    NOT NULL DEFAULT '',
    category       TEXT    NOT NULL DEFAULT '',
    action         TEXT    NOT NULL DEFAULT '',

    -- 'info' | 'low' | 'medium' | 'high' | 'critical'
    severity       TEXT    NOT NULL DEFAULT 'info',

    outcome        TEXT    NOT NULL DEFAULT 'unknown',
    message        TEXT    NOT NULL DEFAULT '',
    username       TEXT    NOT NULL DEFAULT '',
    source_ip      TEXT    NOT NULL DEFAULT '',
    dest_ip        TEXT    NOT NULL DEFAULT '',
    pid            INTEGER NOT NULL DEFAULT 0,
    process_name   TEXT    NOT NULL DEFAULT '',
    raw_fields     TEXT    NOT NULL DEFAULT '{}',
    simulated      INTEGER NOT NULL DEFAULT 0
);

-- Лента событий: свежие сверху. Индексы повторяют исходные.
CREATE INDEX IF NOT EXISTS idx_events_timestamp        ON events (timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_events_agent_time       ON events (agent_id, timestamp);
CREATE INDEX IF NOT EXISTS idx_events_severity_time    ON events (severity, timestamp);
CREATE INDEX IF NOT EXISTS idx_events_category_time    ON events (category, timestamp);

-- ---------------------------------------------------------------------------
--  response_commands — выданные команды реагирования и их результаты.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS response_commands (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    command_uid    TEXT    NOT NULL UNIQUE,
    agent_db_id    INTEGER REFERENCES agents (id) ON DELETE SET NULL,
    agent_name     TEXT    NOT NULL DEFAULT '',
    action         TEXT    NOT NULL,
    target_summary TEXT    NOT NULL DEFAULT '',
    parameters     TEXT    NOT NULL DEFAULT '{}',
    issued_by      TEXT    NOT NULL DEFAULT 'operator',
    issued_at      TEXT    NOT NULL,

    -- 'pending' | 'sent' | 'succeeded' | 'failed' | 'rejected' | 'timed_out'
    status         TEXT    NOT NULL DEFAULT 'pending',

    sent_at        TEXT,
    completed_at   TEXT,
    duration_ms    INTEGER NOT NULL DEFAULT 0,
    result_message TEXT    NOT NULL DEFAULT '',
    rejected       INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_commands_issued ON response_commands (issued_at DESC);
CREATE INDEX IF NOT EXISTS idx_commands_status ON response_commands (status);

-- ---------------------------------------------------------------------------
--  audit_log — журнал значимых действий.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS audit_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp  TEXT NOT NULL,
    actor      TEXT NOT NULL DEFAULT 'system',
    category   TEXT NOT NULL DEFAULT '',
    action     TEXT NOT NULL DEFAULT '',
    target     TEXT NOT NULL DEFAULT '',
    message    TEXT NOT NULL DEFAULT '',
    severity   TEXT NOT NULL DEFAULT 'info',
    details    TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_audit_timestamp ON audit_log (timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_audit_category  ON audit_log (category);
