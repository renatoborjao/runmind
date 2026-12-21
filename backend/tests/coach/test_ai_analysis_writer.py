import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from app.application.coach.writer.ai_analysis_writer import (
    AIAnalysisWriter,
)
from app.domain.entities.workout_structure import WorkoutStructure
from tests.coach.factories import (
    make_activity,
    make_context,
    make_enriched_activity,
    make_planned_session,
)

MODULE = "app.application.coach.writer.ai_analysis_writer"
GEN_TEXT = "app.infrastructure.integrations.gemini.client.generate_text"


def _structure(**overrides) -> WorkoutStructure:

    defaults = dict(
        km_splits=[4.0, 6.5, 4.0, 6.5],
        km_hr=[172, 150, 174, 151],
        lap_count=0,
        lap_paces=[],
        fastest_km_pace=4.0,
        slowest_km_pace=6.5,
        pace_spread=0.625,
        split_trend="even",
        is_interval=True,
        cadence_spm=178,
        hr_avg=160,
        hr_max=182,
        has_detail=True,
    )

    defaults.update(overrides)

    return WorkoutStructure(**defaults)


def test_facts_carry_the_athlete_dossier():
    """A análise NÃO olha só o treino de hoje: recebe o DOSSIÊ (meta, evolução,
    corpo, percepção, padrões, plano, memória, o que já foi cobrado/dito) — a
    mesma base do plano e do chat (LEI base-histórico)."""

    with patch(
        "app.application.coach.context.athlete_dossier.AthleteDossier.render",
        return_value="DOSSIÊ-DO-ATLETA",
    ) as dossier:

        facts = AIAnalysisWriter._facts(make_context())

    assert "DOSSIÊ-DO-ATLETA" in facts
    assert dossier.call_args.kwargs["runner"] is not None


def test_facts_survive_an_empty_dossier():

    with patch(
        "app.application.coach.context.athlete_dossier.AthleteDossier.render",
        return_value="",
    ):

        facts = AIAnalysisWriter._facts(make_context())

    assert facts.startswith("Atleta:")


def _write(context=None, **patch_kwargs):

    with patch(GEN_TEXT, new=AsyncMock(**patch_kwargs)):

        return asyncio.run(
            AIAnalysisWriter.write(context or make_context())
        )


def test_returns_bullets_from_ai():

    result = _write(
        return_value='{"analysis": ["Belo intervalado.", "Segurou os tiros."]}',
    )

    assert result.analysis == ["Belo intervalado.", "Segurou os tiros."]
    # campos opcionais ausentes não quebram — a mensagem usa o neutro
    assert result.headline is None and result.attention is None


def test_returns_headline_attention_and_next_step():
    """Varredura 26/09: a IA devolve a ABERTURA (veredito, sem 'Parabéns'
    automático), o puxão de orelha quando cabe e o próximo passo concreto."""

    result = _write(
        return_value=(
            '{"headline": "Renato, longão feito — mas o corpo mandou recado.",'
            ' "analysis": ["A parte leve saiu em Z3."],'
            ' "attention": "Terceiro leve seguido acima do teto aeróbico.",'
            ' "next_step": "Terça: rodagem com teto de 151 bpm."}'
        ),
    )

    assert result.headline.startswith("Renato, longão feito")
    assert "teto aeróbico" in result.attention
    assert "151 bpm" in result.next_step


def test_null_attention_becomes_none():

    result = _write(
        return_value=(
            '{"headline": "Fartlek no alvo, Renato 👊", "analysis": ["ok"],'
            ' "attention": null, "next_step": "Quinta leve pela FC."}'
        ),
    )

    assert result.attention is None


def test_returns_none_when_ai_fails():

    lines = _write(side_effect=RuntimeError("Gemini fora do ar"))

    assert lines is None


def test_returns_none_on_empty_analysis():

    lines = _write(return_value='{"analysis": []}')

    assert lines is None


def test_caps_at_max_bullets():

    result = _write(
        return_value='{"analysis": ["a", "b", "c", "d", "e", "f"]}',
    )

    assert len(result.analysis) == 4


def test_facts_feed_splits_and_interval_to_prompt():

    executed = make_enriched_activity(structure=_structure())

    context = make_context(executed=executed)

    mock = AsyncMock(return_value='{"analysis": ["ok"]}')

    with patch(GEN_TEXT, new=mock):

        asyncio.run(AIAnalysisWriter.write(context))

    prompt = mock.await_args.kwargs["contents"]

    assert "splits:" in prompt
    assert "intervalado" in prompt
    # pace + FC por km: sem a FC a IA inventava "fadiga" em treino com
    # FC caindo na segunda metade
    assert "km1 4:00 (172bpm)" in prompt


def test_facts_flag_outdoor_when_gps_present():
    """Treino com GPS (rua/parque) recebe 'AR LIVRE' explícito pra a IA NÃO
    assumir esteira a partir da prescrição (bug do Renato: correu no parque e
    a análise disse 'vi que você rodou na esteira')."""

    executed = make_enriched_activity(
        indoor=False,
        activity=make_activity(start_latitude=-23.5, start_longitude=-46.7),
    )

    facts = AIAnalysisWriter._facts(make_context(executed=executed))

    assert "AR LIVRE" in facts
    assert "ESTEIRA" not in facts


def test_facts_include_duration_and_pace_range_for_time_based_workout():
    """Longão POR TEMPO (sem km) com faixa de pace: a linha 'Planejado:'
    precisa trazer a duração e o range — senão a IA compara o executado sem
    a régua certa (o treino de treinador externo 'por 1h45 entre 4:20 e
    4:40/km' chegava só como 'Longão')."""

    planned = make_planned_session(
        workout_type="LONG_RUN",
        planned_distance_km=None,
        planned_duration_minutes=105,
        target_pace_min="4:20",
        target_pace_max="4:40",
    )

    facts = AIAnalysisWriter._facts(make_context(planned=planned))

    assert "Planejado: Longão — 105 min · 4:20–4:40/km" in facts


def test_planned_target_prefers_distance_over_duration():
    """Quando o plano tem km, a distância manda (comportamento de hoje
    intacto); a duração só entra quando não há km."""

    with_km = make_planned_session(
        planned_distance_km=12.0,
        planned_duration_minutes=70,
        target_pace_min=None,
        target_pace_max=None,
    )

    assert AIAnalysisWriter._planned_target(with_km) == "12.0 km"


def test_pace_range_collapses_when_min_equals_max():
    """Pace único (min==max) não vira range redundante '4:30–4:30'."""

    single = make_planned_session(
        target_pace_min="4:30", target_pace_max="4:30",
    )

    assert AIAnalysisWriter._pace_range(single) == "4:30/km"


def test_executed_laps_fact_drops_phantom_laps():
    """Voltas-fantasma (relógio reiniciando: 5 m, 13 m) saem; bloco real fica."""

    laps = [
        {"distance_m": 5, "duration_s": 5, "pace": 15.7, "avg_hr": 131},
        {"distance_m": 600, "duration_s": 190, "pace": 5.27, "avg_hr": 157},
        {"distance_m": 13, "duration_s": 6, "pace": 6.9, "avg_hr": 169},
    ]

    fact = AIAnalysisWriter._executed_laps_fact(laps)

    assert "600m" in fact
    assert "; " not in fact  # só um bloco real (os 2 fantasmas caíram)


def test_facts_use_exact_block_comparison_when_present():
    """Quando o PlannedExecutionMatcher conseguiu casar com confiança, o
    fato já vem com o veredito CALCULADO -- não cai no texto cru de voltas
    (a IA não precisa mais fazer a conta sozinha)."""

    from app.domain.entities.block_comparison import (
        BlockComparison,
        ExecutedBlock,
    )

    comparison = BlockComparison(
        blocks=[
            ExecutedBlock(
                kind="interval", label="Tiro 1",
                planned_distance_m=600, planned_duration_sec=None,
                pace_min="5:15", pace_max="5:30",
                executed_distance_m=600, executed_duration_sec=190,
                executed_pace=5.27, executed_hr=157,
                within_target=True,
            ),
        ],
        missing=["Recuperação 1"],
    )

    executed = make_enriched_activity(
        activity=make_activity(raw={"_garmin_laps": [
            {"distance_m": 999, "duration_s": 1, "pace": 1, "avg_hr": 1},
        ]}),
    )

    facts = AIAnalysisWriter._facts(
        make_context(executed=executed, block_comparison=comparison)
    )

    assert "comparação EXATA, já calculada" in facts
    assert "Tiro 1" in facts
    assert "[pace dentro do alvo]" in facts
    assert "Não completou: Recuperação 1" in facts
    # não cai no texto cru de voltas (999m não devia aparecer)
    assert "999m" not in facts


def test_facts_include_executed_blocks_for_internal_plan():
    """A execução por bloco (voltas do Garmin) agora vai pra IA em QUALQUER
    plano, não só treinador externo — pra comparar bloco a bloco (tempo,
    progressivo, tiro...)."""

    executed = make_enriched_activity(
        activity=make_activity(
            raw={
                "_garmin_laps": [
                    {"distance_m": 600, "duration_s": 190,
                     "pace": 5.27, "avg_hr": 157},
                    {"distance_m": 400, "duration_s": 172,
                     "pace": 7.18, "avg_hr": 155},
                ]
            },
        ),
    )

    facts = AIAnalysisWriter._facts(make_context(executed=executed))

    assert "Execução por bloco" in facts
    assert "600m" in facts


def test_facts_flag_treadmill_when_indoor():

    executed = make_enriched_activity(indoor=True)

    facts = AIAnalysisWriter._facts(make_context(executed=executed))

    assert "ESTEIRA" in facts
    assert "AR LIVRE" not in facts


def test_mild_fade_fact_has_no_verdict():
    """Bug do Renato: 2ª metade ~5% mais lenta chegava pra IA como
    "apagou" e virava "você quebrou" na análise."""

    executed = make_enriched_activity(
        structure=_structure(
            is_interval=False,
            split_trend="positive_mild",
        ),
    )

    context = make_context(executed=executed)

    mock = AsyncMock(return_value='{"analysis": ["ok"]}')

    with patch(GEN_TEXT, new=mock):

        asyncio.run(AIAnalysisWriter.write(context))

    prompt = mock.await_args.kwargs["contents"]

    # o FATO é neutro ("variação normal"), não um veredito de quebra
    facts = prompt.split("FATOS DO TREINO")[1].split("O QUE LER NOS FATOS:")[0]

    assert "variação normal" in facts
    assert "apagou" not in facts
    assert "queda acentuada" not in facts


# ---- campos ricos do Garmin alimentando a IA (de acordo com o executado) ----

FULL_GARMIN = {
    "training_effect": 5.0, "training_effect_label": "LACTATE_THRESHOLD",
    "aerobic_effect_msg": "OVERREACHING_14",
    "anaerobic_effect": 0.0, "anaerobic_effect_msg": "NO_ANAEROBIC_BENEFIT_0",
    "workout_rpe": 50, "workout_feel": 75, "grade_adjusted_speed": 2.619,
    "ground_contact_ms": 284, "stride_length_cm": 97,
    "vertical_oscillation_cm": 8.7, "vertical_ratio": 9.0,
    "avg_power": 328, "normalized_power": 330, "max_power": 436,
    "body_battery_delta": -18, "vigorous_minutes": 76, "moderate_minutes": 1,
    "calories": 1176, "avg_temperature": 19.4, "max_temperature": 22,
}


def test_external_coach_prescription_from_notes_reaches_prompt():
    """Treinador externo guarda a prescrição em notes (siglas), structure
    vazio -> a IA precisa receber a prescrição E a legenda pra decodificar
    (senão analisa o fracionado do Mauricio às cegas, como 'rodagem')."""

    planned = make_planned_session(
        workout_type="Caminhada com corrida",
        notes="CCL 20' ritmo moderado + FF 25' (CCR3' + CAM2') + CAM 15'",
    )

    context = make_context(planned=planned)

    mock = AsyncMock(return_value='{"analysis": ["ok"]}')

    with patch(GEN_TEXT, new=mock):

        asyncio.run(AIAnalysisWriter.write(context))

    prompt = mock.await_args.kwargs["contents"]

    assert "Prescrição do treino:" in prompt
    assert "FF 25'" in prompt                  # a prescrição em si
    assert "Legenda das siglas" in prompt
    assert "FF = Forte e Fraco" in prompt       # a legenda decodifica


def test_executed_laps_fact_formats_and_skips_empty():

    laps = [
        {"distance_m": 548, "duration_s": 180, "pace": 5.47, "avg_hr": 144},
        {"distance_m": 0, "duration_s": 0, "pace": None, "avg_hr": None},
        {"distance_m": 311, "duration_s": 120, "pace": 6.44, "avg_hr": 141},
    ]

    fact = AIAnalysisWriter._executed_laps_fact(laps)

    assert "Execução por bloco" in fact
    assert "3'00 548m" in fact
    assert "2'00 311m" in fact
    assert fact.count(";") == 1          # só os 2 blocos válidos


def test_executed_laps_reach_prompt_for_external_coach():
    """Treinador externo: os blocos EXECUTADOS (voltas do Garmin) chegam ao
    prompt pra IA comparar com a estrutura prescrita — senão diz 'não fez o
    fracionado' quando o atleta FEZ (os km achatam a estrutura)."""

    planned = make_planned_session(
        notes="FF 25' (CCR3' ritmo moderado + CAM2' ritmo moderado)",
    )

    executed = make_enriched_activity(
        activity=make_activity(raw={"_garmin_laps": [
            {"distance_m": 548, "duration_s": 180, "pace": 5.47, "avg_hr": 144},
            {"distance_m": 311, "duration_s": 120, "pace": 6.44, "avg_hr": 141},
        ]}),
    )

    context = make_context(planned=planned, executed=executed)

    mock = AsyncMock(return_value='{"analysis": ["ok"]}')

    with patch(GEN_TEXT, new=mock):

        asyncio.run(AIAnalysisWriter.write(context))

    prompt = mock.await_args.kwargs["contents"]

    assert "Execução por bloco" in prompt
    assert "3'00 548m" in prompt


def test_garmin_facts_none_without_metrics():

    assert AIAnalysisWriter._garmin_facts(None) is None
    assert AIAnalysisWriter._garmin_facts({}) is None


def test_clean_msg_strips_garmin_code_suffix():

    assert AIAnalysisWriter._clean_msg("OVERREACHING_14") == "overreaching"
    assert AIAnalysisWriter._clean_msg("NO_ANAEROBIC_BENEFIT_0") == (
        "no anaerobic benefit"
    )
    assert AIAnalysisWriter._clean_msg(None) is None


def test_garmin_facts_render_everything_meaningful():

    facts = AIAnalysisWriter._garmin_facts(FULL_GARMIN)

    assert "efeito aeróbico 5.0/5 (LACTATE_THRESHOLD / overreaching)" in facts
    assert "efeito anaeróbico 0.0/5 (no anaerobic benefit)" in facts
    assert "esforço percebido marcado no relógio (RPE) 5/10" in facts
    assert "como ele se sentiu (disposição, NÃO esforço): bem" in facts
    assert "pace ajustado ao relevo" in facts
    assert "contato com o solo 284 ms" in facts
    assert "razão vertical 9.0%" in facts
    assert "potência média 328 W (normalizada 330 W, máx 436 W)" in facts
    assert "body battery -18" in facts
    assert "76 vigorosos + 1 moderados" in facts
    assert "1176 kcal" in facts
    assert "temperatura ~19°C (máx 22°C)" in facts


def test_garmin_facts_omit_absent_fields():

    facts = AIAnalysisWriter._garmin_facts(
        {"training_effect": 3.0, "workout_feel": 50}
    )

    assert "efeito aeróbico 3.0/5" in facts
    assert "como ele se sentiu (disposição, NÃO esforço): normal" in facts
    assert "potência" not in facts
    assert "body battery" not in facts
    assert "dinâmica" not in facts


def test_block_fact_flags_easy_block_above_aerobic_ceiling():
    """Longão do Renato 26/09: 10 km a 6:21 (pace no alvo) com FC 156 e teto
    151 — o bloco sai marcado 'NÃO foi leve pela FC', não só '[dentro do
    alvo]' (que a IA lia como 'excelente controle')."""

    block = MagicMock(
        kind="run", label="Corrida contínua", executed_distance_m=10000,
        executed_duration_sec=3808, executed_pace=6.35, executed_hr=156,
        pace_min="6:20", pace_max="6:45", planned_distance_m=None,
        planned_duration_sec=None, within_target=True,
    )

    comparison = MagicMock(blocks=[block], missing=[])

    fact = AIAnalysisWriter._block_comparison_fact(comparison, 151)

    assert "[pace dentro do alvo]" in fact
    assert "FC ACIMA do teto aeróbico (156 > 151)" in fact

    # sem teto (sessão de ritmo): não julga FC do bloco
    assert "teto" not in AIAnalysisWriter._block_comparison_fact(comparison, None)


# ---- retomada: a volta é a notícia (auditoria 14/12) -------------------------------------------


def _comeback_context(current, previous):

    from types import SimpleNamespace

    return SimpleNamespace(
        executed=SimpleNamespace(activity=SimpleNamespace(start_date=current)),
        previous_trainings=[SimpleNamespace(start_date=d) for d in previous],
    )


def test_comeback_fact_after_a_long_gap():

    from datetime import datetime

    from app.application.coach.writer.ai_analysis_writer import AIAnalysisWriter

    fact = AIAnalysisWriter.comeback_fact(_comeback_context(
        datetime(2026, 12, 10, 7), [datetime(2026, 11, 22, 7), datetime(2026, 11, 15, 7)],
    ))

    assert fact.startswith("RETOMADA: primeiro treino depois de 18 dias sem correr")


def test_no_comeback_fact_in_a_normal_week_or_without_history():

    from datetime import datetime

    from app.application.coach.writer.ai_analysis_writer import AIAnalysisWriter

    assert AIAnalysisWriter.comeback_fact(_comeback_context(
        datetime(2026, 12, 10, 7), [datetime(2026, 12, 8, 7)],
    )) is None
    assert AIAnalysisWriter.comeback_fact(_comeback_context(datetime(2026, 12, 10, 7), [])) is None


def test_low_watch_rpe_on_a_hard_session_is_flagged_as_unfilled():
    """Auditoria 21/12: RPE do relógio 3/10 em limiar/longão/80% Z4 é o padrão
    não mexido — a análise não pode dizer 'você relatou 3/10'."""

    facts = AIAnalysisWriter._garmin_facts(
        {"training_effect": 4.2, "workout_rpe": 30}
    )

    assert "provavelmente não preenchido" in facts

    easy = AIAnalysisWriter._garmin_facts(
        {"training_effect": 2.1, "workout_rpe": 30}
    )

    assert "não preenchido" not in easy


def test_walk_logged_as_run_is_named_a_walk():
    """Maurício 19/12: 2,2 km a 13:38/km, cadência 102 — caminhada, não
    'regeneração'. Corrida lenta de verdade (cadência de corrida) não vira."""

    walk = AIAnalysisWriter._structure_facts(_structure(
        km_splits=[13.5, 13.8], is_interval=False, cadence_spm=102,
    ))

    assert "É CAMINHADA" in walk

    jog = AIAnalysisWriter._structure_facts(_structure(
        km_splits=[8.5, 8.7], is_interval=False, cadence_spm=158,
    ))

    assert "CAMINHADA" not in jog
