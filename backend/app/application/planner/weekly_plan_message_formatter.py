import re
from datetime import date

from app.application.coach.writer.labels import plan_workout_label
from app.core.clock import today_local
from app.core.weekdays import weekday_label
from app.domain.entities.training_plan import TrainingPlan

# emoji por intensidade do treino
TYPE_EMOJI = {
    "RECOVERY": "⚪",
    "EASY": "🟢",
    "PROGRESSION": "🟡",
    "FARTLEK": "🟣",
    "TEMPO": "🟠",
    "VO2": "🔴",
    "LONG_RUN": "🔵",
    "WALK": "🚶",
    "RUN_WALK": "🔁",
}

# nome da fase do ciclo em pt-BR (ancorada na prova)
PHASE_LABELS = {
    "BASE": "Base",
    "BUILD": "Construção",
    "PEAK": "Pico",
    "TAPER": "Polimento",
}


class WeeklyPlanMessageFormatter:

    @staticmethod
    def format(
        runner_name: str,
        plan: TrainingPlan,
        profile: str | None = None,
    ) -> str:
        """Plano completo da semana (entrega de domingo). `profile`: quando dado,
        anexa a sugestão de tênis do coach em cada sessão (silêncio total se o
        atleta não montou o armário). Ver [[ShoeRecommendationService]]."""

        lines = [
            "🏃 Ritmind — Plano da semana",
            "",
            f"Bom domingo, {runner_name}! Aqui está seu plano "
            f"pra semana de {plan.week_start.strftime('%d/%m')}:",
            "",
        ]

        lines.extend(WeeklyPlanMessageFormatter._phase_lines(plan, profile))

        lines.extend(
            WeeklyPlanMessageFormatter.session_lines(plan, profile=profile)
        )

        lines.append("Bora treinar! 💪")

        return "\n".join(lines)

    @staticmethod
    def _map_line(plan: TrainingPlan, profile: str | None) -> str:
        """O MAPA até a prova numa linha (quem tem prova com data): quantas semanas
        faltam e como o ciclo costuma se organizar — calculado na hora, rotulado
        "previsto". Best-effort: sem prova, sem perfil ou falha = sem a linha."""

        try:

            from app.application.coach.planning.race_map import RaceMapBuilder

            return RaceMapBuilder.line(
                RaceMapBuilder.for_profile(profile, plan.week_start)
            )

        except Exception as e:  # noqa: BLE001

            print(f"Mapa até a prova (linha) falhou p/ '{profile}': {e}")

            return ""

    @staticmethod
    def _phase_lines(
        plan: TrainingPlan,
        profile: str | None = None,
    ) -> list[str]:
        """Cabeçalho da periodização: fase do ciclo e aviso de semana de
        corte. Plano externo (treinador) não tem fase do Ritmind."""

        if plan.source == "externo":

            return []

        lines = []

        if plan.weekly_objective:

            lines.append(f"🎯 {plan.weekly_objective}")

        if getattr(plan, "block_label", None):

            lines.append(f"📦 Bloco: {plan.block_label}")

        map_line = WeeklyPlanMessageFormatter._map_line(plan, profile)

        # com o MAPA até a prova, a fase é a dele ("base agora → construção 11/01"):
        # a fase do plano é outra conta e ao lado dele se contradizia (Renato 06/12)
        label = None if map_line else PHASE_LABELS.get(plan.phase)

        if label:

            lines.append(f"📈 Fase: {label}")

        if map_line:

            lines.append(map_line)

        if getattr(plan, "extra_day_note", None):

            lines.append(
                f"💡 {plan.extra_day_note} Se topar, me responde que eu incluo "
                "no plano."
            )

        if plan.is_deload:

            why = (getattr(plan, "deload_why", None) or "").strip()

            lines.append(
                f"🔽 Semana mais leve de propósito — {why}"
                if why
                else (
                    "🔽 Semana de recuperação — volume reduzido de "
                    "propósito pra assimilar a carga."
                )
            )

        if lines:

            lines.append("")

        return lines

    @staticmethod
    def week_plan_message(
        runner_name: str,
        plan: TrainingPlan,
        reference_date: date | None = None,
        done_days: set[str] | None = None,
        profile: str | None = None,
    ) -> str:
        """Plano completo da semana, sob demanda ("qual meu plano?"). Com
        `done_days` (dias cumpridos, validados no histórico do Strava), os
        treinos passados aparecem como ✅ feito ou ❌ não feito. `profile`:
        anexa a sugestão de tênis do coach nas sessões futuras (silêncio sem
        armário)."""

        reference_date = reference_date or today_local()

        if not plan.sessions:

            return (
                f"🏃 {runner_name}, ainda não há um plano montado pra "
                f"esta semana. Assim que fechar, te aviso! 💪"
            )

        lines = [f"🏃 Seu plano da semana, {runner_name}:", ""]

        lines.extend(WeeklyPlanMessageFormatter._phase_lines(plan, profile))

        lines.extend(
            WeeklyPlanMessageFormatter.session_lines(
                plan,
                reference_date,
                done_days=done_days,
                profile=profile,
            )
        )

        return "\n".join(lines).strip()

    @staticmethod
    def next_session_message(
        runner_name: str,
        plan: TrainingPlan,
        reference_date: date | None = None,
        done_days: set[str] | None = None,
        profile: str | None = None,
    ) -> str:
        """Próximo treino (a partir de hoje, incluindo hoje) já com o
        detalhe de execução. Semana concluída vira mensagem de descanso.
        `done_days` pula sessões já cumpridas (mesmo fora de ordem).
        `profile`: quando dado, anexa a sugestão de tênis do treino."""

        reference_date = reference_date or today_local()

        session = WeeklyPlanMessageFormatter._next_session(
            plan,
            reference_date,
            done_days,
        )

        if session is None:

            return (
                f"🏃 {runner_name}, você já fechou os treinos desta "
                f"semana! 🎉\n\nSeu novo plano chega no domingo. "
                f"Aproveite pra descansar. 💪"
            )

        return WeeklyPlanMessageFormatter._single_session_message(
            f"🏃 Seu próximo treino, {runner_name}:",
            plan,
            session,
            profile,
        )

    @staticmethod
    def today_session_message(
        runner_name: str,
        plan: TrainingPlan,
        reference_date: date | None = None,
        greet: bool = True,
        profile: str | None = None,
    ) -> str | None:
        """Treino de HOJE detalhado — ou None se hoje é dia de descanso
        (usado pelo lembrete matinal, que aí não envia nada). Casa pela
        DATA real da sessão, NÃO pelo nome do dia: um plano de outra semana
        (ex.: o da semana que vem, já gerado no domingo) jamais vira "treino
        de hoje" só porque cai no mesmo dia da semana.

        `greet=False` tira o "Bom dia, {nome}!" do cabeçalho: no briefing do
        despertar, quando a leitura de corpo já abriu com "Bom dia!", o treino
        vem logo abaixo e não repete a saudação (dois "bom dia" na mesma
        mensagem). Sozinho (lembrete de 06h, ou treino liderando), greet=True."""

        reference_date = reference_date or today_local()

        session = next(
            (
                session
                for session in plan.sessions
                if plan.session_date(session) == reference_date
            ),
            None,
        )

        if session is None:

            return None

        intro = (
            f"🏃 Bom dia, {runner_name}! Hoje é dia de treino 🌅"
            if greet
            else "🏃 Hoje é dia de treino 🌅"
        )

        return WeeklyPlanMessageFormatter._single_session_message(
            intro,
            plan,
            session,
            profile,
        )

    @staticmethod
    def _single_session_message(
        intro: str,
        plan: TrainingPlan,
        session,
        profile: str | None = None,
    ) -> str:

        lines = [intro, ""]

        lines.extend(
            WeeklyPlanMessageFormatter._session_block(plan, session)
        )

        # o coach DECIDE e AVISA o tênis do treino (só quando o atleta montou o
        # armário; silêncio total senão). Ver [[ShoeRecommendationService]].
        shoe_line = WeeklyPlanMessageFormatter._shoe_line(profile, plan, session)

        if shoe_line:

            lines.append(f"   {shoe_line}")

        return "\n".join(lines).strip()

    @staticmethod
    def _shoe_line(profile: str | None, plan: TrainingPlan, session) -> str:

        if not profile:

            return ""

        try:

            from app.application.shoes.shoe_recommendation_service import (
                ShoeRecommendationService,
            )

            # a data do treino deixa a escolha PONTUAL do atleta ("o Red Hare no
            # domingo") sobrepor a recomendação só naquele dia
            session_date = plan.session_date(session).isoformat()

            # os treinos da semana em ordem -> o rodízio gira pela POSIÇÃO do
            # treino (espalha a frota), não pelo dia da semana
            week_sessions = sorted(plan.sessions, key=plan.session_date)

            # as DATAS da semana -> o recomendador não repete um par já sugerido
            # em OUTRA sessão desta mesma semana (bug: Ter e Qui caíam no mesmo
            # Evo Verde). Ver [[ShoeRecommendationService]].
            week_dates = [
                plan.session_date(s).isoformat() for s in week_sessions
            ]

            return ShoeRecommendationService.line(
                profile, session, session_date, week_sessions, week_dates
            )

        except Exception as e:

            print(f"Sugestão de tênis falhou p/ '{profile}': {e}")

            return ""

    @staticmethod
    def _next_session(
        plan: TrainingPlan,
        reference_date: date,
        done_days: set[str] | None = None,
    ):
        """Sessão mais próxima com data >= referência (hoje incluído),
        pulando as já cumpridas (`done_days`)."""

        done = {day.lower() for day in (done_days or set())}

        upcoming = sorted(
            plan.sessions,
            key=lambda session: plan.session_date(session),
        )

        return next(
            (
                session
                for session in upcoming
                if plan.session_date(session) >= reference_date
                and session.day.lower() not in done
            ),
            None,
        )

    @staticmethod
    def session_lines(
        plan: TrainingPlan,
        reference_date: date | None = None,
        past_label: str = "✅ (já feito)",
        done_days: set[str] | None = None,
        profile: str | None = None,
    ) -> list[str]:
        """Blocos detalhados por sessão, em ordem cronológica — reusado
        pelo resumo, onboarding e plano externo. Com `reference_date`,
        sessões já passadas viram uma linha marcada. Se `done_days` for
        dado, marca ✅ feito / ❌ não feito validando o histórico; senão
        usa `past_label` fixo (onboarding: "já passou"). `profile`: anexa a
        sugestão de tênis do coach em cada sessão futura (silêncio sem armário)."""

        sessions = sorted(
            plan.sessions,
            key=lambda session: plan.session_date(session),
        )

        lines: list[str] = []

        for session in sessions:

            lines.extend(
                WeeklyPlanMessageFormatter._session_block(
                    plan,
                    session,
                    reference_date,
                    past_label,
                    done_days,
                    profile,
                )
            )

            lines.append("")

        return lines

    @staticmethod
    def _session_block(
        plan: TrainingPlan,
        session,
        reference_date: date | None = None,
        past_label: str = "✅ (já feito)",
        done_days: set[str] | None = None,
        profile: str | None = None,
    ) -> list[str]:

        session_date_obj = plan.session_date(session)

        session_date = session_date_obj.strftime("%d/%m")

        code = session.workout_type

        distance = session.planned_distance_km or 0

        # tipo conhecido tem emoji por intensidade; plano externo (treinador)
        # usa um marcador de dia neutro
        emoji = TYPE_EMOJI.get(code, "🔹")

        label = plan_workout_label(code, distance)

        # run/walk e caminhada são medidos em tempo; corrida, em km
        if session.planned_distance_km:

            size = f" · {session.planned_distance_km:.1f} km"

        elif session.planned_duration_minutes:

            size = f" · {session.planned_duration_minutes} min"

        else:

            size = ""

        header = (
            f"{emoji} {weekday_label(session.day)} ({session_date}) — "
            f"{label}{size}"
        )

        # Sessão já passou (ou é de HOJE e já foi feita): uma linha marcada,
        # sem detalhe de execução — não faz sentido "como executar" um treino
        # que já foi (o longão de hoje da Fernanda aparecia "a fazer" 27/09).
        done_today = (
            reference_date is not None
            and session_date_obj == reference_date
            and done_days is not None
            and session.day in done_days
        )

        if (
            reference_date is not None
            and session_date_obj < reference_date
        ) or done_today:

            if done_days is not None:

                if session.day in done_days:

                    # km REAL corrido (todos os tipos) — "45 min → 6,2 km"
                    km = session.executed_distance_km

                    extra = f" · {km:.1f} km" if km else ""

                    mark = f"✅ (feito){extra}"

                else:

                    mark = "❌ (não feito)"

            else:

                mark = past_label

            return [f"{header} {mark}"]

        detail = WeeklyPlanMessageFormatter._execution_detail(
            code,
            session,
            profile,
        )

        block = [header]

        block += [f"   • {item}" for item in detail]

        if session.adjusted and session.adjustment_reason:

            block.append(f"   ⚠️ {session.adjustment_reason}")

        # sugestão de tênis do coach (só nas sessões futuras/de hoje — as
        # passadas já retornaram acima; silêncio total sem armário)
        shoe_line = WeeklyPlanMessageFormatter._shoe_line(
            profile, plan, session
        )

        if shoe_line:

            block.append(f"   {shoe_line}")

        return block

    @staticmethod
    def _execution_detail(
        code: str,
        session,
        profile: str | None = None,
    ) -> list[str]:
        """O detalhe do treino + a NUTRIÇÃO quando a sessão é longa (quando tomar
        gel/derivados). A mensagem do plano e o app leem este mesmo texto."""

        detail = WeeklyPlanMessageFormatter._core_detail(code, session)

        try:

            from app.application.planner.fueling_advisor import fueling_lines

            return list(detail) + fueling_lines(session, profile)

        except Exception as e:  # noqa: BLE001

            print(f"Nutrição no longão falhou: {e}")

            return detail

    @staticmethod
    def _core_detail(
        code: str,
        session,
    ) -> list[str]:

        # Plano da IA-treinadora: a própria sessão traz a estrutura (um
        # passo por linha) e o propósito prontos — renderiza cada passo.
        if getattr(session, "structure", ""):

            detail = [
                step
                for step in session.structure.split("\n")
                if step.strip()
            ]

            # GARANTE o pace numérico: a prosa da IA às vezes só diz "ritmo forte"
            # sem o número (bug do Renato: ter/qui por TEMPO saíam sem pace, mesmo
            # com o alvo gravado). Se os passos têm alvo e a prosa não mostrou
            # nenhum pace, anexa o ritmo-alvo do treino.
            pace_line = WeeklyPlanMessageFormatter._pace_target_text(session)

            if pace_line and not any(
                re.search(r"\d{1,2}:\d{2}", line) for line in detail
            ):

                detail.append(pace_line)

            # a prosa da IA muitas vezes já traz a linha "Foco: ..." — não repete
            if session.purpose and not any(
                line.strip().lower().startswith("foco") for line in detail
            ):

                detail.append(f"Foco: {session.purpose}")

            return detail

        pace_range = WeeklyPlanMessageFormatter._pace_range(session)

        if code == "WALK":

            pace = (
                f" (~{session.target_pace_min}/km)"
                if session.target_pace_min
                else ""
            )

            return [
                "Aquecimento: comece devagar nos primeiros minutos",
                f"Execução: {session.planned_duration_minutes} min de "
                f"caminhada em ritmo confortável{pace}, respiração "
                f"tranquila e postura ereta",
                "Foco: criar o hábito e a base aeróbica, sem pressa",
                "Dica: se sobrar fôlego, pode apertar o passo no fim",
            ]

        if code == "RUN_WALK":

            return WeeklyPlanMessageFormatter._run_walk_detail(session)

        if code == "EASY":

            return [
                "Aquecimento: já começa no ritmo, corpo relaxado",
                f"Execução: {(session.planned_distance_km or 0):.1f} km "
                f"confortáveis{pace_range}, dá pra conversar",
                "Foco: base aeróbica, sem forçar",
            ]

        if code == "PROGRESSION":

            return [
                "Aquecimento: primeiros minutos bem leves",
                f"Execução: comece leve e vá acelerando; termine "
                f"forte{pace_range}",
                "Foco: estímulo de ritmo com segurança, sem tiros",
            ]

        if code == "VO2":

            reps = session.notes or "tiros"

            target = (
                f" a {session.target_pace_min}/km"
                if session.target_pace_min
                else ""
            )

            return [
                "Aquecimento: 10 min leve + 3 acelerações curtas",
                f"Série: {reps} forte{target}",
                "Recuperação: 2 min de trote entre os tiros",
                "Desaquecimento: 10 min leve",
            ]

        if code == "LONG_RUN":

            return [
                f"Execução: {(session.planned_distance_km or 0):.1f} km "
                f"em ritmo leve e constante{pace_range}",
                "Foco: resistência — completar bem, hidratando",
                "Dica: se cansar, reduza o ritmo antes de parar",
            ]

        if code == "TEMPO":

            return [
                "Aquecimento: 10 min leve",
                f"Execução: trecho contínuo em ritmo forte porém "
                f"sustentável{pace_range}",
                "Foco: limiar — segurar o ritmo sem estourar",
                "Desaquecimento: 10 min leve",
            ]

        if code == "FARTLEK":

            return [
                "Aquecimento: 10 min leve",
                f"Execução: jogo de velocidades — alterne trechos "
                f"fortes e leves à vontade{pace_range}",
                "Foco: ritmo de prova de forma lúdica, sem cronômetro",
                "Desaquecimento: 5–10 min leve",
            ]

        if code == "RECOVERY":

            return [
                f"Execução: {(session.planned_distance_km or 0):.1f} km "
                f"bem leves{pace_range}",
                "Foco: soltar as pernas e acelerar a recuperação",
                "Dica: se estiver cansado, pode virar caminhada",
            ]

        # tipo desconhecido (ex.: plano externo do treinador): o texto do
        # treinador (objetivo + observações) costuma vir com várias linhas —
        # renderiza CADA linha como um item limpo (sem "•/-" crus embutidos e
        # sem repetir a distância, que já está no cabeçalho).
        detail: list[str] = []

        for block in (
            getattr(session, "objective", "") or "",
            getattr(session, "notes", "") or "",
        ):

            for raw_line in block.split("\n"):

                line = raw_line.strip().lstrip("•-*·").strip()

                if not line or line == code or line in detail:

                    continue

                detail.append(line)

        return detail

    @staticmethod
    def _run_walk_detail(session) -> list[str]:

        iv = session.intervals or {}

        warmup = iv.get("warmup_min", 5)

        cooldown = iv.get("cooldown_min", 5)

        reps = iv.get("reps", 0)

        trot = WeeklyPlanMessageFormatter._duration(iv.get("trot_sec", 0))

        walk = WeeklyPlanMessageFormatter._duration(iv.get("walk_sec", 0))

        trot_pace = (
            f" (~{session.target_pace_min}/km)"
            if session.target_pace_min
            else ""
        )

        return [
            f"Aquecimento: {warmup} min de caminhada leve",
            f"Série: {reps}x (trote {trot}{trot_pace} + caminhada {walk})",
            "Foco: alternar sem forçar — se cansar, é só caminhar mais",
            f"Desaquecimento: {cooldown} min de caminhada",
        ]

    @staticmethod
    def _duration(seconds: int) -> str:
        """Segundos -> texto curto: 60->'1 min', 30->'30s', 90->'1min30'."""

        seconds = int(seconds)

        if seconds < 60:

            return f"{seconds}s"

        minutes, rest = divmod(seconds, 60)

        if rest == 0:

            return f"{minutes} min"

        return f"{minutes}min{rest:02d}"

    @staticmethod
    def _pace_target_text(session) -> str:
        """Ritmo-alvo numérico da sessão pra anexar quando a prosa da IA não
        trouxe número. Vazio sem alvo gravado."""

        lo = session.target_pace_min

        hi = session.target_pace_max

        if not (lo and hi):

            return ""

        rng = lo if lo == hi else f"{lo}–{hi}"

        return f"Ritmo alvo: {rng}/km"

    @staticmethod
    def _pace_range(session) -> str:

        if session.target_pace_min and session.target_pace_max:

            if session.target_pace_min == session.target_pace_max:

                return f" a {session.target_pace_min}/km"

            return (
                f" ({session.target_pace_min}–"
                f"{session.target_pace_max}/km)"
            )

        return ""
