"""Volta de um atleta CONGELADO ([[TrainingPause]]): enquanto ele esteve fora, nada foi
coletado. Quando ele escreve de novo, o tick do Garmin (10 min) passa por aqui UMA vez e
recupera o período: corridas (Strava ou relógio), sono/recuperação e carga dos outros
esportes. Só dado, sem IA e sem mensagem; treino antigo não ganha análise retroativa."""

import asyncio

from app.application.garmin.garmin_activity_poller import GarminActivityPoller
from app.application.garmin.garmin_health_poller import GarminHealthPoller
from app.application.use_cases.load_training_history import LoadTrainingHistory
from app.infrastructure.integrations.garmin.garmin_client import GarminClient
from app.infrastructure.persistence.runner_profile_repository import (
    RunnerProfileRepository,
)

# corridas buscadas na fonte pra refazer o arquivo (o normal do dia a dia é 30)
_HISTORY_LIMIT = 100


class AthleteReturn:

    @staticmethod
    async def run_pending() -> None:

        repository = RunnerProfileRepository()

        for profile in repository.list_active():

            if getattr(repository.load(profile), "resume_backfill", False):

                await AthleteReturn.recover(profile)

    @staticmethod
    async def recover(profile: str) -> None:
        """Cada parte é independente: uma fonte fora do ar não segura as outras."""

        # desliga antes: Garmin fora do ar não pode virar varredura a cada 10 min
        RunnerProfileRepository().update_fields(profile, {"resume_backfill": False})

        try:

            await LoadTrainingHistory.execute(profile, limit=_HISTORY_LIMIT)

        except Exception as e:  # noqa: BLE001

            print(f"Volta de '{profile}': corridas não recuperadas: {e}")

        if not (
            GarminClient.is_connected(profile)
            and GarminClient.analysis_enabled(profile)
        ):

            return

        # lib do Garmin é síncrona e com pausas de ritmo: sempre em thread
        for label, step in (
            ("sono", GarminHealthPoller.seed_history),
            ("outros esportes", GarminActivityPoller.seed_cross_training),
        ):

            try:

                await asyncio.to_thread(step, profile)

            except Exception as e:  # noqa: BLE001

                print(f"Volta de '{profile}': {label} não recuperado: {e}")

        print(f"Volta de '{profile}': histórico do período recuperado")
