/**
 * Inicio: aviso de menciones en Entre aliados (notificaciones «comunidad_mencion»).
 * Lleva al mensaje (#comunidad?m=<id>) y marca la notificación como leída.
 */
(function (global) {
  'use strict';

  var BOX_ID = 'inicio-menciones-aviso';
  var cerradas = {};
  var ultimaFirma = '';

  function apiBase() {
    return typeof global.getApiBase === 'function' ? global.getApiBase() : '';
  }

  function authHeaders() {
    return typeof global.getRuanaAuthHeaders === 'function' ? global.getRuanaAuthHeaders({}) : {};
  }

  function host() {
    return global.__ruanaPanel || null;
  }

  function meta(n) {
    var m = n && n.metadata;
    if (typeof m === 'string') {
      try { m = JSON.parse(m); } catch (_) { m = {}; }
    }
    return m && typeof m === 'object' ? m : {};
  }

  function pendientes() {
    var h = host();
    var lista = h && Array.isArray(h.notificaciones) ? h.notificaciones : [];
    return lista
      .filter(function (n) {
        return n && n.tipo === 'comunidad_mencion' && Number(n.leida) === 0 && !cerradas[n.id] && meta(n).message_id;
      })
      .sort(function (a, b) { return (Number(b.id) || 0) - (Number(a.id) || 0); });
  }

  function marcarLeida(n) {
    var h = host();
    var codigo = (h && (h.codigoAliado || (h.aliado && h.aliado.codigo))) || '';
    n.leida = 1;
    if (!codigo || !n.id) return;
    try {
      fetch(
        apiBase() + '/api/aliados/' + encodeURIComponent(codigo) + '/notificaciones/' + encodeURIComponent(n.id) + '/leida',
        { method: 'POST', credentials: 'same-origin', headers: authHeaders() }
      ).catch(function () {});
    } catch (_) { /* ignore */ }
  }

  function abrir(n) {
    var id = parseInt(meta(n).message_id, 10);
    marcarLeida(n);
    render();
    if (id) global.location.hash = '#comunidad?m=' + id;
  }

  function render() {
    var box = document.getElementById(BOX_ID);
    if (!box) return;
    var lista = pendientes();
    var firma = lista.map(function (n) { return n.id; }).join(',');
    if (firma === ultimaFirma && (lista.length > 0) === !box.hidden) return;
    ultimaFirma = firma;
    if (!lista.length) {
      box.hidden = true;
      box.innerHTML = '';
      return;
    }
    var n = lista[0];
    box.innerHTML = '';
    var icon = document.createElement('span');
    icon.className = 'ea-mention-banner__icon';
    icon.setAttribute('aria-hidden', 'true');
    icon.textContent = '@';
    var copy = document.createElement('div');
    copy.className = 'ea-mention-banner__copy';
    var title = document.createElement('strong');
    title.textContent = n.titulo || 'Te han nombrado en Entre aliados';
    var body = document.createElement('p');
    body.textContent = n.mensaje || '';
    copy.appendChild(title);
    copy.appendChild(body);
    if (lista.length > 1) {
      var mas = document.createElement('small');
      mas.textContent = lista.length === 2 ? 'Y otra mención más' : 'Y ' + (lista.length - 1) + ' menciones más';
      copy.appendChild(mas);
    }
    var acciones = document.createElement('div');
    acciones.className = 'ea-mention-banner__actions';
    var ver = document.createElement('button');
    ver.type = 'button';
    ver.className = 'ea-mention-banner__open';
    ver.textContent = 'Ver mensaje';
    ver.addEventListener('click', function () { abrir(n); });
    var cerrar = document.createElement('button');
    cerrar.type = 'button';
    cerrar.className = 'ea-mention-banner__close';
    cerrar.setAttribute('aria-label', 'Ocultar aviso');
    cerrar.textContent = '×';
    cerrar.addEventListener('click', function () { cerradas[n.id] = true; render(); });
    acciones.appendChild(ver);
    acciones.appendChild(cerrar);
    box.appendChild(icon);
    box.appendChild(copy);
    box.appendChild(acciones);
    box.hidden = false;
  }

  function init() {
    render();
    setInterval(render, 4000);
    document.addEventListener('aliado-module-change', render);
  }

  global.RuanaMenciones = { render: render, pendientes: pendientes };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})(window);
