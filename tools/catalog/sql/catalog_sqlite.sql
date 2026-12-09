-- name: sqlite-init-schema
-- dialect: sqlite
CREATE TABLE IF NOT EXISTS catalog_meta (
    meta_key TEXT PRIMARY KEY,
    meta_value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workspaces (
    workspace_id TEXT PRIMARY KEY,
    repo_name TEXT NOT NULL,
    root_path TEXT NOT NULL,
    bundle_root TEXT NOT NULL,
    okf_version TEXT NOT NULL,
    indexed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS entries (
    entry_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    concept_id TEXT NOT NULL,
    concept_type TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT 'knowledge',
    authority_rank INTEGER NOT NULL DEFAULT 1,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    status TEXT NOT NULL,
    state TEXT,
    trust_tier TEXT NOT NULL,
    verified_by TEXT,
    verified_at TEXT,
    tags_json TEXT NOT NULL,
    truth_block TEXT,
    body_markdown TEXT NOT NULL,
    frontmatter_json TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    mtime_ms INTEGER NOT NULL,
    file_size INTEGER NOT NULL,
    doc_len INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS entry_terms (
    entry_id TEXT NOT NULL,
    term TEXT NOT NULL,
    tf INTEGER NOT NULL,
    PRIMARY KEY (entry_id, term)
);

CREATE INDEX IF NOT EXISTS idx_sqlite_entry_terms_term ON entry_terms (term);

CREATE TABLE IF NOT EXISTS corpus_stats (
    stats_key INTEGER PRIMARY KEY,
    doc_count INTEGER NOT NULL,
    avg_doc_len REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS entry_sources (
    entry_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    resource TEXT NOT NULL,
    file_path TEXT,
    symbol_name TEXT,
    title TEXT,
    resource_exists INTEGER NOT NULL,
    PRIMARY KEY (entry_id, source_id)
);

CREATE INDEX IF NOT EXISTS idx_sqlite_entry_sources_path ON entry_sources (file_path);

CREATE TABLE IF NOT EXISTS entry_links (
    from_entry_id TEXT NOT NULL,
    to_target TEXT NOT NULL,
    to_entry_id TEXT,
    edge_kind TEXT NOT NULL,
    target_exists INTEGER NOT NULL,
    PRIMARY KEY (from_entry_id, to_target, edge_kind)
);

CREATE INDEX IF NOT EXISTS idx_sqlite_entry_links_to_entry ON entry_links (to_entry_id);

CREATE TABLE IF NOT EXISTS embedding_cache (
    content_sha256 TEXT NOT NULL,
    model_name TEXT NOT NULL,
    embedding_dim INTEGER NOT NULL,
    embedding_json TEXT NOT NULL,
    PRIMARY KEY (content_sha256, model_name, embedding_dim)
);

CREATE TABLE IF NOT EXISTS entry_embeddings (
    entry_id TEXT NOT NULL,
    model_name TEXT NOT NULL,
    embedding_dim INTEGER NOT NULL,
    embedding_json TEXT NOT NULL,
    PRIMARY KEY (entry_id, model_name)
);
