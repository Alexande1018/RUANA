/**
 * Módulo PrivatePanel `solicitudes` (Campamento Base).
 * Render de entrantes / propias / historial y tarjetas de solicitud.
 * PrivatePanel conserva fachadas delgadas que delegan aquí.
 * Acciones (invite code, envío) siguen en PrivatePanel.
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

  var ESTADO_ORDEN = {
    pendiente: 0,
    candidato_pendiente: 1,
    atendida: 2,
    contestada: 2,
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

  function normalizarEstadoSolicitud(solicitud) {
    var estado = (solicitud && solicitud.estado ? solicitud.estado : 'pendiente').toLowerCase();
    if (estado === 'contestada') return 'atendida';
    return estado;
  }

  function ordenarPorEstadoYFecha(a, b) {
    var ea = normalizarEstadoSolicitud(a);
    var eb = normalizarEstadoSolicitud(b);
    var pa = ESTADO_ORDEN[ea] != null ? ESTADO_ORDEN[ea] : 9;
    var pb = ESTADO_ORDEN[eb] != null ? ESTADO_ORDEN[eb] : 9;
    if (pa !== pb) return pa - pb;
    var fa = new Date(a.creado_en || a.fecha || a.created_at || 0).getTime();
    var fb = new Date(b.creado_en || b.fecha || b.created_at || 0).getTime();
    return fb - fa;
  }

  function formatoFechaCorta(valor) {
    if (!valor) return '';
    var fecha = new Date(valor);
    if (Number.isNaN(fecha.getTime())) return '';
    return fecha.toLocaleString('es-ES', { dateStyle: 'medium', timeStyle: 'short' });
  }

  function getApiBaseSafe() {
    if (typeof global.getApiBase === 'function') return global.getApiBase();
    return '';
  }

  function getAuthHeadersSafe(extra) {
    if (typeof global.getRuanaAuthHeaders === 'function') {
      return global.getRuanaAuthHeaders(extra || {});
    }
    return extra || {};
  }

  function codigoAliadoHost(host) {
    return String((host && (host.codigoAliado || (host.aliado && host.aliado.codigo))) || '').trim();
  }

  function codigoAsignadoSolicitud(solicitud) {
    return String((solicitud && solicitud.asignada_a_codigo) || '').trim();
  }

  function etiquetaEstado(estado) {
    if (estado === 'atendida') {
      return { label: 'Atendida', badgeClass: 'ruana-badge atendida' };
    }
    if (estado === 'candidato_pendiente') {
      return { label: 'Candidato pendiente', badgeClass: 'ruana-badge warning' };
    }
    return { label: 'Pendiente', badgeClass: 'ruana-badge pendiente' };
  }

  function esRecomendacionPendiente(solicitud) {
    if (!solicitud) return false;
    if (normalizarEstadoSolicitud(solicitud) !== 'pendiente') return false;
    return !!(solicitud.requiere_aprobacion_proximidad ||
      solicitud.proximidad_estado === 'pendiente_aprobacion');
  }

  function nombreRecomendado(solicitud) {
    return (solicitud && solicitud.proximidad && solicitud.proximidad.nombre) ||
      (solicitud && solicitud.proximidad_nombre) ||
      'este profesional';
  }

  function zonaRecomendado(solicitud) {
    var prox = (solicitud && solicitud.proximidad) || {};
    var cp = String(prox.codigo_postal || (solicitud && solicitud.proximidad_cp) || '').trim();
    var etq = String(prox.etiqueta_proximidad || (solicitud && solicitud.proximidad_zona) || '').trim();
    if (cp && etq) return cp + ' · ' + etq;
    return cp || etq || '';
  }

  function recomendacionesPendientesDe(propias) {
    return (Array.isArray(propias) ? propias : []).filter(esRecomendacionPendiente);
  }

  function appendRecomendacionCard(host, container, solicitud) {
    if (!container) return;
    var card = document.createElement('article');
    card.className = 'solicitud-card recomendacion-card';
    var nombre = nombreRecomendado(solicitud);
    var oficio = (solicitud && (solicitud.oficio || solicitud.zona)) || '';
    var zona = zonaRecomendado(solicitud);
    var meta = [oficio, zona].filter(Boolean).join(' · ');
    var msg = (solicitud && solicitud.mensaje_solicitante) ||
      ('No hay este oficio en tu provincia. Te recomendamos a ' + nombre +
        ', el más cercano a tu código postal.');
    card.innerHTML =
      '<p class="recomendacion-kicker">Cercano a tu código postal</p>' +
      '<h3 class="recomendacion-nombre">Te recomendamos a ' + escapeHtmlSafe(host, nombre) + '</h3>' +
      '<p class="recomendacion-msg">' + escapeHtmlSafe(host, msg) + '</p>' +
      (meta ? '<p class="recomendacion-meta">' + escapeHtmlSafe(host, meta) + '</p>' : '') +
      '<div class="recomendacion-actions solicitud-actions">' +
        '<button type="button" class="btn-aceptar-proximidad" data-id="' + ((solicitud && solicitud.id) || 0) + '">Aceptar a ' + escapeHtmlSafe(host, nombre) + '</button>' +
        '<button type="button" class="btn-pedir-recomendacion" data-id="' + ((solicitud && solicitud.id) || 0) + '">Pedir a los aliados de tu provincia que recomienden a alguien</button>' +
        '<button type="button" class="btn-invitar-cercano" data-id="' + ((solicitud && solicitud.id) || 0) + '">Invita a alguien que conozcas más cerca de tu CP</button>' +
      '</div>';
    container.appendChild(card);
  }

  function actualizarContadorSubseccion(wrapId, count) {
    var wrap = document.getElementById(wrapId);
    if (!wrap) return;
    var badge = wrap.querySelector('[data-solicitudes-count]');
    if (!badge) return;
    if (count > 0) {
      badge.textContent = String(count);
      badge.hidden = false;
    } else {
      badge.textContent = '';
      badge.hidden = true;
    }
  }

  function appendGrupoHeader(container, titulo, count) {
    var header = document.createElement('div');
    header.className = 'solicitudes-group-header';
    header.innerHTML =
      '<span class="solicitudes-group-title">' + escapeHtmlSafe(null, titulo) + '</span>' +
      (count > 0 ? '<span class="solicitudes-group-count">' + count + '</span>' : '');
    container.appendChild(header);
  }

  /**
   * Append de una tarjeta de solicitud al contenedor.
   * @param {object} host PrivatePanel
   * @param {HTMLElement} container
   * @param {object} solicitud
   * @param {boolean} conBotonConocer
   */
  function appendSolicitudCard(host, container, solicitud, conBotonConocer) {
    if (!container) return;
    if (!conBotonConocer && esRecomendacionPendiente(solicitud)) {
      appendRecomendacionCard(host, container, solicitud);
      return;
    }
    var card = document.createElement('div');
    var texto = solicitud.descripcion || solicitud.texto || '(sin descripción)';
    var por = solicitud.solicitante_nombre || solicitud.por || '(sin autor)';
    var zona = solicitud.oficio || solicitud.zona || '(sin oficio)';
    var estado = normalizarEstadoSolicitud(solicitud);
    card.className = 'solicitud-card estado-' + estado;
    var estadoInfo = etiquetaEstado(estado);
    var fechaFmt = formatoFechaCorta(solicitud.creado_en || solicitud.fecha || solicitud.created_at || '');
    var atendidoPor = solicitud.atendido_por_nombre || solicitud.atendido_por_codigo || '';
    var atendidoAt = formatoFechaCorta(solicitud.atendido_at || '');
    var candidatoPor = solicitud.candidato_por_nombre || solicitud.candidato_por_codigo || '';
    var candidatoAt = formatoFechaCorta(solicitud.candidato_at || '');
    var asignadaCodigo = codigoAsignadoSolicitud(solicitud);
    var asignadaAMi = !!asignadaCodigo && asignadaCodigo === codigoAliadoHost(host);
    var asignadaA = solicitud.asignada_a_nombre || solicitud.asignada_a_codigo || '';
    var metaExtraParts = [];
    if (estado === 'atendida' && (atendidoPor || atendidoAt)) {
      metaExtraParts.push(
        '<div class="meta-item"><span class="meta-label">Atendida por</span><span class="meta-value"><span class="solicitud-timeline-dot"></span>' +
        escapeHtmlSafe(host, atendidoPor || '—') + (atendidoAt ? ' · ' + atendidoAt : '') + '</span></div>'
      );
    }
    if (estado === 'candidato_pendiente' && candidatoPor) {
      metaExtraParts.push(
        '<div class="meta-item"><span class="meta-label">Candidato propuesto por</span><span class="meta-value">' +
        escapeHtmlSafe(host, candidatoPor) + (candidatoAt ? ' · ' + candidatoAt : '') + '</span></div>'
      );
    }
    if (asignadaA) {
      metaExtraParts.push(
        '<div class="meta-item"><span class="meta-label">Asignada a</span><span class="meta-value">' +
        escapeHtmlSafe(host, asignadaA) + '</span></div>'
      );
    }
    var metaExtra = metaExtraParts.join('');
    var mostrarAtender = conBotonConocer && estado === 'pendiente' && asignadaAMi;
    var mostrarConocer = conBotonConocer && estado === 'pendiente' && !asignadaAMi;
    var esPropiaPendiente = !conBotonConocer && estado === 'pendiente';
    var bloqueRecomienda = '';
    if (esPropiaPendiente && (solicitud.destino === 'buscando_ayuda' || solicitud.etiqueta_busqueda)) {
      bloqueRecomienda = '<p class="solicitud-buscando">Buscando ayuda</p>';
    } else if (esPropiaPendiente && solicitud.mensaje_solicitante) {
      bloqueRecomienda = '<p class="solicitud-buscando">' + escapeHtmlSafe(host, solicitud.mensaje_solicitante) + '</p>';
    }
    card.innerHTML =
      '<div class="solicitud-card-header">' +
        '<div class="solicitud-texto">' + escapeHtmlSafe(host, texto) + '</div>' +
        '<span class="solicitud-estado-badge ' + estadoInfo.badgeClass + '"><span class="ruana-badge-dot"></span>' + estadoInfo.label + '</span>' +
      '</div>' +
      '<div class="solicitud-meta">' +
        '<div class="meta-item">' +
          '<span class="meta-label">Por</span>' +
          '<span class="meta-value">' + escapeHtmlSafe(host, por) + '</span>' +
        '</div>' +
        '<div class="meta-item">' +
          '<span class="meta-label">Oficio</span>' +
          '<span class="meta-value">' + escapeHtmlSafe(host, zona) + '</span>' +
        '</div>' +
        (fechaFmt ? '<div class="meta-item"><span class="meta-label">Fecha</span><span class="meta-value">' + fechaFmt + '</span></div>' : '') +
        metaExtra +
      '</div>' +
      bloqueRecomienda +
      (mostrarAtender
        ? '<div class="solicitud-actions"><button type="button" class="btn-atender" data-id="' + (solicitud.id || 0) + '"><i data-lucide="check" style="width:16px;height:16px;vertical-align:-2px;margin-right:6px"></i>Aceptar solicitud</button></div>'
        : '') +
      (mostrarConocer
        ? '<div class="solicitud-actions"><button type="button" class="btn-conocer" data-id="' + (solicitud.id || 0) + '"><i data-lucide="user-plus" style="width:16px;height:16px;vertical-align:-2px;margin-right:6px"></i>Conozco a alguien</button></div>'
        : '');
    container.appendChild(card);
  }

  function recargarSolicitudes(host) {
    var apiBase = getApiBaseSafe();
    return fetch(apiBase + '/api/solicitudes', {
      credentials: 'same-origin',
      headers: getAuthHeadersSafe(),
    }).then(function (resp) {
      if (!resp.ok) return;
      return resp.json().then(function (dataSol) {
        if (dataSol && typeof dataSol === 'object' && !Array.isArray(dataSol)) {
          host.solicitudesEntrantes = Array.isArray(dataSol.entrantes) ? dataSol.entrantes : [];
          host.solicitudesPropias = Array.isArray(dataSol.propias) ? dataSol.propias : [];
          host.solicitudesHistorial = Array.isArray(dataSol.historial) ? dataSol.historial : [];
        }
        renderSolicitudes(host);
      });
    }).catch(function () {});
  }

  function postAccionSolicitud(host, path, id) {
    var apiBase = getApiBaseSafe();
    return fetch(apiBase + '/api/solicitudes/' + id + '/' + path, {
      method: 'POST',
      credentials: 'same-origin',
      headers: getAuthHeadersSafe({ 'Content-Type': 'application/json' }),
    }).then(function (resp) {
      return resp.json().catch(function () { return {}; }).then(function (data) {
        if (!resp.ok) {
          alert(data.error || data.message || 'No se pudo completar la acción');
          return;
        }
        if (host.solicitudSuccess && data.mensaje) {
          host.solicitudSuccess.textContent = '✓ ' + data.mensaje;
          host.solicitudSuccess.classList.add('show');
          setTimeout(function () {
            host.solicitudSuccess.classList.remove('show');
          }, 5000);
        }
        return recargarSolicitudes(host);
      });
    }).catch(function (e) {
      alert('Error de conexión: ' + (e.message || e));
    });
  }

  function bindAccionesEn(container, host) {
    if (!container) return;
    container.querySelectorAll('.btn-aceptar-proximidad').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var id = parseInt(btn.getAttribute('data-id'), 10);
        if (!id) return;
        btn.disabled = true;
        postAccionSolicitud(host, 'aceptar-proximidad', id);
      });
    });
    container.querySelectorAll('.btn-pedir-recomendacion').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var id = parseInt(btn.getAttribute('data-id'), 10);
        if (!id) return;
        btn.disabled = true;
        postAccionSolicitud(host, 'pedir-recomendacion-grupo', id);
      });
    });
    container.querySelectorAll('.btn-invitar-cercano').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var id = parseInt(btn.getAttribute('data-id'), 10);
        if (!id) return;
        btn.disabled = true;
        var done = Promise.resolve();
        if (typeof host.generarCodigoInvitarCercanoCp === 'function') {
          done = Promise.resolve(host.generarCodigoInvitarCercanoCp(id));
        }
        done.catch(function () {}).then(function () {
          btn.disabled = false;
        });
      });
    });
  }

  function bindAccionesPropias(host) {
    bindAccionesEn(host.solicitudesPropiasList, host);
    bindAccionesEn(document.getElementById('solicitudes-recomendacion-list'), host);
    bindAccionesEn(document.getElementById('inicio-recomendacion-list'), host);
  }

  function renderListaRecomendaciones(host, recomendaciones) {
    var wrap = document.getElementById('solicitudes-recomendacion-wrap');
    var list = document.getElementById('solicitudes-recomendacion-list');
    if (!wrap || !list) return false;
    list.innerHTML = '';
    if (!recomendaciones.length) {
      wrap.hidden = true;
      actualizarContadorSubseccion('solicitudes-recomendacion-wrap', 0);
      return true;
    }
    wrap.hidden = false;
    recomendaciones.forEach(function (solicitud) {
      appendSolicitudCard(host, list, solicitud, false);
    });
    actualizarContadorSubseccion('solicitudes-recomendacion-wrap', recomendaciones.length);
    return true;
  }

  function renderInicioRecomendacion(host, recomendaciones) {
    var wrap = document.getElementById('inicio-recomendacion-wrap');
    var list = document.getElementById('inicio-recomendacion-list');
    if (!wrap || !list) return;
    list.innerHTML = '';
    if (!recomendaciones.length) {
      wrap.hidden = true;
      wrap.classList.remove('is-visible');
      return;
    }
    wrap.hidden = false;
    wrap.classList.add('is-visible');
    recomendaciones.forEach(function (solicitud) {
      appendSolicitudCard(host, list, solicitud, false);
    });
  }

  function renderListaPropias(host, propias) {
    var recomendaciones = recomendacionesPendientesDe(propias);
    var tieneBloqueRecomendacion = renderListaRecomendaciones(host, recomendaciones);
    renderInicioRecomendacion(host, recomendaciones);
    if (!host.solicitudesPropiasList) return;
    host.solicitudesPropiasList.innerHTML = '';
    var resto = tieneBloqueRecomendacion
      ? propias.filter(function (s) { return !esRecomendacionPendiente(s); })
      : propias.slice();
    var propiasWrap = document.getElementById('solicitudes-propias-wrap');
    if (resto.length === 0) {
      if (!recomendaciones.length) {
        host.solicitudesPropiasList.innerHTML = '<p class="solicitudes-empty">Aún no has enviado ninguna solicitud. Usa Conexiones para crear una.</p>';
        if (propiasWrap) propiasWrap.hidden = false;
      } else if (propiasWrap) {
        propiasWrap.hidden = true;
      }
      return;
    }
    if (propiasWrap) propiasWrap.hidden = false;
    var enCurso = resto.filter(function (s) {
      var e = normalizarEstadoSolicitud(s);
      return e === 'pendiente' || e === 'candidato_pendiente';
    });
    var atendidas = resto.filter(function (s) {
      return normalizarEstadoSolicitud(s) === 'atendida';
    });
    if (enCurso.length) {
      appendGrupoHeader(host.solicitudesPropiasList, 'En curso', enCurso.length);
      enCurso.forEach(function (solicitud) {
        appendSolicitudCard(host, host.solicitudesPropiasList, solicitud, false);
      });
    }
    if (atendidas.length) {
      appendGrupoHeader(host.solicitudesPropiasList, 'Atendidas', atendidas.length);
      atendidas.forEach(function (solicitud) {
        appendSolicitudCard(host, host.solicitudesPropiasList, solicitud, false);
      });
    }
  }

  function renderListaHistorial(host, historial) {
    if (!host.solicitudesHistorialList) return;
    host.solicitudesHistorialList.innerHTML = '';
    if (historial.length === 0) {
      host.solicitudesHistorialList.innerHTML = '<p class="solicitudes-empty">Aún no hay solicitudes cerradas o con candidato en tu provincia</p>';
      return;
    }
    historial.forEach(function (solicitud) {
      appendSolicitudCard(host, host.solicitudesHistorialList, solicitud, false);
    });
  }

  /**
   * Renderizar solicitudes de la provincia: entrantes, propias e historial.
   * @param {object} host PrivatePanel
   */
  function renderSolicitudes(host) {
    var entrantes = Array.isArray(host.solicitudesEntrantes) ? host.solicitudesEntrantes.slice() : [];
    var propias = Array.isArray(host.solicitudesPropias) ? host.solicitudesPropias.slice() : [];
    var historial = Array.isArray(host.solicitudesHistorial) ? host.solicitudesHistorial.slice() : [];

    entrantes.sort(ordenarPorEstadoYFecha);
    propias.sort(ordenarPorEstadoYFecha);
    historial.sort(ordenarPorEstadoYFecha);

    if (host.solicitudesList) {
      host.solicitudesList.innerHTML = '';
      if (entrantes.length === 0) {
        host.solicitudesList.innerHTML = '<p class="solicitudes-empty">No hay solicitudes entrantes en este momento</p>';
      } else {
        entrantes.forEach(function (solicitud) {
          appendSolicitudCard(host, host.solicitudesList, solicitud, true);
        });
      }
      document.querySelectorAll('#solicitudes-list .btn-atender').forEach(function (btn) {
        btn.addEventListener('click', function (e) {
          var el = e.currentTarget || e.target.closest('.btn-atender');
          var id = parseInt(el && el.dataset ? el.dataset.id : '0', 10);
          if (!id) return;
          el.disabled = true;
          postAccionSolicitud(host, 'atender', id);
        });
      });
      document.querySelectorAll('#solicitudes-list .btn-conocer').forEach(function (btn) {
        btn.addEventListener('click', function (e) {
          var el = e.currentTarget || e.target.closest('.btn-conocer');
          host.generateInviteCode(el && el.dataset ? el.dataset.id : null);
        });
      });
    }

    renderListaPropias(host, propias);
    bindAccionesPropias(host);
    renderListaHistorial(host, historial);

    actualizarContadorSubseccion('solicitudes-entrantes-wrap', entrantes.length);
    actualizarContadorSubseccion('solicitudes-propias-wrap', propias.length);
    actualizarContadorSubseccion('solicitudes-historial-wrap', historial.length);

    var contactosMod = global.RuanaAliadoModules && global.RuanaAliadoModules.contactos;
    if (contactosMod && typeof contactosMod.renderEncargosActivos === 'function') {
      try {
        contactosMod.renderEncargosActivos(host);
      } catch (err) {
        console.error('Error pintando encargos activos:', err);
      }
    }

    var semMod = global.RuanaAliadoModules && global.RuanaAliadoModules.solicitudesSemanales;
    if (semMod && typeof semMod.renderSeccion === 'function') {
      try {
        semMod.renderSeccion(host);
      } catch (err) {
        console.error('Error pintando solicitudes semanales:', err);
      }
    }

    if (typeof global.RuanaUI !== 'undefined') {
      global.RuanaUI.initIcons(document.querySelector('.solicitudes-zone'));
      global.RuanaUI.initIcons(document.getElementById('inicio-recomendacion-wrap'));
    }
    if (global.AliadoShell && typeof global.AliadoShell.refresh === 'function') {
      global.AliadoShell.refresh();
    } else if (global.AliadoShell && typeof global.AliadoShell.updateNavBadges === 'function') {
      global.AliadoShell.updateNavBadges();
    }
  }

  function render(host) {
    renderSolicitudes(host);
  }

  function refresh(host) {
    renderSolicitudes(host);
  }

  modules.solicitudes = {
    render: render,
    refresh: refresh,
    renderSolicitudes: renderSolicitudes,
    appendSolicitudCard: appendSolicitudCard,
  };
})(typeof window !== 'undefined' ? window : globalThis);
