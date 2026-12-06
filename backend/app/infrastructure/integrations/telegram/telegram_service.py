import asyncio

import httpx

from app.core.config import get_settings
from app.infrastructure.integrations.telegram.telegram_redact import scrubbed
from app.infrastructure.integrations.telegram.telegram_text import (
    to_plain_text,
)

# Uma resposta que engasga no ENVIO não pode virar silêncio (a reativa não
# tem reentrega, diferente da proativa) — ver [[feedback_conversa_viva]]. Um
# blip de rede / 5xx / 429 é transitório: repetimos com recuo. 4xx (fora do
# 429), tipo chat_id inválido, é pedido malformado: repetir não conserta.
_SEND_MAX_ATTEMPTS = 3

_SEND_BACKOFF_SECONDS = 2

# teto do Telegram é 4096; folga pra não brigar com contagem de emoji
TELEGRAM_MAX_CHARS = 4000


def split_for_telegram(text: str, limit: int = TELEGRAM_MAX_CHARS) -> list[str]:
    """Parte o texto em pedaços de até `limit` chars, cortando de preferência
    em parágrafo (linha em branco), depois em quebra de linha, depois em
    espaço; só corta no meio da palavra se não houver outro jeito."""

    parts: list[str] = []

    rest = text.strip()

    while len(rest) > limit:

        window = rest[:limit]

        cut = -1

        for sep in ("\n\n", "\n", " "):

            cut = window.rfind(sep)

            if cut > limit // 3:

                break

        if cut <= 0:

            cut = limit

        parts.append(rest[:cut].rstrip())

        rest = rest[cut:].lstrip()

    if rest:

        parts.append(rest)

    return parts or [""]


class TelegramService:

    @staticmethod
    async def _call(
        endpoint: str,
        *,
        timeout: int,
        label: str,
        **post_kwargs,
    ):
        """POST na API do Telegram com retry em falha TRANSITÓRIA (rede,
        timeout, 5xx, 429). 4xx não-429 sobe na hora — retry não conserta
        pedido inválido. Só levanta depois de esgotar as tentativas."""

        settings = get_settings()

        url = (
            f"https://api.telegram.org/bot"
            f"{settings.telegram_bot_token}/{endpoint}"
        )

        last_exc: Exception | None = None

        for attempt in range(1, _SEND_MAX_ATTEMPTS + 1):

            try:

                async with httpx.AsyncClient(timeout=timeout) as client:

                    response = await client.post(url, **post_kwargs)

                print(f"==== {label} ====")
                print("STATUS:", response.status_code, f"(tentativa {attempt})")
                print(response.text[:300])
                print("==================")

                response.raise_for_status()

                return response.json()

            except httpx.HTTPStatusError as e:

                status = e.response.status_code

                # 4xx (menos 429) = pedido inválido: repetir não ajuda
                if 400 <= status < 500 and status != 429:

                    # sem o token na mensagem (ela vai pro log)
                    raise scrubbed(e) from None

                last_exc = e

            except httpx.HTTPError as e:   # rede / timeout / transporte

                last_exc = e

            if attempt < _SEND_MAX_ATTEMPTS:

                await asyncio.sleep(_SEND_BACKOFF_SECONDS * attempt)

        # esgotou as tentativas — deixa o chamador decidir
        raise scrubbed(last_exc) from None

    @staticmethod
    async def send_message(
        chat_id: str,
        message: str,
    ):

        # Telegram não renderiza o markdown do Gemini sem parse_mode;
        # normalizamos para texto limpo (sem "**", bullets viram "•").
        message = to_plain_text(message)

        # Telegram recusa texto acima de 4096 chars ("message is too long",
        # 400): o plano da semana de 06/12 passou disso e não saiu. Partimos
        # em pedaços pelos parágrafos e mandamos em sequência.
        result = None

        for part in split_for_telegram(message):

            result = await TelegramService._call(
                "sendMessage",
                timeout=30,
                label="TELEGRAM",
                json={
                    "chat_id": chat_id,
                    "text": part,
                },
            )

        return result

    @staticmethod
    async def send_voice(
        chat_id: str,
        audio: bytes,
        caption: str = "",
    ):
        """Manda uma nota de voz (bolha de áudio, não 'arquivo de música').
        `audio` precisa ser OGG/OPUS — o SpeechSynthesizer entrega assim."""

        data = {"chat_id": chat_id}

        if caption:

            # legenda do Telegram tem teto de 1024 chars
            data["caption"] = to_plain_text(caption)[:1024]

        files = {"voice": ("coach.ogg", audio, "audio/ogg")}

        return await TelegramService._call(
            "sendVoice",
            timeout=60,
            label="TELEGRAM VOICE",
            data=data,
            files=files,
        )
