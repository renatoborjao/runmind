"""Retrato ÚNICO "como você está" — o panorama que junta os eixos irmãos (corpo
& carga + forma) num raio-x só, coroado pela SÍNTESE cruzada.

Determinístico de ponta a ponta (sem IA, sem custo): o valor não está em narrar
bonito — pra isso existem as leituras avulsas (a do corpo é narrada pela IA no
on-demand; a evolução tem o seu writer detalhado) — está em CRUZAR os eixos num
único olhar. Aqui o retrato é crisp e consistente; a síntese vem do
[[StatePortraitSynthesizer]]. Degrada com elegância: mostra só os eixos com
lastro. None quando não há NADA pra dizer. Ver [[project_ideias_produto]] #21."""

from app.application.coach.intelligence.state_portrait_synthesizer import (
    StatePortraitSynthesizer,
)
from app.application.coach.writer.fitness_evolution_writer import (
    FitnessEvolutionWriter,
)
from app.application.coach.writer.health_snapshot_formatter import (
    HealthSnapshotFormatter,
)
from app.domain.entities.body_reading import (
    BODY_ABSORBING,
    BODY_BALANCED,
    BODY_BUILDING,
    BODY_FRESH,
    BODY_RECOVERY_FLAG,
    BODY_STRAINED,
    BodyReading,
)
from app.domain.entities.fitness_evolution import (
    EVO_DECLINING,
    EVO_IMPROVING,
    EVO_STABLE,
    FitnessEvolution,
)

_BODY_ONELINER = {
    BODY_FRESH: "descansado, com espaço pra puxar",
    BODY_BALANCED: "carga e recuperação em equilíbrio",
    BODY_ABSORBING: "absorvendo bem o aumento de treino",
    BODY_RECOVERY_FLAG: "recuperação deu uma caída",
    BODY_STRAINED: "pedindo freio (carga alta, recuperação caindo)",
    BODY_BUILDING: "ainda juntando histórico de carga",
}

_LIMITER_SHORT = {
    "sono": "sono",
    "fc_repouso": "FC de repouso",
    "stress": "stress",
}


class StatePortraitWriter:

    @staticmethod
    def write(
        reading: BodyReading,
        evolution: FitnessEvolution,
        runner_name: str,
        worsening: bool | None = None,
    ) -> str | None:
        """Retrato unificado. None quando NENHUM eixo tem leitura (o chamador
        decide o fallback / não envia)."""

        corpo_has = reading.recovery.has_data

        forma_has = evolution.has_data or evolution.stale

        if not corpo_has and not forma_has:

            return None

        state, conduct = StatePortraitSynthesizer.synthesize(
            reading, evolution, worsening,
        )

        from app.application.coach.writer.coach_persona import first_name

        lines = [
            f"📷 Como você está, {first_name(runner_name) or runner_name}",
            "",
            state,
        ]

        corpo = StatePortraitWriter._corpo_section(reading)

        if corpo:

            lines.extend(["", *corpo])

        forma = StatePortraitWriter._forma_section(evolution)

        if forma:

            lines.extend(["", *forma])

        lines.extend(["", conduct])

        return "\n".join(lines)

    # menos que isto dos treinos da semana feitos = a semana não sustenta "pronto pra progredir"
    _LOW_ADHERENCE = 0.5

    @staticmethod
    def with_week_reality(state: str, week_adherence: dict | None) -> str:
        """A síntese corpo × forma fala de PROGREDIR ("janela ideal", "empurrão"); com menos da
        metade dos treinos da semana feitos isso contradiz a semana que o atleta acabou de ler
        (Fernanda e Hélio 15/11: 1 de 3 treinos e "a janela ideal pra progredir"). Aí troca
        pela verdade: o corpo dá espaço, o que falta é a constância."""

        if not week_adherence:

            return state

        planned = week_adherence.get("planned") or 0

        done = week_adherence.get("done") or 0

        if planned <= 0 or done / planned >= StatePortraitWriter._LOW_ADHERENCE:

            return state

        if not any(key in state for key in ("progredir", "empurrão")):

            return state

        return (
            f"Corpo e forma dão espaço pra evoluir, mas a semana teve {done} de {planned} "
            "treinos — o que vai fazer diferença agora é a constância, não puxar mais."
        )

    # a reta final da prova: daqui pra dentro o retrato não fala em progredir
    _TAPER_DAYS = 14

    # aderência das últimas semanas abaixo disto = "empurrão" ainda não é o passo
    _LOW_RECENT_RATE = 0.75

    @staticmethod
    def _talks_progress(state: str) -> bool:

        return any(key in state for key in ("progredir", "empurrão"))

    @staticmethod
    def with_context(
        state: str,
        *,
        days_to_race: int | None = None,
        recent_rate: float | None = None,
        limiter: str | None = None,
    ) -> str:
        """A síntese corpo × forma é uma matriz fixa que não sabe da prova, da constância das
        últimas semanas nem do sono — e o texto do resumo (IA) sabe. Dizia "a janela ideal pra
        progredir" a 7 dias da prova com FC de repouso alta e sono curto, enquanto o texto
        pedia poupar (Leonardo 13/12); e "pronto pra um empurrão" pra quem fez 5 de 12 treinos
        nas últimas 4 semanas (Fernanda 13/12). Só troca a frase de PROGREDIR."""

        if not StatePortraitWriter._talks_progress(state):

            return state

        if days_to_race is not None and 0 <= days_to_race <= StatePortraitWriter._TAPER_DAYS:

            return (
                "Reta final da prova: a forma já está construída — o que conta agora é "
                "chegar descansado e afiado, não ganhar mais."
            )

        if recent_rate is not None and recent_rate < StatePortraitWriter._LOW_RECENT_RATE:

            return (
                "Corpo e forma dão espaço, mas as últimas semanas tiveram treinos ficando "
                "pra trás — antes de puxar mais, o passo é repetir semanas inteiras."
            )

        label = _LIMITER_SHORT.get(limiter or "")

        if label:

            return (
                f"Corpo e forma dão espaço, mas o {label} está pedindo atenção — "
                "recuperar bem vem antes de puxar mais."
            )

        return state

    @staticmethod
    def _body_oneliner(reading: BodyReading) -> str:
        """"descansado, com espaço pra puxar · atenção ao sono" se contradizia na mesma
        linha: com um limitador, a carga está leve, mas puxar não é o recado."""

        limiter = _LIMITER_SHORT.get(reading.limiter or "")

        if limiter and reading.body_state == BODY_FRESH:

            return f"carga leve, mas atenção ao {limiter}"

        oneliner = _BODY_ONELINER.get(reading.body_state, "seguimos acompanhando")

        if limiter:

            oneliner += f" · atenção ao {limiter}"

        return oneliner

    @staticmethod
    def write_compact(
        reading: BodyReading,
        evolution: FitnessEvolution,
        worsening: bool | None = None,
        week_adherence: dict | None = None,
        days_to_race: int | None = None,
        recent_rate: float | None = None,
    ) -> str | None:
        """O retrato CONDENSADO pra dentro do resumo de domingo: a síntese + uma
        linha do corpo (com o aviso do limitador, ex.: sono) + a forma. Sem o
        painel de números de recuperação e sem a conduta (o plano das 20h já
        traz o próximo passo) — o retrato completo segue em "como estou?" e na aba
        Corpo do app. None quando nenhum eixo tem lastro."""

        corpo_has = reading.recovery.has_data

        forma_has = evolution.has_data or evolution.stale

        if not corpo_has and not forma_has:

            return None

        state, _conduct = StatePortraitSynthesizer.synthesize(
            reading, evolution, worsening,
        )

        state = StatePortraitWriter.with_week_reality(state, week_adherence)

        state = StatePortraitWriter.with_context(
            state,
            days_to_race=days_to_race,
            recent_rate=recent_rate,
            limiter=reading.limiter if corpo_has else None,
        )

        lines = ["📷 Como você está", state]

        if corpo_has:

            lines.append(f"💪 Corpo: {StatePortraitWriter._body_oneliner(reading)}")

        forma = StatePortraitWriter._forma_section(evolution)

        if forma:

            lines.extend(forma)

        return "\n".join(lines)

    # ------------------------------------------------------------------

    @staticmethod
    def _corpo_section(reading: BodyReading) -> list[str] | None:
        """Bloco do corpo & carga: um resumo em uma linha + o painel factual de
        recuperação (números do Garmin). Só quando há recuperação de verdade."""

        if not reading.recovery.has_data:

            return None

        out = [f"💪 Corpo: {StatePortraitWriter._body_oneliner(reading)}"]

        panel = HealthSnapshotFormatter.panel(reading.recovery)

        if panel:

            out.append(panel)

        return out

    @staticmethod
    def _forma_section(evolution: FitnessEvolution) -> list[str] | None:
        """Bloco da forma: direção em uma linha + a tradução sentível do EF.
        Honesto quando o dado é velho (sem leitura fresca)."""

        oneliner = StatePortraitWriter._forma_oneliner(evolution)

        if oneliner is None:

            return None

        out = [f"📈 Forma: {oneliner}"]

        # dado velho não ganha tradução tangível (seria número antigo)
        if not evolution.stale:

            tangible = FitnessEvolutionWriter.tangible(evolution)

            if tangible:

                out.append(f"   ↳ {tangible}")

        return out

    @staticmethod
    def _forma_oneliner(evolution: FitnessEvolution) -> str | None:

        if evolution.stale:

            days = evolution.days_since_last_run

            gap = f"faz {days} dias sem correr" if days else "faz um tempo sem correr"

            return f"sem leitura fresca ({gap})"

        if not evolution.has_data:

            return None

        if FitnessEvolutionWriter.hr_up_at_same_pace(evolution):

            return "estável no geral, mas a FC subiu no mesmo pace ⚠️"

        return {
            EVO_IMPROVING: "subindo 📈",
            EVO_DECLINING: "recuou um pouco 📉",
            EVO_STABLE: "estável ➡️",
        }.get(evolution.direction, "estável ➡️")
