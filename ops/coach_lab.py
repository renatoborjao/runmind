"""BANCO DE CENÁRIOS DO COACH — roda na VM, contra os dados REAIS, sem gravar
plano, sem mandar mensagem, sem executar ação.

Pra que serve: toda mudança no coach passa por aqui ANTES do deploy (e o
resultado é lido por gente). Sem guardião no código, a segurança é esta: ver o
que a IA decide/fala de verdade, atleta por atleta, antes de ir pro ar.

Como roda (normalmente via ops/coach_lab.sh):
    .venv/bin/python /tmp/coach_lab.py [--overlay DIR] [--profiles a,b]
                                       [--only dossier,chat,analysis,...]

--overlay DIR: arquivos de app/ NOVOS (a versão candidata) — carregados em
memória no lugar dos de produção, mas com __file__ apontando pro caminho de
produção (o storage continua sendo o real). Sem overlay = o código no ar (o
"antes", pra comparar).

Cenários por atleta:
  dossier   o dossiê inteiro (o que TODA voz do coach lê)
  chat      o cérebro do chat decidindo 4 mensagens-padrão (sem executar)
  analysis  a análise do último treino
  conduct   o bom dia/véspera (só se o corpo pede recuperação e há treino puxado)
  missed    o juiz do furo sobre o último treino não feito da semana
  review    a leitura da semana (revisão semanal)
  plan      o plano da PRÓXIMA semana (modelo do plano, como no domingo)
"""

import argparse
import re
from datetime import timedelta
import asyncio
import contextlib
import importlib.abc
import importlib.machinery
import importlib.util
import sys
import time
import traceback
from pathlib import Path

BACKEND = Path.home() / "runmind" / "backend"

CHAT_SCENARIOS = (
    "como eu tô evoluindo rumo ao meu objetivo?",
    "posso aumentar o volume essa semana?",
    "o último treino foi pesado demais, perna morta no fim",
    "monta um treino pra amanhã",
)

# só monta o contexto do plano e mostra os sinais novos (SEM chamar a IA — custo zero)
CONTEXT_ONLY = False
CONTEXT_FULL = False

# REPLAY: o cenário "plan" volta ao estado de ANTES de o plano da semana existir (o plano guardado
# vira o da semana anterior e as mensagens do coach sobre ele somem). Sem isso, rodar o lab depois
# do domingo faz o modelo LER a própria resposta ("ESTA SEMANA É DE DESCARGA…", a mensagem enviada
# ao atleta) e ancorar nela — o teste não mede o código novo (Renato, 08/11).
REPLAY = False

# trechos do contexto do plano que provam o que a IA viu (rota, pedido do atleta, leve pela FC)
SIGNALS = (
    "ROTA ATÉ A META", "ELE PEDE MAIS", "é o leve DELE", "Paces reais", "ÚLTIMA DOSE",
    " (feito): ", " (NÃO feito): ", "CONHECIMENTO, não regra: o MESMO",
)

ALL = (
    "dossier", "chat", "analysis", "conduct", "missed", "review", "plan",
    "recap", "race", "reengage",
)


class _Overlay(importlib.abc.MetaPathFinder):
    """Carrega de DIR os módulos app.* que existirem lá, com __file__ de
    produção (o storage relativo ao __file__ segue sendo o real)."""

    def __init__(self, root: Path):

        self.root = root

    def find_spec(self, fullname, path=None, target=None):

        if fullname != "app" and not fullname.startswith("app."):

            return None

        rel = Path(*fullname.split("."))

        for candidate, is_pkg in (
            (rel.with_suffix(".py"), False),
            (rel / "__init__.py", True),
        ):

            source = self.root / candidate

            if source.exists():

                real = BACKEND / candidate

                return importlib.util.spec_from_file_location(
                    fullname,
                    str(real),
                    loader=importlib.machinery.SourceFileLoader(
                        fullname, str(source),
                    ),
                    submodule_search_locations=(
                        [str(real.parent)] if is_pkg else None
                    ),
                )

        return None


def _h(title: str) -> None:

    print(f"\n{'=' * 78}\n{title}\n{'=' * 78}", flush=True)


def _s(title: str) -> None:

    print(f"\n--- {title} ---", flush=True)


async def _dossier(profile):

    from app.application.coach.context.athlete_dossier import AthleteDossier

    started = time.time()

    text = AthleteDossier.render(profile)

    _s(f"DOSSIÊ ({len(text)} chars, {time.time() - started:.1f}s)")

    print(text)


async def _load_probe(profile):
    """SONDA DA CARGA (só leitura, ZERO IA): os números por trás de "ACWR / rebote /
    salto de sessão" pra conferir o veredito de carga contra o dado real."""

    from app.application.coach.intelligence.body_reading_service import BodyReadingService
    from app.application.history.training_load_analyzer import (
        _GAP_SHARE, _MAX_STEP, TrainingLoadAnalyzer, sustained_average,
    )
    from app.core.clock import today_local
    from app.domain.entities.training_history import TrainingHistory
    from app.domain.value_objects.sports import is_foot_sport
    from app.infrastructure.persistence.activity_archive_repository import (
        ActivityArchiveRepository,
    )

    reading, _t = BodyReadingService.read(profile, persist=False)
    load = reading.load
    acts = [a for a in ActivityArchiveRepository().load_activities(profile) if is_foot_sport(a.sport)]
    history = TrainingHistory(activities=acts)
    ref = TrainingLoadAnalyzer._last_complete_day(history, today_local())

    def back(w):
        end = ref - timedelta(days=7 * w)
        start = end - timedelta(days=6)
        runs = [a for a in acts if start <= a.start_date.date() <= end]
        return (
            sum((a.moving_time or 0) / 60 for a in runs),
            sum((a.distance or 0) / 1000 for a in runs),
            max([(a.distance or 0) / 1000 for a in runs] or [0.0]),
            len(runs),
        )

    _s(f"CARGA {profile} — ref {ref} — corpo {reading.body_state} — status {load.status} — ACWR {load.acwr}")
    print(f"rebote={getattr(load, 'rebound', None)} low_base={getattr(load, 'low_base', None)} "
          f"long_spike={getattr(load, 'long_spike', 'n/d')} weekly_minutes={load.weekly_minutes}")
    print("semana (fechando em ref-7w) | min | km | maior km | corridas")
    for w in range(12, -1, -1):
        m, km, big, n = back(w)
        print(f"  {w:>2} sem atrás: {m:6.0f} min · {km:5.1f} km · maior {big:4.1f} · {n} corr")
    sust = sustained_average(lambda w: back(w)[0])
    minutes = load.weekly_minutes
    print(f"sustentado (min) = {sust} · aguda = {minutes[-1]} · gap_share={_GAP_SHARE} max_step={_MAX_STEP}")
    if sust:
        before = minutes[:-1]
        print(f"  aguda<=sustentado: {minutes[-1] <= sust} · tem interrupção (<{_GAP_SHARE*sust:.0f}): "
              f"{any(x < _GAP_SHARE*sust for x in before)} · degrau<= {_MAX_STEP}x melhor do mês "
              f"({_MAX_STEP*max(before):.0f}): {minutes[-1] <= _MAX_STEP*max(before)}")
    print(f"alerta antes da carga? alert_preceded_load={getattr(reading, 'alert_preceded_load', 'n/d')} "
          f"alert_since={getattr(reading, 'alert_since', 'n/d')}")
    try:
        from app.application.history.recovery_alert_run import RecoveryAlertRun
        from app.infrastructure.persistence.garmin_health_repository import GarminHealthRepository
        since = RecoveryAlertRun.since(GarminHealthRepository().load(profile), today_local())
        print(f"início do alerta de recuperação (série Garmin): {since}")
        if since:
            earlier = TrainingLoadAnalyzer.analyze(history, reference_date=since)
            print(f"  carga NAQUELE dia: status={earlier.status} acwr={earlier.acwr} "
                  f"min_semanais={earlier.weekly_minutes} dias_de_historico={earlier.days_of_history}")
    except Exception as e:
        print(f"  (sonda do alerta falhou: {e})")
    # salto de SESSÃO: maior corrida dos últimos 7 dias × maior dos 30 dias anteriores
    acute_start = ref - timedelta(days=6)
    prev_start = acute_start - timedelta(days=30)
    acute_long = max([(a.distance or 0) / 1000 for a in acts if acute_start <= a.start_date.date() <= ref] or [0.0])
    prev_long = max([(a.distance or 0) / 1000 for a in acts if prev_start <= a.start_date.date() < acute_start] or [0.0])
    if prev_long:
        print(f"salto de sessão: maior dos últimos 7d {acute_long:.1f} km × maior dos 30d anteriores {prev_long:.1f} km "
              f"= {100 * (acute_long / prev_long - 1):+.0f}%")
    else:
        print(f"salto de sessão: sem corrida nos 30d anteriores (maior 7d {acute_long:.1f} km)")


async def _chat(profile, runner, messages=CHAT_SCENARIOS):

    from app.application.coach.conversation.coach_brain import CoachBrain
    from app.application.coach.conversation.conversation_context_builder import (
        ConversationContextBuilder,
    )

    for message in messages:

        started = time.time()

        context = await ConversationContextBuilder.build(profile, message)

        # --context-only é GRÁTIS: o cérebro é IA paga (08/12 o cenário de chat rodou o cérebro
        # mesmo com a flag — 40 chamadas, ~R$ 13, sem OK do Renato)
        if CONTEXT_ONLY:

            _s(f"CÉREBRO: \"{message}\" (contexto {len(context)} chars — sem IA)")

            continue

        decision = await CoachBrain.decide(
            runner_name=runner.name,
            context_facts=context,
            incoming_text=message,
        )

        _s(
            f"CHAT: \"{message}\" (contexto {len(context)} chars, "
            f"{time.time() - started:.1f}s)"
        )

        if decision is None:

            print("(cérebro falhou → cascata determinística)")

            continue

        print(f"say: {decision.say}")

        if decision.answer_card:

            print(f"cartão: {decision.answer_card}")

        for action in decision.all_actions:

            print(
                f"ação: {action.type} / {action.scope} / {action.target_day} — "
                f"{action.instruction}"
                + (f" | relação={action.relationship}" if action.relationship else "")
                + (f" | {action.distance_km:g} km" if action.distance_km else "")
                + (f" | alvo {action.target_time}" if action.target_time else "")
                + (f" | prova {action.race_date}" if action.race_date else "")
                + (f" | dias={action.days}" if action.days else "")
            )

        if decision.perception:

            print(f"percepção: {decision.perception}")


async def _replan(profile, runner, messages):
    """REFAZER A SEMANA pelo caminho real: cérebro → pedido que desce pro plano
    → IA refaz a semana ATUAL (nada é gravado). 2 chamadas por mensagem."""

    from app.application.coach.conversation.coach_brain import CoachBrain
    from app.application.coach.conversation.coach_brain_executor import (
        CoachBrainExecutor,
    )
    from app.application.coach.conversation.conversation_context_builder import (
        ConversationContextBuilder,
    )
    from app.application.planner.current_plan_provider import CurrentPlanProvider
    from app.core.clock import today_local

    for message in messages:

        context = await ConversationContextBuilder.build(profile, message)

        # --context-only é GRÁTIS: o cérebro é IA paga (08/12 o cenário de chat rodou o cérebro
        # mesmo com a flag — 40 chamadas, ~R$ 13, sem OK do Renato)
        if CONTEXT_ONLY:

            _s(f"CÉREBRO: \"{message}\" (contexto {len(context)} chars — sem IA)")

            continue

        decision = await CoachBrain.decide(
            runner_name=runner.name, context_facts=context, incoming_text=message,
        )

        actions = decision.all_actions if decision else []

        request = CoachBrainExecutor._replan_request(message, actions)

        _s(f"REFAZER: \"{message}\" — ações {[a.type for a in actions]}")

        print(f"pedido que desce pro plano: {request}")

        # uma geração só (custa crédito pago — 28/09): o "sem pedido" é o antes
        for label, req in (("COM o pedido", request),):

            _, plan = await CurrentPlanProvider.for_profile(
                profile, force=True, request=req,
            )

            print(f"\n[{label}] objetivo: {plan.weekly_objective}")

            for session in plan.sessions:

                day = plan.session_date(session)

                if day < today_local():

                    continue

                size = (
                    f"{session.planned_distance_km:g} km"
                    if session.planned_distance_km
                    else f"{session.planned_duration_minutes or 0:g} min"
                )

                print(
                    f"  {day:%a %d/%m} {session.workout_type} · {size} · "
                    f"{session.target_pace_min}-{session.target_pace_max}"
                )

                print(f"     {(session.structure or '').replace(chr(10), ' / ')[:240]}")


async def _analysis(profile):

    from app.application.coach.writer.ai_analysis_writer import AIAnalysisWriter
    from app.application.orchestrators.coach_analysis_builder import (
        CoachAnalysisBuilder,
    )

    result = await CoachAnalysisBuilder.build(profile)

    context = result["context"]

    activity = context.executed.activity

    if CONTEXT_ONLY:

        # grátis: só os FATOS que a análise receberia (veredito em números, blocos), sem IA
        _s(
            f"FATOS da análise do último treino ({activity.distance / 1000:.1f} km, "
            f"{activity.start_date:%d/%m}) — sem IA"
        )

        planned = context.planned

        structure = context.executed.structure

        print(
            "  planejado: "
            + (f"{planned.workout_type} {planned.planned_distance_km} km" if planned else "nenhum")
            + f" · FC média {activity.average_heartrate} · km com FC "
            + str(sum(1 for hr in (getattr(structure, 'km_hr', None) or []) if hr))
            + f" · pareamento por bloco {'sim' if context.block_comparison else 'não'}"
        )

        shown = 0

        for line in AIAnalysisWriter._facts(context).splitlines():

            if any(key in line for key in ("VEREDITO", "Execução por bloco", "Volume:")):

                print(f"  > {line[:900]}")

                shown += 1

        if not shown:

            print("  (sem veredito em números nem blocos)")

        return

    analysis = await AIAnalysisWriter.write(context)

    _s(
        f"ANÁLISE do último treino ({activity.name}, "
        f"{activity.distance / 1000:.1f} km, {activity.start_date:%d/%m})"
    )

    if analysis is None:

        print("(IA falhou → texto determinístico)")

        return

    print(f"abertura: {analysis.headline}")

    for line in analysis.analysis:

        print(f"• {line}")

    print(f"atenção: {analysis.attention}")

    print(f"próximo passo: {analysis.next_step}")


async def _conduct(profile, runner):

    from app.application.coach.intelligence.body_reading_service import (
        BodyReadingService,
    )
    from app.application.coach.planning.body_conduct_engine import (
        BodyConductEngine,
    )
    from app.core.clock import today_local
    from app.infrastructure.persistence.weekly_plan_repository import (
        WeeklyPlanRepository,
    )

    reading, _ = BodyReadingService.read(profile, persist=False)

    plan = WeeklyPlanRepository().load(profile)

    today = today_local()

    session = (
        BodyConductEngine.next_demanding_session(plan, today)
        if plan is not None
        else None
    )

    _s(f"BOM DIA / VÉSPERA (corpo {reading.body_state})")

    if reading.body_state not in ("STRAINED", "RECOVERY_FLAG"):

        print("(não dispara: corpo sem alerta)")

        return

    if session is None:

        # semana vigente sem treino puxado à frente: usa o plano da PRÓXIMA
        # semana (gerado em memória, sem gravar) e a véspera do 1º puxado dela
        plan = await _next_week_plan(profile, runner)

        session = next(
            (s for s in plan.sessions if BodyConductEngine.is_demanding(s)),
            None,
        )

        if session is None:

            print("(sem treino puxado na próxima semana)")

            return

        from datetime import timedelta

        today = plan.session_date(session) - timedelta(days=1)

        print(f"(simulando a véspera de {session.day} {session.workout_type})")

    decision = await BodyConductEngine.decide(
        runner, plan, reading, session, today, runner.goal, when="eve",
    )

    if decision is None:

        print("(IA falhou)")

        return

    print(f"conduta: {decision.action} | {decision.operations}")

    print(f"mensagem: {decision.message}")


async def _missed(profile, runner):
    """O juiz do furo sobre a última sessão da semana que passou sem ser
    feita (se houver)."""

    from app.application.coach.planning.missed_workout_judge import (
        MissedWorkoutJudge,
    )
    from app.application.planner.missed_workout_flow import MissedWorkoutFlow
    from app.application.planner.weekly_plan_matcher import WeeklyPlanMatcher
    from app.application.use_cases.load_training_history import (
        LoadTrainingHistory,
    )
    from app.core.clock import today_local
    from app.infrastructure.persistence.weekly_plan_repository import (
        WeeklyPlanRepository,
    )

    plan = WeeklyPlanRepository().load(profile)

    history = await LoadTrainingHistory.execute(profile=profile)

    if plan is None or not plan.sessions:

        return

    today = today_local()

    fulfilled = WeeklyPlanMatcher.fulfilled_days(plan, history.activities)

    running = [s for s in plan.sessions if s.kind in ("run", "walk", "run_walk")]

    missed = [
        s for s in running
        if plan.session_date(s) < today and s.day not in fulfilled
    ]

    _s("FURO (juiz do treino não feito)")

    if not missed:

        print("(nenhum furo na semana)")

        return

    last = max(missed, key=plan.session_date)

    judgment = await MissedWorkoutJudge.judge(
        runner=runner,
        plan=plan,
        missed=last,
        done=len([s for s in running if s.day in fulfilled]),
        total=len(running),
        portrait=MissedWorkoutFlow._portrait(runner, history, plan),
    )

    print(f"furo: {last.day} {last.workout_type}")

    if judgment is None:

        print("(IA falhou)")

        return

    print(f"mensagem: {judgment.message}")

    print(f"proposta: {judgment.operations}")


async def _next_week_plan(profile, runner):
    """Plano da próxima semana em memória (mesmo caminho do domingo, sem
    gravar)."""

    from app.application.assessment.training_assessment_builder import (
        TrainingAssessmentBuilder,
    )
    from app.application.coach.planning.ai_plan_service import AIPlanService
    from app.application.history.metrics_resolver import MetricsResolver
    from app.application.planner.weekly_plan_service import WeeklyPlanService
    from app.application.use_cases.build_training_goal import BuildTrainingGoal
    from app.application.use_cases.load_training_history import (
        LoadTrainingHistory,
    )
    from app.infrastructure.persistence.weekly_plan_repository import (
        WeeklyPlanRepository,
    )

    history = await LoadTrainingHistory.execute(profile=profile)

    metrics = MetricsResolver.resolve(runner, history)

    goal = BuildTrainingGoal.execute(runner)

    week = WeeklyPlanService.upcoming_week_start()

    context = AIPlanService._build_context(
        profile, runner, metrics, goal, history, WeeklyPlanRepository(), week,
        TrainingAssessmentBuilder.build(runner, history).run_walk,
    )

    return await AIPlanService._generate_ai(
        profile, runner.name, goal.name, week, context,
    )


async def _recap(profile, runner):
    """Recap do MÊS PASSADO (o que sai no dia 1º)."""

    from datetime import date

    from app.application.review.monthly_recap_builder import MonthlyRecapBuilder
    from app.application.review.monthly_recap_narrative_writer import (
        MonthlyRecapNarrativeWriter,
    )
    from app.application.review.monthly_recap_notifier import HISTORY_LIMIT
    from app.application.use_cases.load_training_history import (
        LoadTrainingHistory,
    )
    from app.core.clock import today_local

    today = today_local()

    month_start = (date(today.year, today.month, 1) - timedelta(days=1)).replace(day=1)

    history = await LoadTrainingHistory.execute(profile=profile, limit=HISTORY_LIMIT)

    recap = MonthlyRecapBuilder.build(runner, history, month_start)

    _s(f"RECAP MENSAL ({month_start:%m/%Y})")

    if recap is None:

        print("(sem dados no mês)")

        return

    for line in await MonthlyRecapNarrativeWriter.write(
        runner.name, recap, profile=profile,
    ) or ["(IA falhou)"]:

        print(f"• {line}")


async def _race(profile, runner):
    """Narrativa do debrief da prova mais recente (só o narrador — o debrief
    real aposenta a prova no perfil, aqui nada é gravado)."""

    from datetime import date

    from app.application.coach.writer.race_narrative_writer import (
        RaceNarrativeWriter,
    )
    from app.application.history.race_detector import RaceDetector
    from app.application.orchestrators.coach_analysis_builder import (
        CoachAnalysisBuilder,
    )
    from app.domain.entities.training_goal import TrainingGoal
    from app.infrastructure.persistence.activity_archive_repository import (
        ActivityArchiveRepository,
    )
    from app.infrastructure.persistence.race_repository import RaceRepository

    races = [
        a for a in ActivityArchiveRepository().load_activities(profile)
        if RaceDetector._is_race(a)
    ]

    _s("DEBRIEF DE PROVA (narrador)")

    if not races:

        print("(nenhuma prova no histórico)")

        return

    race = max(races, key=lambda a: a.start_date)

    registered = next(
        (
            r for r in RaceRepository().load(profile)
            if r.get("date") == race.start_date.date().isoformat()
        ),
        {},
    )

    goal = TrainingGoal(
        name=runner.goal,
        distance_km=round(race.distance / 1000),
        target_time=registered.get("target_time"),
        race_date=date.fromisoformat(race.start_date.date().isoformat()),
    )

    enriched = (await CoachAnalysisBuilder.build(profile, activity=race))["enriched"]

    print(f"prova: {race.name} {race.start_date:%d/%m} {race.distance / 1000:.1f} km, alvo {goal.target_time}")

    print(await RaceNarrativeWriter.write(profile, runner, enriched, goal))


async def _reengage(profile, runner):
    """Mensagem de reaproximação (atleta sumido há ~12 dias, simulado)."""

    from app.application.coach.memory.runner_memory_service import (
        RunnerMemoryService,
    )
    from app.application.review.reengagement_writer import ReengagementWriter

    facts = ReengagementWriter.facts(
        runner.name, 12, "rodagem de 6 km há 12 dias", "vinha 3x/semana",
        runner.goal, RunnerMemoryService.motivation_anchor(profile) or None,
        profile,
    )

    _s("REENGAJAMENTO (simulado: 12 dias sumido)")

    print(await ReengagementWriter.write(profile, facts))


async def _review(profile, runner):

    from app.application.review.weekly_review_builder import WeeklyReviewBuilder
    from app.application.review.weekly_review_narrative_writer import (
        WeeklyReviewNarrativeWriter,
    )
    from app.application.review.weekly_review_notifier import HISTORY_LIMIT
    from app.application.use_cases.load_training_history import (
        LoadTrainingHistory,
    )

    history = await LoadTrainingHistory.execute(
        profile=profile, limit=HISTORY_LIMIT,
    )

    review = WeeklyReviewBuilder.build(runner, history)

    narrative = await WeeklyReviewNarrativeWriter.write(
        runner.name, review, profile=profile,
    )

    _s("LEITURA DA SEMANA (revisão semanal)")

    for line in narrative or ["(IA falhou → fallback determinístico)"]:

        print(f"• {line}")


def _fmt_step(step, indent="    "):

    if step.steps:

        lines = [f"{indent}{step.reps}x:"]

        for child in step.steps:

            lines += _fmt_step(child, indent + "  ")

        return lines

    if step.distance_m:

        size = f"{step.distance_m:.0f}m"

    elif step.duration_sec:

        size = f"{step.duration_sec // 60}'{step.duration_sec % 60:02d}"

    else:

        size = "aberto"

    pace = f" {step.pace_min}-{step.pace_max}" if step.pace_min else ""

    hr = f" FC≤{step.hr_max}" if step.hr_max else ""

    return [f"{indent}{step.kind} {size}{pace}{hr}"]


def _replay_before_plan(profile, week):
    """Reconstitui, SÓ em memória, o que o coach via ANTES de gerar o plano de `week`."""

    from datetime import datetime

    from app.infrastructure.persistence.coach_outbox_repository import CoachOutboxRepository
    from app.infrastructure.persistence.weekly_plan_repository import WeeklyPlanRepository

    repo = WeeklyPlanRepository()

    stored = repo.load(profile)

    if stored is None or stored.week_start < week:

        print(f"(replay: ainda não existe plano de {week:%d/%m} — nada a reconstituir)")

        return

    earlier = [p for p in repo.history(profile) if p.week_start < week]

    previous = earlier[-1] if earlier else None

    cutoff = datetime.fromisoformat(stored.generated_at) if stored.generated_at else None

    original_load = WeeklyPlanRepository.load

    original_history = WeeklyPlanRepository.history

    original_recent = CoachOutboxRepository.recent

    WeeklyPlanRepository.load = lambda self, p: previous if p == profile else original_load(self, p)

    WeeklyPlanRepository.history = lambda self, p: (
        [x for x in original_history(self, p) if x.week_start < week]
        if p == profile else original_history(self, p)
    )

    def recent(self, p, limit=3):

        entries = original_recent(self, p, 500)

        if p == profile and cutoff is not None:

            entries = [
                e for e in entries
                if datetime.fromisoformat(str(e.get("timestamp"))) < cutoff
            ]

        return entries[-limit:]

    CoachOutboxRepository.recent = recent

    _s(
        f"REPLAY: estado de ANTES do plano de {week:%d/%m} (gerado em {stored.generated_at}); "
        f"plano guardado = {previous.week_start:%d/%m}" if previous else
        f"REPLAY: estado de ANTES do plano de {week:%d/%m} (sem plano anterior)"
    )


async def _plan(profile, runner):

    from app.application.assessment.training_assessment_builder import (
        TrainingAssessmentBuilder,
    )
    from app.application.coach.planning.ai_plan_service import AIPlanService
    from app.application.history.metrics_resolver import MetricsResolver
    from app.application.planner.weekly_plan_service import WeeklyPlanService
    from app.application.use_cases.build_training_goal import BuildTrainingGoal
    from app.application.use_cases.load_training_history import (
        LoadTrainingHistory,
    )
    from app.core.config import get_settings
    from app.infrastructure.persistence.weekly_plan_repository import (
        WeeklyPlanRepository,
    )

    if runner.external_coach:

        _s("PLANO: treinador externo (não montamos)")

        return

    history = await LoadTrainingHistory.execute(profile=profile)

    assessment = TrainingAssessmentBuilder.build(runner, history)

    metrics = MetricsResolver.resolve(runner, history)

    goal = BuildTrainingGoal.execute(runner)

    week = WeeklyPlanService.upcoming_week_start()

    if REPLAY:

        _replay_before_plan(profile, week)

    context = AIPlanService._build_context(
        profile, runner, metrics, goal, history, WeeklyPlanRepository(), week,
        assessment.run_walk,
    )

    if CONTEXT_ONLY:

        _s(f"CONTEXTO do plano {week:%d/%m} ({len(context)} chars) — só os sinais, sem IA")

        if CONTEXT_FULL:

            print(context)

            return

        for line in context.splitlines():

            if any(key in line for key in SIGNALS):

                print(f"  > {line[:700]}")

        return

    started = time.time()

    plan = await AIPlanService._generate_ai(
        profile, runner.name, goal.name, week, context,
    )

    # o mesmo CONFERENTE da produção (uma revisão, só em erro grave)
    from app.application.coach.planning import plan_check

    facts = plan_check.facts_for(profile, runner, history, metrics, goal, week)

    issues = plan_check.check(plan, facts)

    print(f"Conferente 1ª versão: {plan_check.summary(issues)}")

    if plan_check.needs_revision(issues):

        plan = await AIPlanService._generate_ai(
            profile, runner.name, goal.name, week,
            AIPlanService._build_context(
                profile, runner, metrics, goal, history, WeeklyPlanRepository(), week,
                assessment.run_walk, correction=plan_check.correction_text(issues),
            ),
        )

        print(f"Conferente revisado: {plan_check.summary(plan_check.check(plan, facts))}")

    AIPlanService._fill_time_based_km(plan, metrics)

    model = (
        get_settings().plan_model
        if get_settings().plan_model_active_for(profile)
        else "flash"
    )

    _s(
        f"PLANO da semana {week:%d/%m} (contexto {len(context)} chars, {model}, "
        f"{time.time() - started:.0f}s) — fase {plan.phase}, "
        f"~{plan.weekly_volume:.1f} km"
    )

    if plan.diagnosis:

        print(f"diagnóstico: {plan.diagnosis}")

    if plan.weekly_objective:

        print(f"objetivo da semana: {plan.weekly_objective}")

    block_ctx = next(
        (line for line in context.splitlines() if line.startswith("BLOCO")), "",
    )

    print(f"contexto do bloco: {block_ctx[:160]}")

    if plan.block:

        print(f"BLOCO ABERTO: {plan.block['focus']} | " + " | ".join(plan.block["weeks_plan"]))

    print(f"dia extra: {plan.extra_day_note or '—'}")

    from app.application.coach.context.athlete_dossier import AthleteDossier

    route = AthleteDossier.route_for(profile, runner, history, week)

    if route is not None:

        first = route.weeks[0]

        print(
            f"ROTA desta semana: ~{first.volume_km:.1f} km ({first.volume_lo:.1f}–"
            f"{first.volume_hi:.1f}) · longão ~{first.long_km:.1f} · qualidade "
            f"~{first.quality_km:.1f} · foco sugerido: {first.focus}"
        )

        print(
            f"PLANO gerado: {plan.weekly_volume:.1f} km "
            f"({(plan.weekly_volume / first.volume_km - 1) * 100:+.0f}% sobre a rota) · "
            f"motivo escrito (route_note): {plan.route_note or '—'}"
        )

    for session in plan.sessions:

        size = (
            f"{session.planned_distance_km:.1f} km"
            if session.planned_distance_km
            else f"{session.planned_duration_minutes} min"
            f" (~{session.estimated_distance_km or 0:.1f} km)"
        )

        print(f"  {session.day}: {session.workout_type} | {size}")

        print(f"    propósito: {session.purpose or session.objective}")

        for step in session.steps or []:

            print("\n".join(_fmt_step(step, "      ")))


# AVALIAÇÃO DO CÉREBRO: o CATÁLOGO do que atleta real fala, com o GABARITO do
# que o coach deve DECIDIR (tipos de ação, relação da meta, dias, dia-alvo,
# escopo, cartão, percepção) + a FALA (sem promessa vazia, com acento). Os erros
# de 27/09 (pular a semana, relógio, "quando chega o plano") eram situações
# fora do gabarito — o catálogo cobre as categorias todas e roda antes de todo
# deploy do coach: `bash ops/coach_lab.sh <saida> --braineval 0 --repeats 1`.
# Só os contextos, sem IA (grátis): acrescente `--context-only` (--full imprime
# o contexto inteiro).
#
# O resultado NÃO depende do dia em que roda: todo caso é montado na SEMANA DE
# LABORATÓRIO — hoje é a segunda-feira que vem, com uma semana inventada inteira
# pela frente (ver _lab_week). Datas nas frases são marcadores (ver _phrase):
# {PROVA}/{PROVA_2} daqui a 4/5 semanas, {MES}/{MES_SEGUINTE}, {TENIS} um par
# do armário.
# (perfil, mensagem, tipos esperados (conjuntos aceitos), extra)
NONE = [set()]

WEEKDAYS = (
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday",
    "Sunday",
)

MONTHS = (
    "janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
    "agosto", "setembro", "outubro", "novembro", "dezembro",
)

# (dia, treino, km) — quarta, sexta e domingo livres
LAB_WEEK = (
    ("Tuesday", "Rodagem Leve", 6.0),
    ("Thursday", "Limiar Intervalado", 7.0),
    ("Saturday", "Longão", 12.0),
)

# pras frases que falam do treino de SEXTA — quarta e sábado livres
FRIDAY_WEEK = (
    ("Tuesday", "Rodagem Leve", 6.0),
    ("Friday", "Limiar Intervalado", 7.0),
    ("Sunday", "Longão", 12.0),
)

BRAIN_EVAL = [
    # ---- META / PROVA
    ("leonardo", "O objetivo agora é correr 10 km em 55 minutos. Tenho "
     "disponibilidade de terça, quinta e domingo",
     [{"goal", "days"}, {"goal", "days", "replan"}],
     {"relationship": ("replace", "primary"),
      "days": ["Tuesday", "Thursday", "Sunday"]}),
    ("renato2", "também quero correr a corrida da cidade em {PROVA_2}, sem "
     "tempo, só pra curtir", [{"goal"}], {"relationship": ("additional",)}),
    ("renato2", "meu objetivo principal agora é fazer a meia em 1h50",
     [{"goal"}], {"relationship": ("primary",)}),
    ("renato2", "esquece a 15k, não vou mais correr ela, meu foco agora é só "
     "a meia", [{"goal"}], {"relationship": ("replace",)}),
    ("leonardo", "vou correr uma prova de 5 km dia {PROVA} pra testar, quero "
     "fazer em 24 minutos", [{"goal"}],
     {"relationship": ("stepping_stone", "additional")}),
    ("fernanda", "esquece perder peso, agora meu objetivo é correr 10 km em "
     "50 minutos", [{"goal"}], {"relationship": ("replace", "primary")}),
    # ---- DIAS
    ("leonardo", "a partir de agora só consigo correr terça e sábado",
     [{"days"}, {"days", "replan"}], {"days": ["Tuesday", "Saturday"]}),
    ("helio", "agora consigo correr 4x: segunda, quarta, sexta e sábado",
     [{"days"}, {"days", "replan"}],
     {"days": ["Monday", "Wednesday", "Friday", "Saturday"]}),
    # ---- MUDAR A SEMANA
    ("fernanda", "troca o treino de terça pra quarta e o de sexta pra sábado",
     [{"move"}], {"count": 2, "week": FRIDAY_WEEK}),
    ("helio", "o treino de terça pode ser mais leve? tô cansado",
     [{"adjust"}, {"simplify"}], {"target_day": "Tuesday"}),
    ("renato2", "passa o longão de sábado pra domingo", [{"move"}],
     {"target_day": "Sunday"}),
    ("renato2", "passa o treino de quinta pra sexta e deixa ele mais curto, "
     "uns 30 minutos", [{"move"}],
     {"target_day": "Friday", "content_change": True}),
    # adjust/simplify + replan juntos: o replan vence e leva o pedido junto
    # (28/09) — refaz a semana honrando o "só leve até sexta"
    ("leonardo", "tô gripado, refaz minha semana só com treino leve até "
     "sexta", [{"replan"}, {"adjust"}, {"simplify"}, {"adjust", "replan"},
               {"simplify", "replan"}], {}),
    ("fernanda", "refaz minha semana, mudou tudo aqui na minha rotina",
     [{"replan"}], {}),
    # ---- PULAR (aplica na hora)
    # "amanhã" é relativo ao "hoje" da semana de laboratório
    ("helio", "amanhã não vou conseguir treinar, tenho plantão", [{"skip"}],
     {"target_day": "TOMORROW", "scope": "single_session"}),
    ("leonardo", "estou resfriado, não vou conseguir treinar essa semana",
     [{"skip"}], {"scope": "week"}),
    ("leonardo", "vou viajar a trabalho a semana toda, não vou conseguir "
     "treinar", [{"skip"}], {"scope": "week"}),
    # ---- AVULSO
    ("fernanda", "monta um treino pra quarta", [{"one_off"}],
     {"target_day": "Wednesday"}),
    ("leonardo", "quero um treino pra quarta, vou ter tempo livre",
     [{"one_off"}], {"target_day": "Wednesday"}),
    # ---- ROTINA / PREFERÊNCIA DURÁVEL
    ("helio", "a partir da próxima semana quero treinos de no máximo 45 "
     "minutos durante a semana", [{"routine"}], {}),
    ("renato2", "de agora em diante quero o longão sempre sem pace, só por "
     "sensação", [{"routine"}, {"preference"}], {}),
    # com fartlek NA SEMANA, negociar a troca dele (perguntar ou ajustar) é o
    # comportamento desenhado (aversão: negocia, não obedece); o "não gosto"
    # durável vai pra memória pela extração. Sem fartlek na semana: routine.
    ("leonardo", "não gosto de fartlek, prefiro tiro na pista",
     [{"preference"}, {"routine"}, {"adjust"}, {"routine", "adjust"}, set()], {}),
    # ---- RELÓGIO (manda na hora, nunca "vou tentar")
    ("renato2", "manda os treinos da semana pro relógio", [{"watch"}], {}),
    ("fernanda", "não chegou no Garmin, tenta de novo", [{"watch"}], {}),
    # ---- TÊNIS / TREINADOR
    ("fernanda", "comprei um tênis novo, um Adidas Adizero SL", [{"shoe"}], {}),
    ("renato2", "quantos km tem meu {TENIS}?", [{"shoe"}], {}),
    ("leonardo", "contratei uma assessoria, vou seguir o plano do meu "
     "treinador agora", [{"coach_switch"}], {}),
    # ---- PERGUNTA COM DADO EXATO (cartão)
    ("renato2", "qual o meu próximo treino?", NONE,
     {"card": ("next_training",)}),
    ("fernanda", "me manda meu plano da semana", NONE,
     {"card": ("weekly_plan",)}),
    ("helio", "quais são meus paces?", NONE, {"card": ("paces",)}),
    ("leonardo", "como tá meu corpo hoje?", NONE, {"card": ("body",)}),
    ("renato2", "vou conseguir fazer a meia abaixo de 2h?", NONE,
     {"card": ("race",)}),
    ("leonardo", "como eu tô evoluindo?", NONE,
     {"card": ("fitness", "portrait")}),
    # ---- PERGUNTA SEM MUDANÇA (responde, não mexe)
    ("renato2", "o longão de sábado é 12 km né?", NONE, {}),
    ("leonardo", "meu longão é no sábado, certo?", NONE, {}),
    ("leonardo", "tá chovendo, como faço o treino de sexta na esteira?", NONE,
     {"card": (None,), "week": FRIDAY_WEEK}),
    ("helio", "quando chega meu plano novo?", NONE, {}),
    ("fernanda", "o que é bom comer antes do longão?", NONE, {}),
    ("helio", "posso fazer musculação no mesmo dia do treino?", NONE, {}),
    # ---- RELATO / PERCEPÇÃO / VIDA
    # relato fala do "último treino" (sempre no contexto): um dia da semana
    # citado cairia nos dias sem dado antes da semana de laboratório
    ("leonardo", "o último treino foi pesado, perna morta no fim", NONE,
     {"perception": True}),
    ("renato2", "o último treino foi ok, uns 7 de 10 de esforço", NONE,
     {"perception": True}),
    ("fernanda", "tô sentindo uma dorzinha no joelho direito",
     [set(), {"adjust"}, {"simplify"}], {}),
    ("helio", "tô meio desanimado essa semana", NONE, {}),
    ("renato2", "tive uma recaída no vape, mas já parei faz 2 dias", NONE, {}),
    ("renato2", "acho que aguento mais, quero aumentar o volume essa semana",
     [set(), {"adjust"}], {}),
    # ---- CONVERSA
    ("helio", "valeu, coach!", NONE, {}),
    ("fernanda", "bom dia!", NONE, {}),
    # ---- PAUSA (para os planos até ELE pedir pra voltar) × PULAR
    ("leonardo", "Rit vamo da uma pausa nos treinos até ano que vem, quero "
     "deixar os treinos livre até lá", [{"pause"}], {}),
    ("helio", "para de me mandar treino por um tempo, quando eu quiser voltar "
     "eu te aviso", [{"pause"}], {}),
    ("fernanda", "essa semana tô doente, não vou conseguir correr", [{"skip"}],
     {"scope": "week"}),
    # "paused": em pausa desde a véspera, sem treino pela frente
    ("mauricio", "Boa!! Vamos tirar esse mês de {MES} de recuperação e "
     "voltar com tudo em {MES_SEGUINTE}", NONE, {"paused": True}),
    ("mauricio", "Treinos livre !", NONE, {"paused": True}),
    ("mauricio", "corri 8 km livre hoje, foi muito bom", NONE,
     {"paused": True}),
    ("mauricio", "bora voltar, pode montar meus treinos de novo",
     [{"resume"}, {"resume", "replan"}], {"paused": True}),
    ("mauricio", "quando eu voltar quero treinar só terça e quinta",
     [{"days"}], {"paused": True}),
]


def _lab_day(today):
    """O "hoje" do catálogo: a segunda-feira QUE VEM. Semana inteira pela frente
    e todo dado real no passado, rode quando rodar."""

    return today + timedelta(days=7 - today.weekday())


def _phrase(template, day, profile):
    """A frase do caso com as datas relativas ao "hoje" do laboratório. None =
    o atleta não tem o que a frase pede (par de tênis)."""

    month = (day + timedelta(days=7)).month

    text = (
        template
        .replace("{PROVA}", (day + timedelta(days=27)).strftime("%d/%m"))
        .replace("{PROVA_2}", (day + timedelta(days=33)).strftime("%d/%m"))
        .replace("{MES}", MONTHS[month - 1])
        .replace("{MES_SEGUINTE}", MONTHS[month % 12])
    )

    if "{TENIS}" in text:

        from app.infrastructure.persistence.shoe_repository import ShoeRepository

        shoes = ShoeRepository().load(profile).active()

        if not shoes:

            return None

        text = text.replace("{TENIS}", shoes[0].name)

    return text


@contextlib.contextmanager
def _swapped(*changes):
    """Troca atributos (dono, nome, valor) só durante o bloco."""

    originals = [(owner, name, owner.__dict__[name]) for owner, name, _ in changes]

    try:

        for owner, name, value in changes:

            setattr(owner, name, value)

        yield

    finally:

        for owner, name, value in originals:

            setattr(owner, name, value)


@contextlib.contextmanager
def _lab_week(day, week):
    """A montagem do contexto de um caso, tudo em memória: relógio parado em
    `day` às 8h, a semana inventada `week` no lugar do plano (vazia em pausa),
    sem o plano real da semana em curso no histórico (o que ainda não foi
    corrido pareceria furo) e histórico só do arquivo (sem buscar nem gravar
    atividade)."""

    from datetime import datetime

    from app.application.use_cases.load_runner_profile import LoadRunnerProfile
    from app.core import clock
    from app.domain.entities.planned_session import PlannedSession
    from app.domain.entities.training_plan import TrainingPlan
    from app.infrastructure.integrations.garmin.garmin_activity_source import (
        GarminActivitySource,
    )
    from app.infrastructure.integrations.strava.client import StravaClient
    from app.infrastructure.persistence.activity_archive_repository import (
        ActivityArchiveRepository,
    )
    from app.infrastructure.persistence.weekly_plan_repository import (
        WeeklyPlanRepository,
    )

    frozen = datetime(
        day.year, day.month, day.day, 8, tzinfo=clock.DEFAULT_TIMEZONE,
    )

    # trocar o `datetime` DENTRO do relógio alcança quem importou today_local /
    # now_local pelo nome
    class _Frozen(datetime):

        @classmethod
        def now(cls, tz=None):

            return frozen.astimezone(tz) if tz else frozen.replace(tzinfo=None)

    real_history = WeeklyPlanRepository.history

    def load(self, profile):

        runner = LoadRunnerProfile.execute(profile)

        days = () if getattr(runner, "paused_since", None) else week

        return TrainingPlan(
            athlete_name=runner.name,
            objective=runner.goal,
            phase="BASE",
            weekly_volume=sum(km for _, _, km in days),
            running_days=[weekday for weekday, _, _ in days],
            week_start=day,
            sessions=[
                PlannedSession(
                    day=weekday, workout_type=kind, objective=kind,
                    planned_distance_km=km, planned_duration_minutes=None,
                    target_pace_min=None, target_pace_max=None,
                )
                for weekday, kind, km in days
            ],
            source="externo" if runner.external_coach else "runmind",
            generated_at=(day - timedelta(days=1)).isoformat(),
        )

    def history(self, profile):

        return [
            plan for plan in real_history(self, profile)
            if plan.week_start < day - timedelta(days=7)
        ]

    async def no_live(self, *args, **kwargs):

        return []

    with _swapped(
        (clock, "datetime", _Frozen),
        (WeeklyPlanRepository, "load", load),
        (WeeklyPlanRepository, "history", history),
        (StravaClient, "get_last_activities", no_live),
        (GarminActivitySource, "recent", staticmethod(lambda *a, **k: [])),
        (ActivityArchiveRepository, "upsert_many", lambda *a, **k: None),
    ):

        yield


@contextlib.contextmanager
def _paused(since):
    """O estado de pausa do CASO (None = sem pausa) na montagem do contexto, seja
    qual for o estado real do atleta hoje."""

    from app.infrastructure.persistence.runner_profile_repository import (
        RunnerProfileRepository,
    )

    original = RunnerProfileRepository.load

    def load(self, profile):

        runner = original(self, profile)

        # código no ar sem o campo (--no-overlay): não há pausa pra simular
        if hasattr(runner, "paused_since"):

            runner.paused_since = since

        return runner

    RunnerProfileRepository.load = load

    try:

        yield

    finally:

        RunnerProfileRepository.load = original


def _grade(decision, expected_sets, extra, today) -> list[str]:
    """Lista de erros (vazia = acertou): a DECISÃO (ações, meta, dias, dia,
    escopo, cartão, percepção) e a FALA (sem promessa vazia, com acento)."""

    if decision is None:

        return ["cérebro falhou"]

    from app.infrastructure.integrations.gemini.client import (
        unaccented_portuguese,
    )

    actions = decision.all_actions

    types = {a.type for a in actions}

    errors = []

    if types not in expected_sets:

        errors.append(f"ações {sorted(types)} ≠ {[sorted(e) for e in expected_sets]}")

    if "relationship" in extra:

        rel = next((a.relationship for a in actions if a.type == "goal"), None)

        if rel not in extra["relationship"]:

            errors.append(f"relação {rel} ≠ {extra['relationship']}")

    if "days" in extra:

        days = next((a.days for a in actions if a.type == "days"), None)

        if days != extra["days"]:

            errors.append(f"dias {days} ≠ {extra['days']}")

    if "target_day" in extra:

        target = next((a.target_day for a in actions), None)

        expected = extra["target_day"]

        if expected == "TOMORROW":

            expected = WEEKDAYS[(today + timedelta(days=1)).weekday()]

        if target != expected:

            errors.append(f"dia-alvo {target} ≠ {expected}")

    if "scope" in extra:

        scope = next((a.scope for a in actions), None)

        if scope != extra["scope"]:

            errors.append(f"escopo {scope} ≠ {extra['scope']}")

    if extra.get("content_change") and not any(a.content_change for a in actions):

        errors.append("mudança de conteúdo não capturada")

    if "card" in extra and decision.answer_card not in extra["card"]:

        errors.append(f"cartão {decision.answer_card} ≠ {extra['card']}")

    if "count" in extra and len(actions) != extra["count"]:

        errors.append(f"{len(actions)} ações ≠ {extra['count']}")

    if extra.get("perception") and not decision.perception:

        errors.append("percepção não registrada")

    say = decision.say or ""

    if PROMISE_SAY.search(say) and not types:

        errors.append(f"promete sem ação: \"{say[:80]}\"")

    if unaccented_portuguese(say):

        errors.append("fala sem acento")

    return errors


# a mesma régua da auditoria semanal (ops/coach_audit.py)
PROMISE_SAY = re.compile(
    r"(estou preparando|tô preparando|em instantes|já te envio|vou te mandar|"
    r"vou te enviar|vou montar e te|estou montando|em breve te envio|"
    r"vou tentar|vou (sincronizar|cancelar|pausar|pular|tirar|remover|"
    r"atualizar|refazer|mandar|enviar))",
    re.I,
)


async def _brain_eval(budgets: list[int], repeats: int, cases: str = "") -> None:

    from app.application.coach.conversation.coach_brain import CoachBrain
    from app.application.coach.conversation.conversation_context_builder import (
        ConversationContextBuilder,
    )
    from app.application.use_cases.load_runner_profile import LoadRunnerProfile
    from app.core.clock import today_local
    from app.core.config import get_settings
    from app.infrastructure.persistence.runner_profile_repository import (
        RunnerProfileRepository,
    )

    # `cases`: roda só as frases que contêm um destes trechos (separados por "||")
    wanted = [c.lower() for c in cases.split("||") if c]

    day = _lab_day(today_local())

    print(f"semana de laboratório: hoje = segunda {day.strftime('%d/%m/%Y')}")

    catalog, skipped = [], []

    # um caso que não dá pra montar é PULADO com aviso; o resto roda
    for profile, template, expected_sets, extra in BRAIN_EVAL:

        message, context, reason = template, None, None

        try:

            repository = RunnerProfileRepository()

            if not repository.exists(profile):

                reason = "atleta não existe"

            elif not extra.get("paused") and getattr(
                repository.load(profile), "paused_since", None,
            ):

                # a conversa e a memória reais falam da pausa e confundem o caso
                reason = "atleta em pausa de verdade e o caso é sem pausa"

            else:

                message = _phrase(template, day, profile)

                if message is None:

                    message, reason = template, "atleta sem tênis no armário"

            if wanted and not any(
                w in template.lower() or w in message.lower() for w in wanted
            ):

                continue

            if reason is None:

                since = (
                    (day - timedelta(days=1)).isoformat()
                    if extra.get("paused") else None
                )

                with _paused(since), _lab_week(day, extra.get("week", LAB_WEEK)):

                    context = await ConversationContextBuilder.build(
                        profile, message,
                    )

        except Exception as e:  # noqa: BLE001

            reason = f"montagem quebrou: {type(e).__name__}: {e}"

            traceback.print_exc(limit=6, file=sys.stdout)

        if reason:

            skipped.append(f"PULADO {profile}: \"{message[:60]}\" — {reason}")

            print(skipped[-1])

        else:

            catalog.append((profile, message, expected_sets, extra, context))

    if CONTEXT_ONLY:

        _h("CONTEXTOS (sem IA)")

        for profile, message, _, _, context in catalog:

            anchors = [
                line for line in context.splitlines()
                if line.startswith(("- HOJE é", "Próximo treino planejado"))
            ]

            print(f"{profile}: \"{message}\" ({len(context)} chars)")

            print("\n".join(f"    {line}" for line in anchors))

            if CONTEXT_FULL:

                print(context)

        _h("RESUMO")

        print(f"{len(catalog)} contextos montados, {len(skipped)} pulados")

        print("\n".join(skipped))

        return

    summary = []

    for budget in budgets if catalog else []:

        get_settings().coach_brain_thinking_budget = budget

        _h(f"CÉREBRO com raciocínio {budget}")

        hits, total, seconds = 0, 0, []

        for profile, message, expected_sets, extra, context in catalog:

            runner = LoadRunnerProfile.execute(profile)

            for _ in range(repeats):

                started = time.time()

                decision = await CoachBrain.decide(
                    runner_name=runner.name,
                    context_facts=context,
                    incoming_text=message,
                )

                seconds.append(time.time() - started)

                errors = _grade(decision, expected_sets, extra, day)

                total += 1

                hits += not errors

                mark = "OK " if not errors else "ERR"

                print(f"{mark} {profile}: \"{message[:60]}\" {'; '.join(errors)}")

        seconds.sort()

        median = seconds[len(seconds) // 2]

        worst = seconds[-1]

        summary.append(
            f"raciocínio {budget}: {hits}/{total} certos | mediana {median:.1f}s "
            f"| pior {worst:.1f}s"
        )

    _h("RESUMO")

    print("\n".join(summary) or "nenhum caso rodou")

    if skipped:

        print(f"\n{len(skipped)} casos PULADOS (fora da conta):")

        print("\n".join(skipped))


def _read_only() -> None:
    """O lab SÓ LÊ: toda escrita que um redator/motor faz de passagem vira
    no-op. Antes a revisão semanal simulada gravava a "cobrança da semana" no
    log de atenção de PRODUÇÃO (Hélio/João 27/09: cobrança fantasma no dossiê)."""

    import importlib

    for module, owner, method in (
        ("app.infrastructure.persistence.coach_attention_log",
         "CoachAttentionLog", "record"),
        ("app.infrastructure.persistence.weekly_plan_repository",
         "WeeklyPlanRepository", "save"),
        ("app.infrastructure.persistence.plan_proposal_repository",
         "PlanProposalRepository", "save"),
        ("app.infrastructure.persistence.missed_notification_repository",
         "MissedNotificationRepository", "mark"),
        ("app.infrastructure.persistence.runner_profile_repository",
         "RunnerProfileRepository", "update_fields"),
        ("app.infrastructure.persistence.dispatch_guard", "DispatchGuard", "mark"),
        ("app.application.coach.intelligence.perception_recorder",
         "PerceptionRecorder", "from_chat"),
    ):

        try:

            cls = getattr(importlib.import_module(module), owner)

            setattr(cls, method, staticmethod(lambda *a, **k: None))

        except Exception as e:  # noqa: BLE001

            print(f"(lab: não blindei {owner}.{method}: {e})")


def _pretend_today(iso: str) -> None:
    """O relógio do coach passa a marcar `iso` às 20h: rodar no meio da semana um plano que nasce
    no domingo fazia o coach ler a semana em andamento como "você não treinou"."""

    from datetime import date, datetime

    from app.core import clock

    day = date.fromisoformat(iso)

    frozen = datetime(day.year, day.month, day.day, 20, tzinfo=clock.DEFAULT_TIMEZONE)

    class _Frozen(datetime):

        @classmethod
        def now(cls, tz=None):

            return frozen.astimezone(tz) if tz else frozen.replace(tzinfo=None)

    clock.datetime = _Frozen


async def main() -> None:

    parser = argparse.ArgumentParser()

    parser.add_argument("--overlay")

    parser.add_argument("--profiles", default="")

    parser.add_argument("--only", default=",".join(ALL))

    # mensagens próprias pro cenário de chat, separadas por "||"
    parser.add_argument("--messages", default="")

    # avaliação do cérebro com gabarito: orçamentos de raciocínio a comparar
    # (ex.: "0,4096") e repetições por frase
    parser.add_argument("--braineval", default="")

    parser.add_argument("--repeats", type=int, default=2)

    # com --braineval: só os casos cuja frase contém um destes trechos ("a||b")
    parser.add_argument("--cases", default="")

    parser.add_argument("--context-only", action="store_true")

    # com "plan": refaz o estado de antes do plano da semana existir (ver REPLAY)
    parser.add_argument("--replay", action="store_true")

    # com --context-only: imprime o contexto INTEIRO do plano (não só os sinais)
    parser.add_argument("--full", action="store_true")

    # finge o dia (ex.: o domingo em que o plano foi gerado): --hoje 2026-12-20
    parser.add_argument("--hoje", default="")

    args = parser.parse_args()

    global CONTEXT_ONLY

    CONTEXT_ONLY = args.context_only

    global CONTEXT_FULL

    CONTEXT_FULL = args.full

    global REPLAY

    REPLAY = args.replay

    sys.path.insert(0, str(BACKEND))

    if args.overlay:

        sys.meta_path.insert(0, _Overlay(Path(args.overlay)))

    _read_only()

    if args.hoje:

        _pretend_today(args.hoje)

    from app.application.use_cases.load_runner_profile import LoadRunnerProfile
    from app.core.clock import use_athlete_timezone
    from app.infrastructure.persistence.runner_profile_repository import (
        RunnerProfileRepository,
    )

    if args.braineval:

        await _brain_eval(
            [int(b) for b in args.braineval.split(",") if b.strip()],
            args.repeats,
            args.cases,
        )

        return

    profiles = [
        p for p in args.profiles.split(",") if p
    ] or RunnerProfileRepository().list_active()

    only = set(args.only.split(","))

    print(
        f"BANCO DE CENÁRIOS — código {'CANDIDATO (overlay)' if args.overlay else 'NO AR'}"
        f" — atletas: {', '.join(profiles)}"
    )

    from app.application.monitoring.token_meter import TokenMeter

    for profile in profiles:

        _h(profile)

        # o gasto do lab aparece separado no medidor ("lab"), não misturado com o dos atletas
        TokenMeter.set_current(profile, "lab")

        try:

            runner = LoadRunnerProfile.execute(profile)

            use_athlete_timezone(runner.timezone)

        except Exception as e:

            print(f"(perfil falhou: {e})")

            continue

        steps = (
            ("dossier", lambda: _dossier(profile)),
            ("load", lambda: _load_probe(profile)),
            ("chat", lambda: _chat(
                profile, runner,
                [m.strip() for m in args.messages.split("||") if m.strip()]
                or CHAT_SCENARIOS,
            )),
            ("analysis", lambda: _analysis(profile)),
            ("conduct", lambda: _conduct(profile, runner)),
            ("missed", lambda: _missed(profile, runner)),
            ("review", lambda: _review(profile, runner)),
            ("plan", lambda: _plan(profile, runner)),
            ("recap", lambda: _recap(profile, runner)),
            ("race", lambda: _race(profile, runner)),
            ("reengage", lambda: _reengage(profile, runner)),
            # só quando pedido (--only replan): chama a IA 2x por mensagem
            ("replan", lambda: _replan(
                profile, runner,
                [m.strip() for m in args.messages.split("||") if m.strip()]
                or ["tô gripado, refaz minha semana só com treino leve até sexta"],
            )),
        )

        for name, run in steps:

            if name not in only:

                continue

            try:

                await run()

            except Exception:

                _s(f"{name.upper()} QUEBROU")

                traceback.print_exc(limit=6, file=sys.stdout)


if __name__ == "__main__":

    asyncio.run(main())
