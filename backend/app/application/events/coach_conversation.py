from app.application.coach.conversation.aversion_flow import AversionFlow
from app.application.coach.conversation.coach_brain_executor import (
    CoachBrainExecutor,
)
from app.application.coach.conversation.coach_conversation_engine import (
    CoachConversationEngine,
)
from app.application.coach.conversation.conversation_context_builder import (
    ConversationContextBuilder,
)
from app.application.coach.conversation.conversation_summary_engine import (
    ConversationSummaryEngine,
)
from app.application.coach.conversation.goal_change_applier import (
    GoalChangeApplier,
)
from app.application.coach.conversation.intent_router import (
    ChatIntent,
    IntentRouter,
)
from app.application.coach.conversation.move_skip_flow import MoveSkipFlow
from app.application.coach.conversation.negotiation_flow import NegotiationFlow
from app.application.coach.conversation.on_demand_answers import (
    OnDemandAnswers,
)
from app.application.coach.conversation.one_off_workout_flow import (
    OneOffWorkoutFlow,
)
from app.application.coach.conversation.plan_preference_applier import (
    PlanPreferenceApplier,
)
from app.application.coach.conversation.plan_preference_detector import (
    PlanPreferenceDetector,
)
from app.application.coach.conversation.proposal_flow import ProposalFlow
from app.application.coach.conversation.rpe_flow import RpeFlow
from app.application.coach.conversation.training_preference_flow import (
    TrainingPreferenceFlow,
)
from app.application.coach.intelligence.checkin_service import (
    CheckinService,
)
from app.application.coach.intelligence.training_pause import TrainingPause
from app.application.coach.memory.memory_extraction_engine import (
    MemoryExtractionEngine,
)
from app.application.coach.memory.runner_memory_service import (
    RunnerMemoryService,
)
from app.application.coach.voice.voice_preference_flow import (
    VoicePreferenceFlow,
)
from app.application.events.assistant_errors import (
    AssistantUnavailable,
)
from app.application.coach.conversation.message_shape import is_conversational
from app.application.garmin.garmin_sync import GarminSync
from app.application.monitoring.ai_health_monitor import AIHealthMonitor
from app.application.notifications.notification_service import (
    NotificationService,
)
from app.application.use_cases.load_runner_profile import (
    LoadRunnerProfile,
)
from app.core.clock import use_athlete_timezone
from app.core.config import get_settings
from app.infrastructure.persistence.conversation_repository import (
    ConversationRepository,
)
from app.infrastructure.persistence.runner_memory_repository import (
    RunnerMemoryRepository,
)

MEMORY_EXTRACTION_CONTEXT_TURNS = 6

# janela recente enviada ao Gemini; turnos além dela viram resumo
CONVERSATION_WINDOW = 20

# dobra o resumo em lotes: 1 chamada Gemini a cada ~10 turnos antigos
SUMMARY_BATCH_MIN = 10

# mensagens triviais ("ok", "sim", "valeu 💪") não têm fato durável:
# pular a extração de memória economiza 1 chamada Gemini por mensagem
MEMORY_EXTRACTION_MIN_CHARS = 12

BUSY_REPLY = (
    "Opa, me embananei aqui por um instante 😅 "
    "Me manda sua mensagem de novo daqui a pouquinho?"
)


class CoachUnavailable(AssistantUnavailable):
    """Especialização de [[AssistantUnavailable]] pra conversa do coach.
    Mesmo contrato: sinaliza pro webhook adiar e tentar de novo; só o
    último fôlego (send_fallback=True) manda o fallback."""


class CoachConversationEvent:

    @staticmethod
    async def execute(
        profile: str,
        incoming_text: str,
        sender_name: str = "",
        send_fallback: bool = True,
        notify: bool = True,
        display_text: str | None = None,
        attachment: dict | None = None,
    ) -> str:
        """`notify=False` (chat pelo APP): roda o MESMO pipeline e persiste o
        histórico, mas NÃO reenvia a resposta pelo canal (Telegram/WhatsApp) —
        o app já mostra o retorno na tela. A conversa fica compartilhada entre
        app e canal (mesmo ConversationRepository).

        `display_text`/`attachment`: mensagem que veio de MÍDIA (foto/áudio) —
        `incoming_text` é o que o coach lê (descrição/transcrição); o app mostra
        a legenda + a mídia. Ver CoachMediaMessage."""

        # medidor de tokens: atribui todo Gemini deste turno ao atleta
        from app.application.monitoring.token_meter import TokenMeter

        TokenMeter.set_current(profile, "chat")

        runner = LoadRunnerProfile.execute(profile)

        # todas as datas da conversa (hoje/amanhã, semana) no fuso do atleta
        use_athlete_timezone(runner.timezone)

        # congelado por falta de uso: ele escreveu, então voltou
        TrainingPause.wake(profile, runner)

        repo = ConversationRepository()

        history = repo.recent_turns(profile)

        # Perguntas com dado canônico ("como foi meu último treino?",
        # "qual meu próximo treino?") são respondidas de forma completa e
        # determinística, sem passar pelo Gemini (que resumia/desconfigurava).
        reply_text = None

        used_deterministic = False

        # Resposta de RPE a um treino que acabou de sair ("7", "foi 8"): quando
        # há um treino pendente de RPE, um número solto é a resposta — grava o
        # sRPE e agradece. Antes de tudo: número solto não é proposta nem plano.
        try:

            reply_text = RpeFlow.resolve(profile, incoming_text)

            used_deterministic = reply_text is not None

        except Exception as e:

            print(f"Falha ao capturar RPE de '{profile}': {e}")

            reply_text = None

        # intenção analítica/comando detectada UMA vez e reusada mais abaixo (o
        # cartão determinístico) — evita re-detectar.
        chat_intent = IntentRouter.detect(incoming_text)

        # Mensagem de CONVERSA (pergunta ou texto longo) não é "sim" a uma oferta:
        # com o cérebro ligado ela vai direto pra ele, que executa o pedido (relógio
        # inclusive) E responde o resto. Antes os atalhos de oferta engoliam a
        # mensagem — "você me manda tiro de 1 min… o pace do relógio não é real
        # time" virou push pro Garmin sem resposta (Renato 08/12).
        skip_quick_replies = (
            get_settings().coach_brain_active_for(profile)
            and is_conversational(incoming_text)
        )

        # quem respondeu: "coach" (cérebro ou chat da IA) ou "atalho" (resposta
        # pronta). Vai no turno salvo — o vigia diário conta mensagem de conversa
        # que caiu em atalho (ops/swallowed_audit.py)
        answered_by = "atalho"

        # Pedido do APP ("/app", "quero o app", "link do aplicativo"): entrega o
        # magic link de acesso NO PRÓPRIO CHAT — login sem senha, sem depender de
        # e-mail/SMTP. Fast-path ANTES do cérebro: um pedido de acesso sempre
        # devolve o link, não vira conversa. Ver [[project_app_atleta]].
        if (
            reply_text is None
            and chat_intent == ChatIntent.APP_LINK
            and not skip_quick_replies
        ):

            try:

                reply_text = await OnDemandAnswers.answer(
                    ChatIntent.APP_LINK, profile, runner
                )

                used_deterministic = reply_text is not None

            except Exception as e:

                print(f"Falha ao gerar link do app p/ '{profile}': {e}")

                reply_text = None

        # Resposta a uma proposta pendente ("sim/não" a uma troca que o coach
        # ofereceu): resolve ANTES de tudo — o "sim" é resposta à proposta.
        # Com o cérebro do coach ligado, é ELE quem interpreta a resposta à
        # pendência (aplicar/recusar/refinar) — então pula este detector.
        if reply_text is None and not get_settings().coach_brain_active_for(profile):

            try:

                reply_text = ProposalFlow.resolve(profile, incoming_text)

                used_deterministic = reply_text is not None

            except Exception as e:

                print(f"Falha ao resolver proposta de '{profile}': {e}")

                reply_text = None

        # Liga/desliga os áudios do coach ("prefiro sem áudio" / "pode mandar
        # voz"): preferência dinâmica, detector barato por palavra-chave.
        if reply_text is None and not skip_quick_replies:

            try:

                reply_text = VoicePreferenceFlow.handle(profile, incoming_text)

                used_deterministic = reply_text is not None

            except Exception as e:

                print(f"Falha na preferência de voz de '{profile}': {e}")

                reply_text = None

        # "SIM" pra oferta de mandar a PROVA como treino guiado pro relógio
        # (oferecida pelo companheiro na semana da prova) — empurra o treino de
        # prova protegido, antes dos outros syncs.
        if reply_text is None and not skip_quick_replies:

            try:

                from app.application.coach.conversation.race_workout_flow import (
                    RaceWorkoutFlow,
                )

                reply_text = await RaceWorkoutFlow.resolve_watch_reply(
                    profile,
                    runner,
                    incoming_text,
                )

                used_deterministic = reply_text is not None

            except Exception as e:

                print(f"Falha no relógio da prova de '{profile}': {e}")

                reply_text = None

        # "SIM"/"não" à PROPOSTA de treino avulso (antes de entrar no plano): o
        # coach montou e ESPERA confirmação — 'sim' grava e oferece o relógio,
        # 'não' descarta e nada fica. ANTES do cérebro, pra a confirmação nunca
        # virar outra coisa. Ver [[project_treino_avulso]].
        if reply_text is None and not skip_quick_replies:

            try:

                reply_text = await OneOffWorkoutFlow.resolve_proposal_reply(
                    profile,
                    runner,
                    incoming_text,
                )

                used_deterministic = reply_text is not None

            except Exception as e:

                print(f"Falha na proposta do avulso de '{profile}': {e}")

                reply_text = None

        # "SIM" pra oferta de mandar o treino AVULSO pro relógio — empurra só
        # a sessão avulsa (push escopado), antes do sync do plano da semana.
        if reply_text is None and not skip_quick_replies:

            try:

                reply_text = await OneOffWorkoutFlow.resolve_watch_reply(
                    profile,
                    runner,
                    incoming_text,
                )

                used_deterministic = reply_text is not None

            except Exception as e:

                print(f"Falha no relógio do avulso de '{profile}': {e}")

                reply_text = None

        # "SIM" pra oferta de mandar os treinos pro Garmin (ou pedido
        # explícito "manda pro relógio") — sincroniza na hora, sem Gemini.
        if reply_text is None and not skip_quick_replies:

            try:

                reply_text = await GarminSync.handle_reply(
                    profile,
                    runner,
                    incoming_text,
                )

                used_deterministic = reply_text is not None

            except Exception as e:

                print(f"Falha no fluxo Garmin de '{profile}': {e}")

                reply_text = None

        # "SIM" pra oferta de OFICIALIZAR um dia a mais (o coach viu que ele
        # treina em rotina além dos dias registrados e perguntou). Resolve
        # determinístico ANTES do cérebro: atualiza os dias, regera a semana e
        # arma a oferta de relógio. Só age com oferta pendente. Ver
        # [[project_reconciliacao_coach]].
        if reply_text is None and not skip_quick_replies:

            try:

                from app.application.coach.conversation.frequency_reconcile_flow import (  # noqa: E501
                    FrequencyReconcileFlow,
                )

                reply_text = await FrequencyReconcileFlow.resolve_reply(
                    profile,
                    runner,
                    incoming_text,
                )

                used_deterministic = reply_text is not None

            except Exception as e:

                print(f"Reconciliação de frequência de '{profile}': {e}")

                reply_text = None

        # DEVOLUTIVA a uma pergunta de META do coach (reconciliação/confirmação
        # de objetivo): quando há um objetivo PENDENTE, a resposta do atleta é
        # lida como a meta — ANTES do cérebro, pra a devolutiva NUNCA se perder
        # (captura determinística; o cérebro sozinho poderia tratar como conversa
        # solta). GoalChangeApplier aplica a troca OU libera o estado se for só um
        # "tá certo, mantém". Só age com objetivo pendente armado. Ver
        # [[project_reconciliacao_coach]].
        if reply_text is None:

            try:

                from app.infrastructure.persistence.pending_goal_repository import (  # noqa: E501
                    PendingGoalRepository,
                )

                if PendingGoalRepository().is_pending(profile):

                    reply_text = await GoalChangeApplier.handle(
                        profile,
                        runner,
                        incoming_text,
                    )

                    used_deterministic = reply_text is not None

            except Exception as e:

                print(f"Devolutiva de meta de '{profile}': {e}")

                reply_text = None

        # O cérebro está ativo pra este perfil? Além de escolher o caminho, isso
        # faz a cascata abaixo PULAR os fluxos de MUTAÇÃO que o cérebro já cobre
        # (mover/pular/ajustar/avulso/aversão/rotina/objetivo/preferência) —
        # eles não rodam mais em paralelo com o cérebro (fim do double-maintenance
        # e do risco de os dois divergirem). Ficam só como REDE pro modo brain-OFF
        # (kill switch). O que continua SEMPRE, mesmo com o cérebro ligado, é a
        # sobrevivência sem-Gemini: cartões analíticos determinísticos
        # (IntentRouter/OnDemandAnswers) + o chat final. Ver [[project_roteador_acao_ia]].
        brain_active = get_settings().coach_brain_active_for(profile)

        # CÉREBRO DO COACH (atrás da flag): UM coach só, com o quadro completo,
        # decide e responde na própria voz — proposta pendente (aplicar/recusar/
        # refinar), mudança no plano COM ESCOPO, cartão exato ou conversa. None
        # (IA fora do ar/indecisa) => cai na cascata determinística abaixo, que
        # segue sendo o caminho estável. Ver [[project_roteador_acao_ia]].
        if reply_text is None and brain_active:

            try:

                reply_text = await CoachBrainExecutor.handle(
                    profile,
                    runner,
                    incoming_text,
                    conversation_history=history,
                )

                if reply_text is not None:

                    answered_by = "coach"

            except Exception as e:

                print(f"Falha no cérebro do coach de '{profile}': {e}")

                reply_text = None

        # Pedido de mudança no plano ("longão no domingo") é aplicado de
        # verdade e na hora — determinístico, sem passar pelo Gemini. Só quando
        # o cérebro está OFF (ele já cobre isso com escopo/base completa).
        preference = (
            PlanPreferenceDetector.detect(incoming_text)
            if reply_text is None and not brain_active
            else None
        )

        if preference is not None:

            try:

                reply_text = await PlanPreferenceApplier.apply(
                    profile,
                    runner,
                    preference,
                )

                used_deterministic = True

            except Exception as e:

                print(
                    f"Falha ao aplicar preferência de plano de "
                    f"'{profile}': {e}"
                )

                reply_text = None

        # Pedido de trocar o OBJETIVO/meta ("quero mudar minha meta pra
        # sub-45", "meu objetivo agora é saúde"): aplicado de verdade e na
        # hora, igual preferência de plano — sem passar pelo Gemini de chat.
        # Só com o cérebro OFF (ele já cobre via ação "goal").
        if reply_text is None and not brain_active:

            try:

                reply_text = await GoalChangeApplier.handle(
                    profile,
                    runner,
                    incoming_text,
                )

                used_deterministic = reply_text is not None

            except Exception as e:

                print(f"Falha ao trocar objetivo de '{profile}': {e}")

                reply_text = None

        # Preferência DURÁVEL de rotina ("treinos de semana em até 50 min, a
        # partir da próxima"): entende, grava na MEMÓRIA (que já alimenta a
        # geração do plano) e confirma — sem tocar na semana atual (que pode já
        # ter fechado). ANTES do IntentRouter: uma frase como "quero que no meu
        # PLANO os treinos de semana durem até 50 min" não pode virar o card de
        # "mostrar meu plano" (o portão exige sinal de durabilidade, então
        # "qual meu plano?" puro segue pro IntentRouter normalmente).
        # Só com o cérebro OFF (ele já cobre via ação "routine").
        if reply_text is None and not brain_active:

            try:

                reply_text = await TrainingPreferenceFlow.handle(
                    profile,
                    runner,
                    incoming_text,
                )

                used_deterministic = reply_text is not None

            except Exception as e:

                print(
                    f"Falha na preferência de rotina de '{profile}': {e}"
                )

                reply_text = None

        intent = chat_intent if reply_text is None else None

        if intent is not None:

            try:

                reply_text = await OnDemandAnswers.answer(
                    intent,
                    profile,
                    runner,
                )

                used_deterministic = reply_text is not None

            except Exception as e:

                print(
                    f"Falha na resposta determinística ({intent}) "
                    f"para '{profile}': {e}"
                )

                reply_text = None

        # BASE COMPLETA DO ATLETA, montada UMA vez e compartilhada por todos os
        # motores de fallback abaixo (avulso/aversão/negociação/chat) — nenhum
        # decide no vácuo (LEI: [[feedback_base_historico_sempre]]). Best-effort:
        # se falhar, segue "" (os engines aceitam vazio). Só monta quando a
        # cascata chegou até aqui sem resposta (não paga em quem já respondeu).
        fallback_context = ""

        if reply_text is None:

            try:

                fallback_context = await ConversationContextBuilder.build(
                    profile,
                    incoming_text=incoming_text,
                )

            except Exception as e:

                print(f"Contexto de fallback falhou p/ '{profile}': {e}")

                fallback_context = ""

        # Pedido pra MONTAR um treino avulso ("monta um treino pra domingo"):
        # o nosso coach monta uma sessão pro dia que o plano não cobre (típico
        # do atleta de treinador externo) — ancorada nos dados/evolução dele.
        # Só com o cérebro OFF (ele já cobre via ação "one_off").
        if reply_text is None and not brain_active:

            try:

                reply_text = await OneOffWorkoutFlow.handle(
                    profile,
                    runner,
                    incoming_text,
                    athlete_context=fallback_context,
                )

                used_deterministic = reply_text is not None

            except Exception as e:

                print(f"Falha ao montar treino avulso de '{profile}': {e}")

                reply_text = None

        # Pedido de mover/pular treino ("joga pra quarta" / "não treino hoje"):
        # o coach PROPÕE a mudança no plano e guarda pro "sim".
        # Só com o cérebro OFF (ele já cobre via ações "move"/"skip").
        if reply_text is None and not brain_active:

            try:

                reply_text = await MoveSkipFlow.handle(
                    profile,
                    runner,
                    incoming_text,
                )

                used_deterministic = reply_text is not None

            except Exception as e:

                print(f"Falha no fluxo de mover/pular de '{profile}': {e}")

                reply_text = None

        # Pedido de trocar/evitar um tipo de treino ("não curto tiro"): o
        # coach PROPÕE uma adaptação (mantendo o estímulo) e guarda pro "sim".
        # Só com o cérebro OFF (ele já cobre via ações "adjust"/"simplify").
        if reply_text is None and not brain_active:

            try:

                reply_text = await AversionFlow.handle(
                    profile,
                    runner,
                    incoming_text,
                    athlete_context=fallback_context,
                )

                used_deterministic = reply_text is not None

            except Exception as e:

                print(f"Falha no fluxo de aversão de '{profile}': {e}")

                reply_text = None

        # Negociação geral ("deixa mais leve", "quero mais rodagens"): o coach
        # remonta a semana com critério (segura o essencial da meta), mostra a
        # versão revisada e guarda pro 'sim'. Depois da aversão (tipo) e do
        # mover/pular (dia) — pega o que sobra.
        # Só com o cérebro OFF (ele já cobre via ações "adjust"/"simplify").
        if reply_text is None and not brain_active:

            try:

                reply_text = await NegotiationFlow.handle(
                    profile,
                    runner,
                    incoming_text,
                    athlete_context=fallback_context,
                )

                used_deterministic = reply_text is not None

            except Exception as e:

                print(f"Falha no fluxo de negociação de '{profile}': {e}")

                reply_text = None

        # indisponibilidade (Gemini/Strava fora do ar, rate limit)
        # não pode virar silêncio: o atleta sempre recebe resposta
        if reply_text is None:

            try:

                # reusa a base já montada acima (uma vez só); só remonta se por
                # algum motivo veio vazia
                context_facts = fallback_context or await (
                    ConversationContextBuilder.build(
                        profile,
                        incoming_text=incoming_text,
                    )
                )

                reply_text = await CoachConversationEngine.reply(
                    runner_name=runner.name,
                    context_facts=context_facts,
                    conversation_history=history,
                    incoming_text=incoming_text,
                )

                answered_by = "coach"

                # coach respondeu de verdade (via Gemini): saúde OK, zera o
                # contador de falhas e, se estava alertado, avisa recuperação
                await AIHealthMonitor.record_success()

            except Exception as e:

                print(f"Falha na conversa com '{profile}': {e}")

                # ainda há fôlego pra retry adiado: sinaliza pro webhook
                # tentar de novo em vez de mandar o fallback agora
                if not send_fallback:

                    raise CoachUnavailable(str(e)) from e

                # último fôlego: vai mandar o fallback. Conta a falha (1x por
                # mensagem, não por tentativa) e alerta o dono se virou padrão.
                await AIHealthMonitor.record_failure(str(e))

                reply_text = BUSY_REPLY

        # o coach fala pelo PRIMEIRO nome — mesma regra das automáticas
        # (CoachOutbox), aplicada no ponto único de saída do chat
        from app.application.coach.writer.coach_persona import (
            address_by_first_name,
        )

        reply_text = address_by_first_name(
            getattr(runner, "name", None), reply_text,
        )

        # mensagem de mídia (foto/áudio): o app mostra legenda + mídia
        media_turn = {
            key: value
            for key, value in (
                ("display_text", display_text),
                ("attachment", attachment),
            )
            if value is not None
        }

        repo.append_turn(
            profile,
            role="user",
            text=incoming_text,
            **media_turn,
        )

        repo.append_turn(
            profile,
            role="assistant",
            text=reply_text,
            source=answered_by,
        )

        # chat pelo app: o retorno vai pra tela; não reenvia pelo canal
        if notify:

            await NotificationService.send(
                runner,
                reply_text,
            )

        # A resposta já foi enviada: falha na memória nunca chega ao corredor.
        # Pergunta respondida por card (último/próximo treino) não carrega
        # fato durável — pula a extração e economiza uma chamada Gemini.
        if not used_deterministic:

            try:

                await CoachConversationEvent._update_memory(
                    profile=profile,
                    runner_name=runner.name,
                    history=history,
                    incoming_text=incoming_text,
                )

            except Exception as e:

                print(f"Falha ao atualizar memória de '{profile}': {e}")

        try:

            await CoachConversationEvent._update_summary(
                profile=profile,
                runner_name=runner.name,
                repo=repo,
            )

        except Exception as e:

            print(f"Falha ao atualizar resumo de '{profile}': {e}")

        # captura reativa do estado subjetivo ("dormi mal", "perna doendo"):
        # portão barato por palavra-chave antes do Gemini. Best-effort — nunca
        # chega ao atleta se falhar (a resposta já foi enviada).
        try:

            await CheckinService.capture(
                profile=profile,
                runner_name=runner.name,
                incoming_text=incoming_text,
            )

        except Exception as e:

            print(f"Falha ao capturar check-in de '{profile}': {e}")

        return reply_text

    @staticmethod
    async def _update_summary(
        profile: str,
        runner_name: str,
        repo: ConversationRepository,
    ) -> None:
        """Dobra no resumo corrido os turnos que já saíram da janela
        recente e ainda não foram cobertos."""

        turns = repo.load(profile)

        outside_window = turns[:-CONVERSATION_WINDOW]

        if not outside_window:

            return

        summary_state = repo.load_summary(profile)

        covered_until = summary_state["covered_until"]

        pending = [
            turn
            for turn in outside_window
            if turn["timestamp"] > covered_until
        ]

        if len(pending) < SUMMARY_BATCH_MIN:

            return

        updated = await ConversationSummaryEngine.summarize(
            runner_name=runner_name,
            current_summary=summary_state["summary"],
            turns=pending,
        )

        repo.save_summary(
            profile,
            updated,
            pending[-1]["timestamp"],
        )

    @staticmethod
    async def _update_memory(
        profile: str,
        runner_name: str,
        history: list[dict],
        incoming_text: str,
    ) -> None:

        if len(incoming_text.strip()) < MEMORY_EXTRACTION_MIN_CHARS:

            return

        current_memories = RunnerMemoryRepository().active(profile)

        ops = await MemoryExtractionEngine.extract(
            runner_name=runner_name,
            current_memories=current_memories,
            recent_turns=history[-MEMORY_EXTRACTION_CONTEXT_TURNS:],
            incoming_text=incoming_text,
        )

        if ops["add"] or ops["archive"] or ops.get("race"):

            RunnerMemoryService.process(
                profile,
                ops,
            )
