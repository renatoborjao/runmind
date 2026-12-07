"""Previsão de tempo de prova (fórmula de Riegel): a partir do melhor
esforço real recente do atleta, estima o tempo que ele cruzaria HOJE a
distância da meta. Matemática determinística pura — sem custo de IA.

Honestidade: só prevê quando faz sentido. Sem esforço-âncora real (corrida
de verdade, ≥3km) -> None (silêncio, não invenção). Se a distância do
esforço-âncora e a da meta forem MUITO diferentes (ex.: prever maratona a
partir de um esforço de 3km), a extrapolação de Riegel é conhecidamente
pouco confiável -> corta, também None."""

from app.application.history.pace_model_builder import gps_broken
from app.application.history.race_forecast import build_range, garmin_seconds_for
from app.application.history.runner_metrics import WALK_PACE_CUTOFF
from app.application.planner.race_time_formatter import RaceTimeFormatter
from app.domain.entities.training_history import TrainingHistory
from app.core.clock import today_local
from app.domain.value_objects.sports import RUN_SPORTS, is_foot_sport

# esforço mínimo pra servir de âncora — abaixo disso é tiro/fragmento, não
# representa fundo aeróbico o suficiente pra extrapolar uma prova
MIN_ANCHOR_KM = 3.0

# expoente de fadiga do Riegel (padrão de mercado)
RIEGEL_EXPONENT = 1.06

# acima disso a extrapolação (esforço-âncora <-> meta) não é confiável
MAX_EXTRAPOLATION_RATIO = 4.0

# TREINO só ancora se for recente: a média de um treino é o que ele sustenta HOJE
TRAINING_WINDOW_DAYS = 84
# PROVA (esforço máximo de verdade) vale por mais tempo — ajustada pela FORMA
RACE_WINDOW_DAYS = 183
# até aqui a prova vale como está; depois dela, a forma decide se ainda vale
RACE_FRESH_DAYS = 42
# teto do quanto a forma/parada pode desvalorizar uma prova antiga
MAX_RACE_PENALTY = 0.10


class RaceTimePredictor:

    @staticmethod
    def predict_formatted(
        history: TrainingHistory,
        goal_distance_km: float,
        target_time: str | None,
        profile: str | None = None,
        reference_date=None,
    ) -> dict | None:
        """Previsão já formatada pra exibição + delta vs. a meta declarada
        (se houver) — usado igual pelo resumo semanal e pelo recap mensal,
        pra não duplicar a lógica de formatação/delta em cada um.

        `profile`: com ele, a previsão do GARMIN entra e, quando as duas fontes
        discordam, o dict traz `range` (a FAIXA entre o histórico e o Garmin —
        ver [[race_forecast]]). Sem ele, o número do histórico, como sempre."""

        prediction = RaceTimePredictor.predict(
            history, goal_distance_km, profile=profile,
            reference_date=reference_date,
        )

        if prediction is None:

            return None

        predicted_seconds = prediction["predicted_seconds"]

        target_seconds = RaceTimeFormatter.parse_hms(target_time)

        delta_seconds = (
            predicted_seconds - target_seconds
            if target_seconds is not None
            else None
        )

        result = {
            "formatted": RaceTimeFormatter.format(predicted_seconds),
            "seconds": predicted_seconds,
            "delta_seconds": delta_seconds,
            "delta_formatted": (
                RaceTimeFormatter.format(abs(delta_seconds))
                if delta_seconds is not None
                else None
            ),
        }

        if profile:

            forecast = RaceTimePredictor._range(
                profile, goal_distance_km, predicted_seconds, target_seconds,
            )

            if forecast:

                result["range"] = forecast

        return result

    @staticmethod
    def _range(
        profile: str,
        distance_km: float,
        history_seconds: float,
        target_seconds: int | None,
    ) -> dict | None:
        """A faixa histórico × Garmin, ou None (sem Garmin, sem projeção pra esta
        distância ou fontes que concordam). Best-effort: nunca derruba a previsão."""

        try:

            from app.infrastructure.persistence.race_prediction_repository import (
                RacePredictionRepository,
            )

            garmin = garmin_seconds_for(
                RacePredictionRepository().load(profile), distance_km,
            )

            forecast = build_range(history_seconds, garmin)

            if forecast is None or not forecast.is_range:

                return None

            data = forecast.to_dict()

            data["position"] = (
                forecast.position_of(target_seconds)
                if target_seconds is not None
                else None
            )

            return data

        except Exception as e:  # noqa: BLE001

            print(f"Faixa da previsão de prova falhou p/ '{profile}': {e}")

            return None

    @staticmethod
    def predict(
        history: TrainingHistory,
        goal_distance_km: float,
        profile: str | None = None,
        reference_date=None,
        evolution=None,
    ) -> dict | None:
        """O melhor tempo que o histórico sustenta HOJE na distância da meta.

        - TREINO ancora só das últimas TRAINING_WINDOW_DAYS (a forma de agora).
        - PROVA (com `profile`, pelo registro de provas) vale até RACE_WINDOW_DAYS:
          um 10 km de prova diz mais da capacidade do que a média de um treino
          (Renato 06/12: a Netshoes 10K de 23/08 saía da conta e a previsão caía pra
          ~2:10). Depois de RACE_FRESH_DAYS ela passa pela FORMA: subiu/estável =
          vale inteira; recuou ou parou de correr = perde valor (até 10%).
        - Entre os candidatos, fica o que prevê o MENOR tempo (Riegel normaliza
          distâncias diferentes)."""

        today = reference_date or today_local()

        race_dates = RaceTimePredictor._race_dates(profile)

        best = None

        for run in RaceTimePredictor._candidates(history):

            day = run.start_date.date()

            age = (today - day).days

            if age < 0:

                continue

            is_race = day.isoformat() in race_dates

            if age > (RACE_WINDOW_DAYS if is_race else TRAINING_WINDOW_DAYS):

                continue

            seconds = RaceTimePredictor._riegel(run, goal_distance_km)

            if seconds is None:

                continue

            penalty = 0.0

            if is_race and age > RACE_FRESH_DAYS:

                if evolution is None and profile:

                    evolution = RaceTimePredictor._evolution(profile)

                penalty = RaceTimePredictor.form_penalty(evolution, age)

                seconds *= 1 + penalty

            if best is None or seconds < best["predicted_seconds"]:

                best = {
                    "predicted_seconds": seconds,
                    "anchor_distance_km": round(run.distance / 1000, 2),
                    "anchor_date": day.isoformat(),
                    "anchor_kind": "race" if is_race else "training",
                    "form_penalty": round(penalty, 4),
                }

        return best

    @staticmethod
    def form_penalty(evolution, age_days: int) -> float:
        """Quanto uma prova ANTIGA (> RACE_FRESH_DAYS) perde de valor pela forma.

        - parou de correr (leitura velha): ~1,5% por semana além de 2 semanas;
        - forma RECUOU: o tamanho da queda medida (mín. 2%);
        - forma SUBIU ou ESTÁVEL: nada — a prova segue valendo, quem evolui é puxado;
        - sem leitura de forma: desgaste leve pelo tempo (~1% a cada 4 semanas)."""

        from app.domain.entities.fitness_evolution import (
            EVO_DECLINING,
            EVO_IMPROVING,
            EVO_STABLE,
        )

        if evolution is not None and evolution.stale:

            weeks_off = max(0, (evolution.days_since_last_run or 0) - 14) / 7

            return min(MAX_RACE_PENALTY, 0.015 * weeks_off)

        direction = getattr(evolution, "direction", None)

        if direction in (EVO_IMPROVING, EVO_STABLE):

            return 0.0

        if direction == EVO_DECLINING:

            drops = []

            long_trend = getattr(evolution, "ef_long", None)

            if long_trend is not None and long_trend.relative_change < 0:

                drops.append(abs(long_trend.relative_change))

            ef = getattr(evolution, "ef", None)

            if ef is not None and ef.ef_recent and ef.ef_earlier and ef.ef_recent < ef.ef_earlier:

                drops.append((ef.ef_earlier - ef.ef_recent) / ef.ef_earlier)

            return min(MAX_RACE_PENALTY, max([0.02, *drops]))

        weeks_old = max(0, age_days - RACE_FRESH_DAYS) / 7

        return min(MAX_RACE_PENALTY, 0.01 * weeks_old / 4)

    @staticmethod
    def _riegel(run, goal_distance_km: float) -> float | None:

        anchor_km = run.distance / 1000

        ratio = max(anchor_km, goal_distance_km) / min(anchor_km, goal_distance_km)

        if ratio > MAX_EXTRAPOLATION_RATIO:

            return None

        return run.moving_time * ((goal_distance_km / anchor_km) ** RIEGEL_EXPONENT)

    @staticmethod
    def _candidates(history: TrainingHistory) -> list:

        # GPS quebrado não ancora: Hélio 27/09 recebeu "10 km em ~49:05" de uma
        # corrida com pico de 100,9 km/h ("7,6 km a 4:49"; ele roda 6:50)
        return [
            a for a in history.activities
            if (
                a.sport in RUN_SPORTS
                and is_foot_sport(a.sport)
                and a.distance / 1000 >= MIN_ANCHOR_KM
                and a.average_speed > 0
                and a.moving_time
                and RaceTimePredictor._pace(a) <= WALK_PACE_CUTOFF
                and not gps_broken(a)
            )
        ]

    @staticmethod
    def _race_dates(profile: str | None) -> set[str]:

        if not profile:

            return set()

        try:

            from app.infrastructure.persistence.race_result_repository import (
                RaceResultRepository,
            )

            dates = {str(r.get("date"))[:10] for r in RaceResultRepository().load(profile)}

            dates.discard("None")

            return dates

        except Exception as e:  # noqa: BLE001

            print(f"Previsão: provas de '{profile}' não carregaram: {e}")

            return set()

    @staticmethod
    def _evolution(profile: str):

        try:

            from app.application.coach.intelligence.fitness_reading_service import (
                FitnessReadingService,
            )

            return FitnessReadingService.read_evolution(profile)

        except Exception as e:  # noqa: BLE001

            print(f"Previsão: forma de '{profile}' não carregou: {e}")

            return None

    @staticmethod
    def _pace(activity) -> float:

        return (1000 / activity.average_speed) / 60
