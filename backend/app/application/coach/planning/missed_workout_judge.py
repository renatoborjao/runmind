import json
from dataclasses import dataclass, field
from datetime import date, timedelta

from google.genai import types

from app.application.coach.planning.ai_session_builder import (
    build_session_dict,
)
from app.application.coach.planning.workout_menu import STEPS_RULE
from app.application.coach.writer.coach_persona import first_name
from app.core.clock import today_local
from app.core.config import get_settings
from app.core.weekdays import WEEKDAYS, weekday_label
from app.domain.entities.planned_session import PlannedSession
from app.domain.entities.runner_profile import RunnerProfile
from app.domain.entities.training_plan import TrainingPlan
from app.domain.entities.workout_step import steps_lost
from app.infrastructure.integrations.gemini.client import (
    generate_json,
    repair_json,
)

_VALID_DAYS = set(WEEKDAYS.values())

_DAY_INDEX = {name: index for index, name in WEEKDAYS.items()}

MAX_OUTPUT_TOKENS = 1600

PROMPT_TEMPLATE = """Você é o treinador de corrida do Ritmind. O atleta \
{runner_name} NÃO fez o treino de ontem. Meta: {objective}.

HOJE é {today_label}, {today}.

TREINO QUE FUROU (ontem, {missed_label}): {missed_type}, {missed_distance}.

PLANO DESTA SEMANA:
{sessions}

Execução até agora nesta semana: cumpriu {done} de {total} treinos.

RETRATO REAL DO ATLETA (histórico e evolução — a base da sua decisão):
{portrait}
{patterns}

DECIDA, como treinador, usando o retrato acima:

- Se o furo NÃO atrapalha a evolução (treino absorvível, ele vem consistente):
  apenas TRANQUILIZE. A "message" diz que viu que ontem não rolou e que o plano
  SEGUE O MESMO, sem prejuízo. "operations" fica VAZIO.

- Se o furo IMPORTA (mexe na evolução): REAVALIE os próximos dias da semana com
  base no histórico e na evolução dele. Você NÃO é obrigado a repetir nem
  remanejar o treino que furou — decida o que serve melhor à evolução e à meta:
  pode trocar o tipo, redistribuir o estímulo, ajustar volume, ou o que fizer
  sentido. Toda a inteligência é sua, ancorada no retrato. Preencha
  "operations" e a "message" TERMINA perguntando se pode aplicar. NADA está
  aplicado ainda: a "message" PROPÕE ("posso deixar o domingo em 3,2 km?",
  "proponho…") — nunca "ajustei"/"mudei"/"deixei", que soa como feito e,
  se ele não responder, o lembrete do dia sai com o plano antigo (Fernanda
  19/12: "Ajustei o domingo para 3,2 km" e o lembrete veio com 3,7).

"operations": mudanças só de HOJE em diante, e só dentro desta semana (até \
domingo, {sunday}). Dia que já passou não se muda, e a semana que vem é de \
outro plano: não proponha nela. Se não sobrou o que ajustar, "operations" fica \
vazio e a "message" não pergunta se pode aplicar. Cada uma:
  {{"action": "replace", "day": "Thursday", "session": {{ ...sessão nova... }}}}
  {{"action": "drop", "day": "Friday"}}
Sessão nova em "replace": workout_type, distance_km, pace_min, pace_max,
purpose, structure (lista de passos em texto) e steps. Mesma modalidade do dia.
O distance_km é o total da sessão, igual ao que a "message" disser.
{steps_rule}

Responda APENAS JSON. Furo sem impacto:
{{"impact": "low",
  "message": "Vi que o treino de ontem não rolou — tranquilo, seu plano segue \
o mesmo, não atrapalha sua evolução. 💪",
  "operations": []}}

Furo que importa:
{{"impact": "meaningful",
  "message": "Vi que você não fez o treino de ontem. Dá pra reorganizar seus \
próximos dias pra manter a evolução — quer que eu ajuste?",
  "operations": [ ... ]}}

- FURO REPETIDO (os PADRÕES RECENTES mostram vários furos — ex.: "fez 2 de 7",
  ou o mesmo tipo/dia furando): NÃO responda "tranquilo, segue o mesmo". Sem
  culpa, sem sermão e sem frases de julgamento, mas com franqueza de treinador:
  diga o que o padrão mostra (com o número), pergunte o que está travando
  (horário? dias? cansaço? o tipo de treino?) e ofereça ajustar o plano à vida
  dele (menos dias, sessões mais curtas, trocar o dia). Um plano que não cabe
  na rotina não serve — o objetivo é ele treinar, não o plano ficar bonito.

Sem markdown. Tom de WhatsApp, curto e humano — nunca culpando o atleta. Fale
com ele pelo primeiro nome.
"""


@dataclass(slots=True)
class MissedJudgment:

    message: str

    # vazio = só informar (plano segue igual); com itens = proposta a aplicar
    operations: list[dict] = field(default_factory=list)


class MissedWorkoutJudge:
    """IA-treinadora: dado o furo de ontem e o RETRATO real do atleta, decide
    se o plano segue igual (só tranquiliza) ou se vale reorganizar os próximos
    dias — e, nesse caso, monta o re-plano livremente (não repete o treino
    furado). Nada é aplicado aqui: vira proposta pro 'sim'."""

    @staticmethod
    async def judge(
        runner: RunnerProfile,
        plan: TrainingPlan,
        missed: PlannedSession,
        done: int,
        total: int,
        portrait: str,
        patterns: str = "",
    ) -> MissedJudgment | None:

        settings = get_settings()

        today = today_local()

        prompt = MissedWorkoutJudge._prompt(
            first_name(runner.name) or runner.name, plan, missed, done,
            total, portrait, patterns, today, runner.goal,
        )

        return await generate_json(
            model=settings.gemini_chat_model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                max_output_tokens=MAX_OUTPUT_TOKENS,
                thinking_config=types.ThinkingConfig(thinking_budget=0),
            ),
            parse=lambda raw: MissedWorkoutJudge._parse(raw, plan, today),
        )

    @staticmethod
    def _prompt(
        name: str,
        plan: TrainingPlan,
        missed: PlannedSession,
        done: int,
        total: int,
        portrait: str,
        patterns: str,
        today: date,
        goal: str = "",
    ) -> str:

        sunday = plan.week_start + timedelta(days=6)

        return PROMPT_TEMPLATE.format(
            runner_name=name,
            objective=plan.objective or goal,
            today_label=weekday_label(WEEKDAYS[today.weekday()]),
            today=f"{today:%d/%m}",
            sunday=f"{sunday:%d/%m}",
            missed_label=weekday_label(missed.day),
            missed_type=missed.workout_type,
            missed_distance=(
                f"{missed.planned_distance_km:g}km"
                if missed.planned_distance_km
                else "sem distância"
            ),
            sessions=MissedWorkoutJudge._render_sessions(plan, today),
            done=done,
            total=total,
            portrait=portrait or "(sem retrato disponível)",
            patterns=patterns,
            steps_rule=STEPS_RULE,
        )

    @staticmethod
    def _date_of(plan: TrainingPlan, day: str) -> date:

        return plan.week_start + timedelta(days=_DAY_INDEX[day])

    @staticmethod
    def _render_sessions(plan: TrainingPlan, today: date) -> str:

        lines = []

        for session in plan.sessions:

            distance = (
                f"{session.planned_distance_km:g}km"
                if session.planned_distance_km
                else "s/ distância"
            )

            when = MissedWorkoutJudge._date_of(plan, session.day)

            passed = " (já passou)" if when < today else ""

            lines.append(
                f"- {weekday_label(session.day)} {when:%d/%m} "
                f"({session.day}): {session.workout_type}, {distance}{passed}"
            )

        return "\n".join(lines) or "(sem sessões)"

    @staticmethod
    def _parse(
        raw: str, plan: TrainingPlan, today: date,
    ) -> MissedJudgment | None:

        try:

            data = json.loads(repair_json(raw))

        except (json.JSONDecodeError, TypeError):

            return None

        if not isinstance(data, dict):

            return None

        message = str(data.get("message", "")).strip()

        if not message:

            return None

        # mudança que não dá pra aplicar (dia passado, bloco ilegível): pede
        # outra resposta — descartar só a operação deixaria a mensagem
        # prometendo o que não vai acontecer
        if MissedWorkoutJudge._unusable(data.get("operations"), plan, today):

            return None

        operations = MissedWorkoutJudge._valid_operations(
            data.get("operations"),
            plan,
        )

        return MissedJudgment(message=message, operations=operations)

    @staticmethod
    def _unusable(raw, plan: TrainingPlan, today: date) -> bool:

        for op in raw if isinstance(raw, list) else []:

            if not isinstance(op, dict) or op.get("day") not in _VALID_DAYS:

                continue

            if MissedWorkoutJudge._date_of(plan, op["day"]) < today:

                return True

            session = op.get("session")

            if isinstance(session, dict) and steps_lost(session.get("steps")):

                return True

        return False

    @staticmethod
    def _valid_operations(raw, plan: TrainingPlan) -> list[dict]:
        """Só operações bem formadas e em dias válidos entram; a sessão nova
        é mapeada pro formato da PlannedSession (o applier a reidrata). O que
        vier torto é descartado — nada quebra na hora de aplicar."""

        if not isinstance(raw, list):

            return []

        valid = []

        for op in raw:

            if not isinstance(op, dict) or op.get("day") not in _VALID_DAYS:

                continue

            day = op["day"]

            if op.get("action") == "drop":

                valid.append({"action": "drop", "day": day})

            elif op.get("action") == "replace" and isinstance(
                op.get("session"), dict
            ):

                existing = plan.find_session_by_day(day)

                kind = existing.kind if existing else "run"

                session = build_session_dict(day, kind, op["session"])

                if session is not None:

                    valid.append(
                        {"action": "replace", "day": day, "session": session}
                    )

        return valid
