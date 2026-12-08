"""Tiro curto (Renato 08/12): 6x 1 min de cadência a 6:00-6:20 saíram a 5:53-5:54
e a análise disse "nenhum ficou na faixa" + ponto de atenção. Em tiro de até ~90 s o
pace do relógio não acompanha em tempo real — a IA recebe isso como DADO."""

from app.application.coach.writer.ai_analysis_writer import AIAnalysisWriter
from app.domain.entities.block_comparison import BlockComparison, ExecutedBlock
from app.domain.entities.workout_step import INTERVAL, RUN


def _block(kind=INTERVAL, duration=60, distance=None, pace=5 + 53 / 60,
           within=True):

    return ExecutedBlock(
        kind=kind, label="Tiro 1", planned_distance_m=distance,
        planned_duration_sec=duration, pace_min="6:00", pace_max="6:20",
        executed_distance_m=170, executed_duration_sec=60,
        executed_pace=pace, executed_hr=150, within_target=within,
    )


def _fact(block):

    return AIAnalysisWriter._block_comparison_fact(BlockComparison(blocks=[block]))


def test_short_rep_small_gap_is_normal_variation():

    fact = _fact(_block())

    assert "estímulo curto" in fact
    assert "NÃO diga que saiu da faixa" in fact
    assert "fora do alvo" not in fact


def test_short_rep_big_gap_flagged_without_scolding():

    fact = _fact(_block(pace=5 + 38 / 60, within=False))

    assert "pace fora do alvo (22 s mais rápido)" in fact
    assert "sem bronca" in fact


def test_long_rep_keeps_strict_pace():

    fact = _fact(_block(duration=None, distance=1000, pace=5 + 38 / 60, within=False))

    assert "estímulo curto" not in fact
    assert "[pace fora do alvo]" in fact


def test_continuous_run_is_not_short_rep():

    fact = _fact(_block(kind=RUN, duration=60))

    assert "estímulo curto" not in fact


def test_short_rep_inside_band_untouched():

    fact = _fact(_block(pace=6 + 10 / 60))

    assert "estímulo curto" not in fact
    assert "[pace dentro do alvo]" in fact
