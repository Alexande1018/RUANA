"""Blueprint territorial: resolución CP → ciudad."""

from flask import Blueprint, jsonify, request

from core.services import codigo_postal as codigo_postal_service
from core.services import territorio_service

territorio_bp = Blueprint("territorio", __name__)


@territorio_bp.route("/api/territorio/resolver-cp", methods=["GET"])
def resolver_cp():
    crudo = request.args.get("cp") or request.args.get("codigo_postal") or ""
    cp, err = codigo_postal_service.validar_codigo_postal_es(crudo, obligatorio=True)
    if err:
        return jsonify({
            "status": "error",
            "valido": False,
            "resuelto": False,
            "codigo_postal": codigo_postal_service.normalizar_codigo_postal(crudo),
            "message": err,
        }), 200
    res = territorio_service.resolver_ciudad_por_cp(cp)
    if not res or not res.get("ciudad"):
        return jsonify({
            "status": "success",
            "valido": True,
            "resuelto": False,
            "codigo_postal": cp,
        })
    return jsonify({
        "status": "success",
        "valido": True,
        "resuelto": True,
        "codigo_postal": cp,
        "ciudad": res["ciudad"],
        "provincia": res.get("provincia") or "",
        "preview": f"Entrarás en la red de RUANA {res['ciudad']}",
    })
