"""Módulo Geo — três demonstrações geoespaciais sobre `geo.transacoes`.

O objetivo é provar comportamento, não desenhar mapa bonito:

1. `POST /geo/explain-compare` — mesma query `$geoWithin`, dois `hint`: o índice
   composto `{clienteId, status, local}` e o `2dsphere` puro. O que aparece na
   tela é o `executionStats` medido, não a narrativa esperada.
2. `GET /geo/impossible-travel` — `$setWindowFields` + `$shift` + haversine em
   operadores MQL puros. Nenhum documento sai do cluster para o cálculo.
3. `POST /geo/search` — um único `$search` com relevância textual, filtro
   geográfico e categoria, mais `$searchMeta` para as facetas.
4. `POST /geo/geocerca-comparar` — a mesma geocerca (polígono + categoria)
   respondida pelo 2dsphere nativo e pelo Atlas Search (`geoWithin` num
   `compound` com texto), com latência e explain medidos e a resposta
   comparada terminal a terminal (ADR 0003).

Todos os endpoints devolvem o pipeline executado: nada na tela vem de mock.
"""

from __future__ import annotations

import sys
import types

from fastapi import APIRouter

# Ordem de import = ordem de registro das rotas (e do OpenAPI).
from . import config, apoio, painel, comparar_indices, viagem, operadores, busca, geocerca  # noqa: F401

router = APIRouter(prefix="/geo", tags=["Geo"])
router.include_router(painel.router)
router.include_router(comparar_indices.router)
router.include_router(viagem.router)
router.include_router(operadores.router)
router.include_router(busca.router)
router.include_router(geocerca.router)

# Nome de topo -> submódulo dono. Leitura de `api.X` resolve no dono (sempre o valor atual);
# troca (monkeypatch) tem de ser feita no dono, senão não vale para quem chama.
_DONO = {
    **dict.fromkeys(('ARQUIVO_FRAUDES', 'CAMPO_GEO', 'DIAS_DATASET', 'GEO_COLECAO', 'GEO_DB', 'GEO_GEOCERCA_INDEX', 'GEO_SEARCH_INDEX', 'ID_METADATA', 'INDICE_COMPOSTO', 'INDICE_GEO_PURO', 'RAIO_TERRA_KM', 'banco', 'colecao'), 'config'),
    **dict.fromkeys(('_clientes_plantados', '_comando_explain', '_estado_search_index', '_explain_find', '_haversine_stages', '_manifesto', '_manifesto_cache', '_milhar', '_municipios', '_municipios_cache', '_resumo_plano', '_search_disponivel', 'preflight_checks'), 'apoio'),
    **dict.fromkeys(('COL_SINAIS', 'municipios', 'sinais', 'sinais_ao_vivo', 'status'), 'painel'),
    **dict.fromkeys(('ExplainRequest', 'explain_compare'), 'comparar_indices'),
    **dict.fromkeys(('_gabarito', '_poligono_quadrado', 'impossible_travel'), 'viagem'),
    **dict.fromkeys(('OperadoresRequest', 'PROJECAO_OPERADORES', '_amostra', '_geo_near_resultado', 'comparar_rotas', 'operadores_geo'), 'operadores'),
    **dict.fromkeys(('SearchRequest', '_ancora_da_contestacao', 'geo_search'), 'busca'),
    **dict.fromkeys(('CATEGORIAS_DATASET', 'GeocercaRequest', '_FATORES_GEOCERCA', '_agrupar_por_terminal', '_densificar_anel', '_explain_agregacao', '_mediana', '_msg_erro', '_pipelines_geocerca', '_poligono_geocerca', '_resumo_explain_agregacao', 'comparar_terminais', 'geocerca_comparar'), 'geocerca'),
}

# Nome importado -> submódulos que o usam. Leitura no pacote devolve o do primeiro; troca no pacote
# não alcançaria nenhum deles, então é recusada: troque em cada submódulo (ou no módulo de origem).
_IMPORTADOS = {
    'APIRouter': ('busca', 'comparar_indices', 'geocerca', 'operadores', 'painel', 'viagem'),
    'Any': ('apoio', 'busca', 'geocerca', 'viagem'),
    'BaseModel': ('busca', 'comparar_indices', 'geocerca', 'operadores'),
    'Field': ('busca', 'comparar_indices', 'geocerca', 'operadores'),
    'HTTPException': ('busca', 'comparar_indices', 'geocerca', 'operadores', 'painel'),
    'OperationFailure': ('busca', 'comparar_indices', 'geocerca', 'operadores'),
    'Path': ('config',),
    'Query': ('painel', 'viagem'),
    'client': ('config',),
    'json': ('apoio',),
    'math': ('geocerca', 'operadores', 'viagem'),
    'os': ('config',),
    'time': ('geocerca', 'operadores', 'viagem'),
}

class _Pacote(types.ModuleType):
    def __getattr__(self, nome):
        modulo = _DONO.get(nome) or (_IMPORTADOS.get(nome) or (None,))[0]
        if modulo is None:
            raise AttributeError(f"module {__name__!r} has no attribute {nome!r}")
        # the package's own submodule, not sys.modules: a re-import elsewhere must not cross the wires
        return getattr(self.__dict__[modulo], nome)

    def __setattr__(self, nome, valor):
        if nome in _DONO:
            raise AttributeError(
                f"{nome!r} mora em {__name__}.{_DONO[nome]}: troque lá, senão quem chama não vê a troca"
            )
        if nome in _IMPORTADOS:
            raise AttributeError(
                f"{nome!r} é importado por {', '.join(f'{__name__}.{m}' for m in _IMPORTADOS[nome])}: troque em cada um"
            )
        super().__setattr__(nome, valor)


sys.modules[__name__].__class__ = _Pacote
