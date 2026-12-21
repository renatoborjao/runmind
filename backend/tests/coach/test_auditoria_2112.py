"""Pontos da auditoria das conversas de 21/12/2026."""

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

from app.application.coach.planning.plan_context_builder import PlanContextBuilder
from app.application.history.hr_zone_resolver import HrZoneResolver
from app.application.history.training_patterns import TrainingPatterns
from app.application.review.weekly_review_notifier import WeeklyReviewNotifier
from app.domain.entities.planned_session import PlannedSession
from app.domain.entities.training_plan import TrainingPlan
from app.domain.entities.workout_step import WorkoutStep
from tests.coach.factories import make_activity


# ------------------------------------------------- teto fixo na semana


def test_week_anchor_is_the_saturday_before_and_holds_sunday_to_saturday():

    sunday = date(2026, 12, 20)

    assert HrZoneResolver.week_anchor(sunday) == date(2026, 12, 19)

    # de domingo a sábado seguinte: o MESMO corte (o plano e a semana dele)
    for d in range(7):

        assert HrZoneResolver.week_anchor(sunday + timedelta(days=d)) == date(2026, 12, 19)

    assert HrZoneResolver.week_anchor(date(2026, 12, 27)) == date(2026, 12, 26)


def test_resting_median_ignores_days_after_the_cut():

    series = [
        SimpleNamespace(date=f"2026-12-{d:02d}", resting_hr=60) for d in range(1, 20)
    ] + [SimpleNamespace(date="2026-12-20", resting_hr=90)] * 15

    assert HrZoneResolver.median_resting(series, until=date(2026, 12, 19)) == 60

    assert HrZoneResolver.median_resting(series) > 60


def _plan(week_start, sessions):

    return TrainingPlan(
        athlete_name="H", objective="10k", phase="BUILD", weekly_volume=20,
        running_days=[s.day for s in sessions], week_start=week_start,
        sessions=sessions,
    )


def _session(day, kind="Rodagem Leve", km=5.0, hr_max=None):

    s = PlannedSession(day, kind, "", km, None, None, None)

    if hr_max:

        s.steps = [WorkoutStep(kind="run", distance_m=km * 1000, hr_max=hr_max)]

    return s


def test_ceiling_change_is_told_to_the_plan_only_when_it_moved():

    last = _plan(date(2026, 12, 14), [
        _session("Tuesday", hr_max=150), _session("Saturday", "Longão", 8, 150),
    ])

    line = PlanContextBuilder._ceiling_change_line(last, 158)

    assert "~150" in line and "~158" in line and "weekly_objective" in line

    assert PlanContextBuilder._ceiling_change_line(last, 151) == ""

    assert PlanContextBuilder._ceiling_change_line(last, None) == ""


# ---------------------------------------- troca de dia pelo app


def test_app_moves_become_a_fact_for_the_next_plan():

    turns = [
        {"role": "user", "text": "(pelo app) movi meu treino de segunda para terça",
         "timestamp": "2026-12-15T13:00:00+00:00"},
        {"role": "assistant", "text": "Feito! Movi teu Rodagem Leve de segunda pra terça. 👊"},
        {"role": "user", "text": "(pelo app) movi meu treino de sábado para domingo",
         "timestamp": "2026-12-19T12:00:00+00:00"},
        {"role": "assistant", "text": "Feito! Movi teu Longão de sábado pra domingo."},
        # velho demais (fora das 3 semanas)
        {"role": "user", "text": "(pelo app) movi meu treino de quarta para quinta",
         "timestamp": "2026-10-01T12:00:00+00:00"},
    ]

    line = PlanContextBuilder._app_moves_line(turns, date(2026, 12, 21))

    assert "15/12 Rodagem Leve segunda→terça" in line
    assert "19/12 Longão sábado→domingo" in line
    assert "quarta" not in line
    assert "PREFERÊNCIA" in line

    assert PlanContextBuilder._app_moves_line([], date(2026, 12, 21)) == ""


# ------------------------------------------- aderência estável


def _run(day: date, km: float, act_id: int):

    return make_activity(
        id=act_id,
        start_date=datetime(day.year, day.month, day.day, 9, tzinfo=timezone.utc),
        distance=km * 1000, moving_time=int(km * 360), average_heartrate=140,
    )


def test_adherence_counts_closed_weeks_apart_from_the_current_one():

    monday = date(2026, 12, 14)

    plans = [
        _plan(monday - timedelta(weeks=1), [_session("Tuesday"), _session("Thursday")]),
        _plan(monday, [_session("Tuesday"), _session("Thursday")]),
    ]

    runs = [
        _run(monday - timedelta(weeks=1) + timedelta(days=1), 5, 1),
        _run(monday + timedelta(days=1), 5, 2),
    ]

    # quarta da semana corrente: a semana passada fechada (1 de 2) e esta até agora
    text = TrainingPatterns._adherence_line(plans, runs, monday + timedelta(days=2), 4)

    assert "fez 1 de 2 sessões do plano nas 4 semanas fechadas" in text
    assert "nesta semana, 1 de 1 até agora" in text

    # sexta: a semana fechada NÃO mudou (antes a janela móvel mudava o número)
    later = TrainingPatterns._adherence_line(plans, runs, monday + timedelta(days=4), 4)

    assert "fez 1 de 2 sessões do plano nas 4 semanas fechadas" in later
    assert "nesta semana, 1 de 2 até agora" in later


# --------------------------------------- domingo depois do resumo


def test_late_run_line_text():

    text = WeeklyReviewNotifier.late_line_text(11.43, {"planned": 3, "done": 2})

    assert "a semana fecha em 11,4 km, 2 de 3 treinos do plano." in text
    assert "19h saiu antes deste treino chegar." in text

    assert WeeklyReviewNotifier.late_line_text(6.0, None).endswith("fecha em 6,0 km.")
