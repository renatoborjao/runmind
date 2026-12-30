"""Convite com "primeiro plano no domingo": nada é gerado antes da entrega."""

import asyncio
from contextlib import ExitStack
from datetime import date, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.application.auth import signup_service
from app.application.auth.signup_service import SignupService
from app.application.coach.planning.ai_plan_service import AIPlanService
from app.application.onboarding import app_onboarding_service as onboarding
from app.application.planner.first_plan import WAITING_SOURCE, FirstPlan
from app.application.planner.strava_connect_refresh import StravaConnectRefresh
from app.application.planner.weekly_plan_service import WeeklyPlanService
from app.infrastructure.persistence.runner_profile_repository import (
    RunnerProfileRepository,
)
from app.domain.entities.planned_session import PlannedSession
from app.infrastructure.persistence.weekly_plan_repository import (
    WeeklyPlanRepository,
)
from tests.coach.factories import make_runner
from tests.coach.test_one_off_workout_flow import _enter_common, _oneoff_result

AI = "app.application.coach.planning.ai_plan_service"
WEEKLY = "app.application.planner.weekly_plan_service"
REFRESH = "app.application.planner.strava_connect_refresh"

FIRST = "2027-01-04"


@pytest.mark.parametrize("now, expected", [
    (datetime(2026, 12, 30, 23), "2027-01-04"),  # quarta
    (datetime(2027, 1, 3, 19, 59), "2027-01-04"),  # domingo antes da entrega
    (datetime(2027, 1, 3, 20, 0), "2027-01-11"),  # domingo, entrega já rodando
    (datetime(2027, 1, 4, 0, 5), "2027-01-11"),  # segunda
])
def test_first_week_is_the_one_the_next_sunday_delivers(now, expected):

    assert FirstPlan.first_week(now) == expected


def _ensure(reference, force=False, first=FIRST, existing=None):

    generate = AsyncMock(side_effect=RuntimeError("chamou a IA"))
    fallback = MagicMock(return_value="gerado")

    with (
        patch(f"{AI}.WeeklyPlanRepository") as repo,
        patch.object(AIPlanService, "_generate_ai", new=generate),
        patch.object(AIPlanService, "_deterministic", new=fallback),
        patch.object(AIPlanService, "_build_context", return_value=""),
        patch("app.application.coach.planning.plan_check.facts_for"),
    ):
        repo.return_value.load.return_value = existing

        plan = asyncio.run(AIPlanService.ensure_plan(
            profile="fulano", runner=make_runner(first_plan_week=first),
            assessment=MagicMock(), metrics=MagicMock(), goal=MagicMock(),
            history=MagicMock(), reference_date=reference, force=force,
        ))

    return plan, generate, repo.return_value


@pytest.mark.parametrize("force", [False, True])
def test_no_plan_before_sunday_even_when_forced(force):

    plan, generate, repo = _ensure(date(2026, 12, 31), force)

    assert plan.source == WAITING_SOURCE
    assert plan.sessions == []
    generate.assert_not_called()
    repo.save.assert_not_called()


@pytest.mark.parametrize("reference, first", [
    (date(2027, 1, 4), FIRST),  # a semana que o domingo entrega
    (date(2026, 12, 31), None),  # atleta sem a marca: como sempre
])
def test_generates_from_the_first_week_on(reference, first):

    plan, generate, _ = _ensure(reference, first=first)

    assert plan == "gerado"
    generate.assert_called_once()


def test_reading_the_week_does_not_build_a_plan():

    with (
        patch(f"{WEEKLY}.WeeklyPlanRepository") as repo,
        patch(f"{WEEKLY}.TrainingPlanner") as planner,
    ):
        repo.return_value.load.return_value = None

        plan = WeeklyPlanService.get_or_generate(
            profile="fulano", runner=make_runner(first_plan_week=FIRST),
            assessment=MagicMock(), metrics=MagicMock(), goal=MagicMock(),
            reference_date=date(2027, 1, 3),
        )

    assert plan.source == WAITING_SOURCE
    planner.generate.assert_not_called()
    repo.return_value.save.assert_not_called()


def test_connecting_strava_only_stores_the_history():

    with (
        patch(f"{REFRESH}.LoadRunnerProfile") as load,
        patch(f"{REFRESH}.LoadTrainingHistory") as history,
        patch(f"{REFRESH}.PersonalRecordDetector") as records,
        patch(f"{REFRESH}.StravaRefreshStore") as store,
        patch(f"{REFRESH}.CurrentPlanProvider") as provider,
        patch(f"{REFRESH}.today_local", return_value=date(2026, 12, 31)),
    ):
        load.execute.return_value = make_runner(first_plan_week=FIRST)
        history.execute = AsyncMock()
        records.seed = AsyncMock()
        store.is_done.return_value = False

        asyncio.run(StravaConnectRefresh._refresh("fulano"))

    history.execute.assert_awaited_once()
    store.mark.assert_called_once_with("fulano")
    provider.for_profile.assert_not_called()


@pytest.fixture
def profiles(tmp_path, monkeypatch):

    repo = RunnerProfileRepository()
    repo.storage = tmp_path
    monkeypatch.setattr(signup_service, "RunnerProfileRepository", lambda: repo)
    monkeypatch.setattr(onboarding, "RunnerProfileRepository", lambda: repo)
    monkeypatch.setattr(SignupService, "_send_code", staticmethod(lambda *a: None))

    return repo


@pytest.mark.parametrize("marked", [True, False])
def test_invite_mark_goes_from_signup_to_the_end_of_onboarding(
    profiles, monkeypatch, marked,
):

    invites = MagicMock()
    invites.validate.return_value = True
    invites.first_plan_on_sunday.return_value = marked
    monkeypatch.setattr(signup_service, "InviteCodeRepository", lambda: invites)
    monkeypatch.setattr(signup_service, "BlockedAthleteRepository", MagicMock())
    monkeypatch.setattr(
        SignupService, "_unique_slug", staticmethod(lambda email: "fulano"),
    )
    monkeypatch.setattr(
        signup_service, "now_local", lambda: datetime(2026, 12, 30, 10),
    )

    SignupService.start("fulano@ex.com", "RIT-AAAA")

    assert profiles.load("fulano").first_plan_week == (FIRST if marked else None)

    # terminou o cadastro só na semana seguinte: conta de quando terminou
    monkeypatch.setattr(onboarding, "now_local", lambda: datetime(2027, 1, 5, 10))
    monkeypatch.setattr(onboarding, "RaceService", MagicMock())
    initial = AsyncMock()
    monkeypatch.setattr(onboarding, "ensure_initial_plan", initial)
    inbox = MagicMock(deliver=AsyncMock())
    monkeypatch.setattr(onboarding, "AppInbox", inbox)

    asyncio.run(onboarding.AppOnboardingService.complete("fulano", {
        "name": "Fulano", "age": 30, "sex": "M", "weight": 70, "height": 175,
        "days": [1, 3], "goal": "10k", "runs_today": False,
    }))

    if marked:
        assert profiles.load("fulano").first_plan_week == "2027-01-11"
        initial.assert_not_called()
        assert "domingo (10/01)" in inbox.deliver.call_args.args[1]
    else:
        initial.assert_awaited_once()
        inbox.deliver.assert_not_called()


# ---- treino avulso pedido durante a espera ----

WAIT_WEEK = date(2026, 12, 28)


def _waiting_with_one_off():

    plan = FirstPlan.empty_plan(make_runner(first_plan_week=FIRST), "10 km", WAIT_WEEK)
    plan.sessions = [PlannedSession(**{**_oneoff_result().session, "steps": []})]

    return plan


def test_one_off_is_built_and_saved_while_waiting():

    from app.application.coach.conversation import one_off_workout_flow as flow

    runner = make_runner(first_plan_week=FIRST)
    plan = FirstPlan.empty_plan(runner, "10 km", WAIT_WEEK)

    with ExitStack() as stack:

        repo, _ = _enter_common(
            stack, plan, engine_result=_oneoff_result(), garmin_connected=False,
        )
        stack.enter_context(
            patch.object(flow, "today_local", return_value=date(2026, 12, 31)),
        )

        reply = asyncio.run(flow.OneOffWorkoutFlow.build_for(
            "fulano", runner, "me monta um treino", day_hint="Sunday", commit_now=True,
        ))

    saved = repo.save.call_args.args[1]
    assert [s.day for s in saved.sessions] == ["Sunday"]
    assert saved.source == WAITING_SOURCE
    assert "adicionei teu treino" in reply


def test_forcing_the_week_keeps_the_one_off():

    existing = _waiting_with_one_off()

    plan, generate, _ = _ensure(date(2026, 12, 31), True, existing=existing)

    assert plan is existing
    generate.assert_not_called()


def test_sunday_generates_the_first_week_over_the_waiting_one():

    plan, generate, _ = _ensure(date(2027, 1, 4), existing=_waiting_with_one_off())

    assert plan == "gerado"
    generate.assert_called_once()


def test_nothing_ahead_only_without_a_coming_one_off():

    runner = make_runner(first_plan_week=FIRST)
    empty = FirstPlan.empty_plan(runner, "10 km", WAIT_WEEK)
    plan = _waiting_with_one_off()  # domingo 03/01

    assert FirstPlan.nothing_ahead(empty, date(2026, 12, 31))
    assert not FirstPlan.nothing_ahead(plan, date(2027, 1, 3))
    assert FirstPlan.nothing_ahead(plan, date(2027, 1, 4))


def test_waiting_week_is_not_a_past_plan(tmp_path):

    repo = WeeklyPlanRepository()
    repo.storage = tmp_path
    repo.save("fulano", _waiting_with_one_off())

    monday = date(2027, 1, 4)

    assert repo.load("fulano").source == WAITING_SOURCE
    assert AIPlanService._previous_week_plan(repo, "fulano", monday) is None
    assert AIPlanService._recent_plans(repo, "fulano", monday) == []
    assert WeeklyPlanService._training_week(repo, "fulano", monday) == 1
