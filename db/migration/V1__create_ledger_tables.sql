-- =============================================================================
-- V1: instrument master, order ledger, fills, charges and realised P&L.
--
-- Owned by Flyway: never edit this file once it has been applied anywhere.
-- Change the schema with a new V<n>__<description>.sql file instead, and keep
-- app/db/models.py in step with it (tests/test_migrations.py checks this).
-- =============================================================================

-- -----------------------------------------------------------------------------
-- instruments: our own copy of Kite's daily instrument dump
-- -----------------------------------------------------------------------------
CREATE TABLE instruments (
    instrument_token  BIGINT        NOT NULL,
    exchange_token    BIGINT,
    tradingsymbol     VARCHAR(64)   NOT NULL,
    name              VARCHAR(255),
    exchange          VARCHAR(16)   NOT NULL,
    segment           VARCHAR(32),
    instrument_type   VARCHAR(16),
    expiry            DATE,
    strike            NUMERIC(18, 4),
    tick_size         NUMERIC(18, 4),
    lot_size          INTEGER,
    last_price        NUMERIC(18, 4),
    is_active         BOOLEAN       NOT NULL DEFAULT true,
    last_synced_at    TIMESTAMPTZ,
    created_at        TIMESTAMPTZ   NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ   NOT NULL DEFAULT now(),
    CONSTRAINT pk_instruments PRIMARY KEY (instrument_token)
);
CREATE INDEX ix_instruments_exchange_tradingsymbol ON instruments (exchange, tradingsymbol);
CREATE INDEX ix_instruments_name ON instruments (name);

COMMENT ON TABLE  instruments IS 'Instrument master copied from Kite''s daily dump (POST /api/v1/instruments/sync).';
COMMENT ON COLUMN instruments.is_active IS 'False once the instrument is no longer in Kite''s dump (expired or delisted).';

-- -----------------------------------------------------------------------------
-- orders: one row per order, with its latest state
-- -----------------------------------------------------------------------------
CREATE TABLE orders (
    id                  BIGSERIAL      NOT NULL,
    order_id            VARCHAR(32),
    parent_order_id     VARCHAR(32),
    exchange_order_id   VARCHAR(64),
    client_tag          VARCHAR(20),
    source              VARCHAR(16)    NOT NULL,
    variety             VARCHAR(16),
    exchange            VARCHAR(16),
    tradingsymbol       VARCHAR(64),
    instrument_token    BIGINT,
    transaction_type    VARCHAR(4),
    product             VARCHAR(8),
    order_type          VARCHAR(8),
    validity            VARCHAR(8),
    validity_ttl        INTEGER,
    quantity            INTEGER,
    disclosed_quantity  INTEGER,
    price               NUMERIC(18, 4),
    trigger_price       NUMERIC(18, 4),
    status              VARCHAR(32)    NOT NULL,
    status_message      TEXT,
    filled_quantity     INTEGER        NOT NULL DEFAULT 0,
    pending_quantity    INTEGER        NOT NULL DEFAULT 0,
    cancelled_quantity  INTEGER        NOT NULL DEFAULT 0,
    average_price       NUMERIC(18, 4),
    order_timestamp     TIMESTAMPTZ,
    exchange_timestamp  TIMESTAMPTZ,
    request_payload     JSONB,
    kite_data           JSONB,
    error               TEXT,
    created_at          TIMESTAMPTZ    NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ    NOT NULL DEFAULT now(),
    CONSTRAINT pk_orders PRIMARY KEY (id),
    CONSTRAINT uq_orders_order_id UNIQUE (order_id)
);
CREATE INDEX ix_orders_client_tag ON orders (client_tag);
CREATE INDEX ix_orders_status ON orders (status);
CREATE INDEX ix_orders_order_timestamp ON orders (order_timestamp);
CREATE INDEX ix_orders_position_key ON orders (exchange, tradingsymbol, product);

COMMENT ON TABLE  orders IS 'Every order placed through this service, plus any order found in the Kite order book.';
COMMENT ON COLUMN orders.order_id IS 'Kite order id; NULL when Kite never accepted the order (FAILED / UNKNOWN).';
COMMENT ON COLUMN orders.client_tag IS 'Kite tag sent with the order; links an UNKNOWN row to Kite''s record on sync.';
COMMENT ON COLUMN orders.source IS 'api = placed through this service; external = placed elsewhere (Kite app/web).';
COMMENT ON COLUMN orders.status IS 'Kite status (OPEN, COMPLETE, CANCELLED, REJECTED, ...) or SUBMITTING / PLACED / FAILED / UNKNOWN.';
COMMENT ON COLUMN orders.request_payload IS 'The request this service received (NULL for external orders).';
COMMENT ON COLUMN orders.kite_data IS 'Kite''s latest full order record.';

-- -----------------------------------------------------------------------------
-- order_events: append-only status history of each order
-- -----------------------------------------------------------------------------
CREATE TABLE order_events (
    id               BIGSERIAL       NOT NULL,
    order_ref        BIGINT          NOT NULL,
    event_source     VARCHAR(16)     NOT NULL,
    status           VARCHAR(32)     NOT NULL,
    status_message   TEXT,
    filled_quantity  INTEGER,
    average_price    NUMERIC(18, 4),
    event_time       TIMESTAMPTZ,
    data             JSONB,
    created_at       TIMESTAMPTZ     NOT NULL DEFAULT now(),
    CONSTRAINT pk_order_events PRIMARY KEY (id),
    CONSTRAINT fk_order_events_order_ref_orders FOREIGN KEY (order_ref)
        REFERENCES orders (id) ON DELETE CASCADE
);
CREATE INDEX ix_order_events_order_ref ON order_events (order_ref);

COMMENT ON TABLE  order_events IS 'Audit trail: one row per status change, modify or cancel request.';
COMMENT ON COLUMN order_events.event_source IS 'place | modify | cancel | sync | postback';

-- -----------------------------------------------------------------------------
-- trades: exchange fills (one order can fill in several trades)
-- -----------------------------------------------------------------------------
CREATE TABLE trades (
    id                  BIGSERIAL       NOT NULL,
    trade_id            VARCHAR(32)     NOT NULL,
    order_id            VARCHAR(32),
    exchange_order_id   VARCHAR(64),
    exchange            VARCHAR(16),
    tradingsymbol       VARCHAR(64),
    instrument_token    BIGINT,
    transaction_type    VARCHAR(4),
    product             VARCHAR(8),
    quantity            INTEGER         NOT NULL,
    price               NUMERIC(18, 4)  NOT NULL,
    fill_timestamp      TIMESTAMPTZ,
    exchange_timestamp  TIMESTAMPTZ,
    data                JSONB,
    created_at          TIMESTAMPTZ     NOT NULL DEFAULT now(),
    CONSTRAINT pk_trades PRIMARY KEY (id),
    CONSTRAINT uq_trades_exchange_trade_id UNIQUE (exchange, trade_id)
);
CREATE INDEX ix_trades_order_id ON trades (order_id);

COMMENT ON TABLE trades IS 'Fills from Kite''s trade book.';

-- -----------------------------------------------------------------------------
-- order_charges: brokerage and statutory charges of a filled order
-- -----------------------------------------------------------------------------
CREATE TABLE order_charges (
    order_ref                 BIGINT          NOT NULL,
    quantity                  INTEGER         NOT NULL,
    brokerage                 NUMERIC(18, 4)  NOT NULL DEFAULT 0,
    transaction_tax           NUMERIC(18, 4)  NOT NULL DEFAULT 0,
    transaction_tax_type      VARCHAR(8),
    exchange_turnover_charge  NUMERIC(18, 4)  NOT NULL DEFAULT 0,
    sebi_turnover_charge      NUMERIC(18, 4)  NOT NULL DEFAULT 0,
    stamp_duty                NUMERIC(18, 4)  NOT NULL DEFAULT 0,
    gst                       NUMERIC(18, 4)  NOT NULL DEFAULT 0,
    total                     NUMERIC(18, 4)  NOT NULL,
    data                      JSONB,
    calculated_at             TIMESTAMPTZ     NOT NULL DEFAULT now(),
    CONSTRAINT pk_order_charges PRIMARY KEY (order_ref),
    CONSTRAINT fk_order_charges_order_ref_orders FOREIGN KEY (order_ref)
        REFERENCES orders (id) ON DELETE CASCADE
);

COMMENT ON TABLE  order_charges IS 'Charges from Kite''s contract-note API for the filled quantity of an order.';
COMMENT ON COLUMN order_charges.transaction_tax IS 'STT for equity, CTT for commodities (see transaction_tax_type).';

-- -----------------------------------------------------------------------------
-- order_pnl: realised P&L per filled order, FIFO-matched within its position
-- -----------------------------------------------------------------------------
CREATE TABLE order_pnl (
    order_ref           BIGINT          NOT NULL,
    exchange            VARCHAR(16),
    tradingsymbol       VARCHAR(64),
    product             VARCHAR(8),
    filled_quantity     INTEGER         NOT NULL,
    closed_quantity     INTEGER         NOT NULL,
    opened_quantity     INTEGER         NOT NULL,
    unmatched_quantity  INTEGER         NOT NULL,
    avg_entry_price     NUMERIC(18, 4),
    exit_price          NUMERIC(18, 4),
    gross_pnl           NUMERIC(18, 4)  NOT NULL,
    charges             NUMERIC(18, 4)  NOT NULL,
    net_pnl             NUMERIC(18, 4)  NOT NULL,
    position_after      INTEGER         NOT NULL,
    charges_complete    BOOLEAN         NOT NULL,
    computed_at         TIMESTAMPTZ     NOT NULL DEFAULT now(),
    CONSTRAINT pk_order_pnl PRIMARY KEY (order_ref),
    CONSTRAINT fk_order_pnl_order_ref_orders FOREIGN KEY (order_ref)
        REFERENCES orders (id) ON DELETE CASCADE
);
CREATE INDEX ix_order_pnl_position_key ON order_pnl (exchange, tradingsymbol, product);

COMMENT ON TABLE  order_pnl IS 'Realised P&L per order; rewritten for a position whenever one of its orders changes.';
COMMENT ON COLUMN order_pnl.charges IS 'This order''s charges for the closed part plus the matched entries'' share.';
COMMENT ON COLUMN order_pnl.unmatched_quantity IS 'CNC sells with no recorded buy (shares bought before the ledger existed).';
COMMENT ON COLUMN order_pnl.charges_complete IS 'False while an order in the match is still waiting for its charges.';
