from datetime import datetime

from app.application.history.race_time_predictor import RaceTimePredictor
from app.domain.entities.training_history import TrainingHistory
from tests.coach.factories import make_activity


def _run(distance_m, speed, sport="Run", id_=1, day=1, month=7):

    return make_activity(
        id=id_,
        sport=sport,
        distance=distance_m,
        average_speed=speed,
        moving_time=int(distance_m / speed),
        start_date=datetime(2026, month, day, 7, 0, 0),
    )


def test_no_real_run_returns_none():

    history = TrainingHistory(activities=[
        _run(2_000, 3.0, id_=1),  # abaixo do mínimo de âncora (3km)
    ])

    assert RaceTimePredictor.predict(history, goal_distance_km=10.0) is None


def test_walk_is_not_used_as_anchor():

    history = TrainingHistory(activities=[
        _run(5_000, 3.0, sport="Walk", id_=1),  # sport não é corrida real
    ])

    assert RaceTimePredictor.predict(history, goal_distance_km=10.0) is None


def test_picks_the_fastest_pace_as_anchor_not_the_longest():

    history = TrainingHistory(activities=[
        _run(10_000, 3.0, id_=1),   # pace ~5:33/km
        _run(5_000, 3.5, id_=2),    # pace ~4:45/km — mais rápido
    ])

    result = RaceTimePredictor.predict(history, goal_distance_km=10.0)

    assert result is not None
    assert result["anchor_distance_km"] == 5.0


def test_riegel_math_matches_hand_calculation():

    # 5km em 1200s (4:00/km) -> prever 10km
    history = TrainingHistory(activities=[_run(5_000, 5_000 / 1200, id_=1)])

    result = RaceTimePredictor.predict(history, goal_distance_km=10.0)

    expected = 1200 * (10.0 / 5.0) ** 1.06

    assert result["predicted_seconds"] == expected


def test_extrapolation_ratio_too_large_returns_none():

    # âncora de 3km pra prever uma maratona (42km) -> razão ~14x, corta
    history = TrainingHistory(activities=[_run(3_000, 3.5, id_=1)])

    assert RaceTimePredictor.predict(history, goal_distance_km=42.2) is None


def test_ratio_within_bound_still_predicts():

    # âncora de 10km pra prever 21km -> razão 2.1x, dentro do limite de 4x
    history = TrainingHistory(activities=[_run(10_000, 3.0, id_=1)])

    result = RaceTimePredictor.predict(history, goal_distance_km=21.1)

    assert result is not None


def test_anchor_date_is_carried():

    history = TrainingHistory(activities=[_run(5_000, 3.0, id_=1, day=15)])

    result = RaceTimePredictor.predict(history, goal_distance_km=10.0)

    assert result["anchor_date"] == "2026-07-15"


def test_gps_jump_never_anchors_the_projection():
    """Hélio 27/09: "10 km em ~49:05" veio de uma corrida com pico de
    100,9 km/h (7,6 km a 4:49; ele roda 6:50). GPS quebrado não é nível."""

    broken = _run(7_570, 1000 / (4.83 * 60), id_=1, day=4, month=8)
    broken.max_speed = 100.9 / 3.6
    real = _run(8_000, 1000 / (6.8 * 60), id_=2, day=17, month=9)

    prediction = RaceTimePredictor.predict(
        TrainingHistory(activities=[broken, real]), goal_distance_km=10.0,
    )

    assert prediction["anchor_date"] == "2026-09-17"


def test_the_anchor_comes_only_from_the_30_most_recent_runs():
    """Mesma janela do dossiê do coach: um 10 km rápido de meses antes, fora das 30
    corridas mais recentes, não ancora o resumo enquanto o coach usa o recente
    (Renato 06/12: ~1:59 no bloco × ~2:10 no texto)."""

    from datetime import timedelta

    old_fast = _run(10_000, 3.1, id_=1, day=1, month=6)
    recent = [
        make_activity(
            id=100 + i, sport="Run", distance=8_000, average_speed=2.8,
            moving_time=int(8_000 / 2.8),
            start_date=datetime(2026, 9, 1, 7, 0, 0) + timedelta(days=i),
        )
        for i in range(30)
    ]

    result = RaceTimePredictor.predict(
        TrainingHistory(activities=[*recent, old_fast]), goal_distance_km=21.0975,
    )

    assert result["anchor_distance_km"] == 8.0

    # dentro da janela, o rápido continua ancorando
    inside = RaceTimePredictor.predict(
        TrainingHistory(activities=[*recent[:10], old_fast]), goal_distance_km=21.0975,
    )

    assert inside["anchor_distance_km"] == 10.0
