import json
from datetime import UTC, datetime
from pathlib import Path

from app.infrastructure.persistence.permanent_archive import PermanentArchive

MAX_TURNS_PERSISTED = 200


class ConversationRepository:

    def __init__(self):

        self.storage = (
            Path(__file__)
            .resolve()
            .parents[3]
            / "storage"
            / "conversations"
        )

        self.storage.mkdir(
            parents=True,
            exist_ok=True,
        )

    def load(
        self,
        profile: str,
    ) -> list[dict]:

        file = self.storage / f"{profile}.json"

        if not file.exists():

            return []

        with open(
            file,
            encoding="utf-8",
        ) as f:

            return json.load(f)

    def append_turn(
        self,
        profile: str,
        role: str,
        text: str,
        display_text: str | None = None,
        attachment: dict | None = None,
        source: str | None = None,
    ) -> None:
        """`source` (só na resposta): "coach" ou "atalho" — quem respondeu.
        `text` é o que o coach LÊ (vai pro contexto da IA — p.ex. a descrição
        da foto). `display_text` é o que o app MOSTRA no balão quando difere
        (a legenda que o atleta escreveu); `attachment` liga a mídia do turno
        (ex.: {"type": "image", "id": ...} em ChatMediaStore)."""

        turns = self.load(profile)

        turn = {
            "role": role,
            "text": text,
            "timestamp": datetime.now(
                UTC,
            ).isoformat(),
        }

        if display_text is not None:

            turn["display_text"] = display_text

        if attachment:

            turn["attachment"] = attachment

        if source:

            turn["source"] = source

        turns.append(turn)

        # o que sai da janela vai pro arquivo permanente (nada se perde)
        turns = PermanentArchive.trim_list(
            self.storage, "conversations", profile, turns, MAX_TURNS_PERSISTED,
            reason="saiu da janela de turnos",
        )

        file = self.storage / f"{profile}.json"

        with open(
            file,
            "w",
            encoding="utf-8",
        ) as f:

            json.dump(
                turns,
                f,
                ensure_ascii=False,
                indent=2,
            )

    def recent_turns(
        self,
        profile: str,
        limit: int = 20,
    ) -> list[dict]:

        return self.load(profile)[-limit:]

    # ==========================================================
    # Resumo corrido (turnos fora da janela recente)
    # ==========================================================

    def load_summary(
        self,
        profile: str,
    ) -> dict:

        file = self.storage / f"{profile}_summary.json"

        if not file.exists():

            return {"summary": "", "covered_until": ""}

        with open(
            file,
            encoding="utf-8",
        ) as f:

            return json.load(f)

    def save_summary(
        self,
        profile: str,
        summary: str,
        covered_until: str,
    ) -> None:

        file = self.storage / f"{profile}_summary.json"

        with open(
            file,
            "w",
            encoding="utf-8",
        ) as f:

            json.dump(
                {
                    "summary": summary,
                    "covered_until": covered_until,
                },
                f,
                ensure_ascii=False,
                indent=2,
            )
