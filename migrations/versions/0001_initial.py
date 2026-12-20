"""Initial schema: datasets, snapshots, companies, funding events, vacancies, revisions, passages.

Revision ID: 0001
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute(
        """
        CREATE TABLE datasets (
            id            text PRIMARY KEY,               -- 'demo' | 'live'
            kind          text NOT NULL CHECK (kind IN ('demo', 'live')),
            description   text NOT NULL,
            fixed_as_of   date,                           -- demo clock; NULL means "use now()"
            corpus_version integer NOT NULL DEFAULT 0
        );

        -- One row per published corpus version. Exactly one active row per dataset.
        CREATE TABLE snapshots (
            id                 bigserial PRIMARY KEY,
            dataset_id         text NOT NULL REFERENCES datasets(id),
            corpus_version     integer NOT NULL,
            as_of_date         date,
            provenance         jsonb NOT NULL,            -- fixture labels / source list
            embedding_model    text NOT NULL,
            embedding_revision text NOT NULL,
            embedding_dim      integer NOT NULL,
            chunker_revision   text NOT NULL,
            passage_count      integer NOT NULL,
            is_active          boolean NOT NULL DEFAULT false,
            created_at         timestamptz NOT NULL DEFAULT now(),
            UNIQUE (dataset_id, corpus_version)
        );
        CREATE UNIQUE INDEX snapshots_one_active ON snapshots(dataset_id) WHERE is_active;

        CREATE TABLE companies (
            id                 text PRIMARY KEY,
            dataset_id         text NOT NULL REFERENCES datasets(id),
            canonical_name     text NOT NULL,
            official_domain    text NOT NULL,
            aliases            text[] NOT NULL DEFAULT '{}',
            uk_location_evidence jsonb NOT NULL DEFAULT '[]',  -- [{claim, source_url}]
            board_provider     text,                       -- ashby | greenhouse | lever
            board_id           text,
            board_verified     boolean NOT NULL DEFAULT false,
            needs_review       boolean NOT NULL DEFAULT false,
            UNIQUE (dataset_id, official_domain)
        );

        CREATE TABLE funding_events (
            id                 text PRIMARY KEY,
            dataset_id         text NOT NULL REFERENCES datasets(id),
            company_id         text NOT NULL REFERENCES companies(id),
            announced_on       date NOT NULL,
            stage              text,                       -- only if stated
            amount_text        text,                       -- as stated, not normalised
            source_title       text NOT NULL,
            source_url         text NOT NULL,
            corroborating      jsonb NOT NULL DEFAULT '[]',
            observed_at        timestamptz NOT NULL,
            raw_text           text NOT NULL,
            provenance         text NOT NULL               -- e.g. 'synthetic-fixture'
        );
        CREATE INDEX funding_events_company ON funding_events(company_id, announced_on);

        CREATE TABLE vacancies (
            id                   text PRIMARY KEY,
            dataset_id           text NOT NULL REFERENCES datasets(id),
            company_id           text NOT NULL REFERENCES companies(id),
            provider             text NOT NULL,
            provider_job_id      text NOT NULL,
            source_url           text NOT NULL,
            apply_url            text NOT NULL,
            title                text NOT NULL,
            location_text        text,                     -- as stated by the provider
            workplace_type       text CHECK (workplace_type IN ('remote', 'hybrid', 'onsite')),
            cities               text[] NOT NULL DEFAULT '{}',
            country              text,
            published_at         timestamptz,
            published_at_reliable boolean NOT NULL DEFAULT false,
            first_seen_at        timestamptz NOT NULL,
            last_seen_at         timestamptz NOT NULL,     -- last successful observation
            status               text NOT NULL CHECK (status IN ('open', 'closed')),
            current_revision_id  bigint,
            UNIQUE (dataset_id, provider, provider_job_id)
        );

        CREATE TABLE vacancy_revisions (
            id               bigserial PRIMARY KEY,
            vacancy_id       text NOT NULL REFERENCES vacancies(id),
            content_hash     text NOT NULL,            -- sha256 of title + raw source HTML
            index_config     text NOT NULL,            -- chunker revision + embedding revision
            raw_html         text NOT NULL,
            description_text text NOT NULL,
            fetched_at       timestamptz NOT NULL,
            corpus_version   integer NOT NULL,
            UNIQUE (vacancy_id, content_hash, index_config)
        );
        ALTER TABLE vacancies ADD CONSTRAINT vacancies_current_revision
            FOREIGN KEY (current_revision_id) REFERENCES vacancy_revisions(id);

        -- Passages are immutable per revision; a new revision gets new rows.
        CREATE TABLE passages (
            id                 text PRIMARY KEY,
            vacancy_id         text NOT NULL REFERENCES vacancies(id),
            revision_id        bigint NOT NULL REFERENCES vacancy_revisions(id),
            ordinal            integer NOT NULL,
            section_heading    text,
            section_index      integer NOT NULL,
            char_start         integer NOT NULL,       -- offsets into revision.description_text
            char_end           integer NOT NULL,
            original_text      text NOT NULL,
            indexed_text       text NOT NULL,
            content_hash       text NOT NULL,          -- sha256 of indexed_text
            token_count        integer NOT NULL,
            embedding          vector(384) NOT NULL,
            embedding_revision text NOT NULL,          -- model_id@revision
            UNIQUE (revision_id, ordinal)
        );
        CREATE INDEX passages_vacancy ON passages(vacancy_id);
        CREATE INDEX passages_hash ON passages(content_hash, embedding_revision);
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP TABLE IF EXISTS passages, vacancy_revisions, vacancies, funding_events, "
        "companies, snapshots, datasets CASCADE"
    )
