import json

from app.application.coach.planning.one_off_workout_engine import (
    OneOffWorkoutEngine,
)


def _raw(session=None, message="Montei uma rodagem leve pra domingo 💪"):
    payload = {"message": message}
    if session is not None:
        payload["session"] = session
    return json.dumps(payload)


def test_parse_builds_oneoff_session():

    raw = _raw(
        {
            "workout_type": "Rodagem leve",
            "distance_km": 8.0,
            "pace_min": "6:00",
            "pace_max": "6:30",
            "structure": ["Aquecimento", "8 km confortáveis"],
            "steps": [
                {"kind": "run", "distance_km": 8,
                 "pace_min": "6:00", "pace_max": "6:30"}
            ],
            "purpose": "base aeróbica complementando a semana",
        }
    )

    result = OneOffWorkoutEngine._parse(raw, "Sunday")

    assert result is not None
    assert result.message.startswith("Montei")
    assert result.session["day"] == "Sunday"
    assert result.session["kind"] == "run"
    assert result.session["planned_distance_km"] == 8.0
    # marcada como treino nosso avulso
    assert result.session["origin"] == "oneoff"


def test_parse_none_without_session():

    assert OneOffWorkoutEngine._parse(_raw(session=None), "Sunday") is None


def test_parse_none_without_message():

    raw = json.dumps({"session": {"workout_type": "Rodagem", "distance_km": 6}})

    assert OneOffWorkoutEngine._parse(raw, "Sunday") is None


def test_parse_none_on_session_without_workout_type():
    """build_session_dict devolve None sem workout_type -> engine devolve None."""

    raw = _raw({"distance_km": 8.0, "pace_min": "6:00"})

    assert OneOffWorkoutEngine._parse(raw, "Sunday") is None


def test_parse_none_on_garbage():

    assert OneOffWorkoutEngine._parse("isso não é json", "Sunday") is None


def test_prova_no_dia_entra_no_prompt_com_a_conta_de_pace():
    """30/12: "vou fazer a São Silvestre amanhã" virou treino de 105 min por
    batimento — o motor não sabia da prova nem da distância."""

    block = OneOffWorkoutEngine._race_block([
        {"name": "São Silvestre", "distance_km": 15.0,
         "target_time": "01:45:00"},
    ])

    assert "São Silvestre" in block and "15 km" in block
    assert "7:00/km de média" in block
    assert "6:00/km = 1:30:00" in block


def test_prova_sem_distancia_nem_tempo_nao_quebra():

    assert OneOffWorkoutEngine._race_block([]) == ""
    assert OneOffWorkoutEngine._race_block(None) == ""

    block = OneOffWorkoutEngine._race_block(
        [{"name": "Prova", "distance_km": None, "target_time": "x"}]
    )

    assert "Prova" in block


def test_prompt_completo_monta_com_a_prova():

    import asyncio
    from unittest.mock import AsyncMock, patch

    from tests.coach.factories import make_runner

    module = "app.application.coach.planning.one_off_workout_engine"

    with patch(f"{module}.generate_json", new=AsyncMock()) as gen:

        asyncio.run(OneOffWorkoutEngine.build(
            runner=make_runner(), objective="x", target_day="Thursday",
            target_label="quinta (31/12)", portrait="", week_context="",
            races=[{"name": "SS", "distance_km": 15.0, "target_time": None}],
        ))

    prompt = gen.call_args.kwargs["contents"]

    assert "PROVA DELE NESSE DIA" in prompt
    assert "CORRER UMA PROVA NÃO É TREINO" in prompt
