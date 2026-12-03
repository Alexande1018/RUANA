-- Entre aliados: menciones @ y bienvenida automática al alta.
-- El backend crea lo mismo al arrancar (core.services.comunidad_schema); esta
-- migración solo deja el esquema versionado. No cambia políticas RLS: las tablas
-- nuevas quedan cubiertas por el disparador ruana_enable_rls_on_create_table.

CREATE TABLE IF NOT EXISTS ruana_community_mentions (
    id SERIAL PRIMARY KEY,
    message_id INTEGER NOT NULL,
    aliado_codigo TEXT NOT NULL,
    token TEXT,
    notified_at TIMESTAMP,
    email_sent_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (message_id, aliado_codigo)
);

CREATE INDEX IF NOT EXISTS idx_community_mentions_aliado ON ruana_community_mentions(aliado_codigo, id);

-- Una bienvenida por aliado, para siempre (clave primaria = aliado).
CREATE TABLE IF NOT EXISTS ruana_community_welcomes (
    aliado_codigo TEXT PRIMARY KEY,
    author_codigo TEXT,
    message_id INTEGER,
    template TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

ALTER TABLE ruana_community_config ADD COLUMN IF NOT EXISTS welcome_enabled INTEGER NOT NULL DEFAULT 1;
ALTER TABLE ruana_community_config ADD COLUMN IF NOT EXISTS welcome_author_codigo TEXT DEFAULT '81366';
ALTER TABLE ruana_community_member_settings ADD COLUMN IF NOT EXISTS last_mention_email_at TIMESTAMP;
