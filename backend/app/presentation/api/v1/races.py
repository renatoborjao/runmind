from datetime import date as date_cls

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel

from app.application.races.race_intel_service import RaceIntelService
from app.application.races.race_service import PRIORITIES, RaceService
from app.infrastructure.persistence.runner_profile_repository import (
    RunnerProfileRepository,
)
from app.presentation.api.deps import current_profile

router = APIRouter(prefix="/races", tags=["Races"])


@router.get("")
async def list_races(profile: str = Depends(current_profile)):
    """Provas do atleta (uma ou várias), da mais próxima pra mais distante.
    `is_anchor` marca a que ancora o plano; `past` marca as que já passaram."""

    return {"races": RaceService.list(profile)}


class RaceIn(BaseModel):

    name: str
    date: str  # ISO YYYY-MM-DD
    target_time: str | None = None
    # opcionais: sem distância o nome entrega ("15 km", "meia maratona"); sem
    # papel a tela sugere (A principal · B preparatória · C de treino)
    distance_km: float | None = None
    priority: str | None = None


def _valid_distance(value: float | None) -> float | None:

    if value is None:

        return None

    if not (0.4 <= value <= 500):

        raise HTTPException(status_code=422, detail="Distância fora do intervalo (0,4 a 500 km).")

    return round(float(value), 3)


def _valid_priority(value: str | None) -> str | None:

    if value is None or value == "":

        return None

    value = value.strip().upper()

    if value not in PRIORITIES:

        raise HTTPException(status_code=422, detail="Papel inválido (use A, B ou C).")

    return value


@router.post("")
async def add_race(
    body: RaceIn,
    background_tasks: BackgroundTasks,
    profile: str = Depends(current_profile),
):
    """Cadastra uma prova. A prova futura mais próxima passa a ancorar o plano
    (sem virar a semana atual — o caminho mirando ela sai na próxima geração)."""

    name = (body.name or "").strip()

    if not name:

        raise HTTPException(status_code=422, detail="Dá um nome pra prova.")

    if len(name) > 80:

        raise HTTPException(status_code=422, detail="Nome muito longo.")

    try:

        d = date_cls.fromisoformat((body.date or "").strip())

    except ValueError:

        raise HTTPException(status_code=422, detail="Data inválida (use AAAA-MM-DD).")

    if d.year < 2020 or d.year > 2100:

        raise HTTPException(status_code=422, detail="Data fora do intervalo.")

    target_time = (body.target_time or "").strip() or None

    if target_time and not any(c.isdigit() for c in target_time):

        raise HTTPException(status_code=422, detail="Tempo-alvo inválido (ex.: 0:50:00).")

    record = RaceService.add(
        profile, name, d.isoformat(), target_time,
        distance_km=_valid_distance(body.distance_km),
        priority=_valid_priority(body.priority),
    )

    # pesquisa a prova na web em segundo plano (dossiê de percurso/clima pro
    # coach) — não atrasa a resposta; genérica ("10 km") é ignorada
    # (congelado não gasta IA: a rotina da madrugada pesquisa quando ele voltar)
    if not RunnerProfileRepository().is_frozen(profile):

        background_tasks.add_task(RaceIntelService.ensure, name, d.isoformat())

    return {"ok": True, "race": record}


@router.delete("/{race_id}")
async def delete_race(race_id: str, profile: str = Depends(current_profile)):
    """Remove uma prova. Se era a âncora, o plano passa a mirar a próxima prova
    futura (ou volta ao treino de base, se não sobrar nenhuma)."""

    ok = RaceService.remove(profile, race_id)

    if not ok:

        raise HTTPException(status_code=404, detail="Prova não encontrada.")

    return {"ok": True}


class RacePatch(BaseModel):

    priority: str | None = None
    distance_km: float | None = None


@router.patch("/{race_id}")
async def update_race(
    race_id: str,
    body: RacePatch,
    profile: str = Depends(current_profile),
):
    """Muda o papel (A principal · B preparatória · C de treino) e/ou a
    distância de uma prova. Não mexe na âncora do plano (essa segue a data)."""

    priority = _valid_priority(body.priority)

    distance = _valid_distance(body.distance_km)

    if priority is None and distance is None:

        raise HTTPException(status_code=422, detail="Nada pra atualizar.")

    record = RaceService.update(
        profile, race_id, priority=priority, distance_km=distance
    )

    if record is None:

        raise HTTPException(status_code=404, detail="Prova não encontrada.")

    return {"ok": True, "race": record}
