from datetime import date, datetime

from app.application.history.race_time_predictor import RaceTimePredictor
from app.domain.entities.training_history import TrainingHistory
from tests.coach.factories import make_activity

import pytest


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    """As corridas dos testes são de julho/2026: "hoje" logo depois delas."""

    from datetime import date

    monkeypatch.setattr(
        "app.application.history.race_time_predictor.today_local",
        lambda: date(2026, 7, 31),
    )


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
        reference_date=date(2026, 9, 20),
    )

    assert prediction["anchor_date"] == "2026-09-17"



class _Evo:
    """Dublê do veredito de forma (só o que a previsão lê)."""

    def __init__(self, direction, stale=False, days_since_last_run=2):

        self.direction = direction
        self.stale = stale
        self.days_since_last_run = days_since_last_run
        self.ef_long = None
        self.ef = None


def _race_profile(monkeypatch, dates):

    monkeypatch.setattr(
        RaceTimePredictor, "_race_dates", staticmethod(lambda profile: set(dates)),
    )


def test_an_old_training_run_no_longer_anchors_but_a_race_does(monkeypatch):
    """Treino de mais de 12 semanas não diz a forma de hoje; PROVA de até 6 meses
    diz (Renato 06/12: a Netshoes 10K de 23/08 sumia e a previsão ia pra ~2:10)."""

    old = _run(10_000, 3.1, id_=1, day=23, month=8)
    recent = _run(9_000, 2.8, id_=2, day=3, month=12)
    history = TrainingHistory(activities=[recent, old])
    today = date(2026, 12, 6)

    as_training = RaceTimePredictor.predict(history, 21.0975, reference_date=today)

    assert as_training["anchor_date"] == "2026-12-03"

    _race_profile(monkeypatch, {"2026-08-23"})

    as_race = RaceTimePredictor.predict(
        history, 21.0975, profile="x", reference_date=today,
        evolution=_Evo("STABLE"),
    )

    assert as_race["anchor_date"] == "2026-08-23"
    assert as_race["anchor_kind"] == "race"
    assert as_race["form_penalty"] == 0.0


def test_the_form_decides_how_much_an_old_race_is_still_worth():

    age = 105

    assert RaceTimePredictor.form_penalty(_Evo("IMPROVING"), age) == 0.0
    assert RaceTimePredictor.form_penalty(_Evo("STABLE"), age) == 0.0
    assert RaceTimePredictor.form_penalty(_Evo("DECLINING"), age) == 0.02
    # parado 6 semanas: ~1,5% por semana além de 2
    stopped = _Evo("STABLE", stale=True, days_since_last_run=42)
    assert abs(RaceTimePredictor.form_penalty(stopped, age) - 0.06) < 1e-9
    # sem leitura de forma: desgaste leve pelo tempo, nunca acima de 10%
    assert 0 < RaceTimePredictor.form_penalty(None, age) < 0.03
    assert RaceTimePredictor.form_penalty(_Evo("STABLE", True, 400), age) == 0.10
