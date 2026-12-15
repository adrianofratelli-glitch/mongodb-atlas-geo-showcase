"""Painel 02: /impossible-travel, gabarito sintético e polígono de busca."""

from __future__ import annotations

import math
import time
from typing import Any

from fastapi import APIRouter, Query

from . import apoio, config

router = APIRouter()

@router.get("/impossible-travel")
def impossible_travel(
    limiteKmh: float = Query(900.0, gt=0, le=100_000),
    clienteId: str | None = Query(None, max_length=64),
    limite: int = Query(50, ge=1, le=500),
):
    """Demo B — pares do mesmo cliente com velocidade implícita acima do limite.

    `$setWindowFields` particiona por cliente, `$shift` traz a transação
    anterior e a distância sai de haversine em operadores nativos. O cálculo
    inteiro roda no cluster.
    """
    pipeline: list[dict] = []
    if clienteId:
        pipeline.append({"$match": {"clienteId": clienteId}})

    pipeline += [
        {"$setWindowFields": {
            "partitionBy": "$clienteId",
            "sortBy": {"ts": 1},
            "output": {
                "ts_ant": {"$shift": {"output": "$ts", "by": -1}},
                "coord_ant": {"$shift": {"output": "$local.coordinates", "by": -1}},
                "municipio_ant": {"$shift": {"output": "$municipio", "by": -1}},
                "uf_ant": {"$shift": {"output": "$uf", "by": -1}},
                "dispositivo_ant": {"$shift": {"output": "$dispositivo", "by": -1}},
                "localizacao_meta_ant": {"$shift": {"output": "$localizacaoMeta", "by": -1}},
            },
        }},
        # A primeira transação de cada cliente não tem anterior.
        {"$match": {"ts_ant": {"$ne": None}}},
        {"$addFields": {"minutos": {"$divide": [{"$subtract": ["$ts", "$ts_ant"]}, 60_000]}}},
    ]

    # Corte geométrico antes do haversine: nenhum par de pontos na Terra dista
    # mais que meia circunferência, então um intervalo maior que
    # (π·R / limite) horas não pode violar o limite, seja qual for a geografia.
    # Descarta a maior parte dos documentos antes da parte cara do pipeline sem
    # depender de nada específico deste dataset.
    ramo_sinais: list[dict] = [
        {"$match": {
            "minutos": {"$gt": 0, "$lt": (math.pi * config.RAIO_TERRA_KM / limiteKmh) * 60},
        }},
    ]
    ramo_sinais += apoio._haversine_stages(
        "km",
        {"$arrayElemAt": ["$coord_ant", 1]},
        {"$arrayElemAt": ["$coord_ant", 0]},
        {"$arrayElemAt": ["$local.coordinates", 1]},
        {"$arrayElemAt": ["$local.coordinates", 0]},
    )
    ramo_sinais += [
        {"$addFields": {"kmh": {"$divide": ["$km", {"$divide": ["$minutos", 60]}]}}},
        {"$match": {"kmh": {"$gt": limiteKmh}}},
        {"$sort": {"kmh": -1}},
        {"$limit": limite},
        {"$project": {
            "_id": 0,
            "clienteId": 1,
            "endToEndId": 1,
            "km": {"$round": ["$km", 1]},
            "minutos": {"$round": ["$minutos", 1]},
            "kmh": {"$round": ["$kmh", 0]},
            "de": {
                "municipio": "$municipio_ant", "uf": "$uf_ant", "coordinates": "$coord_ant",
                "dispositivo": "$dispositivo_ant", "localizacaoMeta": "$localizacao_meta_ant",
            },
            "para": {
                "municipio": "$municipio", "uf": "$uf", "coordinates": "$local.coordinates",
                "dispositivo": "$dispositivo", "localizacaoMeta": "$localizacaoMeta",
            },
            "ts_ant": 1,
            "ts": 1,
        }},
    ]

    # Contraponto do ramo sinalizado: uma amostra de pares comuns, dentro do
    # limite, pra mostrar as duas faces da mesma decisão — não só a fila de
    # suspeitos. `$sample` entra logo após o corte de "tem par anterior" pra não
    # rodar haversine sobre a coleção inteira; o corte geométrico do ramo
    # sinalizado não se aplica aqui porque o alvo é o oposto (ficar dentro do
    # limite), então a amostra roda haversine sobre um recorte aleatório pequeno.
    ramo_aprovados: list[dict] = [{"$match": {"minutos": {"$gt": 0}}}, {"$sample": {"size": 200}}]
    ramo_aprovados += apoio._haversine_stages(
        "km",
        {"$arrayElemAt": ["$coord_ant", 1]},
        {"$arrayElemAt": ["$coord_ant", 0]},
        {"$arrayElemAt": ["$local.coordinates", 1]},
        {"$arrayElemAt": ["$local.coordinates", 0]},
    )
    ramo_aprovados += [
        {"$addFields": {"kmh": {"$divide": ["$km", {"$divide": ["$minutos", 60]}]}}},
        {"$match": {"kmh": {"$lte": limiteKmh}}},
        {"$sort": {"ts": -1}},
        {"$limit": limite},
        {"$project": {
            "_id": 0,
            "clienteId": 1,
            "endToEndId": 1,
            "km": {"$round": ["$km", 1]},
            "minutos": {"$round": ["$minutos", 1]},
            "kmh": {"$round": ["$kmh", 0]},
            "de": {
                "municipio": "$municipio_ant", "uf": "$uf_ant", "coordinates": "$coord_ant",
                "dispositivo": "$dispositivo_ant", "localizacaoMeta": "$localizacao_meta_ant",
            },
            "para": {
                "municipio": "$municipio", "uf": "$uf", "coordinates": "$local.coordinates",
                "dispositivo": "$dispositivo", "localizacaoMeta": "$localizacaoMeta",
            },
            "ts_ant": 1,
            "ts": 1,
        }},
    ]

    # `$facet` sobre o MESMO fluxo já particionado: o `$setWindowFields`, que é a
    # parte cara, roda uma vez só. O ramo `avaliados` conta os pares antes do
    # corte geométrico, porque a pergunta de um time de risco não é "quantos
    # sinais saíram" e sim "de quantas oportunidades" — sem denominador,
    # "40 pares" não diz se a regra é seletiva ou se inunda a fila de alertas.
    corte_tabela = next(i for i, etapa in enumerate(ramo_sinais) if "$sort" in etapa)
    pipeline.append({"$facet": {
        "avaliados": [{"$count": "pares"}],
        "sinais": ramo_sinais,
        # Conta antes do corte da tabela; sem array ilimitado no servidor.
        "total_sinais": ramo_sinais[:corte_tabela] + [{"$count": "total"}],
        # Clientes sinalizados (sem o corte da tabela), para conferir a regra
        # contra o gabarito do gerador. Limitado pelo número de clientes.
        "clientes_sinalizados": ramo_sinais[:corte_tabela] + [
            {"$group": {"_id": None, "ids": {"$addToSet": "$clienteId"}}},
        ],
        "aprovados": ramo_aprovados,
    }})

    inicio = time.perf_counter()
    saida = list(config.colecao.aggregate(pipeline, allowDiskUse=True))
    decorrido_ms = round((time.perf_counter() - inicio) * 1000, 1)
    bloco = saida[0] if saida else {}
    sinalizados = bloco.get("sinais", [])
    aprovados = bloco.get("aprovados", [])
    total_sinais = (bloco.get("total_sinais") or [{}])[0].get("total", 0)
    avaliados = (bloco.get("avaliados") or [{}])[0].get("pares", 0)
    ids_sinalizados = set((bloco.get("clientes_sinalizados") or [{}])[0].get("ids", []))
    plantados = apoio._clientes_plantados()

    for r in sinalizados:
        r["classificacao"] = "sinalizada"
        r["plantado"] = r.get("clienteId") in plantados
    for r in aprovados:
        r["classificacao"] = "nao_sinalizada"

    # Intercala as duas classes em vez de ordenar por ts: a amostra aprovada
    # tende a concentrar datas mais recentes que os pares sinalizados, e ordenar
    # só por tempo empurrava todas as sinalizadas para o fim da tabela — quem
    # não rolasse até lá via só aprovação, o oposto do que este painel existe
    # para mostrar.
    resultados = []
    for i in range(max(len(sinalizados), len(aprovados))):
        if i < len(sinalizados):
            resultados.append(sinalizados[i])
        if i < len(aprovados):
            resultados.append(aprovados[i])

    universo = config.colecao.estimated_document_count()

    return {
        "natureza": "sinal_de_risco_retrospectivo",
        "decisao_fraude": False,
        "limite_kmh": limiteKmh,
        "encontrados": len(sinalizados),
        "encontrados_aprovados": len(aprovados),
        "truncado": total_sinais > len(sinalizados),
        "gabarito_sintetico": _gabarito(ids_sinalizados, plantados, clienteId),
        "pipeline": pipeline,
        "resultados": resultados,
        # O volume operacional é a pergunta de quem opera a fila de alertas, e
        # vem antes de qualquer discussão sobre a qualidade do sinal.
        "seletividade": {
            "pares_avaliados": avaliados,
            "sinalizados": total_sinais,
            "taxa_pct": round(total_sinais / avaliados * 100, 4) if avaliados else None,
            "alertas_por_dia": (
                round(total_sinais / config.DIAS_DATASET, 2) if not clienteId else None
            ),
            "janela_dias": config.DIAS_DATASET if not clienteId else None,
            "nota": (
                "Taxa de sinalização sobre pares consecutivos do mesmo cliente, não sobre "
                "transações. Mede volume operacional — quantos casos chegariam à fila —, "
                "não acurácia: sem rótulo de fraude confirmada não existe precisão nem recall, "
                "e esta PoV não tem esse rótulo."
            ),
            # A ressalva mais importante da aba, e a mais fácil de omitir:
            # comparar esta taxa com a de um emissor real é comparar um dataset
            # sintético com uma medição real.
            "aviso": (
                "Este percentual descreve o dataset sintético desta demo, não um portfólio real. "
                "O que se transfere para uma conversa de produção é o método de medir volume "
                "operacional, e o custo da consulta — nunca o número em si."
            ),
        },
        # O custo tem de estar na tela junto com o resultado. Sem isto, a
        # pergunta "e sobre 90 dias reais?" fica sem resposta e o painel parece
        # prometer uma varredura de bilhões de documentos no mesmo tempo.
        "custo": {
            "ms": decorrido_ms,
            "documentos_no_escopo": universo if not clienteId else None,
            # O separador de milhar é formatado no número, isolado: aplicar o
            # replace na frase inteira comia a vírgula da própria frase.
            "escopo": (
                f"um cliente ({clienteId})" if clienteId
                else f"a coleção inteira, {apoio._milhar(universo)} documentos"
            ),
            "complexidade": (
                "$setWindowFields particiona por cliente e ordena dentro da partição: o custo "
                "cresce com o volume varrido, não com o número de sinais encontrados."
            ),
            # Pergunta obrigatória de quem já apanhou de agregação em produção, e
            # que a tela não pode esperar ser feita para responder.
            "memoria": (
                "Cada partição é ordenada em memória, com o teto de 100 MB por stage. Aqui a "
                "consulta roda com allowDiskUse, então uma partição grande transborda para disco "
                "em vez de falhar — ao custo de I/O. Em produção o que mantém a partição pequena é "
                "o recorte (um cliente, uma janela de datas), não o tamanho da máquina."
            ),
            "leitura": (
                "Varredura completa é o modo de investigação: roda sob demanda, sobre o recorte "
                "que o analista pedir. Para decisão no fluxo, o caminho é calcular o sinal na "
                "passagem do evento (Change Streams ou Atlas Stream Processing, fora desta PoV), "
                "sem varrer histórico. Em produção, o recorte "
                "por cliente ou por período é o que mantém este mesmo pipeline barato — filtrar "
                "antes da janela reduz o universo, e o índice de clienteId sustenta o filtro."
            ),
        },
    }


def _gabarito(ids_sinalizados: set[str], plantados: set[str], cliente_id: str | None) -> dict[str, Any] | None:
    """Confere a regra contra o que o gerador plantou — não contra fraude real.

    O seed planta um par acima do limite em N clientes; os demais clientes
    viajam dentro dos próprios clusters. Isso dá um gabarito sintético: quantos
    plantados a regra encontra neste limite e quantos sinalizados não foram
    plantados (emergentes). É cobertura do gerador, não precisão/recall de
    fraude, e por isso não é chamado assim.
    """
    if cliente_id or not plantados:
        return None
    encontrados = len(ids_sinalizados & plantados)
    return {
        "plantados": len(plantados),
        "plantados_encontrados": encontrados,
        "emergentes": len(ids_sinalizados - plantados),
        "nota": (
            "Gabarito do gerador sintético: o seed planta um par acima do limite em cada cliente "
            "listado. Mede se a regra acha o que foi plantado neste limite; não é precisão nem "
            "recall de fraude, porque não existe rótulo de fraude confirmada."
        ),
    }


def _poligono_quadrado(centro: list[float], raio_km: float) -> dict:
    """Quadrado aproximado ao redor do centro — não um círculo geodésico exato.

    Serve de geometria de teste para `$geoWithin`/`$geoIntersects` com
    `$geometry`: o objetivo é mostrar o operador executando sobre uma
    geometria real, não desenhar limite administrativo. A correção por
    `cos(lat)` evita que o quadrado fique achatado longe do equador — sem
    ela, 1° de longitude vale menos km perto dos polos que perto da linha do
    Equador, e o quadrado ficaria retangular sem motivo.
    """
    lng, lat = centro
    delta_lat = raio_km / 111.32
    delta_lng = raio_km / (111.32 * max(math.cos(math.radians(lat)), 0.1))
    # Perto do polo a correção por cos(lat) faz delta_lng explodir, e perto da
    # borda um delta_lat comum já empurra a latitude para fora de [-90, 90] —
    # nos dois casos o GeoJSON resultante é inválido e o driver recusa a
    # consulta (BadValue). O grampeamento mantém o polígono sempre válido, ao
    # custo de ficar menor que o raio pedido nesses extremos — situação que o
    # dataset desta PoV (só municípios do Brasil) nunca produz pela UI, mas que
    # a API aceita se chamada direto.
    lat_min = max(lat - delta_lat, -89.9)
    lat_max = min(lat + delta_lat, 89.9)
    lng_min = max(lng - delta_lng, -179.9)
    lng_max = min(lng + delta_lng, 179.9)
    return {
        "type": "Polygon",
        "coordinates": [[
            [lng_min, lat_min],
            [lng_max, lat_min],
            [lng_max, lat_max],
            [lng_min, lat_max],
            [lng_min, lat_min],
        ]],
    }
