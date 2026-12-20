-- Explore the demo data. Open in pgAdmin's Query Tool (or psql) and run one query at a time.
-- Handy queries for browsing the demo data (pgAdmin or psql).

-- 1. What's in each table?
SELECT 'datasets' AS table_name, count(*) FROM datasets
UNION ALL SELECT 'companies', count(*) FROM companies
UNION ALL SELECT 'funding_events', count(*) FROM funding_events
UNION ALL SELECT 'vacancies', count(*) FROM vacancies
UNION ALL SELECT 'vacancy_revisions', count(*) FROM vacancy_revisions
UNION ALL SELECT 'passages', count(*) FROM passages
UNION ALL SELECT 'snapshots', count(*) FROM snapshots;

-- 2. Companies and their funding rounds (one company → many rounds, linked by company_id)
SELECT c.canonical_name, c.official_domain, f.stage, f.amount_text, f.announced_on, f.source_title
FROM companies c
JOIN funding_events f ON f.company_id = c.id
ORDER BY f.announced_on DESC;

-- 3. Every vacancy with its company and facts (the row the filters check)
SELECT v.id, c.canonical_name AS company, v.title, v.workplace_type, v.cities, v.country,
       v.status, v.last_seen_at::date AS last_checked, v.published_at::date AS published
FROM vacancies v
JOIN companies c ON c.id = v.company_id
ORDER BY company, v.title;

-- 4. One vacancy's chain: vacancy → current revision → its passages
SELECT v.title, r.id AS revision_id, left(r.content_hash, 12) AS content_hash,
       p.ordinal, p.section_heading, p.token_count, p.char_start, p.char_end,
       left(p.original_text, 80) AS original_text_start
FROM vacancies v
JOIN vacancy_revisions r ON r.id = v.current_revision_id
JOIN passages p ON p.revision_id = r.id
WHERE v.id = 'vac_mossbank_settlement'
ORDER BY p.ordinal;

-- 5. Proof that a passage is an exact slice of the advert text (should be all true)
SELECT p.id, substring(r.description_text FROM p.char_start + 1 FOR p.char_end - p.char_start) = p.original_text AS exact_slice
FROM passages p JOIN vacancy_revisions r ON r.id = p.revision_id;

-- 6. Original text vs indexed text (the indexed one has title + heading in front)
SELECT section_heading, original_text, indexed_text
FROM passages WHERE vacancy_id = 'vac_mossbank_settlement' AND ordinal = 2;

-- 7. Look at a vector: 384 numbers per passage
SELECT id, vector_dims(embedding) AS dimensions, left(embedding::text, 90) || ' …' AS first_numbers,
       embedding_revision
FROM passages LIMIT 3;

-- 8. Meaning similarity between every pair of whole-advert passages (1 = same meaning)
SELECT a.vacancy_id AS a, b.vacancy_id AS b, round((1 - (a.embedding <=> b.embedding))::numeric, 3) AS similarity
FROM passages a JOIN passages b ON a.id < b.id
WHERE a.vacancy_id <> b.vacancy_id
ORDER BY similarity DESC LIMIT 10;

-- 9. The filters by hand: funded in the 90 days before the demo date, open, checked within 14 days
SELECT v.title, c.canonical_name AS company, f.announced_on, v.status, v.last_seen_at::date AS last_checked,
       (f.announced_on BETWEEN DATE '2026-11-30' - 90 AND DATE '2026-11-30') AS in_window,
       (v.last_seen_at >= DATE '2026-12-01' - 14) AS fresh
FROM vacancies v
JOIN companies c ON c.id = v.company_id
JOIN funding_events f ON f.company_id = c.id
ORDER BY in_window DESC, fresh DESC, v.title;

-- 10. The published snapshot (what search reads)
SELECT dataset_id, corpus_version, is_active, as_of_date, passage_count, embedding_model,
       left(embedding_revision, 8) AS model_rev, chunker_revision, created_at
FROM snapshots ORDER BY id;
