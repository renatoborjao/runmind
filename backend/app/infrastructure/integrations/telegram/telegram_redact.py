"""Esconde o token do bot em mensagens de erro.

A URL da API do Telegram leva o token (`/bot<id>:<segredo>/...`) e o httpx
copia a URL inteira na mensagem do erro, que acaba no log do servidor. Aqui
trocamos o token por `bot<TOKEN>` antes de o erro subir."""

import re

import httpx

_TOKEN_RE = re.compile(r"bot\d+:[A-Za-z0-9_-]+")

MASK = "bot<TOKEN>"


def redact(text: str) -> str:

    return _TOKEN_RE.sub(MASK, text)


def scrubbed(error: httpx.HTTPError) -> httpx.HTTPError:
    """Devolve um erro do MESMO tipo com a mensagem sem o token. Quem chama
    faz `raise scrubbed(e) from None`, pra o erro original (com a URL crua)
    não aparecer encadeado no traceback."""

    message = redact(str(error))

    try:

        if isinstance(error, httpx.HTTPStatusError):

            return httpx.HTTPStatusError(
                message, request=error.request, response=error.response,
            )

        if isinstance(error, httpx.RequestError):

            return type(error)(message, request=error.request)

    except Exception:

        pass

    return httpx.HTTPError(message)
