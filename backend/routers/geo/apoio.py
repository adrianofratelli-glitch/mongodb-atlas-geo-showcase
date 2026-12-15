"""Utilidades: haversine, manifesto de plantados, explain, estado do índice Search, municípios e preflight."""

from __future__ import annotations

import json
from typing import Any

from . import config

# Caches: municípios e manifesto mudam apenas quando o seed roda de novo.
_municipios_cache: list[dict[str, Any]] | None = None
_manifesto_cache: dict[str, Any] | None = None


# ─────────────────────────────────────────────────────────────── helpers ────
def _haversine_stages(destino: str, lat1: Any, lng1: Any, lat2: Any, lng2: Any) -> list[dict]:
    """Haversine em MQL puro — sem `$function` e sem trazer dado à aplicação.

    a  = sin²(Δφ/2) + cos φ₁ · cos φ₂ · sin²(Δλ/2)
    km = 2R · asin(√a)

    Tudo num único `$addFields` com `$let` aninhado: a versão em quatro stages
    encadeadas custava quatro passadas completas sobre o resultado da janela —
    medido em `executionStats`, era a maior fatia do tempo do pipeline.
    """
    return [{"$addFields": {destino: {"$let": {
        "vars": {
            "phi1": {"$degreesToRadians": lat1},
            "phi2": {"$degreesToRadians": lat2},
            "dphi": {"$degreesToRadians": {"$subtract": [lat2, lat1]}},
            "dlmb": {"$degreesToRadians": {"$subtract": [lng2, lng1]}},
        },
        "in": {"$let": {
            "vars": {"a": {"$add": [
                {"$pow": [{"$sin": {"$divide": ["$$dphi", 2]}}, 2]},
                {"$multiply": [
                    {"$cos": "$$phi1"},
                    {"$cos": "$$phi2"},
                    {"$pow": [{"$sin": {"$divide": ["$$dlmb", 2]}}, 2]},
                ]},
            ]}},
            # $min contra 1 protege o $asin de erro de arredondamento em pares
            # praticamente antipodais.
            "in": {"$multiply": [
                2 * config.RAIO_TERRA_KM,
                {"$asin": {"$sqrt": {"$min": ["$$a", 1]}}},
            ]},
        }},
    }}}}]


def _manifesto() -> dict[str, Any]:
    """Manifesto dos pares plantados: `demo_metadata` do banco, senão o arquivo.

    O banco vem primeiro porque é ele que a API consulta: um seed num banco
    `*_test` grava o manifesto só lá, sem reescrever o arquivo versionado. O
    arquivo continua como fallback para bancos semeados antes dessa mudança.

    Só o manifesto vindo do banco fica em cache. O fallback do arquivo é
    relido a cada chamada: um banco fora do ar ou ainda sem `--ensure` não
    pode prender a API no arquivo depois que o banco passa a responder.
    """
    global _manifesto_cache
    if _manifesto_cache is not None:
        return _manifesto_cache
    manifesto: dict[str, Any] = {}
    try:
        meta = config.banco["demo_metadata"].find_one({"_id": config.ID_METADATA}) or {}
    except Exception:  # noqa: BLE001 - sem banco, tenta o arquivo
        meta = {}
    if meta.get("clientesPlantados"):
        manifesto = {"clientes": meta["clientesPlantados"], "limite_kmh": meta.get("limiteKmh"), "origem": "banco"}
    elif config.ARQUIVO_FRAUDES.exists():
        try:
            dados = json.loads(config.ARQUIVO_FRAUDES.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            dados = {}
        if dados.get("clientes"):
            manifesto = {"clientes": dados["clientes"], "limite_kmh": dados.get("limite_kmh"), "origem": "arquivo"}
    if manifesto.get("origem") == "banco":
        _manifesto_cache = manifesto
    return manifesto


def _clientes_plantados() -> set[str]:
    """IDs cujo par de impossible travel foi plantado pelo seed (gabarito sintético)."""
    return {c["clienteId"] if isinstance(c, dict) else c for c in _manifesto().get("clientes", [])}


def _milhar(n: int) -> str:
    """150000 → "150.000" — a tela é pt-BR e o número aparece dentro da frase."""
    return f"{n:,}".replace(",", ".")


def _resumo_plano(explain: dict) -> dict[str, Any]:
    """Extrai do explain só o que a tela precisa comparar."""
    planner = explain.get("queryPlanner", {})
    vencedor = planner.get("winningPlan", {})
    # MongoDB 7+ aninha o plano clássico em `queryPlan` quando o SBE está ativo.
    raiz = vencedor.get("queryPlan", vencedor)

    estagios: list[str] = []
    indice = None
    nodo: dict | None = raiz
    while isinstance(nodo, dict):
        if nodo.get("stage"):
            estagios.append(nodo["stage"])
        if nodo.get("indexName"):
            indice = nodo["indexName"]
        proximo = nodo.get("inputStage")
        if proximo is None and nodo.get("inputStages"):
            proximo = nodo["inputStages"][0]
        nodo = proximo

    stats = explain.get("executionStats", {})
    return {
        "estagios": estagios,
        "estagio_vencedor": estagios[0] if estagios else None,
        "indice_usado": indice,
        "nReturned": stats.get("nReturned"),
        "totalKeysExamined": stats.get("totalKeysExamined"),
        "totalDocsExamined": stats.get("totalDocsExamined"),
        "executionTimeMillis": stats.get("executionTimeMillis"),
    }


def _comando_explain(filtro: dict, hint: str) -> str:
    """O explain executado por `_explain_find`, em sintaxe mongosh."""
    return (
        f'db.{config.GEO_COLECAO}.find({json.dumps(filtro, ensure_ascii=False)})\n'
        f'  .hint("{hint}")\n'
        f'  .explain("executionStats")'
    )


def _explain_find(filtro: dict, hint: str) -> dict[str, Any]:
    comando = {
        "explain": {"find": config.GEO_COLECAO, "filter": filtro, "hint": hint},
        "verbosity": "executionStats",
    }
    # O texto mongosh sai do mesmo dicionário enviado ao servidor.
    enviado = comando["explain"]
    return {**_resumo_plano(config.banco.command(comando)), "comando": _comando_explain(enviado["filter"], enviado["hint"])}


def _estado_search_index(nome: str) -> tuple[bool, str]:
    """O índice existe E está READY/consultável?

    Conferir só o nome não basta: `$search` contra índice ausente ou ainda em
    BUILDING devolve vazio sem erro, e "zero resultados" seria lido na tela
    como resposta do motor.
    """
    try:
        indices = list(config.colecao.list_search_indexes(nome))
    except Exception as exc:  # driver antigo, permissão ou cluster sem Search
        return False, f"não foi possível listar os search indexes ({type(exc).__name__})"
    if not indices:
        return False, f"crie o índice {nome} com scripts/create_search_index_geo.sh"
    indice = indices[0]
    if indice.get("status") != "READY" or indice.get("queryable") is False:
        return False, f"índice {nome} ainda não está consultável (status {indice.get('status') or 'desconhecido'})"
    return True, "disponível"


def _search_disponivel() -> tuple[bool, str]:
    return _estado_search_index(config.GEO_SEARCH_INDEX)


def _municipios() -> list[dict[str, Any]]:
    global _municipios_cache
    if _municipios_cache is None:
        _municipios_cache = list(config.colecao.aggregate([
            {"$group": {
                "_id": {"municipio": "$municipio", "uf": "$uf"},
                "transacoes": {"$sum": 1},
                "centro": {"$first": "$local.coordinates"},
            }},
            {"$sort": {"transacoes": -1}},
            {"$project": {
                "_id": 0,
                "municipio": "$_id.municipio",
                "uf": "$_id.uf",
                "transacoes": 1,
                "centro": 1,
            }},
        ], allowDiskUse=True))
    return _municipios_cache


def preflight_checks() -> dict[str, dict[str, Any]]:
    """Entra no `/preflight` do `main.py`; o Search é opcional e não reprova."""
    try:
        total = config.colecao.estimated_document_count()
    except Exception as exc:
        return {"geo_dataset": {"ok": False, "message": f"indisponível ({type(exc).__name__})"}}
    search_ok, search_msg = _search_disponivel()
    return {
        "geo_dataset": {
            "ok": total > 0,
            "message": f"{total} transações em {config.GEO_DB}.{config.GEO_COLECAO}" if total else "execute scripts/seed_geo.py",
        },
        "geo_search": {"ok": search_ok, "message": search_msg},
        "geo_geocerca": dict(zip(("ok", "message"), _estado_search_index(config.GEO_GEOCERCA_INDEX))),
    }
