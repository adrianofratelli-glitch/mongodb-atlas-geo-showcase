"""Painel 03: /search com $search geo + texto + facetas."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from pymongo.errors import OperationFailure

from . import apoio, config

router = APIRouter()

class SearchRequest(BaseModel):
    # O termo deixou de ser obrigatório: a pergunta da investigação é "o que
    # existe em volta deste terminal", e o nome é um refinamento opcional em
    # cima dela — não o ponto de partida.
    termo: str = Field("", max_length=120)
    centro: list[float] | None = Field(None, min_length=2, max_length=2, description="[lng, lat]")
    raioKm: float = Field(25.0, gt=0, le=2_000)
    categorias: list[str] = Field(default_factory=list, max_length=10)
    limite: int = Field(20, ge=1, le=100)
    # Âncora da investigação: a compra contestada. Quando vem preenchida, o
    # centro sai da coordenada do terminal dela, e não de um município escolhido
    # num select — que é o que tornava o painel uma busca de catálogo.
    endToEndId: str | None = Field(None, max_length=64)


def _ancora_da_contestacao(end_to_end_id: str) -> dict[str, Any]:
    """A compra sob disputa: o ponto de partida real de uma investigação."""
    doc = config.colecao.find_one(
        {"endToEndId": end_to_end_id},
        {
            "_id": 0, "endToEndId": 1, "clienteId": 1, "estabelecimento": 1,
            "municipio": 1, "uf": 1, "local": 1, "dispositivo": 1, "ts": 1,
            "valor": 1, "status": 1, "localizacaoMeta": 1,
        },
    )
    if not doc:
        raise HTTPException(status_code=404, detail=f"Transação {end_to_end_id} não encontrada.")
    doc["valor"] = str(doc.get("valor"))
    if hasattr(doc.get("ts"), "isoformat"):
        doc["ts"] = doc["ts"].isoformat()
    return doc


@router.post("/search")
def geo_search(pedido: SearchRequest):
    """Demo C — relevância textual, filtro geográfico e facetas em uma stage.

    O `filter` do `$vectorSearch` não aceita operadores geoespaciais; aqui o
    caminho é `$search`, onde `geoWithin` é um operador de primeira classe.
    """
    disponivel, mensagem = apoio._search_disponivel()
    if not disponivel:
        return {"estado": "nao_configurado", "mensagem": mensagem, "index": config.GEO_SEARCH_INDEX}

    ancora = _ancora_da_contestacao(pedido.endToEndId) if pedido.endToEndId else None
    centro = (ancora["local"]["coordinates"] if ancora else pedido.centro)
    if not centro:
        raise HTTPException(
            status_code=422,
            detail="informe `endToEndId` da compra contestada ou um `centro` [lng, lat].",
        )

    lng, lat = centro
    if not (-180 <= lng <= 180 and -90 <= lat <= 90):
        raise HTTPException(status_code=422, detail="centro fora do intervalo [lng, lat] válido.")

    filtros: list[dict] = [{
        "geoWithin": {
            "path": "local",
            "circle": {
                "center": {"type": "Point", "coordinates": [lng, lat]},
                "radius": pedido.raioKm * 1_000,  # o operador usa metros
            },
        },
    }]
    if pedido.categorias:
        filtros.append({"in": {"path": "estabelecimento.categoria", "value": pedido.categorias}})

    # Sem termo, a pergunta é "o que existe aqui" e o `must` vira a existência do
    # próprio campo: o compound precisa de ao menos uma cláusula pontuável, e um
    # compound só de `filter` devolveria tudo com score zero.
    termo = pedido.termo.strip()
    clausula = (
        {"text": {"query": termo, "path": "estabelecimento.nome", "fuzzy": {"maxEdits": 1}}}
        if termo
        else {"exists": {"path": "estabelecimento.nome"}}
    )
    compound: dict[str, Any] = {"must": [clausula], "filter": filtros}
    if termo:
        # Com termo, nomes iguais ("Padaria da Praça") empatam no texto e a ordem
        # viraria arbitrária. O `near` do próprio Search entra como `should`:
        # soma score para quem está mais perto do centro (pivot = metade do
        # raio, onde o bônus cai pela metade), sem excluir ninguém do raio.
        compound["should"] = [{"near": {
            "path": "local",
            "origin": {"type": "Point", "coordinates": [lng, lat]},
            "pivot": max(pedido.raioKm * 500, 1),
        }}]

    pipeline: list[dict] = [
        {"$search": {
            "index": config.GEO_SEARCH_INDEX,
            "compound": compound,
            "highlight": {"path": "estabelecimento.nome"},
        }},
        {"$addFields": {"score": {"$meta": "searchScore"}, "highlights": {"$meta": "searchHighlights"}}},
    ]
    # A distância volta calculada para a UI e para o teste de aceite: o raio
    # pedido é verificável sem confiar na palavra do operador.
    pipeline += apoio._haversine_stages(
        "km_do_centro",
        lat, lng,
        {"$arrayElemAt": ["$local.coordinates", 1]},
        {"$arrayElemAt": ["$local.coordinates", 0]},
    )
    # A coleção contém compras, mas a pergunta da investigação é "quais
    # estabelecimentos existem aqui?". Deduplicar pelo terminal no cluster
    # impede que vinte compras da mesma maquininha ocupem vinte resultados.
    pipeline += [
        # Sem termo todos empatam no score, e "os mais relevantes" viraria uma
        # ordem arbitrária: a pergunta, aí, é geográfica. O critério de
        # desempate entra ANTES da deduplicação por terminal, para que o
        # documento escolhido de cada terminal seja o certo.
        {"$sort": ({"score": -1, "endToEndId": 1} if termo
                   else {"km_do_centro": 1, "endToEndId": 1})},
        {"$group": {"_id": "$dispositivo.id", "documento": {"$first": "$$ROOT"}}},
        {"$replaceWith": "$documento"},
        {"$sort": ({"score": -1} if termo else {"km_do_centro": 1})},
        {"$limit": pedido.limite},
        {"$project": {
        "_id": 0,
        "endToEndId": 1,
        "terminalId": "$dispositivo.id",
        "estabelecimento": 1,
        "municipio": 1,
        "uf": 1,
        "valor": {"$toString": "$valor"},
        "local": 1,
        "score": {"$round": ["$score", 3]},
        "highlights": 1,
        "km_do_centro": {"$round": ["$km_do_centro", 2]},
    }}]

    pipeline_meta = [{"$searchMeta": {
        "index": config.GEO_SEARCH_INDEX,
        "facet": {
            "operator": {"compound": compound},
            "facets": {
                "categoria": {"type": "string", "path": "estabelecimento.categoria"},
                "uf": {"type": "string", "path": "uf"},
            },
        },
    }}]

    try:
        resultados = list(config.colecao.aggregate(pipeline))
        meta = list(config.colecao.aggregate(pipeline_meta))
    except OperationFailure as erro:
        raise HTTPException(status_code=409, detail=f"$search falhou: {erro.details.get('errmsg', str(erro))}")

    # O terminal da própria compra contestada aparece na vizinhança; marcá-lo
    # evita que o analista o confunda com um estabelecimento vizinho.
    terminal_ancora = (ancora or {}).get("dispositivo", {}).get("id")
    for r in resultados:
        r["e_a_ancora"] = bool(terminal_ancora) and r.get("terminalId") == terminal_ancora

    return {
        "estado": "ok",
        "index": config.GEO_SEARCH_INDEX,
        "ancora": ancora,
        "centro": [lng, lat],
        "ordenacao": "relevância textual + proximidade (near)" if termo else "distância do terminal",
        "resultados": resultados,
        "meta": meta[0] if meta else {},
        "pipeline": pipeline,
        "pipeline_meta": pipeline_meta,
    }
