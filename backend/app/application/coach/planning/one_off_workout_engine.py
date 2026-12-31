import json
from dataclasses import dataclass

from google.genai import types

from app.application.coach.planning.ai_session_builder import (
    build_session_dict,
)
from app.application.coach.planning.workout_menu import (
    PHASE_EMPHASIS,
    STEPS_RULE,
    TIME_OR_DISTANCE_RULE,
    ONE_OFF_MENU,
)
from app.application.planner.pace_formatter import PaceFormatter
from app.application.planner.race_time_formatter import RaceTimeFormatter
from app.core.config import get_settings
from app.domain.entities.runner_profile import RunnerProfile
from app.infrastructure.integrations.gemini.client import (
    generate_json,
    repair_json,
)

MAX_OUTPUT_TOKENS = 1600


PROMPT_TEMPLATE = """Você é o treinador de corrida do Ritmind. O atleta \
{runner_name} pediu que VOCÊ monte um treino AVULSO pra um dia específico que o \
plano dele não cobre. Meta: {objective}.

DIA ALVO: {target_label}.
{request_block}{race_block}{previous_block}
O QUE JÁ EXISTE NA SEMANA DELE (não repita à toa, COMPLEMENTE):
{week_context}

RETRATO REAL DO ATLETA (histórico e evolução — a base da sua decisão):
{portrait}
{athlete_context}
Monte UM treino só pra o dia alvo, como treinador de verdade:
- HONRE O PEDIDO EXPLÍCITO: se o atleta especificou distância, duração, tipo ou \
ESTRUTURA (ex.: "1km", "variações a cada 150m", "6x400", "fartlek 1min forte/\
1min leve"), monte EXATAMENTE isso — reflita em distance_km/duration_min E nos \
"steps" (blocos e recuperações, na ordem certa). Ancore no retrato só a \
INTENSIDADE (paces/FC) e a segurança. Só decida o treino VOCÊ quando o pedido \
for ABERTO ("monta um treino", "que treino faço?").
- CORRER UMA PROVA NÃO É TREINO: se o pedido é pra CORRER uma prova nesse dia \
("vou fazer a prova amanhã, monta um plano pra eu correr e põe no relógio"), a \
sessão É a prova: workout_type "Prova", a distância OFICIAL dela e os "steps" \
são só os trechos da prova, que SOMAM essa distância — sem aquecimento nem \
desaquecimento dentro (o relógio começa na largada; o aquecimento vai em uma \
linha da message). Cada trecho leva faixa de PACE que, somada, fecha no tempo \
que ELE pediu: faça a conta (distância × pace) antes de responder e diga o \
tempo final previsto. Poucos trechos (2 a 4), pensados pro percurso, o calor e \
o jeito que ele quer correr (tranquilo = começa segurando, sem sprint no fim). \
Alvo de batimento só se ele pedir. Os paces da "message" são os MESMOS dos \
"steps": o que ele lê é o que o relógio mostra. Se o tempo pedido não cabe no \
que ele sustenta hoje, diga com franqueza e monte o mais próximo que cabe.
- SE O PEDIDO NÃO CABE COM SEGURANÇA (volume/intensidade acima do que ele \
sustenta hoje, recuperação ruim, carga da semana alta): NÃO troque em silêncio \
por outro treino. Monte o mais PRÓXIMO do pedido que for seguro e, na \
"message", diga com franqueza o que você mudou e POR QUÊ, citando o dado real \
(ex.: "8 km depois do tiro de hoje empilha carga — fiz 6 km"). Treinador \
orienta; o atleta decide — deixe claro que ele pode insistir.
- ANCORE tudo no retrato real (volume, paces, evolução) — nada genérico.
- DECIDA PELA TRAJETÓRIA: use a EVOLUÇÃO SEMANA A SEMANA (volume, longão, \
custo cardíaco bpm/km, corpo/sono por semana). Veja como ele ABSORVEU semanas \
parecidas (mesmo volume, corpo no mesmo estado) e se a eficiência está \
melhorando ou piorando — isso pesa junto com o corpo de hoje. Na "message", \
quando negar ou ajustar um pedido, cite o dado da trajetória que decidiu.
- COMPLEMENTE a semana: não empilhe dois dias fortes coladinhos; se ele já \
teve/terá carga forte perto, faça um dia de absorver (rodagem/regenerativo); se \
a semana está leve, este é o dia de ENTREGAR o estímulo que falta rumo à meta.
- ESCOLHA O TIPO CERTO com EXPERTISE — NÃO caia sempre na rodagem leve por \
segurança. Você tem um LEQUE de estímulos; pegue o que a semana e a fase pedem:
{menu}
  QUANDO usar: {phase}. Se a semana já cobre a qualidade que a meta pede e o dia \
é de absorver carga, aí sim rodagem/regenerativo. Mas quando FALTA qualidade \
rumo à meta, traga a qualidade certa (um tempo de limiar, um fartlek, um \
intervalado) — não um trote genérico "por garantia".
- AVERSÃO: se o retrato disser que ele não gosta de um tipo, mantenha o \
estímulo e troque só a FORMA (fartlek na rua no lugar de tiro na pista); só \
remova de verdade se for dor/restrição física.
- {time_rule}
- {steps_rule}
- Respeite saúde, recuperação e lesões. Dose o volume pelo que ele SUSTENTA hoje.

Responda APENAS JSON (o "session" abaixo é só de FORMATO — escolha o tipo pela \
semana/fase/meta, NÃO copie "Rodagem leve"):
{{"message": "mensagem curta de WhatsApp: apresenta o treino e explica em 1 \
frase por que ESSE treino nesse dia (o encaixe na semana). Sem markdown (no \
máximo • e um *negrito*). NÃO pergunte se pode aplicar.",
  "session": {{
    "workout_type": "Rodagem leve",
    "distance_km": 8.0,
    "pace_min": "6:00", "pace_max": "6:30",
    "structure": ["Aquecimento: corpo solto", "8 km confortáveis, dá pra \
conversar", "Foco: base aeróbica sem forçar"],
    "steps": [
      {{"kind": "run", "distance_km": 8, "pace_min": "6:00", "pace_max": "6:30"}}
    ],
    "purpose": "base aeróbica complementando a semana"}}
}}
Sessão POR TEMPO: troque "distance_km": 8.0 por "duration_min": 50 (fica sem km)
e use "duration_min" nos steps.
"""


@dataclass(slots=True)
class OneOffWorkout:

    # sessão pronta pro formato PlannedSession (o repositório/applier reidrata)
    session: dict

    # texto que o atleta vê: apresenta o treino e o porquê do encaixe
    message: str


class OneOffWorkoutEngine:
    """IA-treinadora: monta UMA sessão avulsa pra um dia que o plano não cobre,
    ancorada no retrato real do atleta e complementar ao que já existe na
    semana. Devolve None quando a IA não produz um treino utilizável."""

    @staticmethod
    async def build(
        runner: RunnerProfile,
        objective: str,
        target_day: str,
        target_label: str,
        portrait: str,
        week_context: str,
        athlete_context: str = "",
        request: str = "",
        previous: str = "",
        races: list[dict] | None = None,
    ) -> OneOffWorkout | None:

        settings = get_settings()

        prompt = PROMPT_TEMPLATE.format(
            runner_name=runner.name,
            objective=objective or runner.goal or "saúde e evolução",
            target_label=target_label,
            request_block=OneOffWorkoutEngine._request_block(request),
            race_block=OneOffWorkoutEngine._race_block(races),
            previous_block=OneOffWorkoutEngine._previous_block(previous),
            week_context=week_context or "(nada registrado nesta semana)",
            portrait=portrait or "(sem retrato disponível)",
            athlete_context=OneOffWorkoutEngine._context_block(athlete_context),
            menu=ONE_OFF_MENU,
            phase=PHASE_EMPHASIS,
            time_rule=TIME_OR_DISTANCE_RULE,
            steps_rule=STEPS_RULE,
        )

        return await generate_json(
            model=settings.gemini_chat_model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                max_output_tokens=MAX_OUTPUT_TOKENS,
                thinking_config=types.ThinkingConfig(thinking_budget=0),
            ),
            parse=lambda raw: OneOffWorkoutEngine._parse(raw, target_day),
        )

    @staticmethod
    def _request_block(request: str) -> str:
        """O texto EXATO que o atleta pediu — pra a IA honrar distância/estrutura
        explícitas ("1km com variações a cada 150m") em vez de cair num tipo
        genérico do menu. Vazio (pedido não veio) => a IA decide pelo retrato."""

        text = (request or "").strip()

        if not text:

            return ""

        return (
            '\nPEDIDO DO ATLETA (texto exato — HONRE o que for explícito): '
            f'"{text}"\n'
        )

    @staticmethod
    def _race_block(races: list[dict] | None) -> str:
        """A prova cadastrada NESSE dia, com a conta tempo × pace pronta. Sem isso
        o motor tratava "monta um plano pra eu correr a prova amanhã" como treino
        comum (30/12: São Silvestre virou 105 min por batimento)."""

        if not races:

            return ""

        lines = [
            "\nPROVA DELE NESSE DIA (cadastrada; se o pedido é pra corrê-la, "
            "a sessão é a prova):"
        ]

        for race in races:

            km = race.get("distance_km")

            target = race.get("target_time")

            line = f"- {race.get('name') or 'Prova'}"

            if km:

                line += f" | distância {km:g} km"

            if target:

                line += f" | tempo-alvo {target}"

                seconds = RaceTimeFormatter.parse_hms(target)

                if km and seconds:

                    pace = PaceFormatter.format(seconds / 60 / km)

                    line += f" (= {pace}/km de média)"

            lines.append(line)

            if km:

                table = "; ".join(
                    f"{PaceFormatter.format(sec / 60)}/km = "
                    f"{RaceTimeFormatter.format(sec * km)}"
                    for sec in range(240, 481, 20)
                )

                lines.append(f"  Pace médio e tempo final nos {km:g} km: {table}")

        lines.append(
            "Se ele disse na mensagem o tempo que quer (ou uma faixa), vale o "
            "que ele disse agora.\n"
        )

        return "\n".join(lines)

    @staticmethod
    def _previous_block(previous: str) -> str:
        """O avulso que VOCÊ já propôs pra esse dia: a mensagem do atleta é um
        AJUSTE dele ("bora aumentar pra 8km?"), não um pedido novo. Sem isso a
        IA montava outro treino do zero, diferente e sem explicar (bug 26/09)."""

        text = (previous or "").strip()

        if not text:

            return ""

        return (
            "\nVOCÊ JÁ PROPÔS ESTE TREINO PRA ESSE DIA (o atleta está "
            "respondendo a ele — trate como AJUSTE, não como pedido novo):\n"
            f"{text}\n"
            "Parta DELE: mude só o que o atleta pediu (ex.: aumentar a "
            "distância) e mantenha o resto. Se não der pra atender inteiro, "
            "explique na message o porquê — nunca devolva outro treino sem "
            "dizer o que mudou.\n"
        )

    @staticmethod
    def _context_block(athlete_context: str) -> str:
        """Quadro completo (corpo/recuperação/memória/estado atual) que o cérebro
        viu — complementa o retrato pra o treino avulso considerar TAMBÉM como o
        atleta está AGORA. Vazio (fallback determinístico) => sem bloco."""

        context = (athlete_context or "").strip()

        if not context:

            return ""

        return (
            "\nCOMO O ATLETA ESTÁ AGORA (corpo, recuperação, memória, estado — "
            "considere ao dosar):\n" + context + "\n"
        )

    @staticmethod
    def _parse(raw: str, target_day: str) -> OneOffWorkout | None:

        try:

            data = json.loads(repair_json(raw))

        except (json.JSONDecodeError, TypeError):

            return None

        if not isinstance(data, dict):

            return None

        message = str(data.get("message", "")).strip()

        raw_session = data.get("session")

        if not message or not isinstance(raw_session, dict):

            return None

        session = build_session_dict(target_day, "run", raw_session)

        if session is None:

            return None

        # marca a origem: treino nosso, avulso — empurrado e reconhecido à parte
        session["origin"] = "oneoff"

        return OneOffWorkout(session=session, message=message)
