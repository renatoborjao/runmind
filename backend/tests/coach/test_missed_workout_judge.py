import json
from datetime import date

from app.application.coach.planning.missed_workout_judge import (
    MissedWorkoutJudge,
)
from app.domain.entities.planned_session import PlannedSession
from app.domain.entities.training_plan import TrainingPlan


# quarta-feira da semana do plano abaixo (06/07 a 12/07)
_TODAY = date(2026, 7, 8)


def _session(day, kind="run") -> PlannedSession:

    return PlannedSession(
        day=day, workout_type="Velocidade", objective="",
        planned_distance_km=9.0, planned_duration_minutes=None,
        target_pace_min="4:45", target_pace_max="4:50", kind=kind,
    )


def _plan(*sessions) -> TrainingPlan:

    return TrainingPlan(
        athlete_name="Renato", objective="10k", phase="IA",
        weekly_volume=0.0, running_days=[s.day for s in sessions],
        week_start=date(2026, 7, 6), sessions=list(sessions),
    )


def test_low_impact_carries_only_a_message():

    plan = _plan(_session("Tuesday"), _session("Thursday"))

    raw = json.dumps({
        "impact": "low",
        "message": "Ontem não rolou, mas o plano segue igual. 💪",
        "operations": [],
    })

    judgment = MissedWorkoutJudge._parse(raw, plan, _TODAY)

    assert judgment.message
    assert judgment.operations == []


def test_meaningful_maps_replace_into_planned_session_shape():

    plan = _plan(_session("Tuesday"), _session("Thursday"))

    raw = json.dumps({
        "impact": "meaningful",
        "message": "Dá pra reorganizar seus próximos dias. Aplico?",
        "operations": [{
            "action": "replace",
            "day": "Thursday",
            "session": {
                "workout_type": "Tempo",
                "distance_km": 8.0,
                "pace_min": "5:00", "pace_max": "5:10",
                "purpose": "recolocar limiar",
                "steps": [{"kind": "run", "distance_km": 8}],
            },
        }],
    })

    judgment = MissedWorkoutJudge._parse(raw, plan, _TODAY)

    assert len(judgment.operations) == 1

    op = judgment.operations[0]
    assert op["action"] == "replace"
    assert op["day"] == "Thursday"
    # mapeado pro formato PlannedSession (não os nomes crus da IA)
    assert op["session"]["planned_distance_km"] == 8.0
    assert op["session"]["target_pace_min"] == "5:00"
    assert op["session"]["kind"] == "run"          # herdou do dia original


def test_operations_with_invalid_day_are_discarded():

    plan = _plan(_session("Tuesday"))

    raw = json.dumps({
        "message": "m",
        "operations": [{"action": "drop", "day": "Funday"}],
    })

    judgment = MissedWorkoutJudge._parse(raw, plan, _TODAY)

    assert judgment.operations == []


def test_parse_tolerates_garbage():

    assert MissedWorkoutJudge._parse(
        "não é json", _plan(_session("Tuesday")), _TODAY) is None


def _ops(*operations) -> str:

    return json.dumps({"message": "Posso aplicar?",
                       "operations": list(operations)})


def test_proposta_em_dia_que_ja_passou_pede_outra_resposta():
    """Fernanda 05/12 (sábado): tirar a sexta; Hélio 06/12 (domingo): marcar a
    segunda da própria semana, já passada. Não dá pra aplicar o passado."""

    plan = _plan(_session("Tuesday"), _session("Thursday"))

    for op in ({"action": "drop", "day": "Tuesday"},
               {"action": "replace", "day": "Monday",
                "session": {"workout_type": "Leve", "distance_km": 3}}):

        assert MissedWorkoutJudge._parse(_ops(op), plan, _TODAY) is None


def test_proposta_pra_hoje_vale():

    plan = _plan(_session("Wednesday"))

    judgment = MissedWorkoutJudge._parse(
        _ops({"action": "drop", "day": "Wednesday"}), plan, _TODAY)

    assert judgment.operations == [{"action": "drop", "day": "Wednesday"}]


def test_proposta_com_bloco_de_tiros_ilegivel_pede_outra_resposta():
    """Fernanda 02/12: o texto dizia 4 km e a lista de mudanças 1,5 km, porque
    o bloco de repetição veio fora do formato e sumiu calado."""

    plan = _plan(_session("Thursday"))

    raw = _ops({"action": "replace", "day": "Thursday", "session": {
        "workout_type": "Limiar em Blocos Curtos", "distance_km": 4,
        "steps": [
            {"kind": "warmup", "distance_km": 1},
            {"kind": "repeat", "times": 2,
             "steps": [{"kind": "interval", "distance_km": 1}]},
            {"kind": "cooldown", "distance_km": 0.5},
        ]}})

    assert MissedWorkoutJudge._parse(raw, plan, _TODAY) is None


def test_prompt_diz_o_dia_de_hoje_e_como_escrever_repeticao():

    plan = _plan(_session("Tuesday"), _session("Thursday"))

    prompt = MissedWorkoutJudge._prompt(
        "Renato", plan, plan.sessions[0], 0, 2, "", "", _TODAY)

    assert "HOJE é quarta-feira, 08/07" in prompt
    assert "terça-feira 07/07 (Tuesday)" in prompt
    assert "(já passou)" in prompt
    assert '"reps"' in prompt
