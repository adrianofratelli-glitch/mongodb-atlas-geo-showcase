"""Painel 04: /geocerca-comparar ($search × 2dsphere) e terminais."""

from __future__ import annotations

import math
import time
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from pymongo.errors import OperationFailure

from . import apoio, config

router = APIRouter()

# ───────────────────────────────────── geocerca: dois motores, mesma pergunta ────

# Mesmas categorias de scripts/seed_geo.py (CATEGORIAS). Seleção, não texto
# livre: uma categoria inexistente devolveria geocerca vazia nos dois motores.
CATEGORIAS_DATASET = ["alimentação", "combustível", "farmácia", "vestuário", "serviços"]

# Fatores de raio por vértice: a geocerca é um heptágono irregular, porque uma
# zona de entrega ou de risco real não é um círculo. Fixos para a mesma
# seleção desenhar sempre o mesmo polígono.
_FATORES_GEOCERCA = (1.0, 0.75, 1.1, 0.85, 1.2, 0.7, 0.95)


def _poligono_geocerca(centro: list[float], raio_km: float) -> dict:
    """Heptágono irregular (anel fechado, sentido anti-horário) em torno do centro.

    Geometria sintética de exemplo, não limite real de zona de entrega ou de
    área de risco. A longitude é corrigida por cos(lat), como em
    `_poligono_quadrado`, e a latitude fica dentro de [-89,9; 89,9].
    """
    lng, lat = centro
    cos_lat = max(math.cos(math.radians(lat)), 0.1)
    anel = []
    n = len(_FATORES_GEOCERCA)
    for k, fator in enumerate(_FATORES_GEOCERCA):
        angulo = 2 * math.pi * k / n
        r = raio_km * fator
        anel.append([
            round(min(max(lng + r * math.cos(angulo) / (111.32 * cos_lat), -179.9), 179.9), 6),
            round(min(max(lat + r * math.sin(angulo) / 111.32, -89.9), 89.9), 6),
        ])
    anel.append(list(anel[0]))
    return {"type": "Polygon", "coordinates": [anel]}


def _densificar_anel(poligono: dict, passo_graus: float = 0.05) -> dict:
    """Vértices intermediários a cada ~`passo_graus` ao longo de cada aresta.

    O Search traça a aresta como reta no plano lng/lat (cartesiana); o 2dsphere,
    como arco geodésico. Em arestas de centenas de km os dois traçados se
    afastam e um ponto perto da borda cai dentro num e fora no outro. Com
    arestas curtas, arco e reta praticamente coincidem: os dois motores passam
    a responder à mesma geometria. 0,05° ≈ 5,5 km.
    """
    anel = poligono["coordinates"][0]
    saida: list[list[float]] = []
    for (x1, y1), (x2, y2) in zip(anel, anel[1:]):
        passos = max(1, math.ceil(max(abs(x2 - x1), abs(y2 - y1)) / passo_graus))
        for i in range(passos):
            t = i / passos
            saida.append([round(x1 + (x2 - x1) * t, 6), round(y1 + (y2 - y1) * t, 6)])
    saida.append(list(anel[0]))
    return {"type": "Polygon", "coordinates": [saida]}


def _resumo_explain_agregacao(explain: dict) -> dict[str, Any]:
    """Tempo no servidor e plano de um `explain` de agregação.

    Com estágios (`stages`), o tempo é o `executionTimeMillisEstimate` do último,
    que é cumulativo. Pipeline todo empurrado para a camada de query não tem
    `stages`: aí vale o `executionStats` do topo. Nada do bloco do mongot é
    repassado inteiro: ele traz o host do nó, que não vai para a tela.
    """
    estagios = explain.get("stages")
    if not estagios:
        plano = apoio._resumo_plano(explain)
        return {**plano, "ms_servidor": plano.get("executionTimeMillis"), "primeiro_estagio": plano.get("estagio_vencedor")}
    primeiro = estagios[0]
    nome = next((chave for chave in primeiro if chave.startswith("$")), None)
    resumo: dict[str, Any] = {
        "primeiro_estagio": nome,
        "ms_servidor": estagios[-1].get("executionTimeMillisEstimate"),
        "docs_do_primeiro_estagio": primeiro.get("nReturned"),
    }
    if nome == "$cursor":
        resumo.update(apoio._resumo_plano(primeiro["$cursor"]))
    return resumo


def _explain_agregacao(pipeline: list[dict]) -> dict[str, Any]:
    return _resumo_explain_agregacao(config.banco.command({
        "explain": {"aggregate": config.GEO_COLECAO, "pipeline": pipeline, "cursor": {}},
        "verbosity": "executionStats",
    }))


def _mediana(valores: list[float]) -> float | None:
    if not valores:
        return None
    ordenados = sorted(valores)
    meio = len(ordenados) // 2
    return ordenados[meio] if len(ordenados) % 2 else (ordenados[meio - 1] + ordenados[meio]) / 2


class GeocercaRequest(BaseModel):
    centro: list[float] = Field(..., min_length=2, max_length=2, description="[lng, lat]")
    raioKm: float = Field(15.0, ge=1, le=600)
    categoria: str = Field("farmácia", max_length=32)
    # Refinamento só do lado do Search: entra como `should`, ordena por
    # relevância e não muda o conjunto. Por isso a comparação continua justa.
    termo: str = Field("", max_length=60)
    execucoes: int = Field(3, ge=1, le=5)
    # Arestas curtas: o Search (reta lng/lat) e o 2dsphere (geodésica) passam a
    # ver a mesma borda. Ver `_densificar_anel`.
    densificar: bool = False


def _agrupar_por_terminal() -> list[dict]:
    """O mesmo `$group` nos dois motores: é ele que torna a resposta comparável."""
    return [
        {"$group": {
            "_id": "$dispositivo.id",
            "compras": {"$sum": 1},
            "nome": {"$first": "$estabelecimento.nome"},
            "municipio": {"$first": "$municipio"},
            "uf": {"$first": "$uf"},
            "local": {"$first": "$local"},
        }},
        {"$sort": {"_id": 1}},
    ]


def _pipelines_geocerca(poligono: dict, categoria: str, termo: str = "") -> dict[str, list[dict] | None]:
    """Os pipelines da geocerca, montados num lugar só (endpoint e bench usam estes).

    - `nativo` e `search`: o MESMO trabalho (filtro polígono + categoria e o
      mesmo `$group`). São estes que entram na comparação de resposta e de
      latência; sem texto, nenhum dos lados pontua.
    - `relevancia` (só com termo): o `compound` com o texto como `should`.
      Pontuar e ordenar é trabalho que o nativo não faz, por isso é medido à
      parte, como custo extra do Search, e não entra na comparação.
    """
    filtro_search = [
        {"geoWithin": {"path": "local", "geometry": poligono}},
        {"in": {"path": "estabelecimento.categoria", "value": [categoria]}},
    ]
    nativo = [
        {"$match": {"estabelecimento.categoria": categoria, "local": {"$geoWithin": {"$geometry": poligono}}}},
        *_agrupar_por_terminal(),
    ]
    search = [
        {"$search": {"index": config.GEO_GEOCERCA_INDEX, "compound": {"filter": filtro_search},
                     "returnStoredSource": True}},
        *_agrupar_por_terminal(),
    ]
    relevancia = None
    if termo:
        relevancia = [
            {"$search": {"index": config.GEO_GEOCERCA_INDEX, "compound": {
                "filter": filtro_search,
                "should": [{"text": {"query": termo, "path": "estabelecimento.nome", "fuzzy": {"maxEdits": 1}}}],
            }, "returnStoredSource": True}},
            # Um por terminal: as compras do mesmo terminal empatam no score.
            {"$group": {
                "_id": "$dispositivo.id",
                "nome": {"$first": "$estabelecimento.nome"},
                "municipio": {"$first": "$municipio"},
                "score": {"$max": {"$meta": "searchScore"}},
            }},
            # Score zero = o termo não casou com o nome: não é "relevante".
            {"$match": {"score": {"$gt": 0}}},
            {"$sort": {"score": -1, "_id": 1}},
            {"$limit": 5},
            {"$project": {"_id": 0, "terminalId": "$_id", "nome": 1, "municipio": 1,
                          "score": {"$round": ["$score", 3]}}},
        ]
    return {"nativo": nativo, "search": search, "relevancia": relevancia}


def _msg_erro(erro: OperationFailure) -> str:
    return (erro.details or {}).get("errmsg", str(erro))


def comparar_terminais(nativo: list[dict], search: list[dict]) -> dict[str, Any]:
    """Resposta dos dois motores, terminal a terminal (usado também pelo bench)."""
    por_id_nativo = {t["_id"]: t.get("compras") for t in nativo}
    por_id_search = {t["_id"]: t.get("compras") for t in search}
    return {
        "mesmo_conjunto": set(por_id_nativo) == set(por_id_search),
        "mesmas_compras": por_id_nativo == por_id_search,
        "so_nativo": sorted(set(por_id_nativo) - set(por_id_search)),
        "so_search": sorted(set(por_id_search) - set(por_id_nativo)),
        "compras_divergentes": sorted(
            i for i in set(por_id_nativo) & set(por_id_search) if por_id_nativo[i] != por_id_search[i]
        ),
    }


@router.post("/geocerca-comparar")
def geocerca_comparar(pedido: GeocercaRequest):
    """Demo D — a mesma geocerca respondida pelo 2dsphere nativo e pelo Atlas Search.

    Pergunta: "quais terminais da categoria X estão dentro desta zona, e com
    quantas compras?". Os pipelines comparados fazem o mesmo trabalho (filtro +
    `$group`, sem pontuação): a resposta é comparável terminal a terminal e a
    latência, justa. Cada motor roda `execucoes` vezes, alternados (parede,
    inclui a rede), e um `explain` (servidor). Com termo, o `compound` com o
    texto como `should` roda à parte, uma vez e em explain: é o custo extra da
    relevância, que só o Search tem. A MQL devolvida é a que foi executada.

    Se o conjunto divergir, a divergência aparece na resposta (borda
    cartesiana do Search × geodésica do 2dsphere), sem ajuste. Falha do lado
    Search degrada só o cartão dele: o nativo continua medido.
    """
    lng, lat = pedido.centro
    if not (-180 <= lng <= 180 and -90 <= lat <= 90):
        raise HTTPException(status_code=422, detail="centro fora do intervalo [lng, lat] válido.")
    if pedido.categoria not in CATEGORIAS_DATASET:
        raise HTTPException(status_code=422, detail=f"categoria deve ser uma de {', '.join(CATEGORIAS_DATASET)}.")

    poligono = _poligono_geocerca(pedido.centro, pedido.raioKm)
    if pedido.densificar:
        poligono = _densificar_anel(poligono)
    termo = pedido.termo.strip()
    pipelines = _pipelines_geocerca(poligono, pedido.categoria, termo)
    pipeline_nativo, pipeline_search, pipeline_relevancia = (
        pipelines["nativo"], pipelines["search"], pipelines["relevancia"])

    search_ok, search_msg = apoio._estado_search_index(config.GEO_GEOCERCA_INDEX)
    erro_search = None if search_ok else search_msg
    tempos_nativo: list[float] = []
    tempos_search: list[float] = []
    nativo_saida: list[dict] = []
    search_saida: list[dict] = []

    try:
        for _ in range(pedido.execucoes):
            inicio = time.perf_counter()
            nativo_saida = list(config.colecao.aggregate(pipeline_nativo, maxTimeMS=20_000))
            tempos_nativo.append((time.perf_counter() - inicio) * 1000)
            if erro_search is None:
                inicio = time.perf_counter()
                try:
                    search_saida = list(config.colecao.aggregate(pipeline_search, maxTimeMS=20_000))
                except OperationFailure as erro:
                    erro_search = _msg_erro(erro)
                else:
                    tempos_search.append((time.perf_counter() - inicio) * 1000)
        plano_nativo = _explain_agregacao(pipeline_nativo)
    except OperationFailure as erro:
        raise HTTPException(status_code=409, detail=f"Geocerca falhou: {_msg_erro(erro)}")

    # Lado Search: explain e relevância degradam só o cartão do Search.
    plano_search = None
    relevancia: dict[str, Any] | None = None
    if erro_search is None:
        try:
            plano_search = _explain_agregacao(pipeline_search)
        except OperationFailure as erro:
            erro_search = f"explain do $search falhou: {_msg_erro(erro)}"
    if erro_search is None and pipeline_relevancia:
        try:
            inicio = time.perf_counter()
            top = list(config.colecao.aggregate(pipeline_relevancia, maxTimeMS=20_000))
            parede = (time.perf_counter() - inicio) * 1000
            plano_rel = _explain_agregacao(pipeline_relevancia)
            relevancia = {"pipeline": pipeline_relevancia, "resultados": top,
                          "ms_parede": round(parede, 1), "plano": plano_rel}
        except OperationFailure as erro:
            relevancia = {"pipeline": pipeline_relevancia, "erro": _msg_erro(erro), "resultados": []}

    def _bloco(terminais: list[dict], tempos: list[float], plano: dict | None) -> dict[str, Any]:
        return {
            "terminais": terminais,
            "n_terminais": len(terminais),
            "compras": sum(t.get("compras", 0) for t in terminais),
            "ms_parede": [round(t, 1) for t in tempos],
            "ms_parede_p50": round(_mediana(tempos), 1) if tempos else None,
            "plano": plano,
        }

    nativo = {"motor": "2dsphere nativo", "pipeline": pipeline_nativo,
              **_bloco(nativo_saida, tempos_nativo, plano_nativo)}
    if erro_search is not None:
        search = {"motor": "Atlas Search", "estado": "nao_configurado" if not search_ok else "erro",
                  "mensagem": erro_search, "index": config.GEO_GEOCERCA_INDEX, "pipeline": pipeline_search}
        comparacao = None
    else:
        search = {"motor": "Atlas Search", "estado": "ok", "index": config.GEO_GEOCERCA_INDEX,
                  "pipeline": pipeline_search, "relevancia": relevancia,
                  **_bloco(search_saida, tempos_search, plano_search)}
        comparacao = comparar_terminais(nativo_saida, search_saida)

    return {
        "pergunta": (
            f"Quais terminais de {pedido.categoria} estão dentro da geocerca (≈ {pedido.raioKm:g} km), "
            "e com quantas compras?"
        ),
        "centro": [lng, lat],
        "raioKm": pedido.raioKm,
        "categoria": pedido.categoria,
        "termo": termo,
        "densificado": pedido.densificar,
        "vertices": len(poligono["coordinates"][0]) - 1,
        "poligono": poligono,
        "execucoes": pedido.execucoes,
        "nativo": nativo,
        "search": search,
        "comparacao": comparacao,
    }
