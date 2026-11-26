CREATE TABLE IF NOT EXISTS search.image_profiles (
    profile_id TEXT PRIMARY KEY,
    configuration JSONB NOT NULL,
    dimensions INTEGER NOT NULL CHECK (dimensions > 0),
    UNIQUE(profile_id,dimensions)
);
CREATE TABLE IF NOT EXISTS search.image_state (
    id SMALLINT PRIMARY KEY CHECK(id=1),
    active_profile TEXT REFERENCES search.image_profiles(profile_id),
    maintenance BOOLEAN NOT NULL DEFAULT FALSE,
    target_profile TEXT REFERENCES search.image_profiles(profile_id),
    operation_id UUID
);
INSERT INTO search.image_state(id) VALUES (1) ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS search.image_decks (
    library_id UUID NOT NULL,
    deck_id UUID NOT NULL,
    requested_revision BIGINT NOT NULL,
    active_revision BIGINT,
    excluded_revision BIGINT,
    PRIMARY KEY(library_id,deck_id),
    FOREIGN KEY(library_id,deck_id) REFERENCES search.decks(library_id,deck_id)
);
CREATE TABLE IF NOT EXISTS search.image_jobs (
    id UUID PRIMARY KEY,
    library_id UUID NOT NULL,
    deck_id UUID NOT NULL,
    generation_id UUID NOT NULL,
    source_revision BIGINT NOT NULL,
    index_revision BIGINT NOT NULL,
    profile_id TEXT NOT NULL REFERENCES search.image_profiles(profile_id),
    idempotency_key TEXT NOT NULL UNIQUE,
    payload_sha256 TEXT NOT NULL,
    payload JSONB,
    state TEXT NOT NULL CHECK(state IN ('queued','processing','ready','failed','cancelled')),
    total_assets INTEGER NOT NULL,
    completed_assets INTEGER NOT NULL DEFAULT 0,
    retry_keys JSONB NOT NULL DEFAULT '[]',
    error JSONB,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(library_id,deck_id,index_revision),
    FOREIGN KEY(library_id,deck_id) REFERENCES search.decks(library_id,deck_id)
);
CREATE INDEX IF NOT EXISTS image_jobs_queue ON search.image_jobs(updated_at) WHERE state IN ('queued','processing');
CREATE TABLE IF NOT EXISTS search.image_vectors (
    job_id UUID NOT NULL REFERENCES search.image_jobs(id) ON DELETE CASCADE,
    sha256 TEXT NOT NULL,
    profile_id TEXT NOT NULL,
    embedding VECTOR NOT NULL,
    dimensions INTEGER GENERATED ALWAYS AS (vector_dims(embedding)) STORED NOT NULL,
    PRIMARY KEY(job_id,sha256),
    FOREIGN KEY(profile_id,dimensions) REFERENCES search.image_profiles(profile_id,dimensions)
);
CREATE TABLE IF NOT EXISTS search.image_associations (
    job_id UUID NOT NULL REFERENCES search.image_jobs(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    asset_id UUID NOT NULL,
    slide_number INTEGER NOT NULL,
    occurrence_id TEXT,
    scope TEXT NOT NULL CHECK(scope IN ('graphics','slide_images')),
    role TEXT NOT NULL,
    PRIMARY KEY(job_id,ordinal),
    FOREIGN KEY(job_id,sha256) REFERENCES search.image_vectors(job_id,sha256) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS search.image_reindexes (
    id UUID PRIMARY KEY,
    library_id UUID NOT NULL,
    profile_id TEXT NOT NULL,
    completed BOOLEAN NOT NULL DEFAULT FALSE
);
UPDATE search.schema_version SET version=4 WHERE id=1 AND version=3;
