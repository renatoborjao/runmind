from datetime import date

from app.application.coach.intelligence.state_portrait_service import (
    StatePortraitService,
)
from app.application.coach.memory.coach_learning_engine import (
    CoachLearningEngine,
)
from app.application.coach.memory.coach_learning_service import (
    CoachLearningService,
)
from app.application.coach.memory.coaching_signal_recorder import (
    CoachingSignalRecorder,
)
from app.application.coach.memory.week_evidence_builder import (
    WeekEvidenceBuilder,
)
from app.application.coach.writer.help_menu import HelpMenu
from app.application.coach.writer.state_portrait_writer import (
    StatePortraitWriter,
)
from app.application.notifications.coach_outbox import (
    CoachOutbox,
)
from app.application.review.weekly_review_builder import (
    WeeklyReviewBuilder,
)
from app.application.review.weekly_review_message_formatter import (
    WeeklyReviewMessageFormatter,
)
from app.application.review.weekly_review_narrative_writer import (
    WeeklyReviewNarrativeWriter,
)
from app.application.use_cases.load_runner_profile import LoadRunnerProfile
from app.application.use_cases.load_training_history import (
    LoadTrainingHistory,
)
from app.core.clock import now_in, use_athlete_timezone
from app.core.config import get_settings
from app.infrastructure.persistence.coach_learning_repository import (
    CoachLearningRepository,
)
from app.infrastructure.persistence.dispatch_guard import DispatchGuard
from app.infrastructure.persistence.goal_projection_shown_store import (
    GoalProjectionShownStore,
)
from app.infrastructure.persistence.runner_profile_repository import (
    RunnerProfileRepository,
)

# cobre as 8 semanas da tendência com folga
HISTORY_LIMIT = 60

# domingo (weekday 6) 19h LOCAL: fecha a semana ISO (o dia já rendeu) e o
# cérebro APRENDE com ela — uma hora ANTES da entrega do plano (20h), pra a
# semana nova sair já moldada pelo aprendizado fresco. Ver [[project_memoria_treinamento]].
_SUNDAY = 6

REVIEW_HOUR = 19


def _week_key(local) -> str:

    iso = local.isocalendar()

    return f"{iso[0]}-W{iso[1]:02d}"


class WeeklyReviewNotifier:

    @staticmethod
    async def notify_all() -> None:
        """Roda de HORA EM HORA; cada _notify_one decide se é o horário local
        do atleta (domingo 19h) e faz dedup."""

        for profile in RunnerProfileRepository().list_active():

            try:

                await WeeklyReviewNotifier._notify_one(profile)

            except Exception as e:

                print(
                    f"Falha ao enviar resumo semanal para "
                    f"'{profile}': {e}",
                )

    @staticmethod
    async def late_run_line(profile: str, runner, activity) -> str:
        """Corrida de DOMINGO que chegou DEPOIS do resumo das 19h: o resumo
        contou a semana sem ela (Hélio 20/12: "5,4 km, 1 de 3" com os 6 km de
        domingo chegando às 19:07). A análise leva a semana corrigida numa
        linha — números do mesmo builder do resumo, sem IA. "" fora disso."""

        try:

            local = now_in(runner.timezone)

            if local.weekday() != _SUNDAY or local.hour < REVIEW_HOUR:

                return ""

            if not DispatchGuard.already_sent(
                "weekly_review", profile, _week_key(local)
            ):

                return ""

            from app.application.history.training_patterns import (
                TrainingPatterns,
            )

            start = getattr(activity, "start_date", None)

            if start is None or TrainingPatterns._local_day(start) != local.date():

                return ""

            history = await LoadTrainingHistory.execute(
                profile=profile, limit=HISTORY_LIMIT,
            )

            review = WeeklyReviewBuilder.build(runner, history)

            return WeeklyReviewNotifier.late_line_text(
                review["comparison"]["current_week"]["distance_km"],
                review.get("adherence"),
            )

        except Exception as e:

            print(f"Linha da semana corrigida falhou p/ '{profile}': {e}")

            return ""

    @staticmethod
    def late_line_text(distance_km: float, adherence: dict | None) -> str:

        km = f"{distance_km:.1f}".replace(".", ",")

        line = (
            "\n\n📊 O resumo das 19h saiu antes deste treino chegar. Com ele, "
            f"a semana fecha em {km} km"
        )

        if adherence and adherence.get("planned"):

            line += (
                f", {adherence['done']} de {adherence['planned']} treinos do "
                "plano"
            )

        return line + "."

    @staticmethod
    async def _notify_one(
        profile: str,
    ) -> None:

        runner = LoadRunnerProfile.execute(profile)

        # em pausa nada sai (ver CoachOutbox): nem gasta IA pra escrever
        if runner.paused_since:

            return

        use_athlete_timezone(runner.timezone)

        local = now_in(runner.timezone)

        # só no domingo 19h LOCAL do atleta, uma vez por semana (dedup)
        if local.weekday() != _SUNDAY or local.hour != REVIEW_HOUR:

            return

        period = _week_key(local)

        if DispatchGuard.already_sent("weekly_review", profile, period):

            return

        DispatchGuard.mark("weekly_review", profile, period)

        history = await LoadTrainingHistory.execute(
            profile=profile,
            limit=HISTORY_LIMIT,
        )

        review = WeeklyReviewBuilder.build(
            runner,
            history,
        )

        # a IA escreve a "leitura da semana" guiada pelo objetivo do atleta;
        # se falhar, o formatter usa o fallback determinístico
        narrative = await WeeklyReviewNarrativeWriter.write(
            runner.name,
            review,
            profile=profile,
        )

        message = WeeklyReviewMessageFormatter.format(
            runner.name,
            review,
            narrative,
        )

        if message is None:

            return

        # rodapé "💡 Você sabia?" rotativo — descoberta gradual do que dá pra
        # perguntar ao bot, uma dica por semana (rotaciona pelo nº da semana)
        tip = HelpMenu.weekly_tip(local.isocalendar()[1])

        if get_settings().weekly_review_unified_active_for(profile):

            # DOMINGO EM 2 MENSAGENS: o retrato condensado e o "rumo à meta" (só
            # com novidade ou 1x/mês) vão DENTRO do resumo; o plano das 20h segue
            # separado. Em vez de 3 mensagens no mesmo minuto.
            sections, shown = await WeeklyReviewNotifier._unified_sections(
                profile, runner, history, local, message,
                week_adherence=review.get("adherence"),
                review=review,
            )

            await CoachOutbox.send(
                runner,
                f"{WeeklyReviewNotifier._place_sections(message, sections)}"
                f"\n\n{tip}",
                profile=profile,
                kind="weekly_review",
            )

            if shown is not None:

                GoalProjectionShownStore().save(
                    profile, shown, local.date().isoformat()
                )

        else:

            await CoachOutbox.send(
                runner,
                f"{message}\n\n{tip}",
                profile=profile,
                kind="weekly_review",
            )

            # logo depois, o RETRATO ÚNICO "como você está" (corpo & carga + forma
            # cruzados) — mensagem separada pra não misturar o tom. O gate semanal
            # acima já cobre o dedup.
            await WeeklyReviewNotifier._send_state_portrait(profile, runner)

            # e o NORTE: "rumo à meta" — no nível atual, quanto sairia a distância
            # da meta e o que falta pro alvo (vale mesmo sem data de prova).
            await WeeklyReviewNotifier._send_goal_projection(
                profile, runner, history
            )

        # atualiza a ÂNCORA CONTÍNUA do VDOT (best_efforts do Strava das corridas
        # novas) ANTES de checar o progresso de pace — pra o floor estar fresco.
        await WeeklyReviewNotifier._refresh_best_efforts(profile)

        # ficou mais rápido? se a forma subiu de forma sustentada, o VDOT (fonte
        # dos paces) subiu — avisa o atleta e mostra os ritmos novos (fecha o
        # loop da evolução). Best-effort, uma vez por marco.
        await WeeklyReviewNotifier._notify_pace_progress(
            profile, runner, history,
        )

        # loop de CADÊNCIA: acompanha a evolução da forma e reage (dica inicial,
        # progresso, alvo batido ou um re-cutução se travar). Best-effort.
        await WeeklyReviewNotifier._notify_cadence_progress(
            profile, runner, history,
        )

        # e, silenciosamente, o cérebro coach APRENDE com a semana que fechou
        # (nada é enviado ao atleta — modo observação; ver [[project]]).
        await WeeklyReviewNotifier._distill_learnings(
            profile, runner, history,
        )

    @staticmethod
    async def _refresh_best_efforts(profile) -> None:
        """Sobe a marca-d'água do VDOT contínuo (best_efforts do Strava) das
        corridas novas. Best-effort: falhar aqui nunca derruba o resumo."""

        try:

            from app.application.history.best_effort_refresh import (
                BestEffortRefresh,
            )

            await BestEffortRefresh.refresh(profile)

        except Exception as e:

            print(f"Falha no refresh de best-effort de '{profile}': {e}")

    @staticmethod
    async def _notify_pace_progress(profile, runner, history) -> None:
        """Aviso de "você ficou mais rápido" + ritmos novos, quando a forma
        subiu além do último marco. Best-effort: falhar aqui nunca derruba o
        resumo (que já foi enviado)."""

        try:

            from app.application.coach.intelligence.pace_progress_notifier import (
                PaceProgressNotifier,
            )

            message = PaceProgressNotifier.check(profile, runner, history)

            if message:

                await CoachOutbox.send(
                    runner, message, profile=profile, kind="pace_progress",
                )

        except Exception as e:

            print(f"Falha no aviso de pace de '{profile}': {e}")

    @staticmethod
    async def _notify_cadence_progress(profile, runner, history) -> None:
        """Loop de cadência: dica inicial / progresso / alvo batido / um
        re-cutução se travar. Best-effort: falhar aqui nunca derruba o resumo
        (que já foi enviado)."""

        try:

            from app.application.coach.intelligence.cadence_progress_notifier import (  # noqa: E501
                CadenceProgressNotifier,
            )

            message = CadenceProgressNotifier.check(profile, runner, history)

            if message:

                await CoachOutbox.send(
                    runner, message, profile=profile, kind="cadence_progress",
                )

        except Exception as e:

            print(f"Falha no loop de cadência de '{profile}': {e}")

    @staticmethod
    async def _distill_learnings(profile, runner, history) -> None:
        """Destila a evidência da semana (prescrito×executado + correções
        aceitas + resposta do corpo) em aprendizados duráveis sobre o atleta.
        Best-effort e SILENCIOSO: falhar aqui nunca afeta o que o atleta
        recebe (o resumo já foi enviado). Não injeta nada no plano — isso é
        decisão de flag, à parte."""

        try:

            evidence = WeekEvidenceBuilder.build(profile, history)

            if not evidence:

                return

            current = CoachLearningRepository().active(profile)

            ops = await CoachLearningEngine.extract(
                runner.name,
                current,
                evidence,
            )

            CoachLearningService.process(
                profile,
                ops,
                goal_kind="race" if runner.race_date else "health",
            )

            # os sinais crus da Fonte A já viraram aprendizado — zera pra
            # próxima semana não recontar
            CoachingSignalRecorder.clear(profile)

        except Exception as e:

            print(f"Falha ao destilar aprendizados de '{profile}': {e}")

    # as frases com que o resumo se despede; as seções novas entram ANTES delas
    _CLOSINGS = (
        "Teu plano da próxima semana chega já já.",
        "Segue firme na próxima",
    )

    @staticmethod
    def _place_sections(message: str, sections: list[str]) -> str:
        """Encaixa as seções do domingo unificado ANTES do fecho do resumo ("…
        Bora! 💪"), pra a mensagem terminar no fecho (e na dica), não no meio.
        Sem fecho reconhecível, vão ao final."""

        if not sections:

            return message

        block = "\n\n".join(sections)

        for closing in WeeklyReviewNotifier._CLOSINGS:

            at = message.rfind(closing)

            if at != -1:

                return f"{message[:at]}{block}\n\n{message[at:]}"

        return f"{message}\n\n{block}"

    @staticmethod
    def _portrait_context(review: dict | None, today) -> tuple[int | None, float | None]:
        """O que o retrato condensado precisa saber pra não contradizer o texto do resumo: dias
        até a prova e a aderência das últimas semanas (None quando não há)."""

        review = review or {}

        days_to_race = None

        raw = (review.get("goal") or {}).get("race_date")

        if raw and (review.get("goal") or {}).get("has_race"):

            try:

                days_to_race = (date.fromisoformat(str(raw)) - today).days

            except ValueError:

                days_to_race = None

        history = review.get("adherence_history")

        recent_rate = getattr(history, "rate", None)

        return days_to_race, recent_rate

    @staticmethod
    async def _unified_sections(
        profile: str, runner, history, local, review_text: str = "",
        week_adherence: dict | None = None,
        review: dict | None = None,
    ) -> tuple[list[str], dict | None]:
        """As seções que entram no resumo de domingo unificado: o retrato
        condensado e, SÓ se houver novidade (ou 1x/mês), o "rumo à meta".
        Devolve (seções, snapshot da projeção mostrada — pra gravar depois do
        envio, ou None). Cada seção é best-effort: falhar numa nunca derruba o
        resumo. `review_text`: o resumo já montado — se ele já traz a previsão
        ("se a prova fosse hoje"), o "rumo à meta" leva só o VEREDITO (não repete
        o número)."""

        sections: list[str] = []

        shown: dict | None = None

        try:

            # ler o retrato grava o snapshot canônico de domingo do corpo (o
            # serviço persiste) — por isso roda mesmo se a seção sair vazia
            reading, evolution = StatePortraitService.read(profile)

            from app.application.history.training_patterns import (
                TrainingPatterns,
            )

            drift = TrainingPatterns.drift_for_profile(profile)

            days_to_race, recent_rate = WeeklyReviewNotifier._portrait_context(
                review, local.date(),
            )

            portrait = StatePortraitWriter.write_compact(
                reading, evolution,
                worsening=drift.worsening if drift else None,
                week_adherence=week_adherence,
                days_to_race=days_to_race,
                recent_rate=recent_rate,
            )

            if portrait:

                sections.append(portrait)

        except Exception as e:

            print(f"Retrato condensado falhou p/ '{profile}': {e}")

        try:

            from app.application.review.goal_projection_news import (
                projection_is_news,
            )
            from app.application.review.goal_projection_writer import (
                GoalProjectionWriter,
            )
            from app.application.use_cases.build_training_goal import (
                BuildTrainingGoal,
            )

            today = local.date()

            goal = BuildTrainingGoal.execute(runner)

            weeks = None

            if goal.race_date and goal.race_date > today:

                weeks = (goal.race_date - today).days // 7

            built = GoalProjectionWriter.section(
                runner.name, goal, history, weeks_to_race=weeks,
                lean="Se a prova fosse hoje" in review_text,
                profile=profile,
            )

            if built is not None:

                text, snapshot = built

                news, reason = projection_is_news(
                    GoalProjectionShownStore().load(profile), snapshot, today,
                )

                print(f"Rumo à meta no resumo [{profile}]: {reason}")

                if news:

                    sections.append(text)

                    shown = snapshot

        except Exception as e:

            print(f"Projeção de meta (resumo) falhou p/ '{profile}': {e}")

        return sections, shown

    @staticmethod
    async def _send_goal_projection(profile: str, runner, history) -> None:
        """'Rumo à meta' pós-resumo: projeção no nível atual + gap pro alvo.
        Best-effort: falhar aqui nunca derruba o resumo (que já foi enviado).
        None (sem distância-meta / sem âncora) → não envia."""

        try:

            from app.application.review.goal_projection_writer import (
                GoalProjectionWriter,
            )
            from app.application.use_cases.build_training_goal import (
                BuildTrainingGoal,
            )
            from app.core.clock import today_local

            goal = BuildTrainingGoal.execute(runner)

            weeks = None

            if goal.race_date and goal.race_date > today_local():

                weeks = (goal.race_date - today_local()).days // 7

            message = GoalProjectionWriter.write(
                runner.name, goal, history, weeks_to_race=weeks, profile=profile,
            )

            if message is None:

                return

            await CoachOutbox.send(
                runner, message, profile=profile, kind="goal_projection",
            )

        except Exception as e:

            print(f"Projeção de meta falhou p/ '{profile}': {e}")

    @staticmethod
    async def _send_state_portrait(profile: str, runner) -> None:
        """Retrato único "como você está" pós-resumo (corpo & carga + forma
        cruzados). Best-effort: falhar aqui nunca derruba o resumo (que já foi
        enviado). O serviço grava o snapshot canônico de domingo do corpo.
        None quando nenhum eixo tem lastro (atleta novíssimo) → não envia."""

        try:

            reading, evolution = StatePortraitService.read(profile)

            from app.application.history.training_patterns import (
                TrainingPatterns,
            )

            drift = TrainingPatterns.drift_for_profile(profile)

            message = StatePortraitWriter.write(
                reading, evolution, runner.name,
                worsening=drift.worsening if drift else None,
            )

            if message is None:

                return

            await CoachOutbox.send(
                runner, message, profile=profile, kind="state_portrait",
            )

        except Exception as e:

            print(f"Falha no retrato de '{profile}': {e}")
