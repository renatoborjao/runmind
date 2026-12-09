"""Forma da mensagem do atleta: resposta curta a uma oferta ("sim", "manda pro
relógio") × CONVERSA (pergunta ou texto longo). Os atalhos determinísticos de
oferta são pra resposta curta; conversa vai pro coach responder. Usado também
pelo vigia de mensagens engolidas ([[SwallowedMessageAudit]])."""

# acima disto é conversa, não comando
CONVERSATION_MIN_WORDS = 13

# pergunta curta ("manda pro relógio?") ainda é pedido; a partir disto é conversa
QUESTION_MIN_WORDS = 6


def is_conversational(text: str | None) -> bool:

    words = len((text or "").split())

    if words >= CONVERSATION_MIN_WORDS:

        return True

    return "?" in (text or "") and words >= QUESTION_MIN_WORDS
