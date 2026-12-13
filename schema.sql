-- What each crash run was told to do. The crash test script writes these rows.
CREATE TABLE runs (
    id          integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    version     integer NOT NULL CHECK (version BETWEEN 1 AND 4),
    crash_step  integer NOT NULL CHECK (crash_step BETWEEN 1 AND 10),
    crash_point text    NOT NULL CHECK (crash_point IN ('before_llm', 'after_llm', 'after_refund', 'after_save')),
    repeat      integer NOT NULL CHECK (repeat BETWEEN 1 AND 10)
);

-- How versions 2 and 3 remember their progress.
CREATE TABLE finished_steps (
    run_id integer NOT NULL REFERENCES runs (id),
    step   integer NOT NULL,
    PRIMARY KEY (run_id, step)
);

-- One row per LLM call. A step that is redone after a crash has several rows,
-- and the lowest id is the first call.
CREATE TABLE llm_calls (
    id            integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id        integer NOT NULL REFERENCES runs (id),
    step          integer NOT NULL,
    input_tokens  integer NOT NULL,
    output_tokens integer NOT NULL
);

-- Belongs to the payment tool, a separate service that doesn't know about the
-- tables above, so run_id has no foreign key. Amounts are whole cents. Rows
-- without a key are allowed any number of times, because UNIQUE ignores NULLs.
CREATE TABLE refunds (
    id              integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id          integer NOT NULL,
    customer        integer NOT NULL,
    amount_cents    integer NOT NULL CHECK (amount_cents > 0),
    reason          text    NOT NULL,
    idempotency_key text    UNIQUE
);
