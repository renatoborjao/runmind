"""PLANO COM PROFUNDIDADE (Renato, 21/12: "sinto que está no comodismo... a IA gera sem pensar").

O plano de 20/12 saiu com propósito de uma linha, sem citar o que o atleta fez, o limiar encolhendo
e bloco reiniciado. Aqui: o pedido a mais que vai no contexto e o que o conferente passa a cobrar
(volta pra IA UMA vez; quem decide continua sendo ela). Ligado por atleta em
`plan_depth_profiles` ("*" = todos)."""

import re
from datetime import datetime, timedelta

from app.application.history.stimulus_dose import PROGRESSIVE
from app.application.history.stimulus_ledger import (
    RACE_PACE,
    THRESHOLD,
    VO2,
    EASY,
    LONG,
    StimulusLedger,
)
from app.core.clock import active_timezone
from app.core.config import get_settings

# famílias em que dá pra somar os km no forte e comparar com a última dose feita
QUALITY = (THRESHOLD, VO2, RACE_PACE)

# abaixo disto em relação à última dose FEITA, o forte "encolheu"
SHRINK_RATIO = 0.95

ADDENDUM = (
    "PROFUNDIDADE DO PLANO (o atleta paga por um treinador que pensa nele):\n"
    "- PENSE ANTES DE MONTAR: o JSON começa pela chave \"diagnosis\" (3 a 5 frases, com números): o "
    "que ele fez nas últimas semanas, o que falta pra meta, o que foi combinado na conversa e o que "
    "ESTA semana muda. As sessões nascem desse diagnóstico e não podem contradizê-lo.\n"
    "- O que ele pediu ou o que VOCÊ combinou com ele na conversa (leve, sem tiro, outro dia, menos "
    "km) vale no plano; se não der pra cumprir, diga o porquê no purpose.\n"
    "- O trecho no ritmo da prova não some de uma semana pra outra sem motivo em \"route_note\".\n"
    "- UM teto de FC no plano inteiro pros treinos leves (nos passos e no texto).\n"
    "- Antes de montar, compare as últimas semanas: o que ele FEZ de cada estímulo, em que ritmo, "
    "e o que ainda falta pra meta. A semana responde a isso.\n"
    "- Em cada treino forte, moderado e longão, o \"purpose\" tem 2 a 3 frases: a última vez desse "
    "estímulo (dia e número), o que AVANÇA hoje (ou por que não avança) e o que isso muda pra "
    "meta. Texto que serviria pra qualquer corredor está errado.\n"
    "- O forte não encolhe de uma semana pra outra sem motivo escrito em \"route_note\"; quem "
    "entregou dentro do ritmo sobe um degrau (mais km no forte ou faixa mais perto do alvo).\n"
    "- Se ele não vem cumprindo há 3 semanas, mude o FORMATO (treino por tempo, semana mais "
    "simples, diga o que mudou) em vez de só encolher o mesmo molde.\n"
    "- Havendo BLOCO EM ANDAMENTO, devolva \"block\": null. Só redefina se algo real mudou, e aí "
    "o \"block\" traz também \"reason\": o que mudou, com números."
)


def active(profile: str) -> bool:

    allow = [p.strip() for p in (get_settings().plan_depth_profiles or "").split(",") if p.strip()]

    return "*" in allow or profile in allow


def _seconds(pace: str | None) -> int | None:

    try:

        m, s = str(pace).split(":")

        return int(m) * 60 + int(s)

    except ValueError:

        return None


def _step_km(step) -> float:

    if step.distance_m:

        return step.distance_m / 1000

    paces = [p for p in (_seconds(step.pace_min), _seconds(step.pace_max)) if p]

    if step.duration_sec and paces:

        return step.duration_sec / (sum(paces) / len(paces))

    return 0.0


def _km_of(steps, kind: str) -> float:

    total = 0.0

    for step in steps or []:

        if step.steps:

            total += (step.reps or 1) * _km_of(step.steps, kind)

        elif step.kind == kind:

            total += _step_km(step)

    return total


def quality_km(session) -> float:
    """Os km no forte: os tiros/blocos; em treino contínuo, o trecho principal."""

    steps = getattr(session, "steps", None) or []

    return round(_km_of(steps, "interval") or _km_of(steps, "run"), 2)


# folga (s/km) em volta do ritmo da meta pra um trecho contar como "no ritmo da prova"
_RACE_FASTER_S, _RACE_SLOWER_S = 10, 8

# há quanto tempo um trecho no ritmo da prova ainda é "a semana passada"
RACE_RECENT_DAYS = 21

# quantos dias de conversa vão pro plano, e o tamanho de cada fala
CHAT_DAYS, CHAT_TURNS, _CHAT_CHARS = 7, 24, 320


def race_km(session, goal: float) -> float:
    """Km da sessão (blocos, tiros ou dentro do longão) no ritmo da meta (`goal`, min/km)."""

    target = goal * 60

    def walk(steps) -> float:

        total = 0.0

        for step in steps or []:

            if step.steps:

                total += (step.reps or 1) * walk(step.steps)

                continue

            paces = [p for p in (_seconds(step.pace_min), _seconds(step.pace_max)) if p]

            if step.kind not in ("interval", "run") or not paces:

                continue

            if target - _RACE_FASTER_S <= sum(paces) / len(paces) <= target + _RACE_SLOWER_S:

                total += _step_km(step)

        return total

    return round(walk(getattr(session, "steps", None)), 2)


def chat_block(turns: list[dict], week_start) -> str:
    """A conversa dos últimos dias, pro plano cumprir o que foi combinado (21/12: o coach prometeu
    "as duas curtas e leves" e o plano das 20h veio com 3x1 km)."""

    since = week_start - timedelta(days=CHAT_DAYS)

    lines = []

    for turn in turns:

        text = " ".join(str(turn.get("text") or "").split())

        try:

            day = datetime.fromisoformat(turn.get("timestamp") or "").astimezone(
                active_timezone()
            ).date()

        except ValueError:

            continue

        if not text or not since <= day < week_start:

            continue

        who = "ELE" if turn.get("role") == "user" else "VOCÊ"

        lines.append(f"{day:%d/%m} {who}: {text[:_CHAT_CHARS]}")

    if not lines:

        return ""

    return (
        "CONVERSA DOS ÚLTIMOS DIAS (o que ele pediu e o que VOCÊ prometeu vale no plano):\n"
        + "\n".join(lines[-CHAT_TURNS:])
    )


def last_quality(plans, activities, before, race_goal: float | None = None) -> dict:
    """Por família: (km no forte, dia) da última sessão FEITA antes de `before`."""

    from app.application.planner.weekly_plan_matcher import WeeklyPlanMatcher
    from app.domain.value_objects.sports import is_run_sport

    runs = [a for a in activities if is_run_sport(a.sport) and (a.distance or 0) >= 1000]

    out: dict = {}

    for plan in {p.week_start: p for p in plans}.values():

        for session, act in WeeklyPlanMatcher.pairs(plan, runs):

            day = plan.session_date(session)

            family = StimulusLedger.classify(session.workout_type)

            km = quality_km(session)

            if act is None or day >= before:

                continue

            raced = race_km(session, race_goal) if race_goal else 0.0

            if raced and (before - day).days <= RACE_RECENT_DAYS:

                if "race" not in out or day > out["race"][1]:

                    out["race"] = (raced, day)

            if family not in QUALITY or not km:

                continue

            if family not in out or day > out[family][1]:

                out[family] = (km, day)

    return out


def _ceilings(sessions) -> list[int]:
    """Os tetos de FC escritos nos leves e longões (passos e texto)."""

    found: set[int] = set()

    def walk(steps):

        for step in steps or []:

            walk(step.steps)

            if getattr(step, "hr_max", None):

                found.add(int(step.hr_max))

    for session in sessions:

        if StimulusLedger.classify(session.workout_type) not in (EASY, LONG):

            continue

        walk(getattr(session, "steps", None))

        text = " ".join(
            [*(getattr(session, "structure", None) or []), getattr(session, "purpose", "") or ""]
        )

        found.update(int(n) for n in re.findall(r"(1\d\d)\s*bpm", text))

    return sorted(found)


def findings(
    sessions, last: dict, excused: bool, race_goal: float | None = None,
) -> list[tuple[str, str]]:
    """(código, texto) do que volta pra IA. `excused` = semana de descarga ou route_note escrito."""

    out = []

    if "race" in last and race_goal and not excused:

        if not any(race_km(s, race_goal) for s in sessions):

            km, day = last["race"]

            out.append(("ritmo_prova_sumiu", (
                f"O plano não tem nenhum trecho no ritmo da prova, e em {day:%d/%m} ele fez "
                f"{km:g} km nesse ritmo. Sem motivo em route_note."
            )))

    ceilings = _ceilings(sessions)

    if len(ceilings) > 1:

        out.append(("teto_fc_duplo", (
            "O plano usa mais de um teto de FC nos leves: "
            f"{', '.join(map(str, ceilings))} bpm. Use um só."
        )))

    for session in sessions:

        family = StimulusLedger.classify(session.workout_type)

        if family not in PROGRESSIVE:

            continue

        where = f"{session.workout_type} ({session.day})"

        km = quality_km(session)

        if family in last and km and not excused and km < last[family][0] * SHRINK_RATIO:

            before_km, day = last[family]

            out.append(("forte_encolheu", (
                f"{where}: {km:g} km no forte, e a última dose feita desse estímulo foi "
                f"{before_km:g} km ({day:%d/%m}). Sem motivo em route_note."
            )))

        if not any(c.isdigit() for c in (session.purpose or "")):

            out.append(("proposito_generico", (
                f"{where}: o purpose não diz a última dose nem o que avança, com números."
            )))

    return out
