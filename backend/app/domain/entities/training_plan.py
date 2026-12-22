from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from app.domain.entities.planned_session import PlannedSession

_WEEKDAY_INDEX = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}


@dataclass(slots=True)
class TrainingPlan:
    """
    Plano completo de treinamento.

    Nesta versão representa uma única semana de treino.
    """

    athlete_name: str

    objective: str

    phase: str

    weekly_volume: float

    running_days: list[str]

    week_start: date

    sessions: list[PlannedSession] = field(
        default_factory=list
    )

    # "runmind" = gerado pelo sistema; "externo" = plano de treinador
    # humano enviado pelo corredor (nunca ajustado automaticamente)
    source: str = "runmind"

    # semana de corte (deload) do ciclo 3:1 — volume reduzido pra assimilar
    is_deload: bool = False

    # POR QUE esta semana é mais leve, nas palavras do coach e COM OS NÚMEROS do
    # atleta ("fez 47, 32, 39 e 43 km..."). Fica guardado com o plano: o sinal de
    # carga que motivou a descarga some no dia seguinte, e sem isto nem o atleta
    # nem o chat sabem explicar (Maurício, 19/10: -40% sem explicação).
    deload_why: str | None = None

    # a IA revisora já passou por este plano (marca alertas de realidade
    # nas sessões); evita reprocessar a mesma semana a cada entrega
    reviewed: bool = False

    # Objetivo/foco da semana narrado pela IA-treinadora (ex.: "ganhar
    # velocidade rumo ao sub-50 sem inflar volume").
    weekly_objective: str = ""

    # BLOCO (mesociclo) que ESTE plano abriu ou redefiniu: {"start": ISO,
    # "weeks": N, "focus": str, "weeks_plan": [papel de cada semana]}. As
    # semanas seguintes acham o bloco ativo no histórico. None = seguiu o bloco
    # já aberto (ou nenhum).
    block: dict | None = None

    # "semana 2 de 4 — foco" (pro atleta ver o arco, na mensagem do plano)
    block_label: str | None = None

    # proposta do coach de UM dia a mais (nunca adicionado sozinho — o atleta
    # decide no chat). None = sem proposta nesta semana.
    extra_day_note: str | None = None

    # A ROTA semana a semana que o coach tinha à frente ao montar este plano (as próximas
    # semanas: fase, faixa de km, longão, dose de qualidade, foco) e, quando a semana fugiu dela
    # (volume fora de ±20%), o MOTIVO em palavras dele. É o que deixa a semana seguinte e a
    # auditoria ver o que ele planejou × o que aconteceu. None = plano antigo / sem rota.
    route: dict | None = None
    route_note: str | None = None

    # o que o coach leu do atleta antes de montar a semana (plano com profundidade)
    diagnosis: str | None = None

    # Quando este plano foi gerado pela primeira vez (ISO datetime). É o marco
    # de "a partir de quando as sessões existiram pro atleta": um plano montado
    # no meio da semana (atleta que entrou na quinta) NÃO pode cobrar a segunda
    # que já passou — ela nunca foi prescrita a ele. Sem isso, todo atleta novo
    # levava furo-fantasma nos dias anteriores à entrada. None = legado (sem
    # marco; a aderência não aplica piso). Ver AdherenceAnalyzer.
    generated_at: str | None = None

    def generated_on(self) -> date | None:
        """Data (calendário) em que o plano foi gerado, ou None se legado.
        Aceita datetime ISO completo ou data pura; devolve None se não parsear
        (defensivo — nunca inventa um piso a partir de lixo)."""

        if not self.generated_at:

            return None

        try:

            return datetime.fromisoformat(self.generated_at).date()

        except ValueError:

            try:

                return date.fromisoformat(self.generated_at[:10])

            except ValueError:

                return None

    def session_date(
        self,
        session: PlannedSession,
    ) -> date:
        """
        Data real (calendário) de uma sessão, a partir do dia da
        semana (ex: "Monday") e da segunda-feira desta semana
        (`week_start`).
        """

        offset = _WEEKDAY_INDEX.get(
            session.day.lower(),
            0,
        )

        return self.week_start + timedelta(days=offset)

    def find_best_session(
        self,
        executed_distance: float,
    ) -> PlannedSession | None:
        """
        Mantido para compatibilidade com a versão atual.
        """

        if not self.sessions:

            return None

        return min(

            self.sessions,

            key=lambda session: abs(

                (session.planned_distance_km or 0)

                - executed_distance

            ),

        )

    def next_session_after(
        self,
        reference: date,
        done_days: set[str] | None = None,
    ) -> PlannedSession | None:
        """
        Próxima sessão do plano com data estritamente posterior à
        referência. `done_days` (dias já cumpridos, mesmo fora de ordem)
        são pulados — quem já fez o longão de sábado na quinta não recebe
        "sábado" como próximo treino.
        """

        done = {day.lower() for day in (done_days or set())}

        upcoming = sorted(
            self.sessions,
            key=lambda session: self.session_date(session),
        )

        for session in upcoming:

            if (
                self.session_date(session) > reference
                and session.day.lower() not in done
            ):

                return session

        return None

    def find_session_by_day(
        self,
        day: str,
    ) -> PlannedSession | None:
        """
        Retorna o treino planejado para o dia da semana.
        """

        for session in self.sessions:

            if session.day.lower() == day.lower():

                return session

        return None
