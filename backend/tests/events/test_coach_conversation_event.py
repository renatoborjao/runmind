import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.application.events.coach_conversation import (
    CoachConversationEvent,
    CoachUnavailable,
)
from tests.coach.factories import make_runner

MODULE = "app.application.events.coach_conversation"


def _run_event(
    extraction_ops=None,
    extraction_error=None,
    incoming_text="Bom dia, coach! Tô animado, tudo certo por aí?",
):

    runner = make_runner(name="Renato", phone="+5511975658679")

    with (
        patch(f"{MODULE}.LoadRunnerProfile") as mock_load_runner,
        patch(f"{MODULE}.ConversationContextBuilder") as mock_context_builder,
        patch(f"{MODULE}.ConversationRepository") as mock_repo_cls,
        patch(f"{MODULE}.CoachConversationEngine") as mock_engine,
        patch(f"{MODULE}.NotificationService") as mock_notification,
        patch(f"{MODULE}.RunnerMemoryRepository") as mock_memory_repo_cls,
        patch(f"{MODULE}.MemoryExtractionEngine") as mock_extraction,
        patch(f"{MODULE}.RunnerMemoryService") as mock_memory_service,
    ):

        mock_load_runner.execute.return_value = runner

        mock_context_builder.build = AsyncMock(
            return_value="Volume semanal atual: 30.0 km",
        )

        mock_repo = MagicMock()
        mock_repo.recent_turns.return_value = [
            {"role": "user", "text": "oi"},
        ]
        mock_repo_cls.return_value = mock_repo

        mock_engine.reply = AsyncMock(
            return_value="Bom dia! Foi um baita treino ontem.",
        )

        mock_notification.send = AsyncMock()

        mock_memory_repo_cls.return_value.active.return_value = []

        if extraction_error is not None:
            mock_extraction.extract = AsyncMock(
                side_effect=extraction_error,
            )
        else:
            mock_extraction.extract = AsyncMock(
                return_value=extraction_ops
                or {"add": [], "archive": []},
            )

        reply = asyncio.run(
            CoachConversationEvent.execute(
                profile="renato",
                incoming_text=incoming_text,
                sender_name="Renato",
            )
        )

        return (
            reply,
            mock_load_runner,
            mock_context_builder,
            mock_repo,
            mock_engine,
            mock_notification,
            mock_extraction,
            mock_memory_service,
        )


def test_execute_orchestrates_context_reply_persistence_and_notification():

    (
        reply,
        mock_load_runner,
        mock_context_builder,
        mock_repo,
        mock_engine,
        mock_notification,
        _,
        _,
    ) = _run_event()

    assert reply == "Bom dia! Foi um baita treino ontem."

    mock_load_runner.execute.assert_called_once_with("renato")

    mock_context_builder.build.assert_awaited_once_with(
        "renato",
        incoming_text="Bom dia, coach! Tô animado, tudo certo por aí?",
    )

    mock_engine.reply.assert_awaited_once_with(
        runner_name="Renato",
        context_facts="Volume semanal atual: 30.0 km",
        conversation_history=[{"role": "user", "text": "oi"}],
        incoming_text="Bom dia, coach! Tô animado, tudo certo por aí?",
    )

    assert mock_repo.append_turn.call_count == 2

    mock_repo.append_turn.assert_any_call(
        "renato",
        role="user",
        text="Bom dia, coach! Tô animado, tudo certo por aí?",
    )

    mock_repo.append_turn.assert_any_call(
        "renato",
        role="assistant",
        text="Bom dia! Foi um baita treino ontem.",
        source="coach",
    )

    mock_notification.send.assert_awaited_once()
    runner, msg = mock_notification.send.await_args.args
    assert runner.phone == "+5511975658679"
    assert msg == "Bom dia! Foi um baita treino ontem."


def test_memory_ops_are_applied_after_reply():

    (
        reply,
        *_,
        mock_extraction,
        mock_memory_service,
    ) = _run_event(
        extraction_ops={
            "add": [{"category": "lesao", "content": "Dor no joelho"}],
            "archive": [],
        },
    )

    assert reply == "Bom dia! Foi um baita treino ontem."

    mock_extraction.extract.assert_awaited_once()

    mock_memory_service.process.assert_called_once_with(
        "renato",
        {
            "add": [{"category": "lesao", "content": "Dor no joelho"}],
            "archive": [],
        },
    )


def test_memory_is_not_touched_when_no_ops():

    (
        _,
        *_,
        mock_extraction,
        mock_memory_service,
    ) = _run_event(
        extraction_ops={"add": [], "archive": []},
    )

    mock_extraction.extract.assert_awaited_once()

    mock_memory_service.process.assert_not_called()


def _turns(count: int, start: int = 0) -> list[dict]:

    return [
        {
            "role": "user" if i % 2 == 0 else "assistant",
            "text": f"turno {i}",
            "timestamp": f"2026-07-03T10:{i:02d}:00+00:00",
        }
        for i in range(start, start + count)
    ]


def _run_summary_check(total_turns, covered_until=""):

    with (
        patch(f"{MODULE}.ConversationSummaryEngine") as mock_engine,
    ):

        mock_engine.summarize = AsyncMock(
            return_value="resumo atualizado",
        )

        repo = MagicMock()
        repo.load.return_value = _turns(total_turns)
        repo.load_summary.return_value = {
            "summary": "resumo antigo",
            "covered_until": covered_until,
        }

        asyncio.run(
            CoachConversationEvent._update_summary(
                profile="renato",
                runner_name="Renato",
                repo=repo,
            )
        )

        return mock_engine, repo


def test_summary_folds_when_enough_turns_left_the_window():

    # 32 turnos: 12 fora da janela de 20 (>= lote mínimo de 10)
    mock_engine, repo = _run_summary_check(total_turns=32)

    mock_engine.summarize.assert_awaited_once()

    kwargs = mock_engine.summarize.await_args.kwargs
    assert len(kwargs["turns"]) == 12
    assert kwargs["current_summary"] == "resumo antigo"

    repo.save_summary.assert_called_once_with(
        "renato",
        "resumo atualizado",
        "2026-07-03T10:11:00+00:00",  # último turno dobrado
    )


def test_summary_does_not_fold_below_batch_minimum():

    # 25 turnos: só 5 fora da janela (< 10)
    mock_engine, repo = _run_summary_check(total_turns=25)

    mock_engine.summarize.assert_not_awaited()
    repo.save_summary.assert_not_called()


def test_summary_skips_turns_already_covered():

    # 40 turnos, mas os 15 primeiros já cobertos -> só 5 pendentes
    mock_engine, repo = _run_summary_check(
        total_turns=40,
        covered_until="2026-07-03T10:14:00+00:00",
    )

    mock_engine.summarize.assert_not_awaited()


def test_gemini_failure_sends_busy_reply_instead_of_silence():

    runner = make_runner(name="Renato", phone="+5511975658679")

    with (
        patch(f"{MODULE}.LoadRunnerProfile") as mock_load_runner,
        patch(f"{MODULE}.ConversationContextBuilder") as mock_context,
        patch(f"{MODULE}.ConversationRepository") as mock_repo_cls,
        patch(f"{MODULE}.CoachConversationEngine") as mock_engine,
        patch(f"{MODULE}.NotificationService") as mock_notification,
        patch(f"{MODULE}.RunnerMemoryRepository") as mock_memory_repo,
        patch(f"{MODULE}.MemoryExtractionEngine") as mock_extraction,
        patch(f"{MODULE}.RunnerMemoryService"),
    ):

        mock_load_runner.execute.return_value = runner

        mock_context.build = AsyncMock(return_value="fatos")

        mock_repo = MagicMock()
        mock_repo.recent_turns.return_value = []
        mock_repo_cls.return_value = mock_repo

        mock_engine.reply = AsyncMock(
            side_effect=RuntimeError("429 RESOURCE_EXHAUSTED"),
        )

        mock_notification.send = AsyncMock()

        mock_memory_repo.return_value.active.return_value = []
        mock_extraction.extract = AsyncMock(
            return_value={"add": [], "archive": []},
        )

        reply = asyncio.run(
            CoachConversationEvent.execute(
                profile="renato",
                incoming_text="e aí coach, tudo certo por aí?",
            )
        )

        # o atleta recebe resposta, não silêncio/500
        assert "me embananei" in reply.lower() or "de novo" in reply

        mock_notification.send.assert_awaited_once()


def test_send_fallback_false_raises_instead_of_sending_busy_reply():
    """Com retry adiado disponível (send_fallback=False), a falha do
    Gemini vira sinal (CoachUnavailable) SEM mandar nada — o webhook tenta
    de novo depois em vez de queimar um "me embananei"."""

    runner = make_runner(name="Renato", phone="+5511975658679")

    with (
        patch(f"{MODULE}.LoadRunnerProfile") as mock_load_runner,
        patch(f"{MODULE}.ConversationContextBuilder") as mock_context,
        patch(f"{MODULE}.ConversationRepository") as mock_repo_cls,
        patch(f"{MODULE}.CoachConversationEngine") as mock_engine,
        patch(f"{MODULE}.NotificationService") as mock_notification,
    ):

        mock_load_runner.execute.return_value = runner
        mock_context.build = AsyncMock(return_value="fatos")

        mock_repo = MagicMock()
        mock_repo.recent_turns.return_value = []
        mock_repo_cls.return_value = mock_repo

        mock_engine.reply = AsyncMock(
            side_effect=RuntimeError("429 RESOURCE_EXHAUSTED"),
        )
        mock_notification.send = AsyncMock()

        with pytest.raises(CoachUnavailable):

            asyncio.run(
                CoachConversationEvent.execute(
                    profile="renato",
                    incoming_text="e aí coach?",
                    send_fallback=False,
                )
            )

        # nada foi enviado nem gravado — a mensagem será reprocessada
        mock_notification.send.assert_not_awaited()
        mock_repo.append_turn.assert_not_called()


def test_extraction_failure_does_not_break_reply():

    (
        reply,
        *_,
        mock_notification,
        mock_extraction,
        mock_memory_service,
    ) = _run_event(
        extraction_error=RuntimeError("Gemini fora do ar"),
    )

    assert reply == "Bom dia! Foi um baita treino ontem."

    mock_notification.send.assert_awaited_once()

    mock_memory_service.process.assert_not_called()


def test_trivial_message_skips_memory_extraction():

    (
        reply,
        *_,
        mock_extraction,
        mock_memory_service,
    ) = _run_event(incoming_text="ok 💪")

    assert reply == "Bom dia! Foi um baita treino ontem."

    # mensagem trivial: sem chamada de extração (economia de 1 call)
    mock_extraction.extract.assert_not_awaited()
    mock_memory_service.process.assert_not_called()


def _run_intent_event(on_demand_reply, incoming_text):
    """Executa a conversa com OnDemandAnswers dublado, para checar o
    curto-circuito determinístico (sem passar pelo Gemini)."""

    runner = make_runner(name="Renato", phone="+5511975658679")

    with (
        patch(f"{MODULE}.LoadRunnerProfile") as mock_load_runner,
        patch(f"{MODULE}.ConversationContextBuilder") as mock_context,
        patch(f"{MODULE}.ConversationRepository") as mock_repo_cls,
        patch(f"{MODULE}.CoachConversationEngine") as mock_engine,
        patch(f"{MODULE}.OnDemandAnswers") as mock_on_demand,
        patch(f"{MODULE}.NotificationService") as mock_notification,
        patch(f"{MODULE}.RunnerMemoryRepository") as mock_memory_repo,
        patch(f"{MODULE}.MemoryExtractionEngine") as mock_extraction,
        patch(f"{MODULE}.RunnerMemoryService"),
    ):

        mock_load_runner.execute.return_value = runner

        mock_context.build = AsyncMock(return_value="fatos")

        mock_repo = MagicMock()
        mock_repo.recent_turns.return_value = []
        mock_repo_cls.return_value = mock_repo

        mock_engine.reply = AsyncMock(return_value="resposta do gemini")

        mock_on_demand.answer = AsyncMock(return_value=on_demand_reply)

        mock_notification.send = AsyncMock()

        mock_memory_repo.return_value.active.return_value = []
        mock_extraction.extract = AsyncMock(
            return_value={"add": [], "archive": []},
        )

        reply = asyncio.run(
            CoachConversationEvent.execute(
                profile="renato",
                incoming_text=incoming_text,
            )
        )

        return reply, mock_context, mock_engine, mock_notification, mock_extraction


def test_intent_short_circuits_gemini_with_full_card():

    (
        reply,
        mock_context,
        mock_engine,
        mock_notification,
        mock_extraction,
    ) = _run_intent_event(
        on_demand_reply="📊 Análise completa do treino",
        incoming_text="Como foi meu último treino?",
    )

    # o card determinístico vira a resposta, sem tocar no Gemini
    assert reply == "📊 Análise completa do treino"

    mock_engine.reply.assert_not_awaited()
    mock_context.build.assert_not_awaited()

    mock_notification.send.assert_awaited_once()
    _, msg = mock_notification.send.await_args.args
    assert msg == "📊 Análise completa do treino"

    # pedido de card não tem fato durável: pula extração de memória
    mock_extraction.extract.assert_not_awaited()


def test_plan_preference_is_applied_and_short_circuits_gemini():

    runner = make_runner(
        name="Renato",
        phone="+5511975658679",
        preferred_running_days=["Tuesday", "Thursday", "Sunday"],
    )

    with (
        patch(f"{MODULE}.LoadRunnerProfile") as mock_load_runner,
        patch(f"{MODULE}.ConversationContextBuilder") as mock_context,
        patch(f"{MODULE}.ConversationRepository") as mock_repo_cls,
        patch(f"{MODULE}.CoachConversationEngine") as mock_engine,
        patch(f"{MODULE}.PlanPreferenceApplier") as mock_applier,
        patch(f"{MODULE}.NotificationService") as mock_notification,
        patch(f"{MODULE}.RunnerMemoryRepository") as mock_memory_repo,
        patch(f"{MODULE}.MemoryExtractionEngine") as mock_extraction,
        patch(f"{MODULE}.RunnerMemoryService"),
    ):

        mock_load_runner.execute.return_value = runner

        mock_context.build = AsyncMock(return_value="fatos")

        mock_repo = MagicMock()
        mock_repo.recent_turns.return_value = []
        mock_repo_cls.return_value = mock_repo

        mock_engine.reply = AsyncMock(return_value="resposta do gemini")

        mock_applier.apply = AsyncMock(
            return_value="Fechou! Ajustei seu plano pra fazer o longão domingo.",
        )

        mock_notification.send = AsyncMock()

        mock_memory_repo.return_value.active.return_value = []
        mock_extraction.extract = AsyncMock(
            return_value={"add": [], "archive": []},
        )

        reply = asyncio.run(
            CoachConversationEvent.execute(
                profile="renato",
                incoming_text="domingo eu gosto de longão, pode manter",
            )
        )

        # aplicou a preferência de verdade e não passou pelo Gemini
        assert "Ajustei seu plano" in reply
        mock_applier.apply.assert_awaited_once()
        mock_engine.reply.assert_not_awaited()
        mock_context.build.assert_not_awaited()

        # pedido de plano não vira memória (já foi aplicado no perfil)
        mock_extraction.extract.assert_not_awaited()


def test_durable_preference_wins_over_weekly_plan_intent():
    """Regressão (02/08): 'quero que no MEU PLANO os treinos de semana durem
    até 50 min' tem 'meu plano' e casava a intenção WEEKLY_PLAN (o coach
    despejava o plano e nada virava memória). A preferência DURÁVEL roda ANTES
    do IntentRouter — captura e confirma, sem virar card de plano."""

    runner = make_runner(name="Renato", phone="+5511975658679")

    with (
        patch(f"{MODULE}.LoadRunnerProfile") as mock_load_runner,
        patch(f"{MODULE}.ConversationContextBuilder") as mock_context,
        patch(f"{MODULE}.ConversationRepository") as mock_repo_cls,
        patch(f"{MODULE}.CoachConversationEngine") as mock_engine,
        patch(f"{MODULE}.TrainingPreferenceFlow") as mock_pref,
        patch(f"{MODULE}.OnDemandAnswers") as mock_on_demand,
        patch(f"{MODULE}.NotificationService") as mock_notification,
        patch(f"{MODULE}.RunnerMemoryRepository") as mock_memory_repo,
        patch(f"{MODULE}.MemoryExtractionEngine") as mock_extraction,
        patch(f"{MODULE}.RunnerMemoryService"),
    ):

        mock_load_runner.execute.return_value = runner

        mock_context.build = AsyncMock(return_value="fatos")

        mock_repo = MagicMock()
        mock_repo.recent_turns.return_value = []
        mock_repo_cls.return_value = mock_repo

        mock_engine.reply = AsyncMock(return_value="resposta do gemini")

        mock_pref.handle = AsyncMock(
            return_value="Anotado! Terça e quinta em até 50 min. 💪",
        )

        mock_on_demand.answer = AsyncMock(return_value="🏃 Seu plano da semana")

        mock_notification.send = AsyncMock()

        mock_memory_repo.return_value.active.return_value = []
        mock_extraction.extract = AsyncMock(
            return_value={"add": [], "archive": []},
        )

        reply = asyncio.run(
            CoachConversationEvent.execute(
                profile="renato",
                incoming_text=(
                    "quero que no meu plano os treinos de dia de semana durem "
                    "ate 50 min, de segunda a quinta"
                ),
            )
        )

        # a preferência resolveu; o card de plano NÃO disparou
        assert reply == "Anotado! Terça e quinta em até 50 min. 💪"
        mock_pref.handle.assert_awaited_once()
        mock_on_demand.answer.assert_not_awaited()
        mock_engine.reply.assert_not_awaited()


def test_intent_without_deterministic_answer_falls_back_to_gemini():

    (
        reply,
        mock_context,
        mock_engine,
        mock_notification,
        mock_extraction,
    ) = _run_intent_event(
        on_demand_reply=None,  # ex.: ainda não há treino registrado
        incoming_text="Como foi meu último treino?",
    )

    # sem resposta determinística, a conversa segue no Gemini normalmente
    assert reply == "resposta do gemini"

    mock_engine.reply.assert_awaited_once()
    mock_context.build.assert_awaited_once()

    # caiu no Gemini: memória volta a ser processada
    mock_extraction.extract.assert_awaited_once()


def test_brain_active_skips_deterministic_mutation_flows():
    """Enxugamento (#1): com o cérebro ATIVO, a cascata NÃO roda mais os fluxos
    de mutação em paralelo (o cérebro já os cobre). Mesmo quando o cérebro
    devolve None (fallback), os motores de mutação ficam PULADOS — sobra só a
    sobrevivência sem-Gemini (cartões + chat). Ver [[project_roteador_acao_ia]]."""

    runner = make_runner(name="Renato", phone="+5511975658679")

    with (
        patch(f"{MODULE}.LoadRunnerProfile") as load,
        patch(f"{MODULE}.ConversationContextBuilder") as ctx,
        patch(f"{MODULE}.ConversationRepository") as repo_cls,
        patch(f"{MODULE}.CoachConversationEngine") as engine,
        patch(f"{MODULE}.NotificationService") as notif,
        patch(f"{MODULE}.RunnerMemoryRepository") as mem_repo,
        patch(f"{MODULE}.MemoryExtractionEngine") as extraction,
        patch(f"{MODULE}.RunnerMemoryService"),
        patch(f"{MODULE}.get_settings") as settings,
        patch(f"{MODULE}.CoachBrainExecutor") as brain,
        # pré-cérebro: devolvem None pra a conversa chegar até o cérebro
        patch(f"{MODULE}.RpeFlow") as rpe,
        patch(f"{MODULE}.VoicePreferenceFlow") as voice,
        patch(f"{MODULE}.GarminSync") as garmin,
        # motores de mutação que DEVEM ser pulados com o cérebro ativo
        patch(f"{MODULE}.OneOffWorkoutFlow") as oneoff,
        patch(f"{MODULE}.MoveSkipFlow") as move,
        patch(f"{MODULE}.AversionFlow") as aversion,
        patch(f"{MODULE}.NegotiationFlow") as nego,
        patch(f"{MODULE}.GoalChangeApplier") as goal,
        patch(f"{MODULE}.TrainingPreferenceFlow") as trainpref,
        patch(f"{MODULE}.PlanPreferenceDetector") as planpref,
        # sobrevivência que CONTINUA rodando mesmo com o cérebro ativo
        patch(f"{MODULE}.IntentRouter") as intent,
    ):

        load.execute.return_value = runner
        ctx.build = AsyncMock(return_value="FATOS")

        repo = MagicMock()
        repo.recent_turns.return_value = []
        repo_cls.return_value = repo

        settings.return_value.coach_brain_active_for.return_value = True

        brain.handle = AsyncMock(return_value=None)  # cérebro punta -> fallback

        rpe.resolve.return_value = None
        voice.handle.return_value = None
        garmin.handle_reply = AsyncMock(return_value=None)
        oneoff.resolve_watch_reply = AsyncMock(return_value=None)
        oneoff.resolve_proposal_reply = AsyncMock(return_value=None)

        intent.detect.return_value = None  # não é analítico
        engine.reply = AsyncMock(return_value="resposta do chat")
        notif.send = AsyncMock()
        mem_repo.return_value.active.return_value = []
        extraction.extract = AsyncMock(return_value={"add": [], "archive": []})

        reply = asyncio.run(
            CoachConversationEvent.execute(
                profile="renato",
                incoming_text="joga o treino pra quarta e deixa leve",
                sender_name="Renato",
            )
        )

    # cérebro ativo => motores de mutação NÃO rodam (fim do double-path)
    move.handle.assert_not_called()
    nego.handle.assert_not_called()
    aversion.handle.assert_not_called()
    oneoff.handle.assert_not_called()
    goal.handle.assert_not_called()
    trainpref.handle.assert_not_called()
    planpref.detect.assert_not_called()

    # mas a sobrevivência sem-Gemini CONTINUA: cartões determinísticos + chat
    intent.detect.assert_called_once()
    assert reply == "resposta do chat"


def test_pending_goal_reply_is_captured_before_brain():
    """Devolutiva a uma pergunta de META do coach: com objetivo PENDENTE, a
    resposta do atleta é capturada pelo GoalChangeApplier ANTES do cérebro — a
    devolutiva NUNCA se perde (nem vira conversa solta). Ver
    [[project_reconciliacao_coach]]."""

    runner = make_runner(name="Hélio", phone="+5511999999999")

    with (
        patch(f"{MODULE}.LoadRunnerProfile") as load,
        patch(f"{MODULE}.ConversationContextBuilder") as ctx,
        patch(f"{MODULE}.ConversationRepository") as repo_cls,
        patch(f"{MODULE}.CoachConversationEngine") as engine,
        patch(f"{MODULE}.NotificationService") as notif,
        patch(f"{MODULE}.RunnerMemoryRepository") as mem_repo,
        patch(f"{MODULE}.MemoryExtractionEngine") as extraction,
        patch(f"{MODULE}.RunnerMemoryService"),
        patch(f"{MODULE}.get_settings") as settings,
        patch(f"{MODULE}.CoachBrainExecutor") as brain,
        patch(f"{MODULE}.RpeFlow") as rpe,
        patch(f"{MODULE}.VoicePreferenceFlow") as voice,
        patch(f"{MODULE}.GarminSync") as garmin,
        patch(f"{MODULE}.OneOffWorkoutFlow") as oneoff,
        patch(f"{MODULE}.IntentRouter") as intent,
        patch(f"{MODULE}.GoalChangeApplier") as goal,
        # importado localmente no fluxo + lê disco -> mocka pra teste hermético
        patch(
            "app.application.coach.conversation.frequency_reconcile_flow."
            "FrequencyReconcileFlow"
        ) as freq,
        patch(
            "app.infrastructure.persistence.pending_goal_repository."
            "PendingGoalRepository"
        ) as pending,
    ):

        load.execute.return_value = runner
        ctx.build = AsyncMock(return_value="FATOS")

        repo = MagicMock()
        repo.recent_turns.return_value = []
        repo_cls.return_value = repo

        # cérebro ATIVO (é o cenário real: ligado pra todos)
        settings.return_value.coach_brain_active_for.return_value = True
        brain.handle = AsyncMock(return_value="CÉREBRO NÃO DEVIA RESPONDER")

        rpe.resolve.return_value = None
        voice.handle.return_value = None
        garmin.handle_reply = AsyncMock(return_value=None)
        oneoff.resolve_watch_reply = AsyncMock(return_value=None)
        oneoff.resolve_proposal_reply = AsyncMock(return_value=None)
        intent.detect.return_value = None
        freq.resolve_reply = AsyncMock(return_value=None)

        # há uma pergunta de META pendente -> a resposta é a devolutiva
        pending.return_value.is_pending.return_value = True
        goal.handle = AsyncMock(return_value="Fechou! Foco em 10 km, saúde. 🎯")

        engine.reply = AsyncMock(return_value="chat genérico")
        notif.send = AsyncMock()
        mem_repo.return_value.active.return_value = []
        extraction.extract = AsyncMock(return_value={"add": [], "archive": []})

        reply = asyncio.run(
            CoachConversationEvent.execute(
                profile="helio",
                incoming_text="quero focar em 10km com saúde, sem prova",
                sender_name="Hélio",
            )
        )

    # a devolutiva foi capturada pelo fluxo de meta, ANTES do cérebro
    goal.handle.assert_awaited_once()
    brain.handle.assert_not_awaited()
    assert reply == "Fechou! Foco em 10 km, saúde. 🎯"
