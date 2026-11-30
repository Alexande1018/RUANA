/**
 * Validación de código postal español en el cliente (formato inmediato;
 * existencia real contra /api/territorio/resolver-cp). El backend es la
 * fuente de verdad.
 */
(function (global) {
  'use strict';

  var MENSAJE = 'Ese código postal no existe';

  function normalizar(valor) {
    return String(valor == null ? '' : valor).replace(/\s+/g, '');
  }

  function esFormatoValido(cp) {
    return /^(0[1-9]|[1-4][0-9]|5[0-2])[0-9]{3}$/.test(cp);
  }

  function validarFormato(valor) {
    var cp = normalizar(valor);
    if (!esFormatoValido(cp)) {
      return { ok: false, cp: cp, message: MENSAJE };
    }
    return { ok: true, cp: cp, message: null };
  }

  function validarEnServidor(valor) {
    var formato = validarFormato(valor);
    if (!formato.ok) {
      return Promise.resolve(formato);
    }
    var url = '/api/territorio/resolver-cp?cp=' + encodeURIComponent(formato.cp);
    return fetch(url)
      .then(function (resp) {
        return resp.json().then(function (data) {
          var valido = !!(data && data.valido === true);
          return {
            ok: valido,
            cp: formato.cp,
            message: valido ? null : ((data && data.message) || MENSAJE),
            preview: data && data.preview,
            ciudad: data && data.ciudad
          };
        });
      })
      .catch(function () {
        return { ok: true, cp: formato.cp, message: null, sinConfirmacion: true };
      });
  }

  global.RuanaCodigoPostal = {
    MENSAJE: MENSAJE,
    normalizar: normalizar,
    esFormatoValido: esFormatoValido,
    validarFormato: validarFormato,
    validarEnServidor: validarEnServidor
  };
})(typeof window !== 'undefined' ? window : globalThis);
