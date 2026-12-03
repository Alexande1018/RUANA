/* Actividad autenticada. Sin exportaciones ni datos de contacto. */
(function () {
    'use strict';
    const button = document.getElementById('uso-aliados-cargar');
    if (!button) return;
    const days = document.getElementById('uso-aliados-dias');
    const status = document.getElementById('uso-aliados-estado');
    const result = document.getElementById('uso-aliados-resultado');
    const tbody = document.getElementById('uso-aliados-filas');
    const format = new Intl.DateTimeFormat('es-ES', {
        timeZone: 'Europe/Madrid', dateStyle: 'short', timeStyle: 'short'
    });

    function formatted(iso) {
        const date = new Date(iso);
        return iso && Number.isFinite(date.getTime()) ? format.format(date) : 'Sin entrada';
    }

    async function load() {
        const sessionId = sessionStorage.getItem('admin_session_id');
        result.hidden = true;
        tbody.replaceChildren();
        if (!sessionId) { status.textContent = 'Inicia sesión como administrador.'; return; }
        button.disabled = true;
        days.disabled = true;
        status.textContent = 'Consultando entradas…';
        try {
            const response = await fetch('/api/admin/uso-aliados?dias=' + encodeURIComponent(days.value), {
                headers: { 'X-Ruana-Session-Id': sessionId }, credentials: 'same-origin', cache: 'no-store'
            });
            if (!response.ok) throw new Error('No disponible');
            const data = await response.json();
            for (const aliado of data.aliados) {
                const tr = document.createElement('tr');
                for (const value of [aliado.nombre, aliado.oficio, aliado.cp, formatted(aliado.panel), formatted(aliado.comunidad)]) {
                    const td = document.createElement('td');
                    td.textContent = value || '—';
                    tr.appendChild(td);
                }
                tbody.appendChild(tr);
            }
            status.textContent = 'Panel: ' + data.panel + ' · Entre aliados: ' + data.comunidad
                + ' · Aliados distintos por sección (hora peninsular).';
            result.hidden = data.aliados.length === 0;
        } catch (_) {
            status.textContent = 'No se pudieron consultar las entradas. Vuelve a intentarlo.';
        } finally {
            button.disabled = false;
            days.disabled = false;
        }
    }

    button.addEventListener('click', load);
    days.addEventListener('change', load);
})();
