/* Entre aliados — comunidad de profesionales de RUANA */
(function () {
    'use strict';

    var root = document.getElementById('module-comunidad');
    if (!root) return;

    var els = {
        shell: document.getElementById('ea-shell'),
        notice: document.getElementById('ea-notice'),
        chat: document.getElementById('ea-chat'),
        messages: document.getElementById('ea-messages'),
        input: document.getElementById('ea-input'),
        send: document.getElementById('ea-send'),
        counter: document.getElementById('ea-counter'),
        unread: document.getElementById('ea-unread'),
        reply: document.getElementById('ea-reply'),
        modal: document.getElementById('ea-modal'),
        modalBody: document.getElementById('ea-modal-body'),
        modalActions: document.getElementById('ea-modal-actions')
    };

    var state = { enabled: false, loaded: false, loading: false, replyTo: null, timer: null, member: null, anchor: 0, focusId: 0, highlight: 0 };
    var TOKEN_OK = /^[\p{L}\p{N}]{1,40}$/u;

    function api(path, options) {
        options = options || {};
        options.credentials = 'same-origin';
        options.headers = Object.assign({ 'Content-Type': 'application/json' }, options.headers || {});
        if (typeof window.getRuanaAuthHeaders === 'function') {
            options.headers = window.getRuanaAuthHeaders(options.headers);
        }
        return fetch(path, options).then(function (r) {
            return r.json().catch(function () { return {}; }).then(function (body) {
                return { ok: r.ok, status: r.status, body: body };
            });
        });
    }

    function esc(v) {
        return String(v == null ? '' : v)
            .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    }

    function fecha(iso) {
        if (!iso) return '';
        var s = String(iso);
        if (s.indexOf('T') === -1) s = s.replace(' ', 'T') + 'Z';
        var d = new Date(s);
        if (isNaN(d.getTime())) return '';
        var hoy = new Date();
        var mismoDia = d.toDateString() === hoy.toDateString();
        var hh = String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
        return mismoDia ? hh : d.toLocaleDateString('es-ES', { day: '2-digit', month: 'short' }) + ' · ' + hh;
    }

    // Resalta las @menciones resueltas por el servidor. El texto ya llega escapado:
    // solo se envuelven tokens de letras y números, nunca HTML del mensaje.
    function cuerpoHtml(m) {
        var html = esc(m.body);
        var yo = state.member && state.member.codigo;
        (Array.isArray(m.mentions) ? m.mentions : []).forEach(function (mn) {
            var tok = String((mn && mn.token) || '');
            if (!TOKEN_OK.test(tok)) return;
            var re = new RegExp('(^|[^\\p{L}\\p{N}@])@(' + tok + ')(?![\\p{L}\\p{N}])', 'giu');
            html = html.replace(re, function (_, pre, t) {
                return pre + '<span class="ea-mention' + (mn.codigo === yo ? ' is-me' : '') + '">@' + t + '</span>';
            });
        });
        return html.replace(/\n/g, '<br>');
    }

    function showNotice(html) {
        els.notice.innerHTML = html;
        els.notice.hidden = false;
        els.chat.hidden = true;
    }

    function bindOnce() {
        if (state.bound) return;
        state.bound = true;

        els.input.addEventListener('input', function () {
            els.counter.textContent = els.input.value.length + '/2000';
            autocompletar();
        });
        els.input.addEventListener('keydown', function (e) {
            if (teclaAutocompletar(e)) return;
            if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); enviar(); }
        });
        els.input.addEventListener('blur', function () { setTimeout(cerrarSugerencias, 150); });
        els.send.addEventListener('click', enviar);
        els.messages.addEventListener('click', onMessageClick);
        document.querySelectorAll('[data-aliado-nav="comunidad"]').forEach(function (btn) {
            btn.addEventListener('click', function () { setTimeout(ensureLoaded, 30); });
        });
    }

    function onMessageClick(e) {
        var btn = e.target.closest('[data-ea-action]');
        if (!btn) return;
        var action = btn.getAttribute('data-ea-action');
        var id = btn.getAttribute('data-id');
        if (action === 'like') reaccionar(id);
        else if (action === 'reply') responder(id, btn.getAttribute('data-author'));
        else if (action === 'report') denunciar(id);
        else if (action === 'delete') borrar(id);
    }

    function ensureLoaded() {
        if (state.loaded || state.loading) return;
        state.loading = true;
        api('/api/comunidad/estado').then(function (res) {
            state.loading = false;
            if (res.status === 401) {
                showNotice('Para entrar en <strong>Entre aliados</strong> necesitas iniciar sesión con tu código de aliado. <a href="/aliado">Entrar al panel</a>');
                return;
            }
            if (!res.ok || !res.body.enabled) {
                showNotice('Entre aliados todavía no está abierta. Te avisaremos cuando lo esté.');
                return;
            }
            state.enabled = true;
            state.member = res.body.member || null;
            state.loaded = true;
            els.notice.hidden = true;
            els.chat.hidden = false;
            bindOnce();
            var foco = parseInt(window.__ruanaComunidadFocus || 0, 10) || state.focusId;
            if (foco > 0) enfocar(foco); else cargar();
            arrancarPoll();
        }).catch(function () {
            state.loading = false;
            showNotice('No hemos podido cargar la comunidad. Inténtalo de nuevo en un momento.');
        });
    }

    function arrancarPoll() {
        if (state.timer) clearInterval(state.timer);
        state.timer = setInterval(function () {
            if (!state.enabled) return;
            if (document.hidden) return;
            if (!root.classList.contains('is-active')) return;
            cargar(true);
        }, 15000);
    }

    function cargar(silencioso) {
        var url = state.anchor ? '/api/comunidad/mensajes?limit=45&around=' + state.anchor : '/api/comunidad/mensajes?limit=40';
        return api(url).then(function (res) {
            if (!res.ok) {
                if (res.status === 401 || res.status === 404) { state.enabled = false; }
                return;
            }
            render(res.body.mensajes || []);
            pintarIrAlFinal();
            if (res.body.settings && res.body.settings.unread) {
                els.unread.textContent = res.body.settings.unread + ' sin leer';
                els.unread.hidden = false;
            }
        }).catch(function () { if (!silencioso) showNotice('No hemos podido cargar los mensajes.'); });
    }

    function render(rows) {
        if (!rows.length) {
            els.messages.innerHTML = '<p class="ea-empty">Todavía no hay mensajes. Rompe el hielo: preséntate y cuenta a qué te dedicas.</p>';
            return;
        }
        var html = rows.map(function (m) {
            var mios = state.member && m.author_codigo && m.author_codigo === state.member.codigo;
            var autor = m.author_name || 'Equipo RUANA';
            var meta = [m.oficio, m.codigo_postal].filter(Boolean).join(' · ');
            var acciones = '<button type="button" data-ea-action="like" data-id="' + m.id + '">👍 ' + (m.likes || 0) + '</button>' +
                '<button type="button" data-ea-action="reply" data-id="' + m.id + '" data-author="' + esc(autor) + '">Responder</button>' +
                (mios ? '<button type="button" data-ea-action="delete" data-id="' + m.id + '">Borrar</button>' : '<button type="button" data-ea-action="report" data-id="' + m.id + '">Denunciar</button>');
            var reply = m.reply_to ? '<div class="ea-inline-reply">En respuesta a un mensaje anterior</div>' : '';
            var pin = m.pinned ? '<span class="ea-pin">Fijado</span>' : '';
            return '<article class="ea-msg' + (mios ? ' is-mine' : '') + (Number(m.id) === state.highlight ? ' is-focus' : '') + '" data-id="' + m.id + '">' +
                '<div class="ea-msg-head"><strong>' + esc(autor) + '</strong>' + (meta ? '<span>' + esc(meta) + '</span>' : '') + pin +
                '<time>' + esc(fecha(m.created_at)) + '</time></div>' + reply +
                '<p class="ea-body">' + cuerpoHtml(m) + '</p>' +
                '<div class="ea-actions">' + acciones + '</div>' +
                '</article>';
        }).join('');
        els.messages.innerHTML = html;
    }

    function enviar(confirmar) {
        var texto = (els.input.value || '').trim();
        if (!texto) return;
        var payload = { body: texto, room: 'general' };
        if (state.replyTo) payload.reply_to = state.replyTo;
        if (confirmar) payload.confirmar_no_negociacion = true;
        els.send.disabled = true;
        api('/api/comunidad/mensajes', { method: 'POST', body: JSON.stringify(payload) }).then(function (res) {
            els.send.disabled = false;
            if (res.status === 201) {
                els.input.value = '';
                els.counter.textContent = '0/2000';
                limpiarRespuesta();
                state.anchor = 0;
                cargar();
                return;
            }
            if (res.status === 409) {
                if (res.body.status === 'confirmacion_requerida') return modalConfirmar(texto, res.body);
                return modalBloqueado(texto, res.body);
            }
            alert(res.body.message || 'No se pudo enviar el mensaje.');
        }).catch(function () {
            els.send.disabled = false;
            alert('No se pudo enviar el mensaje.');
        });
    }

    function modalConfirmar(texto, body) {
        abrirModal(
            '<h3>Parece que habláis de un trabajo concreto</h3>' +
            '<p>' + esc(body.mensaje) + '</p>' +
            '<p class="ea-modal-hint">Si solo compartes una experiencia, puedes confirmarlo. Si vais a acordar el trabajo, usad Encargos RUANA.</p>',
            [
                { label: 'No estoy negociando, publicar', primary: true, run: function () { cerrarModal(); publicarConfirmado(texto); } },
                { label: 'Ir a Conexiones', run: function () { cerrarModal(); irA('conexiones'); } },
                { label: 'Editar mensaje', run: cerrarModal }
            ]
        );
    }

    function publicarConfirmado(texto) {
        var payload = { body: texto, room: 'general', confirmar_no_negociacion: true };
        if (state.replyTo) payload.reply_to = state.replyTo;
        api('/api/comunidad/mensajes', { method: 'POST', body: JSON.stringify(payload) }).then(function (res) {
            if (res.status === 201) { els.input.value = ''; els.counter.textContent = '0/2000'; limpiarRespuesta(); state.anchor = 0; cargar(); }
            else if (res.status === 409) modalBloqueado(texto, res.body);
            else alert(res.body.message || 'No se pudo enviar.');
        });
    }

    function modalBloqueado(texto, body) {
        abrirModal(
            '<h3>¡De aquí puede salir un buen trabajo!</h3>' +
            '<p>' + esc(body.mensaje || '') + '</p>' +
            '<p class="ea-modal-hint">Encargos RUANA deja constancia de lo acordado y protege a los dos.</p>',
            [
                { label: 'Ir a Conexiones', primary: true, run: function () { cerrarModal(); irA('conexiones'); } },
                { label: 'Solicitar revisión', run: function () { cerrarModal(); pedirRevision(texto); } },
                { label: 'Editar mensaje', run: cerrarModal }
            ]
        );
    }

    function pedirRevision(texto) {
        api('/api/comunidad/filtro/solicitar-revision', { method: 'POST', body: JSON.stringify({ body: texto, reason: 'Mensaje retenido al publicar' }) }).then(function (res) {
            alert(res.ok ? 'Solicitud enviada. El equipo la revisará.' : (res.body.message || 'No se pudo enviar la solicitud.'));
        });
    }

    function reaccionar(id) {
        api('/api/comunidad/mensajes/' + id + '/reacciones', { method: 'POST', body: JSON.stringify({ reaction: '👍' }) })
            .then(function () { cargar(true); });
    }

    function responder(id, autor) {
        state.replyTo = parseInt(id, 10);
        els.reply.hidden = false;
        els.reply.innerHTML = 'Respondiendo a <strong>' + esc(autor) + '</strong> <button type="button" id="ea-cancel-reply">Cancelar</button>';
        document.getElementById('ea-cancel-reply').onclick = limpiarRespuesta;
        els.input.focus();
    }

    function limpiarRespuesta() {
        state.replyTo = null;
        els.reply.hidden = true;
        els.reply.innerHTML = '';
    }

    function denunciar(id) {
        abrirModal(
            '<h3>Denunciar un mensaje</h3><p>Cuéntanos qué ocurre. Solo lo verá el equipo de RUANA.</p>' +
            '<select id="ea-report-reason">' +
            '<option value="spam">Spam o publicidad</option>' +
            '<option value="acoso">Acoso</option>' +
            '<option value="datos_personales">Datos personales</option>' +
            '<option value="contenido_inapropiado">Contenido inapropiado</option>' +
            '<option value="otro">Otro</option></select>' +
            '<textarea id="ea-report-details" maxlength="500" placeholder="Detalle opcional"></textarea>',
            [
                { label: 'Enviar denuncia', primary: true, run: function () {
                    var reason = document.getElementById('ea-report-reason').value;
                    var details = document.getElementById('ea-report-details').value;
                    cerrarModal();
                    api('/api/comunidad/mensajes/' + id + '/denunciar', { method: 'POST', body: JSON.stringify({ reason: reason, details: details }) })
                        .then(function (res) { alert(res.ok ? 'Gracias. El equipo lo revisará.' : (res.body.message || 'No se pudo enviar.')); });
                } },
                { label: 'Cancelar', run: cerrarModal }
            ]
        );
    }

    function borrar(id) {
        if (!confirm('¿Borrar este mensaje? Dejará de verse en la comunidad.')) return;
        api('/api/comunidad/mensajes/' + id, { method: 'DELETE' }).then(function (res) {
            if (!res.ok) alert(res.body.message || 'No se pudo borrar.');
            cargar();
        });
    }

    function irA(modulo) {
        var btn = document.querySelector('[data-aliado-nav="' + modulo + '"]');
        if (btn) btn.click();
    }

    function abrirModal(html, acciones) {
        els.modalBody.innerHTML = html;
        els.modalActions.innerHTML = '';
        (acciones || []).forEach(function (a) {
            var b = document.createElement('button');
            b.type = 'button';
            b.textContent = a.label;
            if (a.primary) b.className = 'ea-btn-primary';
            b.onclick = a.run;
            els.modalActions.appendChild(b);
        });
        els.modal.hidden = false;
    }

    function cerrarModal() {
        els.modal.hidden = true;
        els.modalBody.innerHTML = '';
        els.modalActions.innerHTML = '';
    }

    // ---- Enlace a un mensaje (#comunidad?m=<id>) --------------------------------
    function enfocar(id) {
        id = parseInt(id, 10);
        if (!id) return;
        window.__ruanaComunidadFocus = 0;
        state.focusId = id;
        if (!state.loaded) { ensureLoaded(); return; }
        state.anchor = id;
        api('/api/comunidad/mensajes?limit=45&around=' + id).then(function (res) {
            if (!res.ok) return;
            render(res.body.mensajes || []);
            pintarIrAlFinal();
            state.focusId = 0;
            try { localStorage.removeItem('ruana_comunidad_pendiente'); } catch (_) {}
            marcarMencionLeidaLocal(id);
            var el = els.messages.querySelector('.ea-msg[data-id="' + id + '"]');
            if (!el) return;
            state.highlight = id;
            el.classList.add('is-focus');
            try { el.scrollIntoView({ block: 'center', behavior: 'smooth' }); } catch (_) { el.scrollIntoView(); }
            setTimeout(function () {
                state.highlight = 0;
                var actual = els.messages.querySelector('.ea-msg[data-id="' + id + '"]');
                if (actual) actual.classList.remove('is-focus');
            }, 6000);
        });
    }

    function pintarIrAlFinal() {
        var tools = root.querySelector('.ea-tools');
        if (!tools) return;
        var btn = document.getElementById('ea-go-latest');
        if (!state.anchor) { if (btn) btn.remove(); return; }
        if (btn) return;
        btn = document.createElement('button');
        btn.type = 'button';
        btn.id = 'ea-go-latest';
        btn.className = 'ea-go-latest';
        btn.textContent = 'Ver lo último';
        btn.addEventListener('click', function () { state.anchor = 0; cargar(); });
        tools.appendChild(btn);
    }

    function marcarMencionLeidaLocal(id) {
        var panel = window.__ruanaPanel;
        var lista = panel && Array.isArray(panel.notificaciones) ? panel.notificaciones : [];
        lista.forEach(function (n) {
            var meta = n && n.metadata && typeof n.metadata === 'object' ? n.metadata : {};
            if (n && n.tipo === 'comunidad_mencion' && Number(meta.message_id) === id) n.leida = 1;
        });
        if (window.RuanaMenciones && typeof window.RuanaMenciones.render === 'function') window.RuanaMenciones.render();
    }

    document.addEventListener('ruana-comunidad-foco', function (e) {
        enfocar(e && e.detail && e.detail.id);
    });

    // ---- Autocompletado de @menciones ---------------------------------------
    var sug = { box: null, items: [], idx: 0, start: -1, timer: null, seq: 0 };

    function cajaSugerencias() {
        if (sug.box) return sug.box;
        sug.box = document.createElement('div');
        sug.box.className = 'ea-mention-list';
        sug.box.id = 'ea-mention-list';
        sug.box.setAttribute('role', 'listbox');
        sug.box.hidden = true;
        sug.box.addEventListener('mousedown', function (e) { e.preventDefault(); });
        sug.box.addEventListener('click', function (e) {
            var b = e.target.closest('[data-ea-idx]');
            if (b) elegir(parseInt(b.getAttribute('data-ea-idx'), 10));
        });
        els.input.parentNode.insertBefore(sug.box, els.input);
        return sug.box;
    }

    function tokenEnCursor() {
        var pos = els.input.selectionStart || 0;
        var antes = els.input.value.slice(0, pos);
        var m = antes.match(/(^|[^\p{L}\p{N}@])@([\p{L}\p{N}]{0,30})$/u);
        return m ? { start: pos - m[2].length - 1, q: m[2], end: pos } : null;
    }

    function autocompletar() {
        var t = tokenEnCursor();
        if (!t) { cerrarSugerencias(); return; }
        sug.start = t.start;
        clearTimeout(sug.timer);
        sug.timer = setTimeout(function () {
            var seq = ++sug.seq;
            api('/api/comunidad/miembros?q=' + encodeURIComponent(t.q)).then(function (res) {
                if (seq !== sug.seq) return;
                var lista = (res.ok && Array.isArray(res.body.miembros)) ? res.body.miembros : [];
                pintarSugerencias(lista);
            });
        }, 160);
    }

    function pintarSugerencias(lista) {
        var box = cajaSugerencias();
        sug.items = lista;
        sug.idx = 0;
        if (!lista.length) { cerrarSugerencias(); return; }
        box.innerHTML = lista.map(function (a, i) {
            var meta = [a.oficio, a.zona].filter(Boolean).join(' · ');
            return '<button type="button" role="option" class="ea-mention-option' + (i === 0 ? ' is-active' : '') + '" data-ea-idx="' + i + '">' +
                '<strong>' + esc(a.nombre) + '</strong>' + (meta ? '<span>' + esc(meta) + '</span>' : '') + '</button>';
        }).join('');
        box.hidden = false;
    }

    function cerrarSugerencias() {
        sug.items = [];
        if (sug.box) { sug.box.hidden = true; sug.box.innerHTML = ''; }
    }

    function elegir(i) {
        var a = sug.items[i];
        var t = tokenEnCursor();
        if (!a || !t) { cerrarSugerencias(); return; }
        var v = els.input.value;
        var insert = '@' + a.token + ' ';
        els.input.value = v.slice(0, t.start) + insert + v.slice(t.end).replace(/^\s+/, '');
        var caret = t.start + insert.length;
        els.input.focus();
        try { els.input.setSelectionRange(caret, caret); } catch (_) {}
        els.counter.textContent = els.input.value.length + '/2000';
        cerrarSugerencias();
    }

    function teclaAutocompletar(e) {
        if (!sug.box || sug.box.hidden || !sug.items.length) return false;
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault();
            sug.idx = (sug.idx + (e.key === 'ArrowDown' ? 1 : sug.items.length - 1)) % sug.items.length;
            Array.prototype.forEach.call(sug.box.children, function (b, i) { b.classList.toggle('is-active', i === sug.idx); });
            return true;
        }
        if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); elegir(sug.idx); return true; }
        if (e.key === 'Escape') { e.preventDefault(); cerrarSugerencias(); return true; }
        return false;
    }

    window.RuanaEntreAliados = { enfocar: enfocar };

    els.modal.addEventListener('click', function (e) {
        if (e.target === els.modal) cerrarModal();
    });

    if (root.classList.contains('is-active')) ensureLoaded();
    else {
        var mo = new MutationObserver(function () {
            if (root.classList.contains('is-active')) { ensureLoaded(); mo.disconnect(); }
        });
        mo.observe(root, { attributes: true, attributeFilter: ['class'] });
    }
})();
