-- Run only during coordinated maintenance after compatible application deployment.
-- No physical deletes. Backup only group assignment columns in private schema.
BEGIN;
LOCK TABLE public.grupos, public.aliados, public.solicitudes, public.solicitudes_semanales, public.invitaciones, public.invitaciones_oficio IN SHARE ROW EXCLUSIVE MODE;
CREATE SCHEMA IF NOT EXISTS ruana_migration_private;
REVOKE ALL ON SCHEMA ruana_migration_private FROM PUBLIC, anon, authenticated;
CREATE TABLE ruana_migration_private.prov_20261208_grupos AS SELECT * FROM public.grupos;
CREATE TABLE ruana_migration_private.prov_20261208_aliados AS SELECT id,grupo_id FROM public.aliados;
CREATE TABLE ruana_migration_private.prov_20261208_solicitudes AS SELECT id,grupo_id FROM public.solicitudes;
CREATE TABLE ruana_migration_private.prov_20261208_semanales AS SELECT id,grupo_id FROM public.solicitudes_semanales;
CREATE TABLE ruana_migration_private.prov_20261208_invitaciones AS SELECT codigo,grupo_id FROM public.invitaciones;
CREATE TABLE ruana_migration_private.prov_20261208_invitaciones_oficio AS SELECT id,grupo_id FROM public.invitaciones_oficio;
CREATE TEMP TABLE provincias_mapa(prefijo text PRIMARY KEY, provincia text NOT NULL) ON COMMIT DROP;
INSERT INTO provincias_mapa VALUES ('01','Álava'),
('02','Albacete'),
('03','Alicante'),
('04','Almería'),
('05','Ávila'),
('06','Badajoz'),
('07','Baleares'),
('08','Barcelona'),
('09','Burgos'),
('10','Cáceres'),
('11','Cádiz'),
('12','Castellón'),
('13','Ciudad Real'),
('14','Córdoba'),
('15','A Coruña'),
('16','Cuenca'),
('17','Girona'),
('18','Granada'),
('19','Guadalajara'),
('20','Guipúzcoa'),
('21','Huelva'),
('22','Huesca'),
('23','Jaén'),
('24','León'),
('25','Lleida'),
('26','La Rioja'),
('27','Lugo'),
('28','Madrid'),
('29','Málaga'),
('30','Murcia'),
('31','Navarra'),
('32','Ourense'),
('33','Asturias'),
('34','Palencia'),
('35','Las Palmas'),
('36','Pontevedra'),
('37','Salamanca'),
('38','Santa Cruz de Tenerife'),
('39','Cantabria'),
('40','Segovia'),
('41','Sevilla'),
('42','Soria'),
('43','Tarragona'),
('44','Teruel'),
('45','Toledo'),
('46','Valencia'),
('47','Valladolid'),
('48','Vizcaya'),
('49','Zamora'),
('50','Zaragoza'),
('51','Ceuta'),
('52','Melilla');
-- Abort rather than guess when an assigned ally has an invalid province.
DO $$ BEGIN
 IF EXISTS (SELECT 1 FROM public.aliados a LEFT JOIN provincias_mapa p ON p.prefijo=left(a.codigo_postal,2) WHERE (a.grupo_id IS NOT NULL OR a.estado='activo') AND (p.prefijo IS NULL OR a.codigo_postal !~ '^[0-9]{5}$')) THEN
 RAISE EXCEPTION 'Aliado asignado sin CP válido';
 END IF;
 IF EXISTS (SELECT 1 FROM public.competencia WHERE estado NOT IN ('cerrada','finalizada','cancelada')) OR EXISTS (SELECT 1 FROM public.competencia_pendiente) THEN
 RAISE EXCEPTION 'Revisar competencias antes de migrar';
 END IF;
END $$;
INSERT INTO public.grupos(nombre,codigo_postal,ciudad,provincia,estado,tipo,fecha_creacion)
SELECT 'RUANA '||p.provincia,min(a.codigo_postal),p.provincia,p.provincia,'activo','territorial',CURRENT_TIMESTAMP
FROM public.aliados a JOIN provincias_mapa p ON p.prefijo=left(a.codigo_postal,2)
WHERE a.grupo_id IS NOT NULL OR a.estado='activo'
GROUP BY p.provincia ON CONFLICT(nombre) DO NOTHING;
CREATE TEMP TABLE destino_aliado ON COMMIT DROP AS
SELECT a.id,a.codigo,g.id AS destino FROM public.aliados a JOIN provincias_mapa p ON p.prefijo=left(a.codigo_postal,2) JOIN public.grupos g ON g.nombre='RUANA '||p.provincia AND g.estado='activo';
CREATE TEMP TABLE destino_grupo ON COMMIT DROP AS
SELECT old.id, g.id AS destino FROM public.grupos old JOIN provincias_mapa p ON p.prefijo=left(old.codigo_postal,2) JOIN public.grupos g ON g.nombre='RUANA '||p.provincia AND g.estado='activo' WHERE old.id<>g.id;
-- Prefer actual requester's province; fallback to original group's postal prefix.
UPDATE public.solicitudes s SET grupo_id=coalesce((SELECT d.destino FROM destino_aliado d WHERE d.codigo=s.solicitante_codigo),(SELECT d.destino FROM destino_grupo d WHERE d.id=s.grupo_id),s.grupo_id);
UPDATE public.solicitudes_semanales s SET grupo_id=coalesce((SELECT d.destino FROM destino_aliado d WHERE d.codigo=s.solicitante_codigo),(SELECT d.destino FROM destino_grupo d WHERE d.id=s.grupo_id),s.grupo_id);
UPDATE public.invitaciones i SET grupo_id=coalesce((SELECT d.destino FROM destino_aliado d WHERE d.id=i.invitador_aliado_id),(SELECT d.destino FROM destino_grupo d WHERE d.id=i.grupo_id),i.grupo_id) WHERE i.grupo_id IS NOT NULL;
UPDATE public.invitaciones_oficio i SET grupo_id=coalesce((SELECT d.destino FROM destino_aliado d WHERE d.id=i.aliado_id),(SELECT d.destino FROM destino_grupo d WHERE d.id=i.grupo_id),i.grupo_id);
UPDATE public.aliados a SET grupo_id=d.destino FROM destino_aliado d WHERE a.id=d.id AND (a.grupo_id IS NOT NULL OR a.estado='activo') AND a.grupo_id IS DISTINCT FROM d.destino;
UPDATE public.grupos g SET estado='disuelto' FROM destino_grupo d WHERE g.id=d.id AND g.estado='activo';
DO $$ BEGIN
 IF EXISTS (SELECT 1 FROM public.aliados a LEFT JOIN public.grupos g ON g.id=a.grupo_id WHERE a.estado='activo' AND (g.id IS NULL OR g.estado<>'activo' OR left(a.codigo_postal,2)<>left(g.codigo_postal,2) OR g.nombre NOT LIKE 'RUANA %')) THEN RAISE EXCEPTION 'Asignación provincial incompleta'; END IF;
 IF EXISTS (SELECT 1 FROM public.grupos WHERE estado='activo' GROUP BY left(codigo_postal,2) HAVING count(*)>1) THEN RAISE EXCEPTION 'Provincia duplicada'; END IF;
END $$;
COMMIT;
