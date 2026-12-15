"""Painel 01: /explain-compare (composto × 2dsphere puro)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from pymongo.errors import OperationFailure

from . import apoio, config

router = APIRouter()

class ExplainRequest(BaseModel):
    clienteId: str = Field(..., min_length=1, max_length=64)
    status: str = Field("APROVADA", max_length=32)
    raioKm: float = Field(50.0, gt=0, le=5_000)
    centro: list[float] = Field(..., min_length=2, max_length=2, description="[lng, lat]")


@router.post("/explain-compare")
def explain_compare(pedido: ExplainRequest):
    """Demo A — o mesmo `$geoWithin` sob dois índices diferentes.

    Nota didática: campos de igualdade primeiro, geo por último; o campo geo não
    precisa ser prefixo do índice para `$geoWithin`/`$geoIntersects`.

    Divergência medida (registrar aqui se aparecer): se em algum cenário o
    2dsphere puro examinar menos chaves que o composto, o número medido é que
    vale — a nota acima descreve o caso geral de igualdade + geo, não uma
    garantia para toda seletividade. Nenhum ajuste de texto para caber na
    narrativa.
    """
    lng, lat = pedido.centro
    if not (-180 <= lng <= 180 and -90 <= lat <= 90):
        raise HTTPException(status_code=422, detail="centro fora do intervalo [lng, lat] válido.")

    filtro = {
        "clienteId": pedido.clienteId,
        "status": pedido.status,
        "local": {"$geoWithin": {"$centerSphere": [[lng, lat], pedido.raioKm / config.RAIO_TERRA_KM]}},
    }

    try:
        composto = apoio._explain_find(filtro, config.INDICE_COMPOSTO)
        geo_puro = apoio._explain_find(filtro, config.INDICE_GEO_PURO)
    except OperationFailure as erro:
        raise HTTPException(status_code=409, detail=f"Explain falhou: {erro.details.get('errmsg', str(erro))}")

    planos = [
        {"rotulo": "Índice composto (igualdade + geo)", "hint": config.INDICE_COMPOSTO, **composto},
        {"rotulo": "2dsphere puro", "hint": config.INDICE_GEO_PURO, **geo_puro},
    ]
    # Um comando por plano, com o hint que de fato foi enviado ao servidor:
    # a tela mostra exatamente o que rodou, sem placeholder.
    for plano in planos:
        plano.setdefault("comando", apoio._comando_explain(filtro, plano["hint"]))
    comandos = [plano["comando"] for plano in planos]
    return {
        "filtro": filtro,
        "query": "\n\n".join(comandos),
        "planos": planos,
    }
