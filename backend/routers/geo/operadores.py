"""Operadores geoespaciais ($geoNear, $geoWithin, $near) e /rotas-comparar."""

from __future__ import annotations

import math
import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from pymongo.errors import OperationFailure

from . import config, viagem

router = APIRouter()

class OperadoresRequest(BaseModel):
    centro: list[float] = Field(..., min_length=2, max_length=2, description="[lng, lat]")
    raioKm: float = Field(50.0, gt=0, le=2_000)
    limite: int = Field(5, ge=1, le=20)


PROJECAO_OPERADORES = {"_id": 0, "endToEndId": 1, "municipio": 1, "uf": 1, "local": 1, "dispositivo.id": 1}


def _amostra(cursor, limite: int) -> list[dict]:
    return list(cursor.limit(limite))


def _geo_near_resultado(ponto: dict, raio_km: float, limite: int) -> dict:
    """`$geoNear` — o estágio de agregação, não o operador de find().

    Resolve exatamente a lacuna de `$near`/`$nearSphere`: roda dentro de um
    pipeline (aqui combinado com `$facet`, mas aceita `$match`/`$group`/etc
    normalmente) e devolve a distância calculada por documento — nenhum dos
    dois operadores de find() faz isso. A troca é a posição fixa: `$geoNear`
    precisa ser o primeiro estágio do pipeline.
    """
    pipeline = [
        {"$geoNear": {
            "near": ponto,
            # `key` resolve a ambiguidade entre os índices 2dsphere de `local`.
            "key": config.CAMPO_GEO,
            "distanceField": "distanciaMetros",
            "maxDistance": raio_km * 1000,
            "spherical": True,
        }},
        {"$facet": {
            "amostra": [
                {"$group": {"_id": "$dispositivo.id", "documento": {"$first": "$$ROOT"}}},
                {"$replaceWith": "$documento"},
                {"$sort": {"distanciaMetros": 1, "dispositivo.id": 1}},
                {"$limit": limite},
                {"$project": {
                    "_id": 0, "endToEndId": 1, "municipio": 1, "uf": 1, "local": 1, "dispositivo.id": 1,
                    "distanciaMetros": {"$round": ["$distanciaMetros", 0]},
                }},
            ],
            "total": [{"$count": "n"}],
        }},
    ]
    base = {"operador": "$geoNear", "colecao": config.GEO_COLECAO, "query": pipeline}
    try:
        saida = list(config.colecao.aggregate(pipeline))
    except OperationFailure as erro:
        # Degrada só este card: os outros quatro operadores continuam na tela.
        return {
            **base,
            "erro": erro.details.get("errmsg", str(erro)) if erro.details else str(erro),
            "descricao": "O servidor recusou o $geoNear nesta coleção; veja o erro e o ADR 0001.",
            "contagem": None,
            "amostra": [],
        }
    bloco = saida[0] if saida else {}
    total = (bloco.get("total") or [{}])[0].get("n", 0)
    return {
        **base,
        "amostra_por_terminal": True,
        "descricao": (
            "Estágio de agregação: ordena por distância E devolve a distância calculada, ao "
            "contrário de $near/$nearSphere. Combina com outros estágios no mesmo pipeline "
            "(aqui, $facet) — a troca é ter que ser o primeiro estágio. Com mais de um índice "
            "2dsphere no campo, `key` diz qual usar."
        ),
        "contagem": total,
        "amostra": bloco.get("amostra", []),
    }


@router.post("/operadores")
def operadores_geo(pedido: OperadoresRequest):
    """Demo B2 — os cinco operadores/estágios de consulta geoespacial do
    MongoDB lado a lado, sobre a mesma geometria: `$geoWithin`, `$geoIntersects`,
    `$near`, `$nearSphere` (todos com `$geometry`) e `$geoNear`.

    `$near`/`$nearSphere` são operadores de `find()`: não funcionam dentro de
    `$match` de um pipeline de agregação, então não têm `count_documents` aqui
    — a mesma restrição do MongoDB, não uma limitação desta demo. `$geoNear`
    resolve isso: é o caminho de agregação, primeiro estágio obrigatório.
    """
    lng, lat = pedido.centro
    if not (-180 <= lng <= 180 and -90 <= lat <= 90):
        raise HTTPException(status_code=422, detail="centro fora do intervalo [lng, lat] válido.")

    poligono = viagem._poligono_quadrado(pedido.centro, pedido.raioKm)
    ponto = {"type": "Point", "coordinates": [lng, lat]}

    filtro_within = {"local": {"$geoWithin": {"$geometry": poligono}}}
    filtro_intersects = {"local": {"$geoIntersects": {"$geometry": poligono}}}
    filtro_near = {"local": {"$near": {"$geometry": ponto, "$maxDistance": pedido.raioKm * 1000}}}
    filtro_near_sphere = {"local": {"$nearSphere": {"$geometry": ponto, "$maxDistance": pedido.raioKm * 1000}}}

    return {
        "centro": pedido.centro,
        "raioKm": pedido.raioKm,
        "poligono": poligono,
        "resultados": [
            {
                "operador": "$geoWithin",
                "descricao": "Documentos cujo ponto está inteiramente dentro da geometria informada.",
                "query": filtro_within,
                "contagem": config.colecao.count_documents(filtro_within),
                "amostra": _amostra(config.colecao.find(filtro_within, PROJECAO_OPERADORES), pedido.limite),
            },
            {
                "operador": "$geoIntersects",
                "descricao": (
                    "Documentos cuja geometria cruza a geometria informada. Sobre dados do tipo "
                    "Point, coincide com $geoWithin — a diferença aparece com LineString/Polygon "
                    "armazenados, que este dataset não tem."
                ),
                "query": filtro_intersects,
                "contagem": config.colecao.count_documents(filtro_intersects),
                "amostra": _amostra(config.colecao.find(filtro_intersects, PROJECAO_OPERADORES), pedido.limite),
            },
            {
                "operador": "$near",
                "descricao": (
                    "Ordena por proximidade ao ponto; exige índice geoespacial. Não devolve a "
                    "distância no resultado. Esta demo exibe os primeiros documentos, sem contar o total."
                ),
                "query": filtro_near,
                "contagem": None,
                "amostra": _amostra(config.colecao.find(filtro_near, PROJECAO_OPERADORES), pedido.limite),
            },
            {
                "operador": "$nearSphere",
                "descricao": (
                    "Mesma ordenação de $near, mas sempre esférica. Sobre índice 2dsphere com dado "
                    "GeoJSON os dois convergem — a diferença só aparece com índice 2d legado."
                ),
                "query": filtro_near_sphere,
                "contagem": None,
                "amostra": _amostra(config.colecao.find(filtro_near_sphere, PROJECAO_OPERADORES), pedido.limite),
            },
            _geo_near_resultado(ponto, pedido.raioKm, pedido.limite),
        ],
    }


@router.get("/rotas-comparar")
def comparar_rotas(
    lng: float = -46.6333, lat: float = -23.5505, raioKm: float = 50,
):
    """Rotas sintéticas regionais, sem persistência; classificação feita no Atlas."""
    if not all(math.isfinite(v) for v in (lng, lat, raioKm)) or not (
        -74 <= lng <= -34 and -34 <= lat <= 6 and 0 < raioKm <= 2000
    ):
        raise HTTPException(status_code=422, detail="Centro deve estar no Brasil e raio entre 0 e 2000 km.")
    centro = [lng, lat]
    area = viagem._poligono_quadrado(centro, raioKm)

    def ponto(leste, norte):
        return [lng + leste / (111.32 * math.cos(math.radians(lat))), lat + norte / 111.32]

    # Distâncias independem do raio: ampliar a área muda os predicados.
    # B cruza o centro com os extremos fora nos raios menores.
    rotas = [
        {"id": "A", "nome": "Percurso local", "local": {"type": "LineString", "coordinates": [
            ponto(-12, -8), ponto(0, 5), ponto(15, 8)]}},
        {"id": "B", "nome": "Travessia regional", "local": {"type": "LineString", "coordinates": [
            ponto(-80, -5), ponto(80, -5)]}},
        {"id": "C", "nome": "Ligação distante", "local": {"type": "LineString", "coordinates": [
            ponto(-20, 130), ponto(35, 130)]}},
    ]
    filtros = {op: {"local": {op: {"$geometry": area}}}
               for op in ("$geoWithin", "$geoIntersects")}
    pipeline = [{"$documents": rotas}, {"$facet": {
        op.removeprefix("$"): [{"$match": filtro}, {"$project": {"_id": 0, "id": 1}}]
        for op, filtro in filtros.items()
    }}]
    inicio = time.perf_counter()
    saida = list(config.banco.aggregate(pipeline, maxTimeMS=10_000))
    bloco = saida[0] if saida else {}
    return {
        "origem": "rotas sintéticas enviadas via $documents; predicados executados no Atlas",
        "centro": centro, "raioKm": raioKm, "poligono": area, "rotas": rotas,
        "ms": round((time.perf_counter() - inicio) * 1000, 2),
        "pipeline": pipeline,
        "resultados": [{"operador": op, "query": filtro,
                        "ids": [r["id"] for r in bloco.get(op.removeprefix("$"), [])]}
                       for op, filtro in filtros.items()],
    }
