BEGIN;
CREATE TABLE IF NOT EXISTS public.ruana_uso_diario (
    dia TEXT NOT NULL,
    aliado_codigo TEXT NOT NULL,
    superficie TEXT NOT NULL CHECK (superficie IN ('panel','comunidad')),
    ultimo_utc TEXT NOT NULL,
    PRIMARY KEY (dia, aliado_codigo, superficie)
);
ALTER TABLE public.ruana_uso_diario ENABLE ROW LEVEL SECURITY;
-- No direct access policies: the admin application uses server-side access.
COMMIT;
