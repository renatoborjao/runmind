import json
from dataclasses import asdict
from datetime import UTC, date, datetime
from pathlib import Path

from app.domain.entities.planned_session import PlannedSession
from app.domain.entities.training_plan import TrainingPlan
from app.domain.entities.workout_step import parse_steps
from app.infrastructure.persistence.permanent_archive import PermanentArchive


class WeeklyPlanRepository:

    def __init__(self):

        self.storage = (
            Path(__file__)
            .resolve()
            .parents[3]
            / "storage"
            / "plans"
        )

        self.storage.mkdir(
            parents=True,
            exist_ok=True,
        )

    def load(
        self,
        profile: str,
    ) -> TrainingPlan | None:

        file = self.storage / f"{profile}.json"

        if not file.exists():

            return None

        with open(
            file,
            encoding="utf-8",
        ) as f:

            data = json.load(f)

        return self._from_dict(data)

    def save(
        self,
        profile: str,
        plan: TrainingPlan,
    ) -> None:

        # carimba o marco de geração na 1ª vez que o plano é salvo — é o que
        # permite à aderência não cobrar dias anteriores à existência do plano
        # (atleta que entra no meio da semana). Ajuste/regeração preserva o
        # marco original da semana (ver _append_history).
        if plan.generated_at is None:

            plan.generated_at = datetime.now(UTC).isoformat()

        data = self._to_dict(plan)

        file = self.storage / f"{profile}.json"

        with open(
            file,
            "w",
            encoding="utf-8",
        ) as f:

            json.dump(
                data,
                f,
                ensure_ascii=False,
                indent=2,
            )

        self._append_history(profile, data)

    def history(
        self,
        profile: str,
    ) -> list[TrainingPlan]:
        """Planos de semanas anteriores, em ordem cronológica —
        base para consultas de aderência ao longo do tempo."""

        file = self._history_file(profile)

        if not file.exists():

            return []

        with open(
            file,
            encoding="utf-8",
        ) as f:

            return [
                self._from_dict(data)
                for data in json.load(f)
            ]

    def _append_history(
        self,
        profile: str,
        data: dict,
    ) -> None:
        """Snapshot por semana: ajustes e planos externos atualizados
        substituem a entrada da mesma week_start."""

        file = self._history_file(profile)

        entries = []

        if file.exists():

            with open(
                file,
                encoding="utf-8",
            ) as f:

                entries = json.load(f)

        # ajuste/regeração da MESMA semana preserva o marco de geração da 1ª
        # vez: "quando o plano dessa semana passou a existir" não muda porque
        # o coach mexeu numa quarta — senão o piso da aderência andaria pra
        # frente e passaria a descartar sessões já vencidas da semana.
        previous = next(
            (
                entry
                for entry in entries
                if entry["week_start"] == data["week_start"]
            ),
            None,
        )

        if previous and previous.get("generated_at"):

            earliest = previous["generated_at"]

            if not data.get("generated_at") or data["generated_at"] > earliest:

                data = {**data, "generated_at": earliest}

        # a versão que sai (plano refeito, ajustado, movido) fica guardada: é o que o coach
        # decidiu e depois mudou — de onde ele aprende. Só quando a nova de fato difere.
        if previous and previous != data:

            PermanentArchive.append(
                self.storage, "plan_versions", profile, [previous],
                "versão substituída (refeito/ajustado)",
            )

        entries = [
            entry
            for entry in entries
            if entry["week_start"] != data["week_start"]
        ]

        entries.append(data)

        entries.sort(key=lambda entry: entry["week_start"])

        with open(
            file,
            "w",
            encoding="utf-8",
        ) as f:

            json.dump(
                entries,
                f,
                ensure_ascii=False,
                indent=2,
            )

    def _history_file(
        self,
        profile: str,
    ) -> Path:

        history_dir = self.storage / "history"

        history_dir.mkdir(
            parents=True,
            exist_ok=True,
        )

        return history_dir / f"{profile}.json"

    @staticmethod
    def _to_dict(
        plan: TrainingPlan,
    ) -> dict:

        return {
            "athlete_name": plan.athlete_name,
            "objective": plan.objective,
            "phase": plan.phase,
            "weekly_volume": plan.weekly_volume,
            "running_days": plan.running_days,
            "week_start": plan.week_start.isoformat(),
            "source": plan.source,
            "is_deload": plan.is_deload,
            "deload_why": plan.deload_why,
            "reviewed": plan.reviewed,
            "weekly_objective": plan.weekly_objective,
            "generated_at": plan.generated_at,
            "block": plan.block,
            "block_label": plan.block_label,
            "extra_day_note": plan.extra_day_note,
            "route": plan.route,
            "route_note": plan.route_note,
            "diagnosis": plan.diagnosis,
            "sessions": [
                asdict(session)
                for session in plan.sessions
            ],
        }

    @staticmethod
    def _session_from_dict(
        session: dict,
    ) -> PlannedSession:
        """Reconstrói a sessão do disco. `steps` foi serializado por asdict
        (viram dicts crus); sem reidratar pra WorkoutStep, o push guiado do
        Garmin quebra (dict não tem .is_repeat) e o treino — tiros
        especialmente — some do relógio. parse_steps lê o mesmo formato."""

        session = dict(session)

        if "steps" in session:

            session["steps"] = parse_steps(session["steps"])

        return PlannedSession(**session)

    @staticmethod
    def _from_dict(
        data: dict,
    ) -> TrainingPlan:

        return TrainingPlan(
            athlete_name=data["athlete_name"],
            objective=data["objective"],
            phase=data["phase"],
            weekly_volume=data["weekly_volume"],
            running_days=data["running_days"],
            week_start=date.fromisoformat(data["week_start"]),
            sessions=[
                WeeklyPlanRepository._session_from_dict(session)
                for session in data["sessions"]
            ],
            source=data.get("source", "runmind"),
            is_deload=data.get("is_deload", False),
            deload_why=data.get("deload_why"),
            reviewed=data.get("reviewed", False),
            weekly_objective=data.get("weekly_objective", ""),
            generated_at=data.get("generated_at"),
            block=data.get("block"),
            block_label=data.get("block_label"),
            extra_day_note=data.get("extra_day_note"),
            route=data.get("route"),
            route_note=data.get("route_note"),
            diagnosis=data.get("diagnosis"),
        )
