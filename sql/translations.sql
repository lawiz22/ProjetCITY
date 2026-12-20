CREATE TABLE IF NOT EXISTS translation_language (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    direction TEXT NOT NULL DEFAULT 'ltr' CHECK (direction IN ('ltr','rtl')),
    state TEXT NOT NULL DEFAULT 'draft' CHECK (state IN ('draft','active','disabled')),
    CHECK (code <> 'fr' OR state = 'active')
);
INSERT INTO translation_language(code,name,state)
VALUES ('fr','Français','active'), ('en','English','draft') ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS translation_reviewer (
    lang TEXT NOT NULL REFERENCES translation_language,
    user_id BIGINT NOT NULL REFERENCES app_user ON DELETE CASCADE,
    PRIMARY KEY(lang,user_id)
);
CREATE TABLE IF NOT EXISTS translation_term (
    lang TEXT NOT NULL REFERENCES translation_language,
    term TEXT NOT NULL,
    target TEXT NOT NULL,
    PRIMARY KEY(lang,term)
);

-- Append-only editorial history: approval and withdrawal are events, not edits.
CREATE TABLE IF NOT EXISTS translation_revision (
    id BIGSERIAL PRIMARY KEY,
    lang TEXT NOT NULL REFERENCES translation_language,
    kind TEXT NOT NULL,
    ident BIGINT NOT NULL,
    section TEXT NOT NULL,
    source TEXT NOT NULL,
    target TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('ai','edit','approve','reject','withdraw','restore')),
    parent_id BIGINT,
    actor_id BIGINT NOT NULL,
    actor TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    note TEXT NOT NULL DEFAULT '',
    agent TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    effective_model TEXT NOT NULL DEFAULT '',
    glossary TEXT NOT NULL DEFAULT '',
    batch_id BIGINT,
    tokens INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS translation_history ON translation_revision (lang,kind,ident,section,id DESC);
CREATE INDEX IF NOT EXISTS translation_public ON translation_revision (lang,kind,ident,section,id DESC)
    WHERE action IN ('approve','withdraw');
