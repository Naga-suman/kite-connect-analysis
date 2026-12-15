-- =============================================================================
-- V2: market data store shared with the analysis service.
--
--   candles_1m       1-minute OHLCV: backfilled from Kite's historical API and
--                    built live from WebSocket ticks. Every other intraday
--                    interval (3, 5, 15, 60 minute...) is computed from it.
--   candles_1d       Kite's official daily candles (the exchange close is not
--                    the last 1-minute close, so days are stored, not computed).
--   candle_coverage  The date range that has been fully fetched from Kite per
--                    instrument and interval: what the analysis service checks
--                    before asking for a backfill.
--   watchlist        Instruments to keep backfilled and stream live.
--   backfill_jobs    Queue of historical downloads, split into Kite-sized chunks.
--
-- The gateway is the only writer. The analysis service only reads, and listens
-- on the 'candles_1m' NOTIFY channel for newly closed live candles.
-- =============================================================================

CREATE TABLE candles_1m (
    instrument_token  BIGINT            NOT NULL,
    ts                TIMESTAMPTZ       NOT NULL,
    open              DOUBLE PRECISION  NOT NULL,
    high              DOUBLE PRECISION  NOT NULL,
    low               DOUBLE PRECISION  NOT NULL,
    close             DOUBLE PRECISION  NOT NULL,
    volume            BIGINT            NOT NULL,
    oi                BIGINT,
    source            VARCHAR(8)        NOT NULL,
    CONSTRAINT pk_candles_1m PRIMARY KEY (instrument_token, ts)
);

COMMENT ON TABLE  candles_1m IS '1-minute candles. ts is the candle open time (IST, aligned to the minute).';
COMMENT ON COLUMN candles_1m.source IS 'kite = Kite historical API (authoritative); live = built from ticks, replaced by kite after the close.';

CREATE TABLE candles_1d (
    instrument_token  BIGINT            NOT NULL,
    trade_date        DATE              NOT NULL,
    open              DOUBLE PRECISION  NOT NULL,
    high              DOUBLE PRECISION  NOT NULL,
    low               DOUBLE PRECISION  NOT NULL,
    close             DOUBLE PRECISION  NOT NULL,
    volume            BIGINT            NOT NULL,
    oi                BIGINT,
    CONSTRAINT pk_candles_1d PRIMARY KEY (instrument_token, trade_date)
);

COMMENT ON TABLE candles_1d IS 'Daily candles from Kite''s historical API (official exchange open/high/low/close).';

CREATE TABLE candle_coverage (
    instrument_token  BIGINT        NOT NULL,
    interval          VARCHAR(8)    NOT NULL,
    from_date         DATE          NOT NULL,
    to_date           DATE          NOT NULL,
    updated_at        TIMESTAMPTZ   NOT NULL DEFAULT now(),
    CONSTRAINT pk_candle_coverage PRIMARY KEY (instrument_token, interval)
);

COMMENT ON TABLE  candle_coverage IS 'One contiguous range per instrument and interval (minute | day) that is fully fetched from Kite.';
COMMENT ON COLUMN candle_coverage.to_date IS 'Last complete session included; today counts only after the market close.';

CREATE TABLE watchlist (
    instrument_token  BIGINT        NOT NULL,
    exchange          VARCHAR(16)   NOT NULL,
    tradingsymbol     VARCHAR(64)   NOT NULL,
    live              BOOLEAN       NOT NULL DEFAULT true,
    created_at        TIMESTAMPTZ   NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ   NOT NULL DEFAULT now(),
    CONSTRAINT pk_watchlist PRIMARY KEY (instrument_token)
);

COMMENT ON COLUMN watchlist.live IS 'Stream ticks and build live 1-minute candles during market hours.';

CREATE TABLE backfill_jobs (
    id                BIGSERIAL     NOT NULL,
    instrument_token  BIGINT        NOT NULL,
    interval          VARCHAR(8)    NOT NULL,
    from_date         DATE          NOT NULL,
    to_date           DATE          NOT NULL,
    priority          INTEGER       NOT NULL DEFAULT 0,
    status            VARCHAR(16)   NOT NULL,
    requested_by      VARCHAR(32)   NOT NULL,
    force             BOOLEAN       NOT NULL DEFAULT false,
    chunks_total      INTEGER       NOT NULL DEFAULT 0,
    chunks_done       INTEGER       NOT NULL DEFAULT 0,
    rows_written      INTEGER       NOT NULL DEFAULT 0,
    error             TEXT,
    started_at        TIMESTAMPTZ,
    finished_at       TIMESTAMPTZ,
    created_at        TIMESTAMPTZ   NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ   NOT NULL DEFAULT now(),
    CONSTRAINT pk_backfill_jobs PRIMARY KEY (id)
);
CREATE INDEX ix_backfill_jobs_status_priority ON backfill_jobs (status, priority);

COMMENT ON COLUMN backfill_jobs.status IS 'PENDING, RUNNING, DONE or FAILED.';
COMMENT ON COLUMN backfill_jobs.force IS 'Re-download the whole range even where coverage says it is fetched (e.g. replacing live candles after the close).';
COMMENT ON COLUMN backfill_jobs.priority IS 'Higher runs first: on-demand requests jump ahead of bulk watchlist backfills.';
