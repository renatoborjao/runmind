from app.infrastructure.persistence.workout_analysis_repository import (
    WorkoutAnalysisRepository,
)
from app.application.use_cases.load_training_history import (
    LoadTrainingHistory,
)


class LastTrainingReport:
    """Devolve, sob demanda, a MESMA análise que o atleta recebeu quando o
    último treino fechou (a guardada em [[WorkoutAnalysisRepository]]) — só
    releitura, sem mexer no plano.

    Sem análise guardada (prova, que tem o debrief próprio; treino ainda não
    analisado) devolve None: quem pediu responde sozinho com o contexto. Antes
    remontava o cartão de regras (CoachWriter) e colava "rodagem confortável…
    rodagem leve" depois da avaliação da prova do Leonardo (auditoria 21/12)."""

    @staticmethod
    async def build(
        profile: str,
    ) -> str | None:

        history = await LoadTrainingHistory.execute(
            profile=profile,
        )

        latest = history.latest

        if latest is None:

            return None

        return WorkoutAnalysisRepository().analysis_for(profile, latest.id)
