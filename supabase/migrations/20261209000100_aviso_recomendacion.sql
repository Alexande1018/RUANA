-- Metadato interno; la autorización se revalida al leer cada aviso.
ALTER TABLE public.ruana_soporte_mensajes ADD COLUMN IF NOT EXISTS recomendacion_ficha_id BIGINT;
