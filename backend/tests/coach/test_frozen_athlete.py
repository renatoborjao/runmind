"""Atleta CONGELADO pelo dono: como se não estivesse no app. Nada é coletado, analisado nem
gerado; ao escrever de novo, o período volta como histórico, sem análise retroativa."""

import asyncio
import json
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.application.coach.intelligence.athlete_return import AthleteReturn
from app.application.coach.intelligence.body_reading_service import BodyReadingService
from app.application.coach.intelligence.training_pause import TrainingPause
from app.application.garmin.garmin_activity_poller import GarminActivityPoller
from app.application.share import share_context
from app.application.strava.strava_activity_catchup import StravaActivityCatchup
from app.infrastructure.persistence.runner_profile_repository import (
    RunnerProfileRepository,
)
from app.presentation.api.v1 import webhooks
from tests.coach.factories import make_activity, make_runner

PAUSE = "app.application.coach.intelligence.training_pause"
RETURN = "app.application.coach.intelligence.athlete_return"
POLLER = "app.application.garmin.garmin_activity_poller"
CATCHUP = "app.application.strava.strava_activity_catchup"
HOOKS = "app.presentation.api.v1.webhooks"
BODY = "app.application.coach.intelligence.body_reading_service"

_BASE = dict(
    id="runner-1", name="Fulano", age=30, weight=70.0, height=175.0,
    goal="10k", weekly_training_days=3, phone="+5511900000000",
)


@pytest.fixture
def repo(tmp_path):

    repository = RunnerProfileRepository()
    repository.storage = tmp_path

    for name, extra in {
        "ativo": {},
        "pausado": {"paused_since": "2026-11-25"},
        "congelado": {"paused_since": "2026-12-30", "paused_by_owner": True},
    }.items():
        (tmp_path / f"{name}.json").write_text(
            json.dumps({**_BASE, **extra}), encoding="utf-8",
        )

    return repository


def test_every_background_job_skips_only_the_frozen_athlete(repo):

    assert sorted(repo.list_active()) == ["ativo", "pausado"]
    assert "congelado" in repo.list_all()
    assert repo.is_frozen("congelado") is True
    assert repo.is_frozen("pausado") is False
    assert repo.is_frozen("ninguem") is False


def test_waking_puts_the_athlete_back_and_asks_for_the_backfill(repo):

    with (
        patch(f"{PAUSE}.RunnerProfileRepository", return_value=repo),
        patch(f"{PAUSE}.RunnerMemoryRepository"),
    ):
        assert TrainingPause.wake("congelado", repo.load("congelado")) is True

        back = repo.load("congelado")

        assert back.paused_since is None
        assert back.resume_backfill is True
        assert "congelado" in repo.list_active()

        day = datetime.fromisoformat(back.resumed_on)

        assert TrainingPause.happened_while_frozen("congelado", day) is False
        assert TrainingPause.happened_while_frozen("congelado", datetime(2026, 1, 1))
        assert not TrainingPause.happened_while_frozen("ativo", datetime(2026, 1, 1))


@pytest.mark.parametrize(("frozen", "client_calls"), [(True, 0), (False, 1)])
def test_strava_webhook_does_nothing_for_a_frozen_athlete(frozen, client_calls):

    with (
        patch(f"{HOOKS}.OwnerResolver") as owner,
        patch(f"{HOOKS}.RunnerProfileRepository") as profiles,
        patch(f"{HOOKS}.ProcessedActivityGuard") as guard,
        patch(f"{HOOKS}.GarminClient") as garmin,
        patch(f"{HOOKS}.GarminActivityPoller") as poller,
        patch(f"{HOOKS}.StravaClient") as strava,
        patch(f"{HOOKS}.TrainingCompletedEvent") as event,
    ):
        owner.resolve.return_value = "fulano"
        profiles.return_value.is_frozen.return_value = frozen
        garmin.is_connected.return_value = False
        poller.poll_one = AsyncMock()
        strava.return_value.get_activity = AsyncMock(
            return_value=make_activity(sport="Ride"),
        )
        event.execute = AsyncMock()

        asyncio.run(webhooks._process_strava_activity(1, 123))

    assert strava.return_value.get_activity.await_count == client_calls
    poller.poll_one.assert_not_awaited()
    if frozen:
        guard.return_value.unmark.assert_called_once_with(123)


def test_garmin_analyzes_only_what_came_after_the_return():

    items = [
        {"activityId": 2, "startTimeLocal": "2027-02-10 07:00:00"},
        {"activityId": 1, "startTimeLocal": "2027-02-01 07:00:00"},
    ]

    with (
        patch(f"{POLLER}._seeded_marker") as marker,
        patch.object(GarminActivityPoller, "_recent_activities", return_value=items),
        patch.object(GarminActivityPoller, "_analyze", new_callable=AsyncMock) as analyze,
        patch(f"{PAUSE}.RunnerProfileRepository") as profiles,
    ):
        marker.return_value.exists.return_value = True
        profiles.return_value.load.return_value = make_runner(resumed_on="2027-02-10")

        asyncio.run(GarminActivityPoller.poll_one("fulano"))

    analyze.assert_awaited_once_with("fulano", 2)


def test_strava_catchup_analyzes_only_what_came_after_the_return():

    runs = [
        make_activity(id=2, start_date=datetime(2027, 2, 10, 7)),
        make_activity(id=1, start_date=datetime(2027, 2, 1, 7)),
    ]

    with (
        patch(f"{CATCHUP}.TokenStore"),
        patch(f"{CATCHUP}.GarminClient") as garmin,
        patch(f"{CATCHUP}.StravaClient") as strava,
        patch(f"{CATCHUP}._seeded_marker") as marker,
        patch.object(StravaActivityCatchup, "_analyze", new_callable=AsyncMock) as analyze,
        patch(f"{PAUSE}.RunnerProfileRepository") as profiles,
    ):
        garmin.is_connected.return_value = False
        marker.return_value.exists.return_value = True
        strava.return_value.get_last_activities = AsyncMock(return_value=runs)
        profiles.return_value.load.return_value = make_runner(resumed_on="2027-02-10")

        asyncio.run(StravaActivityCatchup.run_one("fulano"))

    analyze.assert_awaited_once_with("fulano", 2)


def test_return_recovers_history_sleep_and_other_sports_once():

    pending = make_runner(resume_backfill=True)

    with (
        patch(f"{RETURN}.RunnerProfileRepository") as profiles,
        patch(f"{RETURN}.LoadTrainingHistory") as history,
        patch(f"{RETURN}.GarminClient") as garmin,
        patch(f"{RETURN}.GarminHealthPoller") as health,
        patch(f"{RETURN}.GarminActivityPoller") as activities,
    ):
        repository = profiles.return_value
        repository.list_active.return_value = ["voltou", "ativo"]
        repository.load.side_effect = lambda p: pending if p == "voltou" else make_runner()
        # uma fonte fora do ar não segura as outras
        history.execute = AsyncMock(side_effect=RuntimeError("strava fora"))
        garmin.is_connected.return_value = True
        garmin.analysis_enabled.return_value = True

        asyncio.run(AthleteReturn.run_pending())

    repository.update_fields.assert_called_once_with("voltou", {"resume_backfill": False})
    health.seed_history.assert_called_once_with("voltou")
    activities.seed_cross_training.assert_called_once_with("voltou")


def test_opening_the_body_screen_in_pause_costs_no_ai():

    reading = MagicMock()
    reading.recovery.has_data = True

    with (
        patch(f"{BODY}.BodyReadingHistoryRepository"),
        patch.object(BodyReadingService, "_last_night", return_value="2026-12-30"),
        patch.object(BodyReadingService, "_cached", return_value=None),
        patch(f"{BODY}.BodyReadingWriter") as writer,
    ):
        writer.narrate = AsyncMock()

        text = asyncio.run(BodyReadingService.narrative_for(
            "fulano", "Fulano", reading, MagicMock(), allow_ai=False,
        ))

    assert text is None
    writer.narrate.assert_not_awaited()


def test_share_quote_in_pause_comes_from_the_analysis():

    with (
        patch.object(share_context, "WorkoutAnalysisRepository") as analyses,
        patch.object(share_context, "RunnerProfileRepository") as profiles,
        patch.object(share_context, "generate_text", new_callable=AsyncMock) as ai,
    ):
        analyses.return_value.find.return_value = {
            "analysis": "Análise\n• Fulano, ritmo firme do começo ao fim. Boa.",
        }
        profiles.return_value.load.return_value = make_runner(paused_since="2026-12-30")

        quote = asyncio.run(share_context.coach_quote("fulano", "2026-12-29", 5.0))

    assert quote == "Ritmo firme do começo ao fim."
    ai.assert_not_awaited()
