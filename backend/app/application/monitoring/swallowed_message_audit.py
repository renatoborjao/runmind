"""VIGIA DE MENSAGEM ENGOLIDA — SEM IA, só leitura. Acha mensagem de CONVERSA do atleta (pergunta
ou texto longo, ver [[is_conversational]]) que recebeu RESPOSTA PRONTA (atalho) em vez do coach.
Foi assim que "você me manda tiro de 1 min… o pace do relógio não é real time" virou "Pronto,
mandei pro seu Garmin" sem resposta (Renato 08/12): o dono só viu porque era ele o atleta.

A resposta salva traz `source` ("coach" | "atalho", gravado por CoachConversationEvent). Turno
antigo, sem `source`, não entra (não dá pra saber quem respondeu). Roda no relatório diário
(ops/daily_report.sh → ~/ops/reports/engolidas_AAAA-MM-DD.txt) e avisa o dono no Telegram só com
a CONTAGEM. Dado de atleta fica na VM: ler na tela com `bash ops/relatorio_vm.sh engolidas`.

    python -m app.application.monitoring.swallowed_message_audit            # últimas 24 h
    python -m app.application.monitoring.swallowed_message_audit --horas 72
    python -m app.application.monitoring.swallowed_message_audit --contagem # só o número"""

import argparse
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.application.coach.conversation.message_shape import is_conversational

DEFAULT_HOURS = 24

# trecho que entra no relatório (o dono reconhece a conversa; o resto está na VM)
EXCERPT_CHARS = 160


@dataclass(frozen=True)
class Swallowed:
    profile: str
    at: str
    asked: str
    answered: str


def _excerpt(text: str) -> str:

    flat = " ".join((text or "").split())

    return flat if len(flat) <= EXCERPT_CHARS else flat[: EXCERPT_CHARS - 1] + "…"


def find(profile: str, turns: list[dict], since: datetime) -> list[Swallowed]:
    """Pares (fala do atleta → resposta) em que a fala é conversa e a resposta foi atalho."""

    found = []

    for asked, answered in zip(turns, turns[1:]):

        if asked.get("role") != "user" or answered.get("role") != "assistant":

            continue

        if answered.get("source") != "atalho":

            continue

        try:

            when = datetime.fromisoformat(answered.get("timestamp", ""))

        except ValueError:

            continue

        if when.tzinfo is None:

            when = when.replace(tzinfo=UTC)

        if when < since or not is_conversational(asked.get("text")):

            continue

        found.append(
            Swallowed(
                profile=profile,
                at=when.isoformat(timespec="minutes"),
                asked=_excerpt(asked.get("text", "")),
                answered=_excerpt(answered.get("text", "")),
            )
        )

    return found


def render(items: list[Swallowed], hours: int) -> str:

    if not items:

        return f"Nenhuma mensagem de conversa caiu em resposta pronta nas últimas {hours} h."

    lines = [
        f"{len(items)} mensagem(ns) de conversa respondida(s) por ATALHO nas últimas {hours} h "
        "(o coach não respondeu):",
        "",
    ]

    for item in items:

        lines += [
            f"[{item.profile}] {item.at}",
            f"  atleta: {item.asked}",
            f"  atalho: {item.answered}",
            "",
        ]

    return "\n".join(lines).rstrip()


def collect(storage: Path, hours: int, now: datetime | None = None) -> list[Swallowed]:

    since = (now or datetime.now(UTC)) - timedelta(hours=hours)

    items: list[Swallowed] = []

    for file in sorted((storage / "conversations").glob("*.json")):

        if file.stem.endswith("_summary"):

            continue

        try:

            turns = json.loads(file.read_text(encoding="utf-8"))

        except (OSError, ValueError):

            continue

        if isinstance(turns, list):

            items += find(file.stem, turns, since)

    return items


def main() -> None:

    parser = argparse.ArgumentParser()
    parser.add_argument("--horas", type=int, default=DEFAULT_HOURS)
    parser.add_argument("--contagem", action="store_true")
    args = parser.parse_args()

    from app.infrastructure.persistence.conversation_repository import (
        ConversationRepository,
    )

    items = collect(ConversationRepository().storage.parent, args.horas)

    print(len(items) if args.contagem else render(items, args.horas))


if __name__ == "__main__":

    main()
