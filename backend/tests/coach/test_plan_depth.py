from datetime import date
from types import SimpleNamespace

from app.application.coach.planning import plan_depth
from app.application.history.stimulus_ledger import THRESHOLD


def _step(kind, m=None, reps=1, steps=None, sec=None):
    return SimpleNamespace(
        kind=kind, distance_m=m, duration_sec=sec, pace_min="5:00", pace_max="5:00",
        reps=reps, steps=steps or [],
    )


def _session(steps, purpose="3x1,5 km feitos em 13/12; hoje 3x1,6 km"):
    return SimpleNamespace(
        day="Thursday", workout_type="Limiar Intervalado", steps=steps, purpose=purpose,
    )


def _repeat(reps, m):
    return _step("repeat", reps=reps, steps=[_step("interval", m), _step("recovery", 400)])


def test_quality_km_conta_so_os_tiros():
    session = _session([_step("warmup", 2000), _repeat(3, 1500), _step("cooldown", 2000)])
    assert plan_depth.quality_km(session) == 4.5


def test_quality_km_continuo_por_tempo():
    assert plan_depth.quality_km(_session([_step("run", sec=1200)])) == 4.0


def test_forte_que_encolhe_volta_pra_ia():
    found = plan_depth.findings(
        [_session([_repeat(3, 1500)])], {THRESHOLD: (6.0, date(2026, 12, 3))}, excused=False,
    )
    assert [code for code, _ in found] == ["forte_encolheu"]


def test_com_motivo_escrito_nao_cobra_encolhimento():
    assert plan_depth.findings(
        [_session([_repeat(3, 1500)])], {THRESHOLD: (6.0, date(2026, 12, 3))}, excused=True,
    ) == []


def test_proposito_sem_numero_volta():
    found = plan_depth.findings([_session([], purpose="resistência aeróbica")], {}, excused=False)
    assert [code for code, _ in found] == ["proposito_generico"]


def test_ligado_so_pra_quem_esta_na_lista(monkeypatch):
    monkeypatch.setattr(
        plan_depth, "get_settings", lambda: SimpleNamespace(plan_depth_profiles="renato2"),
    )
    assert plan_depth.active("renato2")
    assert not plan_depth.active("helio")


def _stamp(monkeypatch, block, on=True):
    from app.application.coach.planning.ai_plan_service import AIPlanService

    running = {"weeks": 4, "focus": "base", "weeks_plan": [], "start": "2026-12-07"}
    monkeypatch.setattr(plan_depth, "active", lambda profile: on)
    monkeypatch.setattr(AIPlanService, "_active_block", lambda *a: (running, 3))
    plan = SimpleNamespace(
        block=block, block_label=None, is_deload=False, week_start=date(2026, 12, 21),
    )
    AIPlanService._stamp_block(None, "renato2", plan)
    return plan.block_label


_NEW = {"weeks": 4, "focus": "outro", "weeks_plan": []}


def test_bloco_em_andamento_nao_reinicia_sem_motivo(monkeypatch):
    assert _stamp(monkeypatch, dict(_NEW)) == "semana 3 de 4 — base"


def test_bloco_redefinido_com_motivo_recomeca(monkeypatch):
    assert _stamp(monkeypatch, {**_NEW, "reason": "gripe"}) == "semana 1 de 4 — outro"


def test_fora_da_lista_segue_como_antes(monkeypatch):
    assert _stamp(monkeypatch, dict(_NEW), on=False) == "semana 1 de 4 — outro"


def _race_step(pace="5:41"):
    return SimpleNamespace(
        kind="interval", distance_m=6000, duration_sec=None, pace_min=pace, pace_max=pace,
        reps=1, steps=[], hr_max=None,
    )


def test_ritmo_de_prova_que_some_volta_pra_ia():
    goal, last = 5 + 41 / 60, {"race": (6.0, date(2026, 12, 20))}
    found = plan_depth.findings([_session([_race_step("6:00")])], last, False, goal)
    assert "ritmo_prova_sumiu" in [code for code, _ in found]
    found = plan_depth.findings([_session([_race_step()])], last, False, goal)
    assert "ritmo_prova_sumiu" not in [code for code, _ in found]


def test_dois_tetos_de_fc_no_plano():
    sessions = [
        SimpleNamespace(
            day="Tuesday", workout_type="Rodagem Leve", steps=[], purpose="ok 1",
            structure=[f"abaixo de {bpm} bpm"],
        )
        for bpm in (147, 144)
    ]
    assert "teto_fc_duplo" in [c for c, _ in plan_depth.findings(sessions, {}, False)]


def test_conversa_da_semana_entra_no_plano():
    turns = [
        {"role": "coach", "text": "as duas curtas e leves", "timestamp": "2026-12-13T13:34:00+00:00"},
        {"role": "user", "text": "antiga", "timestamp": "2026-12-01T13:34:00+00:00"},
    ]
    block = plan_depth.chat_block(turns, date(2026, 12, 14))
    assert "13/12 VOCÊ: as duas curtas e leves" in block and "antiga" not in block


def test_regras_enxutas_mantem_retrato_e_formato():
    from app.application.coach.planning import plan_prompt
    from app.application.coach.planning.coach_plan_engine import PROMPT_TEMPLATE

    text = plan_prompt.lean(PROMPT_TEMPLATE).format(
        context="RETRATO-X", menu="MENU-X", time_rule="TEMPO-X", steps_rule="PASSOS-X",
    )
    assert all(x in text for x in ("RETRATO-X", "MENU-X", "TEMPO-X", "PASSOS-X"))
    assert '"suggest_extra_day"' in text and len(text) < len(PROMPT_TEMPLATE) * 0.7
