"""Executa a decisão do CoachBrain com as "mãos" determinísticas.

O cérebro DECIDE (na voz do coach); aqui a gente EXECUTA de verdade: renderiza o
cartão EXATO (sem desconfigurar número), monta a proposta de mudança COM ESCOPO
(uma sessão × semana) e guarda pro "sim", aplica a pendência + oferece o relógio,
ou só devolve a fala do coach. Nada é fingido — toda ação é real.

Devolve o texto pro atleta, ou None se não deu pra concretizar (o chamador cai
na cascata determinística — nunca silêncio). Ver [[project_roteador_acao_ia]]."""

import copy

from app.application.coach.conversation.coach_brain import (
    BrainAction,
    BrainDecision,
    CoachBrain,
)
from app.application.coach.conversation.conversation_context_builder import (
    ConversationContextBuilder,
)
from app.application.coach.conversation.move_skip_flow import MoveSkipFlow
from app.application.coach.conversation.on_demand_answers import OnDemandAnswers
from app.application.coach.conversation.plan_change_applier import (
    PlanChangeApplier,
)
from app.application.coach.intelligence.training_pause import TrainingPause
from app.application.coach.planning.move_skip_engine import MoveSkipEngine
from app.application.coach.planning.negotiation_engine import NegotiationEngine
from app.application.garmin.watch_offer import watch_update_offer
from app.application.planner.current_plan_provider import CurrentPlanProvider
from app.application.planner.first_plan import WAITING_SOURCE, FirstPlan
from app.application.planner.weekly_plan_message_formatter import (
    WeeklyPlanMessageFormatter,
)
from app.core.clock import now_local, today_local
from app.domain.entities.plan_proposal import PlanProposal
from app.domain.entities.runner_profile import RunnerProfile
from app.infrastructure.integrations.garmin.one_off_proposal_store import (
    OneOffProposalStore,
)
from app.infrastructure.persistence.frequency_offer_store import (
    FrequencyOfferStore,
)
from app.infrastructure.persistence.plan_proposal_repository import (
    PlanProposalRepository,
)
from app.infrastructure.persistence.runner_profile_repository import (
    RunnerProfileRepository,
)

# cartão do cérebro -> intent determinístico do OnDemandAnswers
_CARD_TO_INTENT = {
    "weekly_plan": "WEEKLY_PLAN",
    "next_training": "NEXT_TRAINING",
    "last_training": "LAST_TRAINING",
    "body": "BODY_READING",
    "fitness": "FITNESS_TREND",
    "paces": "PACE_ZONES",
    "sleep": "SLEEP",
    "race": "RACE_STRATEGY",
    "portrait": "STATE_PORTRAIT",
    "help": "HELP",
}

# ações que viram PROPOSTA (pedem "sim") vs. as que os appliers já aplicam
_PROPOSAL_ACTIONS = {"move", "skip", "adjust", "simplify"}

# pedidos que a PAUSA já resolve (ou contradiz) quando vêm na mesma mensagem
_PAUSE_SUPERSEDES = {
    "move", "skip", "adjust", "simplify", "one_off", "replan", "resume",
}


class CoachBrainExecutor:

    @staticmethod
    async def handle(
        profile: str,
        runner: RunnerProfile,
        incoming_text: str,
        conversation_history: list[dict] | None = None,
    ) -> str | None:
        """Caminho do cérebro do coach. None => cai na cascata determinística."""

        context_facts = await ConversationContextBuilder.build(
            profile, incoming_text=incoming_text,
        )

        repo = PlanProposalRepository()

        pending = repo.load(profile)

        # proposta que já caducou não é pendência (o "sim" não vale mais): fica só no dossiê
        from app.application.coach.conversation.proposal_status import OPEN, status
        from app.core.clock import now_local

        if pending is not None and status(pending, now_local()) != OPEN:

            pending = None

        # a proposta de TREINO AVULSO também é pendência que o cérebro precisa
        # ver: sem isso, "beleza, monta e manda pro relógio" (aceite) virava um
        # avulso NOVO — remontado, diferente, pedindo SIM de novo (log 26/09)
        oneoff_pending = (
            None if pending else OneOffProposalStore.pending(profile)
        )

        decision = await CoachBrain.decide(
            runner_name=runner.name,
            context_facts=context_facts,
            incoming_text=incoming_text,
            pending_preview=(
                pending.preview if pending
                else CoachBrainExecutor._oneoff_preview(oneoff_pending)
            ),
            conversation_history=conversation_history,
        )

        CoachBrainExecutor._log(profile, incoming_text, pending, decision)

        # vigia de saúde: mede a taxa de fallback (cérebro devolvendo None) numa
        # janela rolante e alerta o dono se estourar — observabilidade ativa,
        # best-effort (nunca derruba a resposta). Ver [[project_roteador_acao_ia]].
        from app.application.monitoring.coach_brain_monitor import (
            CoachBrainMonitor,
        )

        await CoachBrainMonitor.record(fallback=decision is None)

        if decision is None:

            return None

        # o que o coach COBROU/ALERTOU neste turno fica registrado: a próxima
        # mensagem enxerga e não repete o mesmo alerta (Renato 17-18/10: três
        # respostas seguidas com a mesma cautela). Best-effort.
        if decision.cobranca:

            try:

                from app.core.clock import today_local
                from app.infrastructure.persistence.coach_attention_log import (
                    CoachAttentionLog,
                )

                CoachAttentionLog.record(
                    profile, today_local(), decision.cobranca, "chat",
                )

            except Exception as e:  # noqa: BLE001

                print(f"Cobrança do chat não registrada p/ '{profile}': {e}")

        # a PERCEPÇÃO que ele contou (como se sentiu num treino) vira dado — em
        # paralelo a qualquer resposta/ação. Best-effort. Ver PerceptionRecorder.
        if decision.perception:

            from app.application.coach.intelligence.perception_recorder import (
                PerceptionRecorder,
            )

            PerceptionRecorder.from_chat(profile, decision.perception)

        # pausar (ou voltar) vale mais que a resposta a uma proposta em aberto
        pausing = any(a.type in ("pause", "resume") for a in decision.all_actions)

        # 1) resposta a uma proposta PENDENTE
        if pending is not None and decision.on_pending and not pausing:

            return await CoachBrainExecutor._resolve_pending(
                profile, runner, decision, pending, repo, incoming_text,
                context_facts,
            )

        # 1b) resposta à proposta pendente de treino AVULSO (aceite grava a
        # proposta como está — não remonta; refine cai nas ações abaixo, que
        # remontam a partir dela)
        if (
            oneoff_pending is not None
            and decision.on_pending in ("apply", "reject")
            and not pausing
        ):

            resolved = await CoachBrainExecutor._resolve_oneoff_pending(
                profile, runner, decision, incoming_text,
            )

            if resolved is not None:

                return resolved

        # 2) pedido(s) de MUDANÇA no plano — uma OU VÁRIAS numa proposta só
        if decision.all_actions:

            applied = await CoachBrainExecutor._act_all(
                profile, runner, decision.all_actions, repo, incoming_text,
                context_facts, decision.say,
            )

            if applied is not None:

                return applied

            # não deu pra concretizar a ação: cai na fala do coach, se houver

        # 3) resposta com CARTÃO exato (dado denso), emoldurada pela voz do coach
        if decision.answer_card:

            card = await CoachBrainExecutor._render_card(
                decision.answer_card, profile, runner,
            )

            if card:

                return f"{decision.say}\n\n{card}" if decision.say else card

        # 4) só a fala do coach (conversa/dúvida/relato)
        return decision.say or None

    # ==================================================================

    @staticmethod
    def _oneoff_preview(data: dict | None) -> str | None:

        if not data:

            return None

        return (
            f"Treino AVULSO proposto pra {data['date']} (aguardando o atleta "
            f"aceitar pra entrar no plano): {data.get('message', '')}"
        )

    @staticmethod
    async def _resolve_oneoff_pending(
        profile, runner, decision: BrainDecision, incoming_text,
    ) -> str | None:

        from app.application.coach.conversation.one_off_workout_detector import (
            OneOffWorkoutDetector,
        )
        from app.application.coach.conversation.one_off_workout_flow import (
            OneOffWorkoutFlow,
        )

        if decision.on_pending == "reject":

            OneOffProposalStore.clear(profile)

            return decision.say or (
                "Beleza, não adicionei nada. 👍 Qualquer hora é só pedir."
            )

        return await OneOffWorkoutFlow.commit_pending(
            profile, runner,
            send_to_watch=OneOffWorkoutDetector.wants_watch(incoming_text),
        )

    @staticmethod
    async def _resolve_pending(
        profile, runner, decision: BrainDecision, pending, repo, incoming_text,
        context_facts="",
    ) -> str | None:

        if decision.on_pending == "apply":

            updated = PlanChangeApplier.apply(profile, pending)

            repo.clear(profile)

            if updated is None:

                return (
                    "Opa, tua semana virou e essa proposta já não vale mais. "
                    "Me diz de novo o que quer ajustar que eu remonto. 💪"
                )

            confirm = decision.say or "Feito! Ajustei seu plano. 💪"

            return confirm + watch_update_offer(profile)

        if decision.on_pending == "reject":

            repo.clear(profile)

            return decision.say or (
                "Tranquilo, deixo como está. 👍 Qualquer hora a gente ajusta."
            )

        # refine: descarta a velha e re-propõe com a correção (a ação já veio
        # corrigida do cérebro, com o escopo certo)
        repo.clear(profile)

        if decision.all_actions:

            applied = await CoachBrainExecutor._act_all(
                profile, runner, decision.all_actions, repo, incoming_text,
                context_facts, decision.say,
            )

            if applied is not None:

                return applied

        return decision.say or (
            "Beleza, me diz de forma direta o que muda que eu remonto. 💪"
        )

    @staticmethod
    async def _act_all(
        profile, runner, actions: list[BrainAction], repo, incoming_text,
        context_facts="", say="",
    ) -> str | None:
        """Executa a(s) ação(ões). DUAS+ mudanças de plano na mesma mensagem
        (ex.: "troca terça pra quarta E quinta pra sexta") viram UMA proposta
        combinada — nenhuma troca fica de fora (o bug do Renato). Uma ação (ou
        mistura rara com rotina/objetivo) segue o caminho de sempre."""

        if any(a.type == "pause" for a in actions):

            actions = [a for a in actions if a.type not in _PAUSE_SUPERSEDES]

        # voltar da pausa É pedir treino: a semana sai na mesma resposta (senão o
        # primeiro lembrete da manhã geraria o plano calado)
        elif (
            runner.paused_since
            and not runner.external_coach
            and any(a.type == "resume" for a in actions)
            and not any(a.type in ("replan", "coach_switch") for a in actions)
        ):

            actions = actions + [
                BrainAction(
                    type="replan", scope="week", target_day=None, instruction="",
                ),
            ]

        proposal = [
            a for a in actions
            if a.type in _PROPOSAL_ACTIONS
            and not CoachBrainExecutor._skips(a)
        ]

        if len(actions) >= 2 and len(proposal) == len(actions):

            return await CoachBrainExecutor._propose_multi(
                profile, runner, actions, repo, context_facts,
            )

        # VÁRIAS metas/provas na mesma mensagem (ex.: a meia como norte E a 15k
        # como degrau) — aplica TODAS numa tacada (reancora na mais próxima,
        # regenera no máximo uma vez). Sem isso o _act só pegava a 1ª.
        if len(actions) >= 2 and all(a.type == "goal" for a in actions):

            return await CoachBrainExecutor._goals(
                profile, runner, actions, say,
            )

        if len(actions) == 1:

            return await CoachBrainExecutor._act(
                profile, runner, actions[0], repo, incoming_text, context_facts,
                say,
            )

        return await CoachBrainExecutor._act_mixed(
            profile, runner, actions, repo, incoming_text, context_facts, say,
        )

    @staticmethod
    async def _act_mixed(
        profile, runner, actions: list[BrainAction], repo, incoming_text,
        context_facts="", say="",
    ) -> str | None:
        """MISTURA de pedidos na mesma mensagem (ex.: troca de objetivo + troca
        de dias + "refaz minha semana"): executa TODOS, na ordem que faz
        sentido — o estado (meta, dias, rotina, preferência...) primeiro, a
        semana depois, e o replanejamento por último (já com o estado novo).
        Antes só a 1ª ação rodava e o resto sumia calado (João 05/09: trocou
        meta E dias; os dias se perderam e o coach seguiu prometendo)."""

        goals = [a for a in actions if a.type == "goal"]

        # PULAR não é proposta: é decisão do atleta (aplica na hora, ver _skip)
        week = [
            a for a in actions
            if a.type in _PROPOSAL_ACTIONS
            and not CoachBrainExecutor._skips(a)
        ]

        replan = any(a.type == "replan" for a in actions)

        resuming = bool(runner.paused_since) and any(
            a.type == "resume" for a in actions
        )

        # o relógio vai por ÚLTIMO — já com a semana do jeito que ficou
        watch = any(a.type == "watch" for a in actions)

        state = [
            a for a in actions
            if (
                a.type not in _PROPOSAL_ACTIONS
                or CoachBrainExecutor._skips(a)
            )
            and a.type not in ("goal", "replan", "watch")
        ]

        # pausar/voltar vem antes do resto do estado
        state.sort(key=lambda a: a.type not in ("pause", "resume"))

        parts: list[str | None] = []

        lead = (say or "").strip()

        if goals:

            # o executor de metas abre com a VOZ do coach (o say)
            # com "replan" na mesma mensagem, a semana é refeita UMA vez, no fim
            parts.append(
                await CoachBrainExecutor._goals(
                    profile, runner, goals, lead,
                    regenerate=not (
                        replan or any(a.type == "pause" for a in actions)
                    ),
                )
            )

            lead = ""

        for action in state:

            parts.append(
                await CoachBrainExecutor._act(
                    profile, runner, action, repo, incoming_text,
                    context_facts, "", replan_follows=replan,
                )
            )

        if replan:

            # refazer a semana já cobre as mudanças pontuais dela — por isso o
            # que elas pediam vai JUNTO pro refazer (antes "adjust + replan"
            # refazia a semana sem o "só leve até sexta" do atleta)
            parts.append(
                await CoachBrainExecutor._replan(
                    profile, runner,
                    CoachBrainExecutor._replan_request(incoming_text, actions),
                    **({"resumed": True} if resuming else {}),
                )
            )

        elif len(week) >= 2:

            parts.append(
                await CoachBrainExecutor._propose_multi(
                    profile, runner, week, repo, context_facts,
                )
            )

        elif week:

            parts.append(
                await CoachBrainExecutor._act(
                    profile, runner, week[0], repo, incoming_text,
                    context_facts, "",
                )
            )

        if watch:

            parts.append(await CoachBrainExecutor._watch(profile, runner))

        texts = list(dict.fromkeys(p.strip() for p in parts if p and p.strip()))

        if not texts:

            return None

        body = "\n\n".join(texts)

        return f"{lead}\n\n{body}" if lead else body

    @staticmethod
    async def _act(
        profile, runner, action: BrainAction, repo, incoming_text,
        context_facts="", say="", replan_follows=False,
    ) -> str | None:
        """Concretiza UMA ação: mudança da semana vira PROPOSTA (pede 'sim');
        rotina durável vira MEMÓRIA; objetivo/preferência os appliers aplicam.
        None se não deu."""

        if CoachBrainExecutor._skips(action):

            reply, removed = await CoachBrainExecutor._skip(
                profile, runner, action,
            )

            # nada saiu (não havia treino / já feito): a fala do coach pode ter
            # dito "cancelei" — fica só a verdade do sistema (lab 27/09, Hélio)
            if not removed:

                return reply

            return f"{say}\n\n{reply}" if say and reply else reply

        if action.type == "pause":

            reply = await CoachBrainExecutor._pause(profile, runner)

            return f"{say}\n\n{reply}" if say else reply

        if action.type == "resume":

            reply = CoachBrainExecutor._resume(profile, runner)

            return f"{say}\n\n{reply}" if say and reply else reply

        if action.type in _PROPOSAL_ACTIONS:

            # correção de um AVULSO nosso (ex.: "não, 1km só" logo após montar):
            # o cérebro pode ler como ajuste, mas ajustar um avulso é REMONTAR o
            # avulso do dia — não virar proposta de plano (que listaria a semana
            # toda). Ver [[project_treino_avulso]].
            corrected = await CoachBrainExecutor._oneoff_correction(
                profile, runner, action, incoming_text, context_facts,
            )

            if corrected is not None:

                return corrected

            proposed = await CoachBrainExecutor._propose(
                profile, runner, action, repo, context_facts,
            )

            if proposed is not None:

                return proposed

            # TREINADOR EXTERNO: não editamos a semana dele (é do treinador) —
            # o _propose devolve None. Mas se ele quer um treino, MONTAMOS um
            # avulso pro dia da AÇÃO (o texto atual pode ser só "ok/monto?"),
            # nunca a promessa vazia "vou montar" (o coach fingindo). Bug real
            # do Mauricio. Ver [[project_treino_avulso]].
            if runner.external_coach and action.target_day:

                return await CoachBrainExecutor._one_off_for_day(
                    profile, runner, action.target_day, context_facts,
                )

            return None

        if action.type == "one_off":

            # o cérebro já decidiu O QUE muda ("8 km leve", ou o meio-termo
            # "6 km" quando o pedido não cabe): isso vai pro motor junto com a
            # fala — senão o cérebro promete uma coisa e o motor monta outra
            # (log do Renato 26/09: "ajustando pra 8 km" e saiu 30 min).
            request = incoming_text

            if action.content_change:

                request = (
                    f"{incoming_text} — ajuste decidido pelo coach: "
                    f"{action.content_change}"
                )

            from app.application.coach.conversation.one_off_workout_detector import (
                OneOffWorkoutDetector,
            )

            return await CoachBrainExecutor._one_off(
                profile, runner, request, context_facts,
                day_hint=action.target_day,
                commit_now=OneOffWorkoutDetector.wants_watch(incoming_text),
            )

        if action.type == "routine":

            return await CoachBrainExecutor._routine(profile, runner, incoming_text)

        if action.type == "days":

            reply = CoachBrainExecutor._days(
                profile, runner, action, replan_follows=replan_follows,
            )

            return f"{say}\n\n{reply}" if say and reply else reply

        if action.type == "replan":

            # em pausa a fala do coach pode prometer plano: vale só a verdade
            if runner.paused_since:

                say = ""

            reply = await CoachBrainExecutor._replan(
                profile, runner,
                CoachBrainExecutor._replan_request(incoming_text, [action]),
            )

            return f"{say}\n\n{reply}" if say and reply else reply

        if action.type == "watch":

            reply = await CoachBrainExecutor._watch(profile, runner)

            return f"{say}\n\n{reply}" if say and reply else reply

        if action.type == "goal":

            return await CoachBrainExecutor._goals(profile, runner, [action], say)

        if action.type == "preference":

            return await CoachBrainExecutor._preference(profile, runner, action)

        if action.type == "coach_switch":

            return await CoachBrainExecutor._coach_switch(profile, runner, action)

        if action.type == "shoe":

            return await CoachBrainExecutor._shoe(profile, runner, incoming_text)

        return None

    @staticmethod
    async def _watch(profile, runner: RunnerProfile) -> str | None:
        """Manda a semana pro Garmin AGORA e devolve o resultado real (o que
        desceu, ou o erro) — nunca "vou tentar sincronizar" sem fazer (Renato
        27/09: o envio falhou, ele disse "sim" pra tentar de novo e o coach só
        prometeu). Treinador externo: o relógio é da ferramenta dele."""

        if runner.external_coach:

            return None

        from app.application.garmin.garmin_sync import GarminSync

        return await GarminSync._push(profile, runner)

    @staticmethod
    def _skips(action: BrainAction) -> bool:
        """PULAR — a semana ("não vou conseguir cumprir o plano") ou um dia
        dito ("hoje não vou conseguir"). Sem dia resolvido, segue o caminho da
        proposta (o MoveSkipEngine acha o dia no texto)."""

        return action.type == "skip" and (
            action.scope == "week" or bool(action.target_day)
        )

    @staticmethod
    async def _pause(profile, runner: RunnerProfile) -> str:
        """PAUSA pedida pelo atleta: liga o estado que trava os geradores, esquece
        oferta de dia extra em aberto e tira o que falta da semana."""

        TrainingPause.start(profile, runner, today_local())

        FrequencyOfferStore.clear(profile)

        PlanProposalRepository().clear(profile)

        OneOffProposalStore.clear(profile)

        reply = (
            "⏸️ Pausa ligada: não monto nem mando plano novo até você pedir pra "
            "voltar. Quando quiser, é só me chamar aqui."
        )

        dropped, removed = await CoachBrainExecutor._skip(
            profile, runner,
            BrainAction(type="skip", scope="week", target_day=None, instruction=""),
            pausing=True,
        )

        return f"{reply}\n\n{dropped}" if removed else reply

    @staticmethod
    def _resume(profile, runner: RunnerProfile) -> str | None:
        """Ele pediu pra voltar. None se não havia pausa (fica a fala do coach)."""

        if not TrainingPause.end(profile, runner):

            return None

        return "▶️ Pausa encerrada, teus planos estão ligados de novo."

    @staticmethod
    async def _skip(
        profile, runner: RunnerProfile, action: BrainAction, pausing: bool = False,
    ) -> tuple[str | None, bool]:
        """Pular é decisão DO ATLETA (doente, viagem, não vai dar): tira NA HORA
        e diz EXATAMENTE o que saiu — ou que não havia treino. Nunca proposta
        esperando um 'sim' que o doente não manda, nem "já tirei" sem ter tirado.
        Antes o pulo da SEMANA caía no MoveSkipEngine, que só entende UM dia:
        nada era aplicado e o coach prometia "vou pausar a semana" — o Hélio
        resfriado recebeu o longão no bom dia e a cobrança do furo (22-27/09).
        Só sai o que ainda está por vir e não foi feito. Treinador externo: a
        semana é do treinador, não mexemos. Devolve (texto, saiu_algo)."""

        from datetime import timedelta

        from app.application.planner.weekly_plan_matcher import (
            WeeklyPlanMatcher,
        )
        from app.application.use_cases.load_training_history import (
            LoadTrainingHistory,
        )
        from app.core.weekdays import WEEKDAYS, weekday_label

        if runner.external_coach:

            return None, False

        _, plan = await CurrentPlanProvider.for_profile(profile)

        if not plan.sessions or plan.source == "externo":

            return None, False

        history = await LoadTrainingHistory.execute(profile=profile)

        fulfilled = WeeklyPlanMatcher.fulfilled_days(plan, history.activities)

        today = today_local()

        ahead = [
            session for session in plan.sessions
            if plan.session_date(session) >= today
            and session.day not in fulfilled
        ]

        week = action.scope == "week"

        if week:

            days = list(dict.fromkeys(session.day for session in ahead))

            if not days:

                return "🗓️ Desta semana não sobrou treino pra tirar.", False

        else:

            index = {name: i for i, name in WEEKDAYS.items()}.get(action.target_day)

            if index is None:

                return None, False

            # o PRÓXIMO dia com esse nome (hoje incluso) — no domingo o plano
            # vigente já pode ser o da semana que vem
            when = today + timedelta(days=(index - today.weekday()) % 7)

            label = weekday_label(action.target_day)

            days = [
                session.day for session in ahead
                if plan.session_date(session) == when
            ]

            if not days:

                if any(plan.session_date(s) == when for s in plan.sessions):

                    return f"🗓️ O treino de {label} você já fez. 💪", False

                return (
                    f"🗓️ {label.capitalize()} não tinha treino no plano — é só "
                    "descansar."
                ), False

            days = days[:1]

        updated = PlanChangeApplier.apply(
            profile,
            PlanProposal(
                kind="skip",
                week_start=plan.week_start.isoformat(),
                preview="",
                created_at=now_local().isoformat(),
                operations=[{"action": "drop", "day": d} for d in days],
            ),
        )

        if updated is None:

            return None, False

        if week:

            labels = ", ".join(weekday_label(d) for d in days)

            done = f"🗓️ Tirei os treinos que faltavam desta semana ({labels})."

            if not pausing:

                done += " Quando estiver bem, me avisa que a gente volta com calma."

        else:

            done = f"🗓️ Tirei o treino de {label} do teu plano."

        return done + watch_update_offer(profile), True

    @staticmethod
    async def _goals(
        profile, runner, actions: list[BrainAction], say="", regenerate=True,
    ) -> str | None:
        """Roteia a(s) meta(s)/prova(s). Flag goal_brain ON: executor
        ESTRUTURADO (âncora certa + hierarquia degrau×norte + múltiplas provas
        numa tacada, sem re-parsear texto). OFF: cascata estável de sempre
        (GoalChangeApplier, uma meta por vez — a 1ª)."""

        from app.core.config import get_settings

        if get_settings().goal_brain_active_for(profile):

            from app.application.coach.conversation.goal_action_executor import (
                GoalActionExecutor,
            )

            result = await GoalActionExecutor.apply_many(
                profile, runner, actions, say, regenerate=regenerate,
            )

            if result is not None:

                return result

        from app.application.coach.conversation.goal_change_applier import (
            GoalChangeApplier,
        )

        return await GoalChangeApplier.handle(
            profile, runner, actions[0].instruction or actions[0].type,
        )

    @staticmethod
    async def _shoe(profile, runner, incoming_text) -> str | None:
        """Contador de km por tênis: registra pares, define o do dia a dia,
        ensina o rodízio, corrige atribuição, aposenta ou responde a km — com os
        números EXATOS do armário. Ver [[project_tracker_tenis]]."""

        from app.application.shoes.shoe_command_engine import ShoeCommandEngine

        return await ShoeCommandEngine.handle(profile, runner, incoming_text)

    @staticmethod
    async def _coach_switch(
        profile, runner: RunnerProfile, action: BrainAction,
    ) -> str | None:
        """Troca de TREINADOR, nos dois sentidos. externo→NOSSO: liga o coach do
        Ritmind e JÁ monta o plano da semana (força a regeneração). nosso→
        EXTERNO: passa o comando pro treinador humano e explica como mandar o
        plano dele. No-op se já está no modo pedido (deixa a fala do coach).
        Ver [[project_treino_avulso]]."""

        to_external = "extern" in (action.instruction or "").lower()

        if to_external:

            if runner.external_coach:

                return None  # já é externo — nada a trocar

            RunnerProfileRepository().update_fields(
                profile, {"external_coach": True},
            )

            return (
                f"Fechado, {runner.name}! A partir de agora quem manda no plano "
                "é o teu treinador. 👊 Me manda uma foto (ou várias) do treino "
                "que ele montar, que eu registro, acompanho cada sessão e te dou "
                "o feedback completo — do jeito que você já conhece. Sigo aqui "
                "com você. 💪"
            )

        # externo -> NOSSO coach
        if not runner.external_coach:

            return None  # já sou eu quem monta

        RunnerProfileRepository().update_fields(
            profile, {"external_coach": False},
        )

        # pedir que EU assuma é pedir plano: encerra uma pausa
        TrainingPause.end(profile, runner)

        # regenera a semana com o NOSSO motor (o flag já está False no disco;
        # for_profile recarrega o perfil e gera de verdade)
        fresh, plan = await CurrentPlanProvider.for_profile(profile, force=True)

        if plan.source == WAITING_SOURCE:

            return FirstPlan.athlete_message(fresh)

        plan_text = WeeklyPlanMessageFormatter.week_plan_message(
            runner.name, plan, profile=profile,
        )

        # semana nova gerada -> oferece mandar pro relógio (o 'sim' empurra; o
        # lembrete cobre se ele não responder). watch_update_offer se auto-anula
        # se ele nunca sincronizou antes (sem ruído).
        return (
            f"Que honra, {runner.name}! A partir de agora EU cuido do teu "
            "treino. 🙌 Vou montar cada semana ancorado no teu histórico, no teu "
            "corpo e na tua meta — e evoluindo contigo. Bora começar: aqui está "
            f"teu plano desta semana. 💪\n\n{plan_text}{watch_update_offer(profile)}"
        )

    @staticmethod
    def _days(profile, runner, action: BrainAction, replan_follows=False) -> str | None:
        """Mudança DURÁVEL dos dias de corrida: vira o dado do perfil que o plano
        usa pra agendar (não só uma nota na memória — o João pediu seg/qui/sáb
        duas vezes e o plano seguiu ter/sáb, 05/09). A semana ATUAL só muda se
        ele pedir pra refazer (replan)."""

        from app.core.weekdays import weekday_label

        days = action.days or []

        if not days:

            return None

        RunnerProfileRepository().update_fields(
            profile,
            {"preferred_running_days": days, "weekly_training_days": len(days)},
        )

        runner.preferred_running_days = days

        runner.weekly_training_days = len(days)

        labels = ", ".join(weekday_label(d) for d in days)

        try:

            from app.application.coach.memory.runner_memory_service import (
                RunnerMemoryService,
            )
            from app.core.clock import today_local

            RunnerMemoryService.process(
                profile,
                {
                    "add": [{
                        "category": "disponibilidade",
                        "content": (
                            f"Dias de corrida a partir de "
                            f"{today_local().strftime('%d/%m')}: {labels} "
                            f"({len(days)}x/semana) — o plano segue esses dias."
                        ),
                    }]
                },
            )

        except Exception as e:

            print(f"Memória dos dias falhou p/ '{profile}': {e}")

        reply = f"📅 Teus dias de treino agora: {labels} ({len(days)}x/semana)."

        if runner.external_coach or replan_follows:

            return reply

        if runner.paused_since:

            return f"{reply} Quando você voltar da pausa, o plano nasce nesses dias."

        return (
            f"{reply} A semana atual segue como está e o plano de domingo já "
            "nasce nesses dias — se quiser que eu refaça esta semana agora, é "
            "só falar."
        )

    @staticmethod
    def _replan_request(incoming_text: str, actions: list[BrainAction]) -> str:
        """O pedido que o refazer tem que honrar: as palavras do atleta + o que
        o coach entendeu delas (as instruções das ações da semana e do próprio
        replan — num "sim" a uma pergunta, é a instrução que carrega o sentido)."""

        readings = list(dict.fromkeys(
            a.instruction.strip() for a in actions
            if (a.type in _PROPOSAL_ACTIONS or a.type == "replan")
            and not CoachBrainExecutor._skips(a)
            and (a.instruction or "").strip()
        ))

        text = f'"{(incoming_text or "").strip()}"' if (incoming_text or "").strip() else ""

        if readings:

            reading = "; ".join(readings)

            text = f"{text} — o que você entendeu: {reading}" if text else reading

        return text

    @staticmethod
    async def _replan(
        profile, runner, request: str = "", resumed: bool = False,
    ) -> str | None:
        """Refaz AGORA os dias que faltam da semana, com o estado atual (meta,
        dias, corpo — o dossiê inteiro) E o pedido que motivou refazer, e
        entrega o plano + oferta do relógio. É a ação que cumpre o "monta meu
        plano novo" — antes o coach prometia "já estou preparando, em instantes
        te envio" e nada chegava."""

        if runner.external_coach:

            return None

        from app.application.garmin.watch_offer import watch_update_offer
        from app.application.planner.current_plan_provider import (
            CurrentPlanProvider,
        )
        from app.application.planner.weekly_plan_message_formatter import (
            WeeklyPlanMessageFormatter,
        )

        # só o pedido de VOLTAR encerra a pausa (ação resume, que roda antes):
        # um replan solto (meta ou dias novos) não religa os planos
        if runner.paused_since:

            return TrainingPause.athlete_message(runner.name)

        fresh, plan = await CurrentPlanProvider.for_profile(
            profile, force=True, request=request,
        )

        if plan.source == WAITING_SOURCE:

            return FirstPlan.athlete_message(fresh)

        plan_text = WeeklyPlanMessageFormatter.week_plan_message(
            fresh.name, plan, profile=profile,
        )

        lead = (
            "Montei teus treinos pro que falta da semana"
            if resumed
            else "Refiz o que falta da tua semana com isso"
        )

        return f"{lead} 👇\n\n{plan_text}{watch_update_offer(profile)}"

    @staticmethod
    async def _routine(profile, runner, incoming_text) -> str | None:
        """Preferência DURÁVEL de rotina: destila pra memória evolutiva (que já
        alimenta a geração do plano) via o motor especialista. None se a IA
        concluir que não é durável (cai na fala do coach)."""

        from app.application.coach.conversation.training_preference_flow import (
            TrainingPreferenceFlow,
        )

        return await TrainingPreferenceFlow.apply_preference(
            profile, runner, incoming_text,
        )

    @staticmethod
    async def _one_off(
        profile, runner, incoming_text, context_facts="", day_hint=None,
        commit_now=False,
    ) -> str | None:
        """Treino AVULSO pra um dia que o plano não cobre ("monta um treino pra
        domingo") — monta UMA sessão ancorada no histórico/evolução do atleta e
        oferece o relógio. Roteia pro fluxo especialista SEM o portão de
        palavra-chave (o cérebro já reconheceu). `day_hint` = o dia que o
        cérebro leu da conversa (o texto atual pode não ter data: "bora
        aumentar pra 8km?"). None se não deu (cai na fala)."""

        from app.application.coach.conversation.one_off_workout_flow import (
            OneOffWorkoutFlow,
        )

        return await OneOffWorkoutFlow.build_for(
            profile, runner, incoming_text, athlete_context=context_facts,
            day_hint=day_hint, commit_now=commit_now,
        )

    @staticmethod
    async def _oneoff_correction(
        profile, runner, action: BrainAction, incoming_text, context_facts="",
    ) -> str | None:
        """Se a ação de ajuste/mover mira um dia cuja sessão é um AVULSO nosso
        (origin='oneoff'), REMONTA o avulso do dia com a correção do atleta —
        em vez de abrir proposta de plano (que listaria a semana). None quando
        não se aplica (o fluxo de proposta segue normal). Bug do teste do
        Renato: "não, 1km só" virava ajuste e despejava a semana."""

        from datetime import timedelta

        from app.application.coach.conversation.one_off_workout_flow import (
            OneOffWorkoutFlow,
        )
        from app.core.weekdays import WEEKDAYS

        # WEEKDAYS é dict {0:"Monday",...}; índice do dia (0=segunda) pelo nome
        day_index = {name: idx for idx, name in WEEKDAYS.items()}

        if not action.target_day or action.target_day not in day_index:

            return None

        _, plan = await CurrentPlanProvider.for_profile(profile)

        existing = plan.find_session_by_day(action.target_day)

        if existing is None or existing.origin != "oneoff":

            return None

        target_date = plan.week_start + timedelta(
            days=day_index[action.target_day]
        )

        return await OneOffWorkoutFlow.build_for(
            profile, runner, incoming_text,
            athlete_context=context_facts, forced_date=target_date,
        )

    @staticmethod
    async def _one_off_for_day(
        profile, runner, target_day: str, context_facts="",
    ) -> str | None:
        """Treino avulso pra um DIA explícito (o dia da ação do cérebro), sem
        depender do texto atual (que pode ser só "ok"/"monto?"). Sintetiza o
        pedido com o dia e roteia pro fluxo avulso."""

        from app.core.weekdays import weekday_label

        request = f"monta um treino pra {weekday_label(target_day)}"

        return await CoachBrainExecutor._one_off(
            profile, runner, request, context_facts,
        )

    @staticmethod
    async def _propose(
        profile, runner, action: BrainAction, repo, context_facts="",
    ) -> str | None:
        """Monta a proposta (move/skip via MoveSkipEngine; adjust/simplify via
        NegotiationEngine) COM ESCOPO, guarda pendente e devolve o preview.
        Pedido COMPOSTO (mover de dia E mudar o conteúdo) vira UMA proposta só:
        move + ajuste da sessão movida. O ajuste passa pela base completa do
        atleta (context_facts) — nunca no vácuo."""

        _, plan = await CurrentPlanProvider.for_profile(profile)

        if not plan.sessions or plan.source == "externo":

            return None

        request_text = CoachBrainExecutor._action_text(action)

        if action.type in ("move", "skip"):

            request = await MoveSkipEngine.propose(
                runner, plan, request_text, today_local(),
            )

            if request is None:

                return None

            operations = MoveSkipFlow._operations(plan, request)

            if not operations:

                return None

            message, kind = request.message, request.action

            # composto: mover E mudar o conteúdo do treino movido, numa tacada
            if (
                action.type == "move"
                and action.content_change
                and request.target_day
            ):

                combined = await CoachBrainExecutor._move_and_adjust(
                    runner, plan, operations, request, action.content_change,
                    context_facts,
                )

                if combined is not None:

                    operations, message = combined

        else:  # adjust | simplify

            negotiation = await NegotiationEngine.propose(
                runner, plan, request_text, athlete_context=context_facts,
            )

            if negotiation is None:

                return None

            operations, kind = negotiation.operations, "negotiation"

            message = CoachBrainExecutor._revised_message(
                plan, operations, negotiation.message,
            )

        repo.save(
            profile,
            PlanProposal(
                kind=kind,
                week_start=plan.week_start.isoformat(),
                preview=message,
                created_at=now_local().isoformat(),
                operations=operations,
            ),
        )

        return message

    @staticmethod
    async def _propose_multi(
        profile, runner, actions: list[BrainAction], repo, context_facts="",
    ) -> str | None:
        """VÁRIAS mudanças da mesma mensagem numa proposta ÚNICA. Cada ação é
        calculada sobre o plano JÁ com as anteriores aplicadas (um plano-espelho
        que evolui) — então a 2ª troca enxerga a 1ª e o descanso entre elas fica
        certo. Junta todas as operações, monta UM 'como fica' e guarda UMA
        pendente. None se nenhuma vingou (cai na fala do coach)."""

        _, plan = await CurrentPlanProvider.for_profile(profile)

        if not plan.sessions or plan.source == "externo":

            return None

        mirror = copy.deepcopy(plan)

        all_ops: list[dict] = []

        leads: list[str] = []

        for action in actions:

            result = await CoachBrainExecutor._ops_for_action(
                runner, mirror, action, context_facts,
            )

            if result is None:

                continue

            ops, lead = result

            if not ops:

                continue

            PlanChangeApplier._apply_operations(mirror, ops)

            all_ops.extend(ops)

            if lead:

                leads.append(lead)

        if not all_ops:

            return None

        message = CoachBrainExecutor._revised_message(
            plan, all_ops, CoachBrainExecutor._join_leads(runner.name, leads),
        )

        repo.save(
            profile,
            PlanProposal(
                kind="multi",
                week_start=plan.week_start.isoformat(),
                preview=message,
                created_at=now_local().isoformat(),
                operations=all_ops,
            ),
        )

        return message

    @staticmethod
    async def _ops_for_action(
        runner, plan, action: BrainAction, context_facts="",
    ) -> tuple[list[dict], str] | None:
        """Operações + um LEAD curto de UMA ação sobre `plan` (o espelho já
        evoluído). Move/skip via MoveSkipEngine (com composto move+conteúdo);
        adjust/simplify via NegotiationEngine. None se a ação não vingou."""

        request_text = CoachBrainExecutor._action_text(action)

        if action.type in ("move", "skip"):

            request = await MoveSkipEngine.propose(
                runner, plan, request_text, today_local(),
            )

            if request is None:

                return None

            operations = MoveSkipFlow._operations(plan, request)

            if not operations:

                return None

            if (
                action.type == "move"
                and action.content_change
                and request.target_day
            ):

                combined = await CoachBrainExecutor._move_and_adjust(
                    runner, plan, operations, request, action.content_change,
                    context_facts,
                )

                if combined is not None:

                    operations, _ = combined

                    return operations, CoachBrainExecutor._move_lead(
                        request, adjusted=True,
                    )

            return operations, CoachBrainExecutor._move_lead(request)

        negotiation = await NegotiationEngine.propose(
            runner, plan, request_text, athlete_context=context_facts,
        )

        if negotiation is None:

            return None

        return negotiation.operations, negotiation.message

    @staticmethod
    def _move_lead(request, adjusted: bool = False) -> str:
        """Frase curta de UMA troca/pulo pro cabeçalho da proposta combinada."""

        from app.core.weekdays import weekday_label

        if request.action == "skip":

            return f"tiro o de {weekday_label(request.day)}"

        base = f"{weekday_label(request.day)} → {weekday_label(request.target_day)}"

        return f"{base} (conteúdo ajustado)" if adjusted else base

    @staticmethod
    def _join_leads(name: str, leads: list[str]) -> str:

        if not leads:

            return f"Beleza, {name}! Ajustando teus treinos:"

        return f"Beleza, {name}! Ajustando: {'; '.join(leads)}."

    @staticmethod
    async def _move_and_adjust(
        runner, plan, move_ops: list[dict], request, content_change: str,
        context_facts="",
    ) -> tuple[list[dict], str] | None:
        """Composto: sobre o plano JÁ movido, ajusta o CONTEÚDO da sessão que
        mudou de dia (escopo = o dia de destino) e devolve (operações
        combinadas, preview). None se o ajuste não vingar — aí o chamador segue
        só com o move."""

        post_move = copy.deepcopy(plan)

        PlanChangeApplier._apply_operations(post_move, move_ops)

        adjust_text = CoachBrainExecutor._action_text(
            BrainAction(
                type="adjust",
                scope="single_session",
                target_day=request.target_day,
                instruction=content_change,
            )
        )

        negotiation = await NegotiationEngine.propose(
            runner, post_move, adjust_text, athlete_context=context_facts,
        )

        if negotiation is None:

            return None

        # move (tira do dia de origem, põe no destino) + ajuste do conteúdo no
        # destino, aplicados em sequência: o último replace do destino vence
        operations = move_ops + negotiation.operations

        from app.core.weekdays import weekday_label

        lead = (
            f"Movo teu treino de {weekday_label(request.day)} pra "
            f"{weekday_label(request.target_day)} e já ajusto o conteúdo. "
            f"{negotiation.message}"
        )

        return operations, CoachBrainExecutor._revised_message(
            plan, operations, lead,
        )

    @staticmethod
    def _revised_message(plan, operations: list[dict], lead: str) -> str:
        """Aplica as operações num plano-espelho e monta o preview padrão
        ('como fica' + pedido de confirmação) — sem tocar no plano real."""

        preview_plan = copy.deepcopy(plan)

        PlanChangeApplier._apply_operations(preview_plan, operations)

        revised = "\n".join(
            WeeklyPlanMessageFormatter.session_lines(preview_plan)
        ).strip()

        return (
            f"{lead}\n\n📋 Como fica:\n\n{revised}\n\n"
            "Posso aplicar? (responde *sim* ou *não*)"
        )

    @staticmethod
    async def _preference(profile, runner, action: BrainAction) -> str | None:

        from app.application.coach.conversation.plan_preference_applier import (
            PlanPreferenceApplier,
        )
        from app.application.coach.conversation.plan_preference_detector import (
            PlanPreference,
        )

        if not action.target_day:

            return None

        return await PlanPreferenceApplier.apply(
            profile, runner, PlanPreference(long_run_day=action.target_day),
        )

    @staticmethod
    def _action_text(action: BrainAction) -> str:
        """Sintetiza o pedido pro engine, carregando o ESCOPO (o engine é
        scope-aware: 'só o treino de <dia>' muda só aquela sessão)."""

        parts = [action.instruction or action.type]

        if action.scope == "single_session" and action.target_day:

            from app.core.weekdays import weekday_label

            parts.append(f"(só o treino de {weekday_label(action.target_day)})")

        return " ".join(parts).strip()

    @staticmethod
    def _log(profile, incoming_text, pending, decision) -> None:
        """Registra a decisão do cérebro (modo observação). Best-effort: falhar
        aqui NUNCA pode derrubar a conversa."""

        try:

            from app.core.clock import now_local
            from app.infrastructure.persistence.coach_brain_log_repository import (
                CoachBrainLogRepository,
            )

            entry = {
                "ts": now_local().isoformat(timespec="seconds"),
                "incoming": (incoming_text or "")[:200],
                "pending": pending is not None,
                "fallback": decision is None,
            }

            if decision is not None:

                entry["say"] = (decision.say or "")[:200]

                entry["card"] = decision.answer_card

                entry["on_pending"] = decision.on_pending

                if decision.all_actions:

                    entry["actions"] = [
                        {
                            "type": a.type,
                            "scope": a.scope,
                            "target_day": a.target_day,
                            "content_change": a.content_change,
                        }
                        for a in decision.all_actions
                    ]

            CoachBrainLogRepository().record(profile, entry)

        except Exception as e:

            print(f"Log do cérebro falhou p/ '{profile}': {e}")

    @staticmethod
    async def _render_card(card: str, profile, runner) -> str | None:

        from app.application.coach.conversation.intent_router import ChatIntent

        intent_name = _CARD_TO_INTENT.get(card)

        if intent_name is None:

            return None

        try:

            return await OnDemandAnswers.answer(
                ChatIntent(intent_name), profile, runner,
            )

        except Exception as e:

            print(f"Cartão '{card}' falhou p/ '{profile}': {e}")

            return None
