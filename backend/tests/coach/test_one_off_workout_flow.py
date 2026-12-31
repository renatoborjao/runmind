import asyncio
from contextlib import ExitStack
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from app.application.coach.conversation.one_off_workout_flow import (
    OneOffWorkoutFlow,
)
from app.application.coach.planning.one_off_workout_engine import OneOffWorkout
from app.domain.entities.planned_session import PlannedSession
from app.domain.entities.training_plan import TrainingPlan
from tests.coach.factories import make_runner

MODULE = "app.application.coach.conversation.one_off_workout_flow"

# 2026-07-27 é segunda; o domingo dessa semana é 02/08
MONDAY = date(2026, 7, 27)


def _plan(sessions, source="externo") -> TrainingPlan:
    return TrainingPlan(
        athlete_name="Mauricio",
        objective="21 km",
        phase="EXTERNO",
        weekly_volume=0,
        running_days=[s.day for s in sessions],
        week_start=MONDAY,
        sessions=sessions,
        source=source,
    )


def _session(day, wtype="Rodagem", dist=8.0) -> PlannedSession:
    return PlannedSession(
        day=day, workout_type=wtype, objective="",
        planned_distance_km=dist, planned_duration_minutes=None,
        target_pace_min=None, target_pace_max=None, kind="run",
    )


def _oneoff_result():
    return OneOffWorkout(
        session={
            "day": "Sunday", "workout_type": "Longão leve",
            "objective": "base", "planned_distance_km": 12.0,
            "planned_duration_minutes": None, "target_pace_min": "6:00",
            "target_pace_max": "6:30", "kind": "run",
            "structure": "12 km leves", "purpose": "base", "steps": [],
            "origin": "oneoff",
        },
        message="Montei um longão leve pra domingo, complementando ter/qui 💪",
    )


def _run(coro):
    return asyncio.run(coro)


def _enter_common(stack, plan, engine_result=None, garmin_connected=True):
    """Entra os mocks do fluxo no ExitStack. Retorna (plan_repo, proposal_store)
    mockados — o plan_repo pra assertar a GRAVAÇÃO (só no 'sim') e o
    proposal_store pra assertar que a PROPOSTA foi guardada (no build)."""

    plan_repo = MagicMock()
    proposal_store = MagicMock()
    proposal_store.pending.return_value = None
    proposal_store.pop_awaiting_day.return_value = None

    stack.enter_context(patch(f"{MODULE}.today_local", return_value=MONDAY))
    stack.enter_context(patch(
        f"{MODULE}.CurrentPlanProvider.for_profile",
        new=AsyncMock(return_value=(None, plan)),
    ))
    stack.enter_context(patch(
        f"{MODULE}.LoadTrainingHistory.execute",
        new=AsyncMock(return_value=SimpleNamespace(activities=[])),
    ))
    stack.enter_context(
        patch(f"{MODULE}.build_portrait", return_value="retrato")
    )
    stack.enter_context(patch(
        f"{MODULE}.WeeklyEvolutionDigest.for_profile", return_value="",
    ))
    stack.enter_context(patch(
        f"{MODULE}.StimulusLedger.for_profile", return_value="",
    ))
    stack.enter_context(
        patch(f"{MODULE}.ExecutedWeekSummary.build", return_value="contexto")
    )
    stack.enter_context(patch(
        f"{MODULE}.OneOffWorkoutEngine.build",
        new=AsyncMock(return_value=engine_result),
    ))
    stack.enter_context(
        patch(f"{MODULE}.WeeklyPlanRepository", return_value=plan_repo)
    )
    stack.enter_context(patch(
        f"{MODULE}.GarminClient.is_connected", return_value=garmin_connected,
    ))
    stack.enter_context(patch(f"{MODULE}.OneOffOfferStore"))
    stack.enter_context(
        patch(f"{MODULE}.OneOffProposalStore", new=proposal_store)
    )

    return plan_repo, proposal_store


def test_ignores_non_request():

    runner = make_runner(external_coach=True)

    reply = _run(
        OneOffWorkoutFlow.handle("mauricio", runner, "como foi meu treino?")
    )

    assert reply is None


def test_asks_for_day_when_no_date():

    runner = make_runner(external_coach=True)

    with (
        patch(f"{MODULE}.today_local", return_value=MONDAY),
        patch(f"{MODULE}.OneOffProposalStore") as store,
    ):

        store.pending.return_value = None

        reply = _run(
            OneOffWorkoutFlow.handle(
                "mauricio", runner, "monta um treino de 10km pra mim"
            )
        )

    assert reply is not None
    assert "qual dia" in reply.lower()
    # guarda o pedido pra a resposta curta ("amanhã") não chegar sozinha
    store.set_awaiting_day.assert_called_once_with(
        "mauricio", "monta um treino de 10km pra mim"
    )


def _pending_sunday():
    return {
        "date": "2026-08-02", "session": _oneoff_result().session,
        "message": "x",
    }


def test_revision_of_pending_proposal_does_not_ask_day():
    """Bug do Renato (26/09): com proposta pendente pra domingo, "bora aumentar
    pra 8km?" (sem data) perguntava "pra qual dia?" em LOOP. Agora é ajuste da
    proposta: usa o dia dela e o motor recebe o treino anterior."""

    runner = make_runner(external_coach=False)

    plan = _plan([_session("Saturday", wtype="Longão")], source="runmind")

    build_mock = AsyncMock(return_value=_oneoff_result())

    with ExitStack() as stack:

        _, proposal = _enter_common(stack, plan)

        proposal.pending.return_value = _pending_sunday()
        proposal.pop_awaiting_day.return_value = None

        stack.enter_context(
            patch(f"{MODULE}.OneOffWorkoutEngine.build", new=build_mock)
        )

        reply = _run(
            OneOffWorkoutFlow.build_for(
                "renato2", runner, "Bora aumentar pra 8km?"
            )
        )

    assert "qual dia" not in reply.lower()
    kwargs = build_mock.await_args.kwargs
    assert kwargs["target_day"] == "Sunday"
    assert kwargs["request"] == "Bora aumentar pra 8km?"
    # o motor VÊ o treino anterior -> ajusta/justifica em vez de refazer do zero
    assert "Longão leve" in kwargs["previous"]


def test_brain_day_hint_used_when_text_has_no_date():
    """O cérebro leu o dia da conversa: usa ele em vez de perguntar."""

    runner = make_runner(external_coach=True)

    plan = _plan([_session("Tuesday")])

    build_mock = AsyncMock(return_value=_oneoff_result())

    with ExitStack() as stack:

        _, proposal = _enter_common(stack, plan)

        proposal.pending.return_value = None
        proposal.pop_awaiting_day.return_value = None

        stack.enter_context(
            patch(f"{MODULE}.OneOffWorkoutEngine.build", new=build_mock)
        )

        _run(
            OneOffWorkoutFlow.build_for(
                "mauricio", runner, "quero um de 8km", day_hint="Sunday",
            )
        )

    kwargs = build_mock.await_args.kwargs
    assert kwargs["target_day"] == "Sunday"
    assert kwargs["previous"] == ""  # pedido novo, sem treino anterior


def test_day_answer_carries_the_waiting_request():
    """Resposta "amanhã" ao "pra qual dia?": o motor recebe o pedido original
    junto (antes chegava só "amanhã" e o 8km se perdia)."""

    runner = make_runner(external_coach=True)

    plan = _plan([_session("Tuesday")])

    build_mock = AsyncMock(return_value=_oneoff_result())

    with ExitStack() as stack:

        _, proposal = _enter_common(stack, plan)

        proposal.pending.return_value = None
        proposal.pop_awaiting_day.return_value = "treino de 8km"

        stack.enter_context(
            patch(f"{MODULE}.OneOffWorkoutEngine.build", new=build_mock)
        )

        _run(OneOffWorkoutFlow.build_for("mauricio", runner, "amanhã"))

    kwargs = build_mock.await_args.kwargs
    assert kwargs["target_day"] == "Tuesday"
    assert "8km" in kwargs["request"]


def test_external_coach_fills_empty_day_proposes_before_saving():
    """Treinador externo (ter/qui do treinador), domingo vazio: monta o avulso
    e PROPÕE (pede 'sim') — NÃO grava ainda. Guarda a proposta pendente."""

    runner = make_runner(external_coach=True)

    plan = _plan([_session("Tuesday"), _session("Thursday")])

    with ExitStack() as stack:

        plan_repo, proposal = _enter_common(
            stack, plan, engine_result=_oneoff_result()
        )

        reply = _run(
            OneOffWorkoutFlow.handle(
                "mauricio", runner, "monta um treino pra domingo"
            )
        )

    # respondeu com a mensagem do motor + o treino + o pedido de confirmação
    assert "Montei um longão leve" in reply
    assert "domingo" in reply.lower()
    assert "sim" in reply.lower()  # pede confirmação

    # NÃO gravou ainda — só guardou a proposta pendente
    plan_repo.save.assert_not_called()
    proposal.set_pending.assert_called_once()


def test_managed_athlete_with_session_that_day_points_to_it():
    """Atleta NOSSO que já tem treino no dia: aponta o existente, não monta
    outro (não duplica)."""

    runner = make_runner(external_coach=False)

    plan = _plan([_session("Sunday", wtype="Longão")], source="runmind")

    with ExitStack() as stack:

        plan_repo, _ = _enter_common(
            stack, plan, engine_result=_oneoff_result()
        )

        reply = _run(
            OneOffWorkoutFlow.handle(
                "renato2", runner, "monta um treino pra domingo"
            )
        )

    assert "já tem" in reply.lower()
    plan_repo.save.assert_not_called()


def test_managed_athlete_extra_on_empty_day_proposes():
    """Atleta nosso pedindo treino num dia de folga (sem sessão): PROPÕE o
    extra (pede 'sim'), sem gravar ainda."""

    runner = make_runner(external_coach=False)

    plan = _plan([_session("Saturday", wtype="Longão")], source="runmind")

    with ExitStack() as stack:

        plan_repo, proposal = _enter_common(
            stack, plan, engine_result=_oneoff_result()
        )

        reply = _run(
            OneOffWorkoutFlow.handle(
                "renato2", runner, "monta um treino extra pra domingo"
            )
        )

    assert "Montei" in reply
    plan_repo.save.assert_not_called()
    proposal.set_pending.assert_called_once()


def test_passes_request_text_to_engine():
    """Fix raiz do teste do Renato: o motor do avulso PRECISA receber o texto do
    pedido pra honrar distância/estrutura ("1km com variações a cada 150m").
    Antes o incoming_text nunca chegava no engine → virava treino genérico."""

    runner = make_runner(external_coach=True)

    plan = _plan([_session("Tuesday")])

    build_mock = AsyncMock(return_value=_oneoff_result())

    pedido = "monta um treino de 1km com variações a cada 150m pra domingo"

    with ExitStack() as stack:

        _enter_common(stack, plan)

        stack.enter_context(
            patch(f"{MODULE}.OneOffWorkoutEngine.build", new=build_mock)
        )

        _run(OneOffWorkoutFlow.handle("mauricio", runner, pedido))

    build_mock.assert_awaited_once()
    assert build_mock.await_args.kwargs["request"] == pedido


def test_rebuilds_over_existing_oneoff_with_forced_date():
    """Correção de um avulso nosso ("não, 1km só"): o dia já tem uma sessão
    origin='oneoff' -> PROPÕE por cima (não devolve 'já tem'), e forced_date
    dispensa data no texto. É o caso da correção que antes despejava a semana."""

    runner = make_runner(external_coach=False)

    existing = _session("Sunday", wtype="Regenerativo")
    existing.origin = "oneoff"

    plan = _plan([existing], source="runmind")

    with ExitStack() as stack:

        plan_repo, proposal = _enter_common(
            stack, plan, engine_result=_oneoff_result()
        )

        reply = _run(
            OneOffWorkoutFlow.build_for(
                "renato2", runner, "não, quero 1km só",
                forced_date=date(2026, 8, 2),
            )
        )

    assert "já tem" not in reply.lower()
    assert "Montei" in reply
    plan_repo.save.assert_not_called()  # propõe, não grava
    proposal.set_pending.assert_called_once()


def test_proposal_reply_yes_commits_and_offers_watch():
    """'SIM' à proposta: grava a sessão no plano E oferece o relógio."""

    runner = make_runner(external_coach=False)

    plan = _plan([_session("Tuesday")], source="runmind")

    plan_repo = MagicMock()

    session_dict = _oneoff_result().session

    with (
        patch(
            f"{MODULE}.OneOffProposalStore.pending",
            return_value={
                "date": "2026-08-02", "session": session_dict, "message": "x",
            },
        ),
        patch(f"{MODULE}.OneOffProposalStore.clear") as clear,
        patch(
            f"{MODULE}.CurrentPlanProvider.for_profile",
            new=AsyncMock(return_value=(None, plan)),
        ),
        patch(f"{MODULE}.WeeklyPlanRepository", return_value=plan_repo),
        patch(f"{MODULE}.GarminClient.is_connected", return_value=True),
        patch(f"{MODULE}.OneOffOfferStore") as offer,
    ):

        reply = _run(
            OneOffWorkoutFlow.resolve_proposal_reply("renato2", runner, "sim")
        )

    plan_repo.save.assert_called_once()  # AGORA sim gravou
    clear.assert_called_once_with("renato2")
    offer.set_pending.assert_called_once()  # armou o relógio
    saved_plan = plan_repo.save.call_args.args[1]
    sunday = saved_plan.find_session_by_day("Sunday")
    assert sunday is not None and sunday.origin == "oneoff"
    assert "adicionei" in reply.lower()
    assert "relógio" in reply.lower()


def test_wants_watch_detects_explicit_request():

    from app.application.coach.conversation.one_off_workout_detector import (
        OneOffWorkoutDetector as D,
    )

    assert D.wants_watch("Beleza, monta o treino e envie ao relógio  por favor")
    assert D.wants_watch("manda pro garmin")
    assert D.wants_watch("joga no relógio")
    assert not D.wants_watch("sim")
    assert not D.wants_watch("monta um treino pra domingo")


def test_commit_now_saves_and_pushes_without_asking():
    """Pedido explícito "monta e manda pro relógio": grava E manda direto —
    sem o SIM de adicionar nem o SIM do relógio (pedido do Renato 26/09)."""

    runner = make_runner(external_coach=True)

    plan = _plan([_session("Tuesday")])

    with ExitStack() as stack:

        plan_repo, proposal = _enter_common(
            stack, plan, engine_result=_oneoff_result()
        )

        push = stack.enter_context(patch(
            f"{MODULE}.push_one_off",
            new=AsyncMock(return_value={"ok": True}),
        ))

        reply = _run(
            OneOffWorkoutFlow.build_for(
                "mauricio", runner, "monta pra domingo e manda pro relógio",
                commit_now=True,
            )
        )

    plan_repo.save.assert_called_once()
    proposal.set_pending.assert_not_called()
    push.assert_awaited_once()
    assert "Adicionei" in reply and "Garmin" in reply
    assert "Responde *SIM*" not in reply


def test_commit_pending_with_watch_pushes_directly():

    runner = make_runner(external_coach=False)

    plan = _plan([_session("Tuesday")], source="runmind")

    plan_repo = MagicMock()

    with (
        patch(f"{MODULE}.OneOffProposalStore.pending", return_value=_pending_sunday()),
        patch(f"{MODULE}.OneOffProposalStore.clear"),
        patch(
            f"{MODULE}.CurrentPlanProvider.for_profile",
            new=AsyncMock(return_value=(None, plan)),
        ),
        patch(f"{MODULE}.WeeklyPlanRepository", return_value=plan_repo),
        patch(f"{MODULE}.GarminClient.is_connected", return_value=True),
        patch(
            f"{MODULE}.push_one_off", new=AsyncMock(return_value={"ok": True}),
        ) as push,
    ):

        reply = _run(
            OneOffWorkoutFlow.commit_pending(
                "renato2", runner, send_to_watch=True,
            )
        )

    plan_repo.save.assert_called_once()
    push.assert_awaited_once()
    assert "Responde *SIM*" not in reply


def test_proposal_reply_no_discards_and_saves_nothing():
    """'não' à proposta: descarta e NADA fica no plano."""

    runner = make_runner(external_coach=False)

    plan_repo = MagicMock()

    with (
        patch(
            f"{MODULE}.OneOffProposalStore.pending",
            return_value={"date": "2026-08-02", "session": {}, "message": "x"},
        ),
        patch(f"{MODULE}.OneOffProposalStore.clear") as clear,
        patch(f"{MODULE}.WeeklyPlanRepository", return_value=plan_repo),
    ):

        reply = _run(
            OneOffWorkoutFlow.resolve_proposal_reply("renato2", runner, "não")
        )

    clear.assert_called_once_with("renato2")
    plan_repo.save.assert_not_called()
    assert "não adicionei" in reply.lower()


def test_proposal_reply_none_when_no_pending():

    runner = make_runner(external_coach=False)

    with patch(f"{MODULE}.OneOffProposalStore.pending", return_value=None):

        reply = _run(
            OneOffWorkoutFlow.resolve_proposal_reply("renato2", runner, "sim")
        )

    assert reply is None


def test_watch_reply_yes_pushes():

    runner = make_runner(external_coach=True)

    with (
        patch(
            f"{MODULE}.OneOffOfferStore.pending_date",
            return_value=date(2026, 8, 2),
        ),
        patch(f"{MODULE}.OneOffOfferStore.clear") as mock_clear,
        patch(
            f"{MODULE}.push_one_off",
            new=AsyncMock(return_value={"ok": True, "date": "2026-08-02"}),
        ) as mock_push,
    ):

        reply = _run(
            OneOffWorkoutFlow.resolve_watch_reply("mauricio", runner, "sim")
        )

    mock_push.assert_awaited_once()
    mock_clear.assert_called_once_with("mauricio")
    assert "Garmin" in reply


def test_watch_reply_no_declines_without_push():

    runner = make_runner(external_coach=True)

    with (
        patch(
            f"{MODULE}.OneOffOfferStore.pending_date",
            return_value=date(2026, 8, 2),
        ),
        patch(f"{MODULE}.OneOffOfferStore.clear"),
        patch(f"{MODULE}.push_one_off", new=AsyncMock()) as mock_push,
    ):

        reply = _run(
            OneOffWorkoutFlow.resolve_watch_reply("mauricio", runner, "não")
        )

    mock_push.assert_not_awaited()
    assert reply is not None


def test_watch_reply_none_when_no_pending_offer():

    runner = make_runner(external_coach=True)

    with patch(
        f"{MODULE}.OneOffOfferStore.pending_date", return_value=None
    ):

        reply = _run(
            OneOffWorkoutFlow.resolve_watch_reply("mauricio", runner, "sim")
        )

    assert reply is None


def test_motor_recebe_so_a_prova_do_dia_pedido():

    races = [
        {"name": "Alvo", "date": "2026-08-02", "distance_km": 15.0},
        {"name": "Outra", "date": "2026-09-02", "distance_km": 21.1},
    ]

    with patch(f"{MODULE}.RaceService.list", return_value=races):

        found = OneOffWorkoutFlow._races_on("x", date(2026, 8, 2))

    assert [r["name"] for r in found] == ["Alvo"]


def test_falha_ao_ler_provas_nao_derruba_o_treino():

    with patch(f"{MODULE}.RaceService.list", side_effect=OSError("x")):

        assert OneOffWorkoutFlow._races_on("x", date(2026, 8, 2)) == []


def test_remontar_avulso_leva_o_registro_do_relogio():

    old = _session("Sunday")
    old.origin = "oneoff"
    old.garmin = {"workout_id": 1}
    plan = _plan([old])

    with (
        patch(f"{MODULE}.CurrentPlanProvider.for_profile",
              new=AsyncMock(return_value=(None, plan))),
        patch(f"{MODULE}.WeeklyPlanRepository"),
    ):

        _, new = _run(OneOffWorkoutFlow._commit_session(
            "x", "Sunday", _oneoff_result().session,
        ))

    assert new.garmin == {"workout_id": 1}


def test_reenvio_apaga_o_treino_antigo_so_depois_de_subir_o_novo():

    from app.application.garmin.push_one_off import push_one_off

    mod = "app.application.garmin.push_one_off"
    session = _session("Sunday")
    session.origin = "oneoff"

    for ok, removed in ((True, 1), (False, 0)):

        session.garmin = {"workout_id": 1}

        with (
            patch(f"{mod}.CurrentPlanProvider.for_profile",
                  new=AsyncMock(return_value=(None, _plan([session])))),
            patch(f"{mod}.GarminClient"),
            patch(f"{mod}.WeeklyPlanRepository"),
            patch(f"{mod}.push_session",
                  return_value={"ok": ok, "workout_id": 2}),
            patch(f"{mod}.remove_session") as remove,
        ):

            _run(push_one_off("x", date(2026, 8, 2)))

        assert remove.call_count == removed
        assert session.garmin["workout_id"] == (2 if ok else 1)
