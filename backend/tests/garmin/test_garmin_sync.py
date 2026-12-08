import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.application.garmin.garmin_sync import GarminSync

MODULE = "app.application.garmin.garmin_sync"


def _runner(external_coach=False):

    # o fluxo usa runner.name e runner.external_coach
    return SimpleNamespace(name="Renato", external_coach=external_coach)


def _handle(text, *, pending, connected, push_results=None,
            external_coach=False):

    with (
        patch(f"{MODULE}.GarminOfferStore") as store,
        patch(f"{MODULE}.GarminClient") as client,
        patch(
            f"{MODULE}.push_current_plan", new_callable=AsyncMock
        ) as push,
    ):

        store.is_pending.return_value = pending
        client.is_connected.return_value = connected
        push.return_value = (None, None, push_results or [])

        reply = asyncio.run(
            GarminSync.handle_reply(
                "renato2", _runner(external_coach), text
            )
        )

        return reply, store, push


_OK_LONGAO = [
    {"ok": True, "day": "Saturday", "date": "2026-07-18", "workout": "Longão"},
]


def test_sim_with_pending_offer_pushes():

    reply, store, push = _handle(
        "sim", pending=True, connected=True, push_results=_OK_LONGAO
    )

    push.assert_awaited_once()
    store.clear.assert_called_once()
    assert "Garmin" in reply
    assert "Longão" in reply


def test_sim_without_pending_does_nothing():
    """Sem oferta ativa, um 'sim' solto não sincroniza (evita falso positivo)."""

    reply, _, push = _handle("sim", pending=False, connected=True)

    assert reply is None
    push.assert_not_awaited()


def test_explicit_request_pushes_even_without_offer():

    reply, _, push = _handle(
        "manda pro meu garmin", pending=False, connected=True,
        push_results=_OK_LONGAO,
    )

    push.assert_awaited_once()
    assert "Garmin" in reply


def test_decline_clears_offer_without_pushing():

    reply, store, push = _handle("agora nao", pending=True, connected=True)

    push.assert_not_awaited()
    store.clear.assert_called_once()
    assert "mudar de ideia" in reply.lower()


def test_ambiguous_reply_with_pending_defers_to_gemini():
    """Oferta pendente + resposta que não é claramente sim/não -> None
    (deixa a conversa normal seguir)."""

    reply, _, push = _handle(
        "como foi meu treino de ontem?", pending=True, connected=True
    )

    assert reply is None
    push.assert_not_awaited()


def test_external_coach_athlete_is_not_pushed():
    """Atleta com treinador externo já recebe treinos pela ferramenta do
    treinador — nem o SIM nem o pedido explícito disparam push."""

    reply, _, push = _handle(
        "manda pro garmin", pending=True, connected=True,
        external_coach=True,
    )

    assert reply is None
    push.assert_not_awaited()


def test_should_offer_false_for_external_coach():

    from types import SimpleNamespace
    from unittest.mock import patch

    with patch(f"{MODULE}.GarminClient") as client:

        client.is_connected.return_value = True

        external = SimpleNamespace(name="Mauricio", external_coach=True)
        runmind = SimpleNamespace(name="Renato", external_coach=False)

        assert GarminSync.should_offer("mauricio", external) is False
        assert GarminSync.should_offer("renato2", runmind) is True


def test_push_with_no_successful_sessions_reports_problem():

    reply, _, push = _handle(
        "sim", pending=True, connected=True,
        push_results=[{"ok": False, "error": "boom", "day": "Sat",
                       "date": "x", "workout": "Longão"}],
    )

    push.assert_awaited_once()
    assert "nao consegui" in reply.lower() or "não consegui" in reply.lower()


def test_talk_about_workout_mentioning_watch_is_not_a_push():
    """Renato 08/12: conversa sobre o treino com "manda" e "relógio" longe um
    do outro virou push pro Garmin e a pergunta ficou sem resposta."""

    reply, _, push = _handle(
        "Chefe, em relação ao treino de hj...voce me manda tiro de 1minuto e "
        "quer q eu crave em 6? Eh dificil...O pace do relógio atualiza mas n "
        "eh real time n",
        pending=False, connected=True, push_results=_OK_LONGAO,
    )

    assert reply is None
    push.assert_not_awaited()


def test_watch_complaint_is_not_a_push():

    for text in (
        "o relogio manda o pace atrasado",
        "o garmin nao mostra o pace que eu quero",
    ):
        reply, _, push = _handle(
            text, pending=False, connected=True, push_results=_OK_LONGAO,
        )
        assert reply is None, text
        push.assert_not_awaited()


def test_explicit_request_variants_still_push():

    for text in (
        "manda os treinos pro relógio",
        "pode mandar pro meu Garmin?",
        "sincroniza o garmin",
        "coloca a semana no meu relógio por favor",
        "quero no relogio",
        "garmin, manda ai",
    ):
        reply, _, push = _handle(
            text, pending=False, connected=True, push_results=_OK_LONGAO,
        )
        push.assert_awaited_once()
        assert "Garmin" in reply, text
