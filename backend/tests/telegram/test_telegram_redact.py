import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.infrastructure.integrations.telegram.telegram_redact import (
    redact,
    scrubbed,
)
from app.infrastructure.integrations.telegram.telegram_service import (
    TelegramService,
)

TOKEN = "123456789:AAEfakeTOKEN_abc-xyz"

URL = f"https://api.telegram.org/bot{TOKEN}/sendMessage"


def _status_error(code: int) -> httpx.HTTPStatusError:

    request = httpx.Request("POST", URL)
    response = httpx.Response(code, request=request, text="{}")
    return httpx.HTTPStatusError(
        f"Client error '{code}' for url '{URL}'",
        request=request,
        response=response,
    )


def test_redact_hides_token():

    assert redact(URL) == "https://api.telegram.org/bot<TOKEN>/sendMessage"
    assert redact("sem token aqui") == "sem token aqui"


def test_scrubbed_keeps_type_and_status():

    clean = scrubbed(_status_error(400))

    assert isinstance(clean, httpx.HTTPStatusError)
    assert clean.response.status_code == 400
    assert TOKEN not in str(clean)
    assert "bot<TOKEN>" in str(clean)


def test_scrubbed_transport_error():

    error = httpx.ConnectError(f"falhou {URL}", request=httpx.Request("GET", URL))

    clean = scrubbed(error)

    assert isinstance(clean, httpx.ConnectError)
    assert TOKEN not in str(clean)


def test_send_message_error_has_no_token():

    response = MagicMock()
    response.status_code = 400
    response.text = '{"ok":false}'
    response.raise_for_status.side_effect = _status_error(400)

    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.post = AsyncMock(return_value=response)

    module = "app.infrastructure.integrations.telegram.telegram_service"

    with patch(f"{module}.httpx.AsyncClient", return_value=client):

        with pytest.raises(httpx.HTTPStatusError) as info:

            asyncio.run(TelegramService.send_message(chat_id="1", message="oi"))

    assert TOKEN not in str(info.value)
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__ is True
