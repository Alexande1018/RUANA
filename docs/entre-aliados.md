# Entre aliados — comunidad de profesionales

Espacio de conversación entre aliados dentro del panel (`/#comunidad`), pensado para
que se conozcan y se recomienden sin convertir el chat en un canal paralelo de
negociación.

| Campo | Valor |
|---|---|
| Pestaña | «Entre aliados» en el panel del aliado (escritorio y móvil) |
| API | `web/blueprints/comunidad_bp.py` (`/api/comunidad/*`, `/api/admin/comunidad/*`) |
| Filtro | `core/services/comunidad_clasificador.py` |
| Esquema | `core/services/comunidad_schema.py` + `supabase/migrations/20261202000100_entre_aliados.sql` |
| UI | `static/js/entre-aliados.js` y `static/css/entre-aliados.css` |
| Estado | **En producción desde el 2026-12-02**, sala nacional abierta, salas locales apagadas |

## Cómo se enciende y se apaga

El estado vive en `ruana_community_config` (fila `id = 1`). Por defecto nace apagada.

```sql
UPDATE ruana_community_config
   SET enabled = 1, local_rooms_enabled = 0, filter_mode = 'active'
 WHERE id = 1;
```

También por API, con sesión de administración:

```http
PUT /api/admin/comunidad/config
{ "enabled": true, "local_rooms_enabled": false, "filter_mode": "active" }
```

`filter_mode`:

- `active` — aplica el filtro (por defecto).
- `observe` — no bloquea nada, solo registra la clasificación.

## Qué hace el filtro

Clasifica cada mensaje con reglas locales (sin modelos externos, sin enviar texto a
terceros) usando el propio mensaje y los últimos seis de la sala.

| Nivel | Qué significa | Qué ocurre |
|---|---|---|
| 0 | Conversación general | Se publica |
| 1 | Posible oportunidad de trabajo | Se publica con CTA a Encargos |
| 2 | Posible negociación de un trabajo concreto | Se pide confirmación: «No estoy negociando» o «Ir a Conexiones» |
| 3 | Cierre o evasión explícita | Se bloquea y se ofrece «Ir a Conexiones» o «Solicitar revisión» |

El filtro **no toca el score** ni sanciona. Las revisiones las resuelve administración.

## Endpoints

| Ruta | Uso |
|---|---|
| `GET /api/comunidad/estado` | Saludo, miembro, no leídos y ajustes |
| `GET /api/comunidad/mensajes` | Listado paginado (`before`, `limit`) |
| `POST /api/comunidad/mensajes` | Publicar (`body`, `reply_to`, `confirmar_no_negociacion`) |
| `PATCH/DELETE /api/comunidad/mensajes/<id>` | Editar o borrar el propio |
| `POST /api/comunidad/mensajes/<id>/reacciones` | 👍 |
| `POST /api/comunidad/mensajes/<id>/denunciar` | Denunciar |
| `POST /api/comunidad/filtro/solicitar-revision` | Revisar un mensaje retenido |
| `PUT /api/comunidad/preferencias` | Avisos (`all`, `mentions`, `official`, `off`) |
| `GET /api/admin/comunidad/resumen` | Métricas y configuración |
| `PUT /api/admin/comunidad/config` | Encender/apagar y modo del filtro |
| `POST /api/admin/comunidad/mensajes-oficiales` | Aviso oficial (fijado) |
| `GET /api/admin/comunidad/moderacion` | Denuncias y revisiones pendientes |
| `PATCH /api/admin/comunidad/denuncias/<id>` | Resolver denuncia |
| `PATCH /api/admin/comunidad/revisiones-filtro/<id>` | Resolver revisión |
| `PATCH /api/admin/comunidad/mensajes/<id>/fijar` | Fijar mensaje |

## Límites actuales

- Solo sala nacional. Las salas `grupo:<id>` existen en el backend pero están apagadas y sin UI.
- Sin fotos ni menciones (la preferencia de avisos se guarda, pero no se envían avisos de comunidad).
- Sin panel visual de moderación: las rutas de administración existen y se usan por API.
- Sondeo cada 15 s; no hay WebSocket.
- La campaña de bienvenida por correo **no** se ha ejecutado.
