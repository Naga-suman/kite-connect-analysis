-- =============================================================================
-- V3: the Kite login, kept across restarts.
--
--   kite_sessions  At most one row (id = 1): the access token from the last
--                  login, encrypted with a key derived from KITE_API_SECRET, so
--                  database access alone does not give access to the Kite account.
--                  Kite tokens stop working at 06:00 IST the next day; an older
--                  row is ignored and replaced at the next login.
-- =============================================================================

CREATE TABLE kite_sessions (
    id                      INTEGER       NOT NULL,
    user_id                 VARCHAR(32),
    access_token_encrypted  TEXT          NOT NULL,
    login_time              TIMESTAMPTZ   NOT NULL,
    created_at              TIMESTAMPTZ   NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ   NOT NULL DEFAULT now(),
    CONSTRAINT pk_kite_sessions PRIMARY KEY (id)
);
