-- Migration 034: the default log view now lists framework warnings, so its partial index must cover them.
--
-- SQLite uses a partial index only when the query's WHERE contains this exact predicate, so the WHERE below
-- must stay identical to SQL_DEFAULT_LOG_VIEW in hassette/core/database/telemetry/helpers.py.
DROP INDEX idx_lr_default_view;
CREATE INDEX idx_lr_default_view ON log_records(timestamp, seq)
    WHERE author = 'app' OR level IN ('WARNING', 'ERROR', 'CRITICAL');
