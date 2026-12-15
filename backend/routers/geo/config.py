"""Configuração do módulo Geo: banco, coleção, índices e caches (sem I/O)."""

from __future__ import annotations

import os
from pathlib import Path

from database import client

GEO_DB = os.getenv("GEO_DB", "geo").strip() or "geo"
GEO_COLECAO = "transacoes"
GEO_SEARCH_INDEX = os.getenv("GEO_SEARCH_INDEX", "idx_geo_estabelecimento").strip() or "idx_geo_estabelecimento"
# Índice próprio, separado do `GEO_SEARCH_INDEX` do painel 03: guarda em
# `storedSource` só os campos que a resposta usa, e o `$search` devolve direto
# do mongot (`returnStoredSource`), sem buscar o documento inteiro no mongod.
# Criado por scripts/create_search_index_geo.sh. ADR 0003.
GEO_GEOCERCA_INDEX = os.getenv("GEO_GEOCERCA_INDEX", "idx_geo_geocerca").strip() or "idx_geo_geocerca"

INDICE_COMPOSTO = "cliente_status_local_idx"
INDICE_GEO_PURO = "local_2dsphere_idx"

RAIO_TERRA_KM = 6371.0088
ARQUIVO_FRAUDES = Path(__file__).resolve().parents[2] / "data" / "fraud_seeds.json"
# Janela coberta pelo dataset (mesmo valor de `DIAS` em scripts/seed_geo.py).
# Serve para converter a contagem de sinais em alertas por dia, que é a unidade
# em que uma operação de risco raciocina.
DIAS_DATASET = 90

banco = client[GEO_DB]
colecao = banco[GEO_COLECAO]
# `local` tem três índices 2dsphere de propósito (puro, composto da Demo A e
# categoria+local). Sem `key`, `$geoNear` recusa escolher entre eles; com
# `key: "local"` ele roda na própria coleção (medido no 9.0.7: mesma contagem e
# mesmos documentos examinados que a antiga cópia com índice único). ADR 0001.
CAMPO_GEO = "local"
ID_METADATA = "geo_seed"
