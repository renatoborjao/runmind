from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class RunnerProfile:

    id: str

    name: str

    age: int

    weight: float

    height: float

    phone: str

    goal: str

    weekly_training_days: int

    preferred_running_days: list[str] = field(
        default_factory=list
    )

    strength_training_days: list[str] = field(
        default_factory=list
    )

    # NOTA: a preferência de DIA do longão não é mais um campo rígido — virou
    # preferência DINÂMICA na memória evolutiva (o longão é um treino como
    # outro qualquer). Ver [[project_longao_dinamico]] e PlanPreferenceApplier.

    target_race: str | None = None

    target_time: str | None = None

    # Data da prova alvo (ISO). Opcional: só existe se o atleta tiver
    # prova — registrada naturalmente pela conversa ou onboarding.
    race_date: str | None = None

    # ID do atleta no Strava.
    # Será utilizado pelo webhook para identificar
    # automaticamente o corredor.
    strava_athlete_id: int | None = None

    injuries: list[str] = field(
        default_factory=list
    )

    # Autodeclarados no onboarding; usados como fallback de métricas
    # enquanto não há histórico do Strava.
    initial_pace_min_km: float | None = None

    initial_weekly_km: float | None = None

    # Capacidade de quem ainda não corre (extraída do texto livre no
    # onboarding). Guia a trilha run/walk até o Strava trazer dados reais.
    #   mobility: "walker" (só caminha) | "run_walker" (trote+caminhada) |
    #             "runner" (já corre contínuo, pouco) | None
    mobility: str | None = None

    # Quanto tempo (min) consegue correr sem parar; walk pace declarado.
    continuous_run_minutes: float | None = None

    walk_pace_min_km: float | None = None

    # Retrato-base importado de um plano do atleta (ex.: plano gerado por
    # outra IA acompanhando a evolução dele). Quando o histórico do Strava
    # é fino/incompleto, isto vira o PISO do baseline — o motor planeja
    # nesse nível em vez de subestimar. Chaves: weekly_km, runs_per_week,
    # typical_km, longest_km.
    plan_baseline: dict | None = None

    # Tem treinador humano: o Ritmind só acompanha os treinos enviados
    # (print/foto/PDF), nunca gera nem ajusta plano.
    external_coach: bool = False

    # PAUSA a pedido do atleta (ISO da data em que ele pediu). Enquanto
    # preenchido, nenhum plano é gerado nem enviado — só ELE encerra, pedindo
    # pra voltar. Ver [[TrainingPause]].
    paused_since: str | None = None

    # A pausa acima foi ligada pelo DONO porque o atleta parou de usar (não foi
    # pedido dele): qualquer mensagem dele a encerra. Ver [[TrainingPause]].
    paused_by_owner: bool = False

    # Volta de um congelamento (ISO do dia em que ele escreveu): treino anterior
    # a esse dia entra no histórico, mas não ganha análise retroativa.
    resumed_on: str | None = None

    # A volta ainda precisa recuperar o que as coletas não viram no período.
    # Ver [[AthleteReturn]].
    resume_backfill: bool = False

    # Segunda-feira (ISO) da primeira semana com plano, pra quem entrou com convite
    # de "primeiro plano no domingo". Ver [[FirstPlan]].
    first_plan_week: str | None = None

    # Canal de mensagens do atleta e endereço nativo do Telegram.
    # "whatsapp" usa `phone`; "telegram" usa `telegram_id` (chat_id).
    channel: str = "whatsapp"

    telegram_id: str | None = None

    # E-mail do atleta — identidade de acesso ao app (login por magic link).
    # Opcional: quem só usa o bot pode não ter. Único por atleta.
    email: str | None = None

    # Fuso horário do atleta (IANA, ex.: "Europe/Lisbon"). Guia as datas do
    # coach (hoje/amanhã, semana) e o horário dos disparos. Default Brasil;
    # ajustável por atleta (ex.: amigo em Portugal).
    timezone: str = "America/Sao_Paulo"

    # Sexo biológico ("M"/"F") — usado no cálculo de carga por FC (TRIMP de
    # Banister tem fator diferente por sexo). None = desconhecido (a carga cai
    # no %FCR linear). Coletado no onboarding.
    sex: str | None = None

    # Zonas de FC CONFIGURADAS no relógio (Garmin) — {"floors": [5 bpm],
    # "method", "max_hr", "resting_hr"}. Gravado sozinho a cada treino do
    # Garmin; None = sem relógio, zonas calculadas. Ver [[HrZoneResolver]].
    hr_zones: dict | None = None

    # Histórico da régua de zonas (a FC muda com a evolução): uma entrada por
    # MUDANÇA — {"date", "floors", "method", "max_hr", "resting_hr"}. O coach
    # usa pra perceber/comentar a evolução. Ver [[HrZoneHistory]].
    hr_zones_history: list = field(default_factory=list)

    # Foto do atleta pro app — data URL (base64, imagem já redimensionada no
    # cliente pra ficar leve). Opcional; None = usa as iniciais. Só o app usa.
    avatar: str | None = None

    # Cadastro concluído? Só o self-cadastro pelo APP nasce com isto False
    # (perfil-esqueleto entre o cadastro e o fim do onboarding wizard). Default
    # True: todo atleta que veio pelo bot (ou legado) já está completo — o app
    # usa este flag pra decidir se manda pro wizard de onboarding.
    onboarding_complete: bool = True