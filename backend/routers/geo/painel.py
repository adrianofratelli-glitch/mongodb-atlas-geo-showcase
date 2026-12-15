"""Rotas de painel: /sinais-ao-vivo (herdada), /status e /municipios."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from . import apoio, config

router = APIRouter()

# ──────────────────────────────────────────── sinal em event time (ASP) ────
COL_SINAIS = "sinais_ao_vivo"
sinais = config.banco[COL_SINAIS]


@router.get("/sinais-ao-vivo")
def sinais_ao_vivo(limite: int = Query(default=12, ge=1, le=50)):
    """
    Sinais de impossible travel materializados pelo processor `geoSinais30s`.

    A diferença para `/geo/impossible-travel` é o *quando*: aqui o cálculo já
    aconteceu na janela, na passagem do evento, e esta rota apenas lê o
    resultado. O painel sob demanda continua existindo — ele responde a
    investigação retrospectiva, que é outra pergunta.

    `plantados` e `emergentes` vêm separados de propósito: o gerador injeta
    pares para a demo ter sinal garantido, e misturar os dois números
    transformaria a garantia em prova.
    """
    try:
        recentes = list(
            sinais.find({}, {"pontos": 0})
            .sort("detectadoEm", -1)
            .limit(limite)
        )
        plantados = sinais.count_documents({"origem": "plantado"})
        emergentes = sinais.count_documents({"origem": "emergente"})
    except Exception as exc:  # noqa: BLE001 - o painel é opcional
        return {
            "estado": "indisponivel",
            "mensagem": f"{config.GEO_DB}.{COL_SINAIS} inacessível ({type(exc).__name__})",
            "sinais": [], "plantados": 0, "emergentes": 0,
        }

    for s in recentes:
        s["_id"] = str(s.get("_id"))
        for extremo in ("de", "para"):
            ponto = s.get(extremo) or {}
            if isinstance(ponto.get("ts"), object) and hasattr(ponto.get("ts"), "isoformat"):
                ponto["ts"] = ponto["ts"].isoformat()
        if hasattr(s.get("detectadoEm"), "isoformat"):
            s["detectadoEm"] = s["detectadoEm"].isoformat()

    return {
        "estado": "ok" if recentes else "sem_sinais",
        "colecao": f"{config.GEO_DB}.{COL_SINAIS}",
        "sinais": recentes,
        "plantados": plantados,
        "emergentes": emergentes,
        "total": plantados + emergentes,
    }


# ────────────────────────────────────────────────────────────── endpoints ────
@router.get("/status")
def status():
    """Estado do dataset, dos índices e do Atlas Search — sem nada hard-coded."""
    try:
        total = config.colecao.estimated_document_count()
        indices = [
            {"nome": nome, "chave": [[campo, tipo] for campo, tipo in definicao.get("key", [])]}
            for nome, definicao in sorted(config.colecao.index_information().items())
        ]
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Coleção {config.GEO_DB}.{config.GEO_COLECAO} indisponível: {type(exc).__name__}")

    search_ok, search_msg = apoio._search_disponivel()
    fraudes = {}
    manifesto = apoio._manifesto()
    if manifesto:
        # A lista vai inteira para a UI: os campos da aba de Geo são seleções,
        # não texto livre — um clienteId digitado errado devolve tela vazia e no
        # palco isso é lido como "a demo não achou nada".
        ids = sorted(apoio._clientes_plantados())
        fraudes = {"clientes": len(ids), "limite_kmh": manifesto.get("limite_kmh"), "lista": ids,
                   "origem": manifesto.get("origem")}

    return {
        "db": config.GEO_DB,
        "colecao": config.GEO_COLECAO,
        "transacoes": total,
        "indices": indices,
        "search": {"index": config.GEO_SEARCH_INDEX, "disponivel": search_ok, "mensagem": search_msg},
        "geocerca": dict(zip(("index", "disponivel", "mensagem"),
                             (config.GEO_GEOCERCA_INDEX, *apoio._estado_search_index(config.GEO_GEOCERCA_INDEX)))),
        "fraudes_plantadas": fraudes,
    }


@router.get("/municipios")
def municipios():
    """Municípios presentes no dataset, com um ponto representativo para centrar o mapa."""
    return {"municipios": apoio._municipios()}
