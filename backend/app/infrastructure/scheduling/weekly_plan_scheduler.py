from datetime import datetime, timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.application.coach.intelligence.coach_reconcile_notifier import (
    CoachReconcileNotifier,
)
from app.application.coach.intelligence.athlete_return import AthleteReturn
from app.application.garmin.garmin_activity_poller import (
    GarminActivityPoller,
)
from app.application.garmin.garmin_health_poller import (
    GarminHealthPoller,
)
from app.application.garmin.watch_update_reminder_notifier import (
    WatchUpdateReminderNotifier,
)
from app.application.planner.morning_briefing_notifier import (
    TICK as MORNING_BRIEFING_TICK,
)
from app.application.planner.morning_briefing_notifier import (
    MorningBriefingNotifier,
)
from app.application.planner.weekly_plan_notifier import WeeklyPlanNotifier
from app.application.races.race_intel_service import RaceIntelService
from app.application.review.monthly_recap_notifier import (
    MonthlyRecapNotifier,
)
from app.application.review.race_companion_notifier import (
    RaceCompanionNotifier,
)
from app.application.review.reengagement_notifier import (
    ReengagementNotifier,
)
from app.application.review.weekly_review_notifier import WeeklyReviewNotifier
from app.application.review.wellbeing_followup_notifier import (
    WellbeingFollowUpNotifier,
)
from app.application.strava.strava_activity_catchup import (
    StravaActivityCatchup,
)
from app.application.strava.strava_activity_renamer import (
    StravaActivityRenamer,
)
from app.core.clock import DEFAULT_TIMEZONE
from app.core.config import get_settings
from app.infrastructure.backup.storage_backup import StorageBackup
from app.infrastructure.integrations.evolution.connection_watchdog import (
    ConnectionWatchdog,
)

_scheduler: AsyncIOScheduler | None = None

# tolerância dos jobs de INTERVALO (poll/catch-up/watchdog): o event loop fica
# ocupado por 1-2s processando webhook/análise/Telegram, e a graça padrão do
# APScheduler é 1s -> o tick era PULADO e logava "missed by 0:00:02". 5 min de
# folga faz o job rodar mesmo com o loop ocupado, sem ruído no log.
_INTERVAL_GRACE = 300


async def _watchdog_tick() -> None:

    try:

        await ConnectionWatchdog.check_and_heal()

    except Exception as e:

        # Evolution fora do ar etc. — só loga, tenta de novo em 5 min
        print(f"Watchdog do WhatsApp falhou: {e}")


async def _garmin_poll_tick() -> None:

    try:

        await GarminActivityPoller.poll_all()

    except Exception as e:

        # Garmin fora do ar / token expirado — só loga, tenta em 10 min
        print(f"Garmin poll falhou: {e}")

    # rede do nome no Strava: aplica o que ficou pendente porque a cópia da
    # corrida ainda não tinha chegado no Strava (cobre webhook perdido).
    # Barato: só bate no Strava de quem tem pendência.
    try:

        await StravaActivityRenamer.retry_pending()

    except Exception as e:

        print(f"Renomear Strava pendente falhou: {e}")

    # quem voltou de um congelamento: recupera corridas, sono e carga do período
    try:

        await AthleteReturn.run_pending()

    except Exception as e:

        print(f"Volta de atleta congelado falhou: {e}")


async def _garmin_health_tick() -> None:

    try:

        await GarminHealthPoller.poll_all()

    except Exception as e:

        # Garmin fora do ar / token expirado — só loga, tenta na próxima hora
        print(f"Garmin health poll falhou: {e}")


async def _garmin_recovery_tick() -> None:
    """Só a LEITURA DA MANHÃ (sono/HRV/bateria-ao-acordar): barata (o gate por
    data/sono corta a maioria dos pulls) e frequente, pra o sono da noite
    aparecer no app logo depois que o relógio sincroniza — sem esperar o tick
    horário. Os scans caros ficam no _garmin_health_tick."""

    try:

        await GarminHealthPoller.poll_all(recovery_only=True)

    except Exception as e:

        # Garmin fora do ar / token expirado — só loga, tenta em 15 min
        print(f"Garmin recovery poll falhou: {e}")


async def _strava_catchup_tick() -> None:

    try:

        await StravaActivityCatchup.run_all()

    except Exception as e:

        # Strava fora do ar / rate limit — só loga, tenta na próxima passada
        print(f"Strava catch-up falhou: {e}")


#  em dev, --reload reinicia o processo (e o scheduler) a cada arquivo
# salvo — sem essa janela, cada hot-reload disparava um snapshot novo
_MIN_BACKUP_INTERVAL = timedelta(minutes=5)


def _backup_tick() -> None:

    try:

        settings = get_settings()

        backup = StorageBackup(
            backup_dir=settings.backup_dir or None,
            keep=settings.backup_keep,
        )

        if backup.has_recent_snapshot(_MIN_BACKUP_INTERVAL):

            return

        path = backup.run()

        if path is not None:

            print(f"Backup do storage: {path.name}")

    except Exception as e:

        # backup nunca pode derrubar o app — só loga, tenta na próxima
        print(f"Backup do storage falhou: {e}")


def start_weekly_plan_scheduler() -> AsyncIOScheduler:

    global _scheduler

    if _scheduler is not None:

        return _scheduler

    _scheduler = AsyncIOScheduler(
        timezone=DEFAULT_TIMEZONE.key,
    )

    # MULTI-FUSO: os jobs abaixo rodam de HORA EM HORA; cada notifier decide,
    # por atleta, se é o horário LOCAL de enviar (domingo 19h/20h, segunda 8h,
    # 06h diário no fuso DELE) e faz dedup pra não repetir. Assim o amigo de
    # Portugal recebe no horário de Lisboa, não no do Brasil.

    # Fechamento da semana — domingo 19h local (gate no WeeklyReviewNotifier):
    # resumo + "como você está" e, em silêncio, o cérebro APRENDE com a semana.
    _scheduler.add_job(
        WeeklyReviewNotifier.notify_all,
        trigger="cron",
        minute=0,
        misfire_grace_time=3600,
        id="weekly_review_notification",
    )

    # Entrega do plano — domingo 20h local (gate no WeeklyPlanNotifier): UMA
    # HORA DEPOIS do fechamento, pra o plano sair já moldado pelo aprendizado.
    _scheduler.add_job(
        WeeklyPlanNotifier.notify_all,
        trigger="cron",
        minute=0,
        misfire_grace_time=3600,
        id="weekly_plan_notification",
    )

    # Recap mensal — dia 1 do mês, 9h local: balanço do mês que fechou,
    # pensado pra ser encaminhado (compartilhável).
    _scheduler.add_job(
        MonthlyRecapNotifier.notify_all,
        trigger="cron",
        minute=0,
        misfire_grace_time=3600,
        id="monthly_recap_notification",
    )

    # Reforço do treinador externo — segunda 8h local.
    _scheduler.add_job(
        WeeklyPlanNotifier.remind_external_pending,
        trigger="cron",
        minute=0,
        misfire_grace_time=3600,
        id="external_plan_reminder",
    )

    # Companheiro de prova — 7h local: polimento, semana da prova, véspera e
    # manhã da prova, ancorados na data da prova (dedup por marco). Silencioso
    # quando não há prova marcada.
    _scheduler.add_job(
        RaceCompanionNotifier.notify_all,
        trigger="cron",
        minute=0,
        misfire_grace_time=3600,
        id="race_companion",
    )

    # Dossiê das provas — 05h20: pesquisa na web (Gemini + Google) o percurso/
    # altimetria/largada/clima de cada prova futura (uma busca por prova,
    # compartilhada) e atualiza a previsão do tempo na última semana. Roda
    # antes do acompanhante de prova e do plano, que leem o cache.
    _scheduler.add_job(
        RaceIntelService.refresh_all,
        trigger="cron",
        hour=5,
        minute=20,
        misfire_grace_time=3600,
        id="race_intel_refresh",
    )

    # Re-engajamento — 17h local (gate no ReengagementNotifier): quando o
    # atleta some (sem treino NEM conversa há tempo demais pro padrão dele), o
    # coach vai atrás, acolhe e convida a retomar. UM toque por episódio de
    # silêncio (dedup por episódio) — nunca vira spam. Silencioso pra quem está
    # em dia. Ver [[project_ideias_produto]].
    _scheduler.add_job(
        ReengagementNotifier.notify_all,
        trigger="cron",
        minute=0,
        misfire_grace_time=3600,
        id="reengagement_notification",
    )

    # Acompanhamento de bem-estar — 12h local (gate no notifier): dias depois de
    # o atleta relatar gripe/dor, o coach VOLTA pra perguntar como está. UM
    # toque por episódio (dedup). Silencioso quando não há queixa recente.
    _scheduler.add_job(
        WellbeingFollowUpNotifier.notify_all,
        trigger="cron",
        minute=0,
        misfire_grace_time=3600,
        id="wellbeing_followup",
    )

    # Rede de segurança do relógio — de hora em hora (gate de horário local no
    # notifier): o atleta pediu mudança no treino, o coach ofereceu mandar pro
    # Garmin e ele não confirmou -> a mudança ficaria só no plano, não no
    # relógio. O coach cobra UMA vez, e só se o relógio está mesmo defasado.
    _scheduler.add_job(
        WatchUpdateReminderNotifier.notify_all,
        trigger="cron",
        minute=0,
        misfire_grace_time=3600,
        id="watch_update_reminder",
    )

    # Conversas de RECONCILIAÇÃO — de hora em hora (gate de horário/flag no
    # notifier): quando o atleta treina em ROTINA além dos dias registrados, o
    # coach pergunta se quer oficializar o dia; e quando a META está vaga, pede
    # pra cravar. DESLIGADA por padrão (coach_reconcile_enabled=false) — no-op
    # até o Renato liberar. Uma por atleta/dia, dedup, governada. Ver
    # [[project_reconciliacao_coach]].
    _scheduler.add_job(
        CoachReconcileNotifier.notify_all,
        trigger="cron",
        minute=0,
        misfire_grace_time=3600,
        id="coach_reconcile",
    )

    # "Bom dia" do DESPERTAR — a cada 15 min, mas só age na janela da manhã
    # (04:30–11:30 local). Quem TEM Garmin: segura o briefing inteiro até o SONO
    # da noite chegar (atleta acordou e sincronizou) — furo de ONTEM + corpo/
    # prontidão + treino de HOJE numa mensagem só; se o sono não vier até o
    # PRAZO pessoal (antes do horário habitual de treino), manda sem o corpo e o
    # corpo vem como complemento. Quem NÃO tem relógio: rede das 06h. Dedup: um
    # por dia. O intervalo é o TICK do notificador (ele decide no último tick
    # antes do prazo).
    _scheduler.add_job(
        MorningBriefingNotifier.notify_all,
        trigger="interval",
        minutes=int(MORNING_BRIEFING_TICK.total_seconds() // 60),
        misfire_grace_time=_INTERVAL_GRACE,
        id="morning_briefing",
    )

    # Ajuste de corpo (STRAINED): a proposta de aliviar o treino agora sai no
    # "bom dia" do DESPERTAR, no DIA do treino, com o dado fresco da noite
    # (BodyConductProposer.for_briefing dentro do MorningBriefingNotifier) —
    # não é mais um job fixo de 09h. Ver [[project_analise_corpo_garmin]].

    # autocura da sessão do WhatsApp (quedas transitórias) — só quando
    # o canal está ligado; com WHATSAPP_ENABLED=false não fica batendo
    # numa Evolution desligada a cada 5 min
    if get_settings().whatsapp_enabled:

        _scheduler.add_job(
            _watchdog_tick,
            trigger="interval",
            minutes=5,
            misfire_grace_time=_INTERVAL_GRACE,
            id="whatsapp_connection_watchdog",
        )

    # Garmin não tem webhook: detecta treino novo por polling (~10 min).
    # Barato quando ninguém tem Garmin (só checa arquivo de token).
    _scheduler.add_job(
        _garmin_poll_tick,
        trigger="interval",
        minutes=10,
        misfire_grace_time=_INTERVAL_GRACE,
        id="garmin_activity_poll",
    )

    # Saúde do Garmin (sono/HRV/stress/prontidão): ingere o dia anterior, de
    # graça (sem IA). De hora em hora, mas o dedup por data faz virar UM pull/
    # atleta/dia — e resiliente a máquina que dorme. Barato quando ninguém tem
    # Garmin (só checa arquivo de token).
    _scheduler.add_job(
        _garmin_health_tick,
        trigger="cron",
        minute=7,
        misfire_grace_time=_INTERVAL_GRACE,
        id="garmin_health_poll",
    )

    # LEITURA DA MANHÃ a cada 15 min: o sono da noite aparece no app pouco
    # depois de o relógio sincronizar (não fica preso ao tick horário). Barato
    # — o gate por data/sono corta o pull de quem já fechou a manhã; só puxa
    # quem ainda espera o sono de hoje, e para assim que ele cai.
    _scheduler.add_job(
        _garmin_recovery_tick,
        trigger="interval",
        minutes=15,
        misfire_grace_time=_INTERVAL_GRACE,
        id="garmin_recovery_poll",
    )

    # Rede de segurança do webhook Strava (atleta só-Strava): roda LOGO no
    # startup (recupera o feedback perdido enquanto o servidor esteve fora) e
    # a cada 15 min (cobre entregas que o Strava perdeu). Dedup pelo mesmo
    # guard do webhook — não reprocessa o que já saiu.
    _scheduler.add_job(
        _strava_catchup_tick,
        trigger="interval",
        minutes=15,
        misfire_grace_time=_INTERVAL_GRACE,
        id="strava_activity_catchup",
        next_run_time=datetime.now(DEFAULT_TIMEZONE),
    )

    # Backup do storage — snapshot .zip dos dados dos atletas. A cada 6h e
    # UM logo no startup (next_run_time), pra sempre haver cópia recente
    # mesmo numa máquina que dorme (interval roda quando ela está ligada).
    if get_settings().backup_enabled:

        _scheduler.add_job(
            _backup_tick,
            trigger="interval",
            hours=6,
            misfire_grace_time=_INTERVAL_GRACE,
            id="storage_backup",
            next_run_time=datetime.now(DEFAULT_TIMEZONE),
        )

    _scheduler.start()

    return _scheduler


def stop_weekly_plan_scheduler() -> None:

    global _scheduler

    if _scheduler is not None:

        _scheduler.shutdown()

        _scheduler = None
