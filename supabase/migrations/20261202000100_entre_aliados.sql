-- Entre aliados: comunidad nacional y salas de grupo.
-- Las tablas las crea tambien el backend al arrancar (core.services.comunidad_schema),
-- esta migracion deja el esquema versionado en Supabase y activa RLS (solo service_role).

CREATE TABLE IF NOT EXISTS ruana_community_config (
    id SERIAL PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 0,
    local_rooms_enabled INTEGER NOT NULL DEFAULT 0,
    filter_mode TEXT NOT NULL DEFAULT 'active',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS ruana_community_messages (
    id SERIAL PRIMARY KEY,
    room_key TEXT NOT NULL DEFAULT 'general',
    group_id INTEGER,
    author_codigo TEXT,
    author_type TEXT NOT NULL DEFAULT 'aliado',
    body TEXT NOT NULL,
    reply_to INTEGER,
    classification INTEGER NOT NULL DEFAULT 0,
    classifier_reason TEXT,
    edited_at TIMESTAMP,
    pinned INTEGER NOT NULL DEFAULT 0,
    deleted_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS ruana_community_reactions (
    id SERIAL PRIMARY KEY,
    message_id INTEGER NOT NULL,
    aliado_codigo TEXT NOT NULL,
    reaction TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(message_id, aliado_codigo, reaction)
);

CREATE TABLE IF NOT EXISTS ruana_community_reports (
    id SERIAL PRIMARY KEY,
    message_id INTEGER NOT NULL,
    reporter_codigo TEXT NOT NULL,
    reason TEXT NOT NULL,
    details TEXT,
    status TEXT NOT NULL DEFAULT 'pendiente',
    reviewed_by TEXT,
    reviewed_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(message_id, reporter_codigo)
);

CREATE TABLE IF NOT EXISTS ruana_community_filter_reviews (
    id SERIAL PRIMARY KEY,
    message_id INTEGER,
    aliado_codigo TEXT NOT NULL,
    review_type TEXT NOT NULL,
    message_text TEXT,
    reason TEXT,
    status TEXT NOT NULL DEFAULT 'pendiente',
    reviewed_by TEXT,
    reviewed_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS ruana_community_member_settings (
    aliado_codigo TEXT PRIMARY KEY,
    notification_mode TEXT NOT NULL DEFAULT 'mentions',
    last_read_general INTEGER NOT NULL DEFAULT 0,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_community_messages_room ON ruana_community_messages(room_key, id);
CREATE INDEX IF NOT EXISTS idx_community_reports_status ON ruana_community_reports(status);
CREATE INDEX IF NOT EXISTS idx_community_reviews_status ON ruana_community_filter_reviews(status);

INSERT INTO ruana_community_config (id, enabled, local_rooms_enabled, filter_mode)
VALUES (1, 0, 0, 'active')
ON CONFLICT (id) DO NOTHING;

ALTER TABLE ruana_community_config ENABLE ROW LEVEL SECURITY;
ALTER TABLE ruana_community_messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE ruana_community_reactions ENABLE ROW LEVEL SECURITY;
ALTER TABLE ruana_community_reports ENABLE ROW LEVEL SECURITY;
ALTER TABLE ruana_community_filter_reviews ENABLE ROW LEVEL SECURITY;
ALTER TABLE ruana_community_member_settings ENABLE ROW LEVEL SECURITY;
