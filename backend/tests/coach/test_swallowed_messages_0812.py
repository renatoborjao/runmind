"""Mensagem de conversa não fica só no atalho (Renato 08/12) + vigia diário."""

from datetime import UTC, datetime, timedelta

from app.application.coach.conversation.message_shape import is_conversational
from app.application.monitoring.swallowed_message_audit import find, render

NOW = datetime(2026, 12, 8, 12, tzinfo=UTC)

TODAY_MSG = (
    "Chefe, em relação ao treino de hj...voce me manda tiro de 1minuto e quer q eu "
    "crave em 6? Eh dificil...O pace do relógio atualiza mas n eh real time n"
)


def test_short_replies_are_not_conversation():

    for text in ("sim", "manda pro relógio", "pode mandar pro meu Garmin?",
                 "prefiro sem áudio", "/app", "7"):
        assert not is_conversational(text), text


def test_questions_and_long_texts_are_conversation():

    assert is_conversational(TODAY_MSG)
    assert is_conversational("o que você acha do treino de quinta?")
    assert is_conversational(
        "hoje foi puxado, dormi pouco e a perna ficou pesada desde o começo do treino"
    )


def _turns(source, text=TODAY_MSG, hours_ago=1):

    at = (NOW - timedelta(hours=hours_ago)).isoformat()

    return [
        {"role": "user", "text": text, "timestamp": at},
        {"role": "assistant", "text": "Pronto, mandei pro seu Garmin", "timestamp": at,
         "source": source},
    ]


def test_conversation_answered_by_shortcut_is_flagged():

    found = find("renato2", _turns("atalho"), NOW - timedelta(hours=24))

    assert len(found) == 1
    assert "1 mensagem" in render(found, 24)


def test_coach_answer_short_reply_old_or_untagged_are_ignored():

    since = NOW - timedelta(hours=24)

    assert find("x", _turns("coach"), since) == []
    assert find("x", _turns("atalho", text="sim"), since) == []
    assert find("x", _turns("atalho", hours_ago=30), since) == []
    assert find("x", _turns(None), since) == []


def test_render_empty():

    assert "Nenhuma" in render([], 24)
