from app.application.coach.conversation.intent_router import (
    ChatIntent,
)
from app.application.coach.intelligence.body_reading_service import (
    BodyReadingService,
)
from app.application.coach.intelligence.fitness_reading_service import (
    FitnessReadingService,
)
from app.application.coach.intelligence.progress_report import (
    ProgressReport,
)
from app.application.coach.intelligence.sleep_reading_service import (
    SleepReadingService,
)
from app.application.coach.intelligence.state_portrait_service import (
    StatePortraitService,
)
from app.application.coach.intelligence.training_pause import TrainingPause
from app.application.coach.planning.body_conduct_proposer import (
    BodyConductProposer,
)
from app.application.coach.writer.body_reading_writer import (
    BodyReadingWriter,
)
from app.application.coach.writer.fitness_evolution_writer import (
    FitnessEvolutionWriter,
)
from app.application.coach.writer.help_menu import HelpMenu
from app.application.coach.writer.pace_zones_writer import PaceZonesWriter
from app.application.coach.writer.sleep_reading_writer import (
    SleepReadingWriter,
)
from app.application.coach.writer.state_portrait_writer import (
    StatePortraitWriter,
)
from app.application.history.metrics_resolver import MetricsResolver
from app.application.history.pace_model_builder import PaceModelBuilder
from app.application.history.pace_zone_builder import PaceZoneBuilder
from app.application.orchestrators.last_training_report import (
    LastTrainingReport,
)
from app.application.planner.current_plan_provider import (
    CurrentPlanProvider,
)
from app.application.planner.first_plan import FirstPlan
from app.application.planner.weekly_plan_matcher import (
    WeeklyPlanMatcher,
)
from app.application.planner.weekly_plan_message_formatter import (
    WeeklyPlanMessageFormatter,
)
from app.application.races.race_strategy_service import RaceStrategyService
from app.application.use_cases.build_training_goal import BuildTrainingGoal
from app.application.use_cases.load_training_history import (
    LoadTrainingHistory,
)
from app.core.clock import today_local
from app.core.config import get_settings
from app.domain.entities.pace_model import SOURCE_DECLARED, SOURCE_ROOKIE
from app.domain.entities.runner_profile import RunnerProfile
from app.domain.entities.training_load import LOAD_INSUFFICIENT


class OnDemandAnswers:
    """Respostas canônicas e completas para perguntas com dado pronto no
    sistema — devolvidas sem passar pelo Gemini, para não resumir nem
    desconfigurar. None = não há resposta determinística (segue no chat)."""

    # pontes entre os eixos IRMÃOS: FORMA = evolução de MESES (crônico); CORPO =
    # recuperação/prontidão de HOJE (agudo). Sem isto, o atleta sente que "um
    # anula o outro" (a forma elogia, o corpo cobra) quando na verdade leem
    # relógios diferentes — os dois podem estar certos ao mesmo tempo.
    _FORM_TO_BODY_BRIDGE = (
        "🧭 Isso é a tua FORMA — a evolução ao longo de meses. Como o corpo "
        "está pra treinar HOJE (recuperação, prontidão) é outra leitura: manda "
        '"como tá meu corpo".'
    )

    _BODY_TO_FORM_BRIDGE = (
        "🧭 Isso é o teu CORPO AGORA — recuperação e carga do momento, não a "
        "tua forma. A evolução do arco longo é outra pergunta: manda "
        '"como tá minha forma".'
    )

    @staticmethod
    def _paused_week(runner: RunnerProfile, plan) -> bool:
        """Em pausa e sem treino pela frente: a resposta é a pausa, não "o plano
        chega no domingo"."""

        today = today_local()

        return bool(runner.paused_since) and not any(
            plan.session_date(s) >= today for s in plan.sessions
        )

    @staticmethod
    async def answer(
        intent: ChatIntent,
        profile: str,
        runner: RunnerProfile,
    ) -> str | None:

        if intent == ChatIntent.LAST_TRAINING:

            # None quando não há treino registrado — cai no Gemini, que
            # responde com naturalidade a partir do contexto.
            return await LastTrainingReport.build(profile)

        if intent == ChatIntent.NEXT_TRAINING:

            _, plan = await CurrentPlanProvider.for_profile(profile)

            if OnDemandAnswers._paused_week(runner, plan):

                return TrainingPause.athlete_message(runner.name)

            if FirstPlan.nothing_ahead(plan, today_local()):

                return FirstPlan.athlete_message(runner)

            # pula as sessões já cumpridas (mesmo fora de ordem)
            history = await LoadTrainingHistory.execute(profile=profile)

            done_days = WeeklyPlanMatcher.fulfilled_days(
                plan,
                history.activities,
            )

            return WeeklyPlanMessageFormatter.next_session_message(
                runner.name,
                plan,
                done_days=done_days,
                profile=profile,
            )

        if intent == ChatIntent.WEEKLY_PLAN:

            _, plan = await CurrentPlanProvider.for_profile(profile)

            if OnDemandAnswers._paused_week(runner, plan):

                return TrainingPause.athlete_message(runner.name)

            if FirstPlan.nothing_ahead(plan, today_local()):

                return FirstPlan.athlete_message(runner)

            # valida contra o histórico real: o que foi de fato treinado
            # aparece como feito; o resto do passado, como não feito
            history = await LoadTrainingHistory.execute(profile=profile)

            done_days = WeeklyPlanMatcher.fulfilled_days(
                plan,
                history.activities,
            )

            # km REAL corrido por sessão feita (todos os tipos): "✅ feito · X km"
            WeeklyPlanMatcher.hydrate_executed(plan, history.activities)

            return WeeklyPlanMessageFormatter.week_plan_message(
                runner.name,
                plan,
                done_days=done_days,
                profile=profile,
            )

        if intent == ChatIntent.BODY_READING:

            # o service lê o corpo E grava/compara com o histórico (trajetória)
            reading, trajectory = BodyReadingService.read(profile)

            # sem recuperação (não tem Garmin) E sem carga suficiente: não há
            # leitura útil — cai no Gemini, que responde com naturalidade
            if (
                not reading.recovery.has_data
                and reading.load.status == LOAD_INSUFFICIENT
            ):

                return None

            # a trajetória só entra na MENSAGEM atrás da flag (modo observação);
            # a gravação já aconteceu independente disso
            note = (
                trajectory
                if get_settings().body_trajectory_in_message_enabled
                else None
            )

            # a MESMA leitura do app — uma por noite de sono, sem IA a cada
            # pergunta; sem relógio (só carga) não há cache e escreve na hora
            cached = await BodyReadingService.narrative_for(
                profile, runner.name, reading, trajectory,
            )

            text = (
                BodyReadingWriter.with_panel(cached, reading)
                if cached
                else await BodyReadingWriter.write(
                    reading, runner.name, trajectory=note, profile=profile,
                )
            )

            # se o corpo pede freio e AMANHÃ tem treino exigente, o coach já
            # emenda a proposta de aliviar/remanejar (o 'sim' aplica). Best-
            # effort: nunca derruba a leitura do corpo.
            offer = await OnDemandAnswers._body_conduct_offer(
                profile, runner, reading, trajectory,
            )

            body = f"{text}\n\n{offer}" if offer else text

            # ponte pro eixo irmão (forma) — enquadra "isto é o agora"
            return f"{body}\n\n{OnDemandAnswers._BODY_TO_FORM_BRIDGE}"

        if intent == ChatIntent.FITNESS_TREND:

            # eixo "estou evoluindo?": veredito COMBINADO (EF + VO₂máx +
            # FC-repouso) da tendência recente...
            evolution = FitnessReadingService.read_evolution(profile)

            evo_msg = FitnessEvolutionWriter.write(evolution, runner.name)

            # projeção de prova do Garmin (5K/10K/meia/maratona) — capacidade de
            # HOJE, meta visível. Só aparece pra quem tem o dado (Garmin).
            from app.application.coach.writer.race_prediction_writer import (
                RacePredictionWriter,
            )
            from app.infrastructure.persistence.race_prediction_repository import (
                RacePredictionRepository,
            )

            race_block = RacePredictionWriter.block(
                RacePredictionRepository().load(profile)
            )

            # ...+ o VOCÊ vs VOCÊ de arco LONGO (meses): de onde você veio.
            # Torna a evolução visível mesmo pra quem não tem EF com lastro.
            progress = ProgressReport.build(profile)

            # escada de tempo: agora (semanas) → capacidade (projeção) → arco
            # longo (meses). Cada um rotula sua janela, os números não brigam.
            # None em tudo → cai no Gemini (sem a ponte solta).
            parts = [p for p in (evo_msg, race_block, progress) if p]

            if not parts:

                return None

            parts.append(OnDemandAnswers._FORM_TO_BODY_BRIDGE)

            return "\n\n".join(parts)

        if intent == ChatIntent.STATE_PORTRAIT:

            # retrato ÚNICO: corpo & carga + forma cruzados num panorama só.
            # None (nenhum eixo com lastro) cai no Gemini, que responde a
            # partir do contexto.
            reading, evolution = StatePortraitService.read(profile)

            from app.application.history.training_patterns import (
                TrainingPatterns,
            )

            drift = TrainingPatterns.drift_for_profile(profile)

            return StatePortraitWriter.write(
                reading, evolution, runner.name,
                worsening=drift.worsening if drift else None,
            )

        if intent == ChatIntent.RACE_STRATEGY:

            from app.application.review.goal_projection_writer import (
                GoalProjectionWriter,
            )

            goal = BuildTrainingGoal.execute(runner)

            history = await LoadTrainingHistory.execute(profile=profile)

            metrics = MetricsResolver.resolve(runner, history)

            # NORTE primeiro: projeção "rumo à meta" (no nível atual + gap),
            # depois a estratégia de pace. Cada um é opcional.
            projection = GoalProjectionWriter.write(
                runner.name, goal, history, profile=profile,
            )

            # com a previsão do atleta (histórico × Garmin) e o calor do dia, quando há
            strategy = await RaceStrategyService.message(
                runner, profile, goal, metrics, history,
            )

            parts = [p for p in (projection, strategy) if p]

            # percurso/clima da prova REAL (dossiê pesquisado na web), se houver
            if strategy:

                from app.application.races.race_intel_service import (
                    RaceIntelService,
                )

                course = RaceIntelService.briefing(
                    RaceIntelService.for_runner(runner)
                )

                if course:

                    parts.append(course)

            if parts:

                return "\n\n".join(parts)

            # sem distância/tempo e sem forma pra estimar: pede o alvo
            return (
                "Bora montar sua estratégia de prova! 🏁 Me diz a "
                "distância e um tempo-alvo (ex.: '10 km em 50 min') que "
                "eu te passo o pace e os splits."
            )

        if intent == ChatIntent.PACE_ZONES:

            # tabela Z1–Z5 da FONTE ÚNICA (VDOT do melhor esforço real + trava
            # de condição). O builder sempre resolve (real -> declarado ->
            # estreante), então o cartão sempre sai — honesto pro momento dele.
            history = await LoadTrainingHistory.execute(profile=profile)

            model = PaceModelBuilder.build(history, runner)

            zones = PaceZoneBuilder.build(model)

            estimated = model.source in (SOURCE_DECLARED, SOURCE_ROOKIE)

            return PaceZonesWriter.write(
                zones, runner.name, estimated=estimated
            )

        if intent == ChatIntent.SLEEP:

            # sono como EIXO PRÓPRIO: média/tendência/regularidade/dívida. None
            # (sem Garmin/sem noite medida) cai no Gemini, que responde natural.
            reading = SleepReadingService.read(profile)

            # + o CUSTO real do sono no desempenho dele (best-effort)
            impact = await OnDemandAnswers._sleep_impact(profile)

            return SleepReadingWriter.write(
                reading, runner.name, impact=impact
            )

        if intent == ChatIntent.HELP:

            # cardápio de descoberta — o que dá pra perguntar ao bot
            return HelpMenu.card(runner.name)

        if intent == ChatIntent.APP_LINK:

            return OnDemandAnswers._app_link(profile, runner)

        return None

    @staticmethod
    def _app_link(profile: str, runner: RunnerProfile) -> str:
        """Gera um magic link de acesso ao app e o entrega no próprio chat —
        login sem senha e sem depender de e-mail configurado. Uso único, expira."""

        from app.core.config import get_settings
        from app.infrastructure.persistence.auth_token_repository import (
            AuthTokenRepository,
        )

        settings = get_settings()

        repo = AuthTokenRepository()

        # janela GENEROSA pro onboarding: 24h. O código de 20 min expirava antes
        # do atleta instalar o app/digitar (causava "código inválido"). Uso único,
        # entregue no Telegram privado do atleta — 24h é seguro e sem fricção.
        ttl = 24 * 60

        # CÓDIGO (digitado no app) é o caminho à prova de iOS: o link abre no
        # navegador do Telegram/num contexto diferente do app instalado e o
        # login não "gruda" onde ele usa o app; o código digitado na própria
        # tela loga no contexto certo. Link fica como atalho (desktop/1ª vez).
        code = repo.issue_code(profile, ttl_minutes=ttl)

        token = repo.issue(profile, ttl_minutes=ttl)

        link = f"{settings.app_base_url.rstrip('/')}/entrar?token={token}"

        pretty = f"{code[:3]}-{code[3:]}" if len(code) == 6 else code

        first = (runner.name or "").split(" ")[0] or "corredor"

        return (
            "📱 Seu acesso ao app Ritmind\n\n"
            f"Fala, {first}! Abra o app ({settings.app_base_url}) e digite "
            "este código pra entrar:\n\n"
            f"🔑 {pretty}\n\n"
            "(vale por 24h, uso único)\n\n"
            "No iPhone, se você já instalou o app na tela inicial, abra por ali "
            "e digite o código — é o jeito certo.\n\n"
            f"Se preferir, dá pra tocar no link (funciona melhor no computador): {link}"
        )

    @staticmethod
    async def _sleep_impact(profile: str):
        """Custo real do sono no desempenho (best-effort). None se falhar —
        nunca derruba o cartão de sono."""

        try:

            from app.application.coach.intelligence.fitness_reading_service import (
                FitnessReadingService,
            )
            from app.application.history.sleep_performance_analyzer import (
                SleepPerformanceAnalyzer,
            )

            # mesma matéria-prima do dossiê (atividades + saúde + FC repouso/máx)
            activities, series, resting_hr, max_hr = (
                FitnessReadingService._load(profile)
            )

            return SleepPerformanceAnalyzer.assess(
                activities, series, resting_hr, max_hr
            )

        except Exception as e:

            print(f"Impacto do sono falhou p/ '{profile}': {e}")

            return None

    @staticmethod
    async def _body_conduct_offer(
        profile, runner, reading, trajectory,
    ) -> str | None:

        try:

            _, plan = await CurrentPlanProvider.for_profile(profile)

            history = await LoadTrainingHistory.execute(profile=profile)

            return await BodyConductProposer.propose(
                profile, runner, plan, reading, trajectory,
                history, today_local(),
            )

        except Exception as e:

            print(f"Proposta de conduta (on-demand) falhou p/ '{profile}': {e}")

            return None
