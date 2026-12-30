"""PRIMEIRO plano na entrega de domingo, em vez de na hora do cadastro (Renato 30/12).

Vem marcado no convite: dá tempo de ligar o relógio antes, e o plano já nasce com o
histórico real. `runner.first_plan_week` é a segunda-feira da primeira semana com plano;
semana anterior a ela não gera a semana (nem com force). Vazio = plano sai no cadastro.
Treino AVULSO que ele pedir antes disso sai normal: entra nesse plano em espera."""

from datetime import date, datetime, timedelta

from app.domain.entities.runner_profile import RunnerProfile
from app.domain.entities.training_plan import TrainingPlan

# `source` do plano vazio devolvido enquanto o primeiro não sai
WAITING_SOURCE = "aguardando"


class FirstPlan:

    @staticmethod
    def first_week(now: datetime) -> str:
        """Segunda-feira (ISO) da semana que a PRÓXIMA entrega de domingo monta.
        Domingo com a entrega já passada: fica pro domingo seguinte."""

        from app.application.planner.weekly_plan_notifier import PLAN_HOUR

        today = now.date()

        monday = today + timedelta(days=7 - today.weekday())

        if today.weekday() == 6 and now.hour >= PLAN_HOUR:

            monday += timedelta(days=7)

        return monday.isoformat()

    @staticmethod
    def waits(runner: RunnerProfile, week_start: date) -> bool:

        first = getattr(runner, "first_plan_week", None)

        return isinstance(first, str) and week_start.isoformat() < first

    @staticmethod
    def _delivery(runner: RunnerProfile) -> str:

        sunday = date.fromisoformat(runner.first_plan_week) - timedelta(days=1)

        return f"domingo ({sunday:%d/%m})"

    @staticmethod
    def nothing_ahead(plan: TrainingPlan, today: date) -> bool:
        """Em espera e sem avulso pela frente: não há treino pra mostrar."""

        return plan.source == WAITING_SOURCE and not any(
            plan.session_date(s) >= today for s in plan.sessions
        )

    @staticmethod
    def athlete_message(runner: RunnerProfile) -> str:

        return (
            f"🗓️ {runner.name}, teu primeiro plano chega {FirstPlan._delivery(runner)} "
            "à noite, pra semana que começa na segunda. Se quiser um "
            "treino antes disso, é só me dizer o dia que eu monto."
        )

    @staticmethod
    def coach_line(runner: RunnerProfile, today: date) -> str:
        """O fato pro coach (dossiê). Vazio pra quem não espera."""

        if not FirstPlan.waits(runner, today - timedelta(days=today.weekday())):

            return ""

        return (
            f"ATLETA NOVO, AINDA SEM PLANO: o primeiro sai {FirstPlan._delivery(runner)} "
            "às 20h, automático. O quadro vazio desta semana não é descanso prescrito; o "
            "que ele correr é treino livre. Não prometa a semana antes disso, mas se ele "
            "pedir um treino pra um dia, monte normalmente (treino avulso)."
        )

    @staticmethod
    def empty_plan(runner: RunnerProfile, objective: str, week_start: date) -> TrainingPlan:

        return TrainingPlan(
            athlete_name=runner.name,
            objective=objective,
            phase="AGUARDANDO",
            weekly_volume=0.0,
            running_days=[],
            week_start=week_start,
            sessions=[],
            source=WAITING_SOURCE,
        )
