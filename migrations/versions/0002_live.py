"""Live ingestion: raw source documents, fetch runs, announcements and review items.

Revision ID: 0002
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        -- Every body we fetch, kept verbatim so a refresh can be replayed and audited.
        CREATE TABLE raw_documents (
            id            bigserial PRIMARY KEY,
            url           text NOT NULL,
            content_type  text,
            content_hash  text NOT NULL UNIQUE,        -- sha256 of body; identical bodies stored once
            body          text NOT NULL,
            first_fetched_at timestamptz NOT NULL DEFAULT now()
        );

        -- One row per attempt to read a source (an investor feed or a company's job board).
        CREATE TABLE fetch_runs (
            id            bigserial PRIMARY KEY,
            dataset_id    text NOT NULL REFERENCES datasets(id),
            source_kind   text NOT NULL CHECK (source_kind IN ('investor_feed', 'job_board')),
            source_key    text NOT NULL,               -- 'seedcamp', 'ashby:metaview', ...
            url           text NOT NULL,
            started_at    timestamptz NOT NULL,
            finished_at   timestamptz NOT NULL,
            status        text NOT NULL CHECK (status IN ('ok', 'failed')),
            complete      boolean NOT NULL DEFAULT false,  -- the whole board/feed was read
            attempts      integer NOT NULL,
            http_status   integer,
            item_count    integer,
            error         text,
            raw_document_id bigint REFERENCES raw_documents(id)
        );
        CREATE INDEX fetch_runs_source ON fetch_runs(dataset_id, source_key, started_at DESC);

        -- Round announcements as read from investor feeds, before and after company resolution.
        CREATE TABLE announcements (
            id            text PRIMARY KEY,            -- source key + item guid
            dataset_id    text NOT NULL REFERENCES datasets(id),
            source_key    text NOT NULL,
            source_url    text NOT NULL,
            title         text NOT NULL,
            published_on  date NOT NULL,
            raw_text      text NOT NULL,
            company_name  text,                        -- as extracted from the title
            amount_text   text,
            stage         text,
            observed_at   timestamptz NOT NULL,
            company_id    text REFERENCES companies(id),
            resolution    text NOT NULL CHECK (resolution IN ('matched', 'review', 'not_a_round')),
            resolution_note text
        );

        -- Things a person must decide: unknown companies, unverified boards.
        CREATE TABLE review_items (
            id            bigserial PRIMARY KEY,
            dataset_id    text NOT NULL REFERENCES datasets(id),
            kind          text NOT NULL,               -- 'unknown_company' | 'unverified_board'
            subject_key   text NOT NULL,
            detail        jsonb NOT NULL,
            status        text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved')),
            created_at    timestamptz NOT NULL DEFAULT now(),
            updated_at    timestamptz NOT NULL DEFAULT now(),
            UNIQUE (dataset_id, kind, subject_key)
        );

        ALTER TABLE companies
            ADD COLUMN careers_url text,
            ADD COLUMN board_evidence jsonb NOT NULL DEFAULT '[]';   -- [{claim, source_url, checked_at}]
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE companies DROP COLUMN IF EXISTS careers_url, DROP COLUMN IF EXISTS board_evidence;
        DROP TABLE IF EXISTS review_items, announcements, fetch_runs, raw_documents CASCADE;
        """
    )
