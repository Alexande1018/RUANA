from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(shutil.which("node") is None, reason="Node requerido para ejecutar el JS de acceso")
def test_el_acceso_conserva_solo_destinos_generales_de_aliados():
    web = Path(__file__).resolve().parents[1] / "web"
    result = subprocess.run(
        [
            shutil.which("node"), "-e",
            r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
const start = source.indexOf('async completeLogin(result) {');
const end = source.indexOf('registerUrlWithUtms(code) {', start);
assert.ok(start !== -1 && end > start, 'No se encontró el método de acceso');
const method = source.slice(start, end).trim();

(async () => {
    for (const [hash, expected] of [
        ['#comunidad', '/aliado#comunidad'],
        ['#conexiones', '/aliado#conexiones'],
        ['', '/aliado'],
        ['#perfil', '/aliado'],
        ['#comunidad?m=42', '/aliado'],
        ['#Conexiones', '/aliado'],
        ['#comunidad%20', '/aliado'],
        ['#conexiones-extra', '/aliado'],
    ]) {
        const session = new Map();
        const location = {hash, href: '/'};
        const complete = vm.runInNewContext('({' + method + '}).completeLogin', {
            window: {location},
            sessionStorage: {setItem: (key, value) => session.set(key, value)},
            setTimeout: resolve => resolve(),
        });
        await complete.call({authCard: {classList: {add() {}}}}, {
            session_id: 'sesion-de-prueba',
            codigo: 'aliado-de-prueba',
        });
        assert.equal(location.href, expected, 'destino para fragmento ' + hash);
        assert.equal(session.get('ruana_session_id'), 'sesion-de-prueba');
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
""",
            str(web / "index.html"),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr or result.stdout
