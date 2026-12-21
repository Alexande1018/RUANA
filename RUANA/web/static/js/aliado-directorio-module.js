/**
 * Módulo PrivatePanel `directorio` (Campamento Base).
 * Lista de profesionales de la provincia, búsqueda y meta de score/etiqueta.
 * PrivatePanel conserva fachadas delgadas que delegan aquí.
 * Contactar / abrir chat siguen en PrivatePanel (callbacks desde render).
 */
(function (global) {
  'use strict';

  var modules = global.RuanaAliadoModules = global.RuanaAliadoModules || {
    inicio: null,
    directorio: null,
    solicitudes: null,
    conexiones: null,
    perfil: null,
    referidos: null,
  };

  function escapeHtmlSafe(host, str) {
    if (host && typeof host.escapeHtml === 'function') {
      return host.escapeHtml(str);
    }
    if (str == null || str === '') return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  /**
   * Códigos del directorio con los que ya hay una conversación activa (contacto abierto).
   * Mapa codigo -> { contacto } para abrir la conversación del encargo existente.
   * @param {object} host PrivatePanel
   */
  function codigosConConversacionActiva(host) {
    var codigo = (host.codigoAliado || (host.aliado && host.aliado.codigo) || '').toString().trim();
    var contactos = Array.isArray(host.contactosAbiertos) ? host.contactosAbiertos : [];
    var map = new Map();
    contactos.forEach(function (c) {
      var sol = (c.solicitante_codigo || '').toString().trim();
      var pro = (c.profesional_codigo || '').toString().trim();
      var otro = codigo === sol ? pro : codigo === pro ? sol : null;
      if (otro && c.id != null) map.set(otro, c);
    });
    return map;
  }

  /**
   * Meta de etiqueta/score RUANA para tarjetas del directorio.
   * Bandas: ÉLITE ≥350, DESTACADO ≥200, ESTABLE ≥50, EN RIESGO ≥15, COMPETENCIA <15.
   */
  function scoreEtiquetaMeta(score, estadoRuana) {
    var s = 0;
    try {
      s = score != null && score !== '' ? parseInt(score, 10) : 0;
      if (isNaN(s)) s = 0;
    } catch (e) {
      s = 0;
    }
    var map = {
      'ÉLITE': { status: 'elite', label: 'Élite' },
      'ELITE': { status: 'elite', label: 'Élite' },
      'DESTACADO': { status: 'destacado', label: 'Destacado' },
      'PRIORITARIO': { status: 'destacado', label: 'Destacado' },
      'ESTABLE': { status: 'estable', label: 'Estable' },
      'EN RIESGO': { status: 'en_riesgo', label: 'En riesgo' },
      'COMPETENCIA': { status: 'competencia', label: 'Competencia' }
    };
    var key = (estadoRuana || '').toString().trim().toUpperCase();
    if (map[key]) {
      return { score: s, status: map[key].status, label: map[key].label };
    }
    if (s >= 350) return { score: s, status: 'elite', label: 'Élite' };
    if (s >= 200) return { score: s, status: 'destacado', label: 'Destacado' };
    if (s >= 50) return { score: s, status: 'estable', label: 'Estable' };
    if (s >= 15) return { score: s, status: 'en_riesgo', label: 'En riesgo' };
    return { score: s, status: 'competencia', label: 'Competencia' };
  }

  /**
   * Directorio sin otros profesionales: mensaje de inicio de zona.
   * Si el vacío viene de la búsqueda, el mensaje es otro y no invita.
   */
  var DIRECTORIO_MENSAJE_FUNDADOR_TITULO = 'Eres el primero de tu zona';
  var DIRECTORIO_MENSAJE_FUNDADOR = 'Todavía no hay más profesionales en tu provincia. Invita a 2 o 3 profesionales de confianza de otros oficios: cuantos más seamos, más encargos nos podremos pasar.';
  var DIRECTORIO_SIN_RESULTADOS = 'Ningún profesional de tu provincia coincide con la búsqueda.';

  function estadoDirectorioVacio(query) {
    var q = String(query || '').trim();
    if (q) {
      return {
        tipo: 'sin_resultados',
        titulo: '',
        mensaje: DIRECTORIO_SIN_RESULTADOS,
        invitar: false
      };
    }
    return {
      tipo: 'fundador',
      titulo: DIRECTORIO_MENSAJE_FUNDADOR_TITULO,
      mensaje: DIRECTORIO_MENSAJE_FUNDADOR,
      invitar: true
    };
  }

  function renderListaVacia(host, lista, query) {
    var estado = estadoDirectorioVacio(query);
    lista.innerHTML = '';
    var wrap = document.createElement('div');
    wrap.className = estado.invitar ? 'directorio-vacio' : 'directorio-sin-resultados';
    if (estado.titulo) {
      var title = document.createElement('h3');
      title.className = 'directorio-vacio-titulo';
      title.textContent = estado.titulo;
      wrap.appendChild(title);
    }
    var texto = document.createElement('p');
    texto.className = estado.invitar ? 'directorio-vacio-texto' : 'directorio-sin-resultados-texto';
    texto.textContent = estado.mensaje;
    wrap.appendChild(texto);
    if (estado.invitar) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'directorio-vacio-cta';
      btn.setAttribute('data-action', 'invitar-aliado');
      btn.textContent = 'Ampliar mi red';
      btn.addEventListener('click', function () {
        if (host && typeof host.generarCodigoInvitacionPerfil === 'function') {
          host.generarCodigoInvitacionPerfil();
        }
      });
      wrap.appendChild(btn);
    }
    lista.appendChild(wrap);
    if (query) {
      pedirProximidad(host, lista, query);
    }
  }

  /**
   * Renderizar lista de profesionales de la provincia (panel Directorio).
   * @param {object} host PrivatePanel
   */
  function profesionalesContactables(host) {
    var profesionalesArray = Array.isArray(host && host.profesionales) ? host.profesionales : [];
    var miCp = ((host && host.aliado && host.aliado.codigo_postal) || '').trim();
    if (miCp) {
      profesionalesArray = profesionalesArray.filter(function (p) {
        var cp = ((p && (p.codigo_postal || p.zona)) || '').trim();
        return /^\d{5}$/.test(cp) && /^\d{5}$/.test(miCp) && cp.slice(0, 2) === miCp.slice(0, 2);
      });
    }
    return profesionalesArray.some(function (p) { return p && p.rol != null; })
      ? profesionalesArray.filter(function (p) { return p && p.rol === 'Titular'; })
      : profesionalesArray;
  }

  function resolverFichaRecomendada(host, id) {
    if (!host || !host.aliado || !Number.isSafeInteger(id) || id < 1) return null;
    var miCodigo = String(host.codigoAliado || host.aliado.codigo || '').trim();
    if (!miCodigo) return null;
    return profesionalesContactables(host).find(function (p) {
      return p && Number(p.id) === id && !!p.nombre && !!p.codigo
        && String(p.codigo).trim() !== miCodigo;
    }) || null;
  }

  function renderProfesionales(host) {
    var listaProfesionales = document.getElementById('profesionales-list');
    if (!listaProfesionales) return;

    listaProfesionales.innerHTML = '';

    var profesionalesDisponibles = profesionalesContactables(host);

    var query = ((document.getElementById('directorio-search') || {}).value || '').trim().toLowerCase();
    var filtrados = query
      ? profesionalesDisponibles.filter(function (p) {
          var nombre = (p.nombre || '').toLowerCase();
          var oficio = (p.oficio || '').toLowerCase();
          var zona = (p.zona || p.codigo_postal || '').toLowerCase();
          return nombre.includes(query) || oficio.includes(query) || zona.includes(query);
        })
      : profesionalesDisponibles;

    if (filtrados.length === 0) {
      renderListaVacia(host, listaProfesionales, query);
      return;
    }

    var contactoPorCodigo = codigosConConversacionActiva(host);

    filtrados.forEach(function (prof) {
      var codigoProf = (prof.codigo || '').toString().trim();
      var tieneConversacion = codigoProf && contactoPorCodigo.has(codigoProf);
      var contactoExistente = tieneConversacion ? contactoPorCodigo.get(codigoProf) : null;

      var esIncompleto = prof.perfil_incompleto === true;
      var nombre = prof.nombre || '(sin nombre)';
      var oficio = prof.oficio || '(sin oficio)';
      var zona = prof.zona || prof.codigo_postal || '(sin zona)';
      var descripcionServicio = (prof.descripcion_servicio || prof.descripcion || '').trim();
      var badgeTexto = tieneConversacion ? 'Negociación activa' : (esIncompleto ? 'Perfil incompleto' : 'DISPONIBLE');
      var scoreMeta = scoreEtiquetaMeta(prof.score, prof.estado_ruana);

      var badgeRuana = tieneConversacion ? 'conversacion-activa' : (esIncompleto ? 'perfil-incompleto' : '');
      var badgeTipo = tieneConversacion ? 'ruana-badge pendiente' : (esIncompleto ? 'ruana-badge observacion' : 'ruana-badge disponible');
      var avatarHtml = typeof host.renderAvatarHtml === 'function'
        ? host.renderAvatarHtml(prof.foto_perfil_url, nombre, 'profesional-avatar', scoreMeta.status)
        : '';

      var card = document.createElement('div');
      card.className = 'profesional-card' + (esIncompleto ? ' perfil-incompleto' : '');
      card.innerHTML =
        '<div class="profesional-header">' +
          '<div class="profesional-identity">' +
            avatarHtml +
            '<div>' +
              '<div class="profesional-nombre">' + escapeHtmlSafe(host, nombre) + '</div>' +
              '<div class="profesional-oficio-sub">' + escapeHtmlSafe(host, oficio) + ' · ' + escapeHtmlSafe(host, zona) + '</div>' +
            '</div>' +
          '</div>' +
          '<div class="profesional-badge ' + badgeRuana + ' ' + badgeTipo + '"><span class="ruana-badge-dot"></span>' + escapeHtmlSafe(host, badgeTexto) + '</div>' +
        '</div>' +
        '<div class="profesional-score-row">' +
          '<span class="profesional-etiqueta ' + scoreMeta.status + '">' + escapeHtmlSafe(host, scoreMeta.label) + '</span>' +
          (scoreMeta.score >= 100
            ? '<span class="profesional-score ' + scoreMeta.status + '">Score <strong>' + escapeHtmlSafe(host, String(scoreMeta.score)) + '</strong></span>'
            : '') +
        '</div>' +
        (descripcionServicio ? '<div class="profesional-descripcion">' + escapeHtmlSafe(host, descripcionServicio) + '</div>' : '') +
        '<div class="profesional-acciones">' +
          (tieneConversacion
            ? '<button type="button" class="btn-abrir-negociacion btn-abrir-chat" data-contacto-id="' + contactoExistente.id + '" data-id="' + (prof.id || 0) + '"><i data-lucide="messages-square" style="width:16px;height:16px;vertical-align:-2px;margin-right:4px"></i>Abrir conversación</button>'
            : '<button type="button" class="btn-contactar" data-id="' + (prof.id || 0) + '"><i data-lucide="handshake" style="width:16px;height:16px;vertical-align:-2px;margin-right:4px"></i>Contactar</button>') +
        '</div>';
      listaProfesionales.appendChild(card);
    });

    document.querySelectorAll('.btn-contactar').forEach(function (btn) {
      btn.addEventListener('click', function (e) {
        var proId = e.target.dataset.id;
        var profesional = profesionalesDisponibles.find(function (p) { return p.id == proId; });
        if (profesional && profesional.nombre) host.mostrarAvisoPrevioContacto(profesional);
        else alert('No se pudo iniciar el contacto');
      });
    });
    document.querySelectorAll('.btn-abrir-negociacion, .btn-abrir-chat').forEach(function (btn) {
      btn.addEventListener('click', function (e) {
        var contactoId = e.target.dataset.contactoId;
        var proId = e.target.dataset.id;
        var profesional = profesionalesDisponibles.find(function (p) { return p.id == proId; });
        if (contactoId && profesional) host.abrirChatContacto(parseInt(contactoId, 10), profesional);
      });
    });
    if (typeof global.RuanaUI !== 'undefined') global.RuanaUI.initIcons(document.getElementById('profesionales-list'));
  }

  function pedirProximidad(host, listaProfesionales, query) {
    var oficio = (query || '').trim();
    if (!oficio) return;
    var apiBase = typeof global.getApiBase === 'function' ? global.getApiBase() : '';
    var headers = typeof global.getRuanaAuthHeaders === 'function' ? global.getRuanaAuthHeaders() : {};
    fetch(apiBase + '/api/aliado/proximidad?oficio=' + encodeURIComponent(oficio), {
      credentials: 'same-origin',
      headers: headers
    }).then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (!data || data.status !== 'success' || !data.proximidad) return;
        var rec = data.proximidad;
        var card = document.createElement('div');
        card.className = 'profesional-card proximidad-card';
        card.innerHTML =
          '<div class="profesional-header">' +
            '<div class="profesional-identity"><div>' +
              '<div class="profesional-nombre">' + escapeHtmlSafe(host, rec.nombre || 'Profesional cercano') + '</div>' +
              '<div class="profesional-oficio-sub">' + escapeHtmlSafe(host, rec.oficio || oficio) +
                ' · ' + escapeHtmlSafe(host, rec.etiqueta_proximidad || 'Cercano') + '</div>' +
            '</div></div>' +
            '<div class="profesional-badge ruana-badge observacion"><span class="ruana-badge-dot"></span>Cercano</div>' +
          '</div>' +
          '<p class="profesional-descripcion">No hay este oficio en tu provincia. Puedes solicitar contacto a un profesional de una zona cercana.</p>' +
          '<div class="profesional-acciones">' +
            '<button type="button" class="btn-solicitar-proximidad">Solicitar contacto</button>' +
          '</div>';
        listaProfesionales.appendChild(card);
        var btn = card.querySelector('.btn-solicitar-proximidad');
        if (btn) {
          btn.addEventListener('click', function () {
            btn.disabled = true;
            fetch(apiBase + '/api/aliado/proximidad/solicitar', {
              method: 'POST',
              credentials: 'same-origin',
              headers: Object.assign({ 'Content-Type': 'application/json' }, headers),
              body: JSON.stringify({ oficio: oficio, profesional_codigo: rec.codigo || '' })
            }).then(function (r) { return r.json(); })
              .then(function (res) {
                if (res && res.status === 'success' && res.notificado) {
                  btn.textContent = 'Solicitud enviada';
                } else {
                  btn.disabled = false;
                  alert((res && res.message) || 'No se pudo notificar al profesional');
                }
              })
              .catch(function () {
                btn.disabled = false;
                alert('Error de red');
              });
          });
        }
      }).catch(function () {});
  }

  function render(host) {
    renderProfesionales(host);
  }

  function refresh(host) {
    renderProfesionales(host);
  }

  modules.directorio = {
    resolverFichaRecomendada: resolverFichaRecomendada,
    render: render,
    refresh: refresh,
    renderProfesionales: renderProfesionales,
    estadoDirectorioVacio: estadoDirectorioVacio,
    DIRECTORIO_MENSAJE_FUNDADOR_TITULO: DIRECTORIO_MENSAJE_FUNDADOR_TITULO,
    DIRECTORIO_MENSAJE_FUNDADOR: DIRECTORIO_MENSAJE_FUNDADOR,
    DIRECTORIO_SIN_RESULTADOS: DIRECTORIO_SIN_RESULTADOS,
    codigosConConversacionActiva: codigosConConversacionActiva,
    scoreEtiquetaMeta: scoreEtiquetaMeta,
  };
})(typeof window !== 'undefined' ? window : globalThis);
