# Mapa do código — mongodb-atlas-geo-showcase

> Também conhecida como: Geo (id `geo` no catálogo do Portal, `pov-portfolio/povs.json`, desde 2026-11-13). Portas: frontend 5184 / backend 8184. Em uma frase: mostra, contra um cluster Atlas real, o que o MongoDB faz com dados geográficos (índices 2dsphere, `$geoWithin`/`$near`/`$geoNear`, `$setWindowFields` para "viagem impossível" e `$search` com geo), com o cálculo rodando no banco.

Detalhes das queries: [briefing/queries.md](briefing/queries.md). Telas: [briefing/ui-flows.md](briefing/ui-flows.md). Arquitetura: [briefing/architecture.md](briefing/architecture.md). Este mapa só aponta onde o código está.

## 1. Árvore anotada

```
backend/                      API FastAPI (porta 8184)
  main.py                     app, middlewares, /, /health/live, /health/ready, /preflight
  database.py                 MongoClient único (appname "mongodb-atlas-feature-showcase") e readiness()
  settings.py                 lê backend/.env (MONGO_URI, MONGO_DB, origens permitidas, token opcional...)
  security.py                 middlewares: bloqueia mutação remota/CSRF e põe cabeçalhos de segurança
  routers/geo/                TODAS as rotas /geo/* e todas as queries MongoDB (pacote; abrir o __init__ primeiro: mapa _DONO)
    config.py                 banco, coleção, índices e caches (sem I/O)
    apoio.py                  haversine, manifesto de plantados, explain, estado do Search, municípios, preflight
    painel.py                 /sinais-ao-vivo (herdada), /status, /municipios
    comparar_indices.py       painel 01: /explain-compare
    viagem.py                 painel 02: /impossible-travel e gabarito sintético
    operadores.py             $geoNear/$geoWithin/$near e /rotas-comparar
    busca.py                  painel 03: /search ($search geo + texto + facetas)
    geocerca.py               painel 04: /geocerca-comparar ($search × 2dsphere)
  data/municipios.json        lista de municípios usada pelo seed
  data/fraud_seeds.json       clientes "plantados" (fallback; a API lê primeiro geo.demo_metadata)
  tests/test_geo.py           45 testes com Mongo simulado
  tests_live/test_live_geo.py 6 testes contra banco *_test real (só com GEO_LIVE=1)
frontend/                     React + Vite (porta 5184; proxy /api -> 8184, sem o prefixo /api: vite.config.js)
  src/App.jsx                 casca: cabeçalho, pill de preflight (GET /api/preflight), toasts de erro
  src/pages/Geo.jsx           a tela: seção 01 (viagem impossível), seção 02 (operadores geo), monta a seção 03
  src/hooks/useApi.js         fetch com timeout, aborto e eventos (api-query-executed, api-error)
  src/components/ComparacaoOperadores.jsx   cartões dos 5 operadores
  src/components/ComparacaoRotas.jsx        $geoWithin x $geoIntersects com 3 rotas LineString (GET /geo/rotas-comparar)
  src/components/MapaConsulta.jsx, MapaBrasil.jsx, geoMapMath.mjs   mapas (SVG local ou Google Maps) e a matemática de projeção
  src/components/PainelIndiceBusca.jsx      seção 03: explain de dois índices e busca $search (texto + near + raio + facetas)
  src/components/PainelGeocerca.jsx         seção 04: geocerca no 2dsphere nativo × Atlas Search, medida e comparada (ADR 0003)
  src/components/CasoNegocio.jsx            faixa "caso de negócio" de cada seção (perguntas por setor, sem cliente)
  src/components/QueryBlock.jsx             bloco "ver query executada"
  src/components/Limites.jsx                caixa "escopo desta demonstração"
  src/data/brasil-uf.js       contornos das UFs para o mapa local
  src/pov-signature.css       estilo de marca (copiado de _shared/ui; não editar à mão)
  tests/geo-map.test.mjs      teste da matemática do mapa
scripts/
  seed_geo.py                 gera 150 mil transações, cria índices, grava o manifesto em demo_metadata
  create_search_index_geo.sh  cria/atualiza o Atlas Search index (via mongosh; GEO_DB do ambiente vence o .env)
  bench_geo.py                latência por fluxo: parede p50/p95 e tempo no servidor (explain); só leitura
docs/                         briefing/, setup-geo.md, screenshots/
pyproject.toml                config do pytest (testpaths backend/tests) e do ruff
```

`start.sh` (raiz) sobe backend :8184 e frontend :5184 em primeiro plano e derruba a árvore no SIGTERM: é o launcher do Portal. `POV_BACKEND_PORT`/`POV_FRONTEND_PORT` trocam as portas (instância de teste do Portal). Sem Makefile; passos à mão no README, "Commands".

## 2. "Apertei o botão X, o que roda?"

Todo fetch do front passa por `useApi().call` (`frontend/src/hooks/useApi.js`); o prefixo `/api` é removido pelo proxy do Vite. Todas as rotas vivem em `backend/routers/geo/`, exceto `/preflight` (`backend/main.py:75`).

| Tela / botão | Componente (arquivo:linha) | Chamada HTTP | Handler | Função de negócio | Onde toca o MongoDB |
|---|---|---|---|---|---|
| Abrir a página: pill "pronto/não pronto" | `App.jsx:67` (fetch direto) | `GET /preflight` | `main.py:75` `preflight` | `database.py::readiness` + `backend/routers/geo/apoio.py::preflight_checks` (:190) | `ping`; `estimated_document_count` em `geo.transacoes`; `list_search_indexes` |
| Abrir a página: status do dataset (lista de clientes plantados, índices) | `Geo.jsx:53` | `GET /geo/status` | `backend/routers/geo/painel.py:66` `status` | `backend/routers/geo/painel.py::status`, `_manifesto` (apoio.py:52, cache) | `estimated_document_count`, `index_information` em `transacoes`; `find_one` em `demo_metadata` (fallback `backend/data/fraud_seeds.json`) |
| Abrir a página: lista de municípios (select de centro) | `Geo.jsx:54` | `GET /geo/municipios` | `backend/routers/geo/painel.py:101` `municipios` | `backend/routers/geo/apoio.py::_municipios` (apoio.py:169, cache em memória) | `aggregate` `$group` por município/UF em `transacoes` |
| 01 · "Varrer a coleção inteira" | `Geo.jsx:179` -> `rodarViagens()` (:79) | `GET /geo/impossible-travel?limiteKmh=` | `backend/routers/geo/viagem.py:16` `impossible_travel` | `backend/routers/geo/viagem.py::impossible_travel` + `_haversine_stages` (:16) + `_gabarito` (:251) | `aggregate` `$setWindowFields`/`$shift` + `$facet`, `allowDiskUse` (`backend/routers/geo/viagem.py:150`) em `transacoes` |
| 01 · "Só este cliente" (select "recorte por cliente") | `Geo.jsx:190` -> `rodarViagens(clienteFiltro)` | `GET /geo/impossible-travel?limiteKmh=&clienteId=` | idem | idem (com `$match` de `clienteId` antes da janela) | idem |
| 01 · select de limite km/h | `Geo.jsx:174` | nenhuma até clicar em um botão acima | n/a | n/a | n/a |
| 01 · clicar numa linha da tabela / mini mapa | `Geo.jsx:279` (`setViagemSel`), `MiniMapa` `Geo.jsx:306` | nenhuma (usa o resultado já recebido) | n/a | n/a | n/a |
| 02 · select de município (centro) e de raio | `Geo.jsx:386-391` -> estado `centroIdx`, `raioOperadores` | dispara o efeito abaixo | n/a | n/a | n/a |
| 02 · carga automática ao mudar centro/raio (debounce 250 ms) e botão "rodar" (`rodarOperadores`) | `Geo.jsx:60-72`, botão `Geo.jsx:395` | `POST /geo/operadores` | `backend/routers/geo/operadores.py:90` `operadores_geo` | `backend/routers/geo/operadores.py::operadores_geo`, `_poligono_quadrado` (painel.py:24), `_geo_near_resultado` (:29) | `count_documents` + `find` com `$geoWithin`, `$geoIntersects`, `$near`, `$nearSphere` em `transacoes`; `aggregate` `$geoNear` com `key: "local"` em `transacoes` |
| 02 · abas `$geoWithin`/`$geoIntersects` x `$near`/`$nearSphere` | `Geo.jsx:374-377` e `ComparacaoOperadores.jsx:40` | nenhuma | n/a | n/a | n/a |
| 02 · "Rotas · LineString" (e "Executar novamente no Atlas") | `Geo.jsx:405`, `ComparacaoRotas.jsx:12-15` e botão `:41` | `GET /geo/rotas-comparar?lng=&lat=&raioKm=` | `backend/routers/geo/operadores.py:161` `comparar_rotas` | `backend/routers/geo/operadores.py::comparar_rotas` | `db.aggregate` com `$documents` + `$facet` (`backend/routers/geo/operadores.py:187`), sem coleção |
| 02 · "Terminais · Point" | `Geo.jsx:406` | nenhuma (mostra o resultado de `/geo/operadores`) | n/a | n/a | n/a |
| 03 · "Comparar planos" (selects cliente/raio, centro próprio) | `PainelIndiceBusca.jsx:32` | `POST /geo/explain-compare` | `backend/routers/geo/comparar_indices.py:21` `explain_compare` | `backend/routers/geo/comparar_indices.py::explain_compare`, `_explain_find` (`backend/routers/geo/apoio.py:136`), `_resumo_plano` (`backend/routers/geo/apoio.py:95`) | `command` `explain` (`executionStats`) de `find` com `hint` nos dois índices, em `transacoes` |
| 03 · "Buscar" (selects termo/raio) | `PainelIndiceBusca.jsx:51` | `POST /geo/search` | `backend/routers/geo/busca.py:49` `geo_search` | `backend/routers/geo/busca.py::geo_search` | `aggregate` `$search` (:160) e `$searchMeta` (:161) em `transacoes` |
| 04 · "Comparar os dois motores" (selects centro/tamanho/categoria/texto, "densificar bordas") | `PainelGeocerca.jsx:68` | `POST /geo/geocerca-comparar` | `backend/routers/geo/geocerca.py:205` `geocerca_comparar` | `backend/routers/geo/geocerca.py::geocerca_comparar`, `_pipelines_geocerca` (:138), `_poligono_geocerca` (:29), `_densificar_anel` (:51), `_resumo_explain_agregacao` (:71) | `aggregate` `$match` + `$geoWithin` (:244) e `$search` `compound` sem texto (:249), cada um 3×; `explain` do nativo (:254) e do Search; com termo, `$search` com `should: text` à parte (:269, explain :271), em `transacoes` |
| "Ver query executada" / "Ver pipeline completo" | `QueryBlock.jsx`, `App.jsx:126`, `Geo.jsx:353,447`, `PainelIndiceBusca.jsx:141` | nenhuma (texto vem da resposta) | n/a | n/a | n/a |

Rotas que existem na API mas **não têm botão na UI** (conferido: nenhum `call` para elas em `frontend/src`):

| Rota | Handler | Função / o que faz | Mongo |
|---|---|---|---|
| `GET /geo/sinais-ao-vivo` | `backend/routers/geo/painel.py:17` | `sinais_ao_vivo`: lê sinais já calculados por um processor externo | `find`+`sort`+`limit`, 2x `count_documents` em `sinais_ao_vivo` |
| `GET /health/live`, `/health/ready`, `/` | `main.py:59-72` | saúde | `ping` (ready) |

## 3. Onde estão as queries MongoDB

Textos completos dos pipelines: [briefing/queries.md](briefing/queries.md) (os números de linha de `backend/routers/geo/` citados lá estão desatualizados; use os daqui).

| O que faz | arquivo::função (linha) | Operador / pipeline principal | Collection |
|---|---|---|---|
| Municípios do dataset | `backend/routers/geo/apoio.py::_municipios` (:169-187) | `$group` + `$sort` + `$project`, `allowDiskUse` | `transacoes` |
| Contagem para preflight/status | `backend/routers/geo/apoio.py::preflight_checks` (:190), `status` (`backend/routers/geo/painel.py:66`) | `estimated_document_count` | `transacoes` |
| Índices existentes | `backend/routers/geo/painel.py::status` (:66) | `index_information` | `transacoes` |
| Search index existe e está READY? | `backend/routers/geo/apoio.py::_estado_search_index` (:146), `_search_disponivel` (:165) | `list_search_indexes` (status `READY` e `queryable`) | `transacoes` |
| Explain com hint | `backend/routers/geo/apoio.py::_explain_find` (:136-143) e `explain_compare` (`backend/routers/geo/comparar_indices.py:21`) | comando `explain` (`executionStats`) de `find` com `$geoWithin` + `$centerSphere` | `transacoes` |
| Viagem impossível | `backend/routers/geo/viagem.py::impossible_travel` (:16; `aggregate` :150) | `$setWindowFields` + `$shift`, haversine em MQL (`_haversine_stages` :71), `$facet` com ramos `avaliados`/`sinais`/`total_sinais`/`clientes_sinalizados` (`$addToSet`, gabarito)/`aprovados` (`$sample`) | `transacoes` |
| Operadores geo (find) | `backend/routers/geo/operadores.py::operadores_geo` (:90; filtros :107-110; `count_documents`/`find` :121-153) | `$geoWithin`, `$geoIntersects` (`$geometry` Polygon), `$near`, `$nearSphere` | `transacoes` |
| `$geoNear` | `backend/routers/geo/operadores.py::_geo_near_resultado` (:29; `aggregate` :63) | `$geoNear` com `key: "local"` + `$facet` (amostra por terminal e total); degrada o card se o servidor recusar | `transacoes` |
| Rotas sintéticas | `backend/routers/geo/operadores.py::comparar_rotas` (:161) | `$documents` + `$facet` com `$geoWithin` e `$geoIntersects` em `$match`, `maxTimeMS` | nenhuma (documentos em memória) |
| Busca textual + geo | `backend/routers/geo/busca.py::geo_search` (:49; execução :160-161) | `$search` `compound` (`text` fuzzy ou `exists`; `should: near` com termo; `geoWithin` circular + `in` categoria), `$searchMeta` `facet` | `transacoes` (index `idx_geo_estabelecimento`) |
| Geocerca nos dois motores | `backend/routers/geo/geocerca.py::geocerca_comparar` (:205; execução :244-271), pipelines em `_pipelines_geocerca` (:138) | nativo: `$match` (categoria + `$geoWithin` `$geometry` Polygon) + `$group`; Search: `$search` `compound` (`filter`: `geoWithin` geometry + `in` categoria), `returnStoredSource`, o mesmo `$group`; relevância à parte (`should: text`, top 5 por terminal); `explain` `executionStats` | `transacoes` (index `idx_geo_geocerca`) |
| Âncora da contestação | `backend/routers/geo/busca.py::_ancora_da_contestacao` (:30) | `find_one` por `endToEndId` | `transacoes` |
| Manifesto de plantados | `backend/routers/geo/apoio.py::_manifesto` (:52) | `find_one({_id: "geo_seed"})`, fallback arquivo | `demo_metadata` |
| Sinais ao vivo | `backend/routers/geo/painel.py::sinais_ao_vivo` (:17; `find` :32; counts :36-37) | `find` sem o campo `pontos`, ordenado por `detectadoEm` desc | `sinais_ao_vivo` |
| Preflight | `backend/database.py::readiness` (:19) | `admin.command("ping")` | n/a |
| Criar índices | `scripts/seed_geo.py::criar_indices` (:261-280) | `create_index`: `e2e_unq_idx` (único), `cliente_status_local_idx`, `local_2dsphere_idx`, `cliente_ts_idx`, `uf_ts_idx`, `categoria_local_idx` | `transacoes` |
| Carga do dataset | `scripts/seed_geo.py::main` (`insert_many` :504; `drop` :486-490; guarda `assert_writable_db` :401) | `insert_many(ordered=False)` em lotes de 5.000 | `transacoes` |
| Registro da versão do dataset | `scripts/seed_geo.py::registrar_dataset` (:302, grava `clientesPlantados`), `verificar_prontidao` (:330), `dataset_atual` (:368) | `replace_one(upsert)` / leituras de conferência | `demo_metadata`, `transacoes` |
| Search index | `scripts/create_search_index_geo.sh` (`updateSearchIndex` :115, `createSearchIndex` :119) | definições `idx_geo_estabelecimento` (string pt, token+facet, geo) e `idx_geo_geocerca` (geo + token + string pt, `storedSource`) | `transacoes` |

Armadilha registrada no código: `transacoes` tem três índices 2dsphere em `local`; `$geoNear` só roda com `key: "local"` (comentário em `backend/routers/geo/config.py:31-35`, ADR 0001). A antiga cópia `transacoes_geonear` foi aposentada.

## 4. Compartilhado × só desta PoV

- **`_shared`**: nenhum import em código Python/JS. A única ligação é visual: `frontend/src/pov-signature.css` é cópia mantida por `_shared/ui/pov-signature.css` via `_shared/ui/sync-ui.sh` (fonte: `CLAUDE.md` deste repo, linha 95); não editar à mão.
- **Variáveis de ambiente** (`backend/.env`, modelo `backend/.env.example`; `frontend/.env.example`):
  - Conexão: `MONGO_URI` (cluster; vem do ambiente comum), `MONGO_DB` (padrão `POC`; **não é** o banco do Geo), `MONGO_TIMEOUT_MS` — `backend/settings.py`.
  - Locais do módulo Geo: `GEO_DB` (padrão `geo`) e `GEO_SEARCH_INDEX` (padrão `idx_geo_estabelecimento`) e `GEO_GEOCERCA_INDEX` (padrão `idx_geo_geocerca`) — lidos em `backend/routers/geo/config.py:10-17` e no seed/script (a variável de ambiente vence o `.env` nos dois scripts).
  - Segurança/operação: `DEMO_ADMIN_TOKEN`, `ALLOWED_ORIGINS`, `MAX_REQUEST_BYTES`; front: `VITE_DEMO_API_TOKEN`, `VITE_API_PROXY_TARGET`.
  - `ATLAS_PUBLIC_KEY/PRIVATE_KEY/PROJECT_ID/CLUSTER`: lidas em `settings.py`, sem uso no restante do código (conferido).
  - Não confirmei no repositório quais vêm do `.env.shared`/`sync_env`.
- **Bancos/coleções**: banco `geo` com `transacoes` e `demo_metadata` (criados pelo seed, exclusivos desta PoV). `sinais_ao_vivo` é lida pela rota `/geo/sinais-ao-vivo` mas **não é escrita neste repo**: a docstring de `backend/routers/geo/painel.py::sinais_ao_vivo` atribui a leitura ao processor `geoSinais30s` do repositório de origem. Não existe aqui.
- **Chamadas externas**: apenas o MongoDB Atlas (pymongo) e `mongosh` no script do search index. Opcionalmente o SDK do Google Maps no navegador (`frontend/src/components/MapaBrasil.jsx`, `carregarSdk` :294). Sem LLM, Voyage ou Langfuse.

## 5. "Quero mexer em..."

- Texto/títulos da tela -> `frontend/src/pages/Geo.jsx` (seções 01 e 02), `frontend/src/components/PainelIndiceBusca.jsx` (seção 03), `PainelGeocerca.jsx` (seção 04); casos de negócio nos `CasoNegocio` de cada seção e `App.jsx` (cabeçalho).
- A regra de viagem impossível (limite, corte, saída) -> `backend/routers/geo/viagem.py::impossible_travel` (:16); fórmula de distância em `_haversine_stages` (:16); gabarito em `_gabarito` (:251).
- Opções do select de km/h -> `LIMITES_KMH` em `frontend/src/pages/Geo.jsx`.
- Operadores comparados (filtros e `$geoNear`) -> `backend/routers/geo/operadores.py::operadores_geo` (:90) e `_geo_near_resultado` (:29).
- Rotas de exemplo (coordenadas) -> `backend/routers/geo/operadores.py::comparar_rotas` (:161).
- Adicionar rota -> `backend/routers/geo/` (decorator `@router`) + chamada com `call('/geo/...')` na página.
- Busca e explain da seção 03 -> `frontend/src/components/PainelIndiceBusca.jsx` (termos e raios nas constantes do topo) e `backend/routers/geo/busca.py::geo_search` (:49, corpo em `SearchRequest` :15).
- Geocerca da seção 04 (polígono, categorias, densificação) -> `backend/routers/geo/geocerca.py::_poligono_geocerca` (:29), `_densificar_anel` (:51), `CATEGORIAS_DATASET`, `_pipelines_geocerca` (:138) e `geocerca_comparar` (:205); selects em `PainelGeocerca.jsx` (constantes do topo).
- Índices -> `scripts/seed_geo.py::criar_indices` (:261); depois `python scripts/seed_geo.py --ensure`/`--drop`.
- Quantidade de dados/clientes/fraudes plantadas -> `scripts/seed_geo.py` (`--clientes`, `--por-cliente`, `--fraudes`, :428-430); gerador em `gerar` (:145).
- Definição do Atlas Search index -> `scripts/create_search_index_geo.sh` (objeto `definicoes`, um por índice).
- Porta -> `frontend/vite.config.js` (5184 e alvo 8184), `uvicorn ... --port 8184` (README) e `ALLOWED_ORIGINS` padrão em `backend/settings.py`.
- Segurança de mutações -> `backend/security.py::MutationGuardMiddleware` (:28). (Hoje não há rota de escrita em `/geo`; o guard protege POST/DELETE em geral, e os POSTs de leitura passam por ele.)

## 6. Testes

- `backend/tests/test_geo.py` (53 testes, Mongo simulado, sem cluster): manifesto (banco antes do arquivo), gabarito do gerador, `$geoNear` com `key` e degradação do card, `near` como `should` no `$search`; resumo de plano do `explain`, `explain_compare` com os dois hints, monta `$setWindowFields`+haversine em um único estágio, corte geométrico, seletividade (pares avaliados/alertas por dia), `$search` (degrada sem índice, geoWithin em metros, âncora, sem termo ordena por distância), `$geoNear` amostrando terminais, rotas via `$documents`, determinismo do seed, `dataset_atual`, preflight somente leitura; geocerca (anel fechado anti-horário, densificação, índice só READY, pipelines exibidos = executados, divergência exposta, Search não roda sem índice).
- `backend/tests_live/test_live_geo.py` (8 testes, só com `GEO_LIVE=1` e `GEO_DB=*_test`): IXSCAN e chaves do composto ≪ puro, `$geoNear` = círculo `$centerSphere`, 40/40 plantados a 900 km/h, recorte de 74 pares, raio e facetas do `$search`, rotas A vs A+B, geocerca com a mesma resposta nos dois motores e geocerca de 600 km alinhada após densificar.
- `scripts/bench_geo.py`: latência (parede p50/p95 e servidor via explain); `--geocerca` mede o painel 04 com o mesmo trabalho nos dois motores e a relevância à parte, `--varredura` compara a resposta em 40 municípios × 8/60/600 km, com e sem densificar; números no README, "Measured latency", e no ADR 0003.
- `frontend/tests/geo-map.test.mjs`: matemática de projeção/mapa.
- `backend/tests/test_start_sh.py` (5 testes): contrato do `start.sh` com o Portal (bash válido, portas padrão 8184/5184, traps armados antes dos filhos, `wait` em primeiro plano, preview na porta do launcher) e SIGTERM real durante a partida num repo falso (`sleep`/`curl` falsos): sai com 143 em < 6 s (folga para CI) sem backend vivo.
- Comandos (README, "Commands"), na raiz: `pytest` (usa `pyproject.toml`, `testpaths = backend/tests`); `ruff check backend`; `cd frontend && node --test tests/*.test.mjs`. Antes da demo: `curl http://localhost:8184/preflight`.
