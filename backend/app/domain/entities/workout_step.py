from __future__ import annotations

from dataclasses import dataclass, field

# Tipos de passo que o coach pode desenhar — cobrem qualquer treino que o
# Garmin aceita (e o que um treinador prescreve na vida real).
WARMUP = "warmup"
COOLDOWN = "cooldown"
RUN = "run"  # bloco principal contínuo (rodagem, longão, tempo)
INTERVAL = "interval"  # tiro (esforço)
RECOVERY = "recovery"  # trote/caminhada entre tiros
REST = "rest"  # parado
REPEAT = "repeat"  # grupo que repete N vezes (contém outros passos)

EXECUTABLE_KINDS = {WARMUP, COOLDOWN, RUN, INTERVAL, RECOVERY, REST}


@dataclass(slots=True)
class WorkoutStep:
    """Um passo estruturado do treino, agnóstico de plataforma. A partir
    dele a gente monta o treino guiado no Garmin E o texto da mensagem —
    uma fonte de verdade só.

    Fim do passo (escolhe um): distância (metros), duração (segundos) ou
    aberto (nenhum dos dois = avança no botão lap). Alvo (escolhe um):
    faixa de pace, faixa de FC ou nenhum. `repeat` usa `reps` + `steps`
    (os passos que se repetem)."""

    kind: str

    distance_m: float | None = None
    duration_sec: int | None = None

    # pace_min é o mais RÁPIDO, pace_max o mais LENTO (ex.: "4:45"/"4:50")
    pace_min: str | None = None
    pace_max: str | None = None

    hr_min: int | None = None
    hr_max: int | None = None

    # só para kind == "repeat"
    reps: int | None = None
    steps: list[WorkoutStep] = field(default_factory=list)

    @property
    def is_repeat(self) -> bool:

        return self.kind == REPEAT


def _to_meters(item: dict) -> float | None:

    if isinstance(item.get("distance_m"), (int, float)):

        return float(item["distance_m"])

    if isinstance(item.get("distance_km"), (int, float)):

        return round(float(item["distance_km"]) * 1000, 1)

    return None


def _to_seconds(item: dict) -> int | None:

    if isinstance(item.get("duration_sec"), (int, float)):

        return round(item["duration_sec"])

    # round, não int: "20s" vem da IA como 0.33 min -> 19.8 s; int() truncava
    # pra 19 s no relógio (strides do Mauricio, 28/09)
    if isinstance(item.get("duration_min"), (int, float)):

        return round(float(item["duration_min"]) * 60)

    return None


def _hr(item: dict, key: str) -> int | None:

    value = item.get(key)

    return int(value) if isinstance(value, (int, float)) else None


def _distance_and_reliable(steps: list[WorkoutStep]) -> tuple[float, bool]:
    """(soma da distância em m, confiável?). Recursivo: 'repeat' = reps × soma
    dos filhos. Não é confiável se ALGUM passo executável (fora REST, que fica
    parado) for por TEMPO/aberto — aí a soma subestima (fartlek de 1min/tiro
    por tempo) e não dá pra usar como distância total."""

    total = 0.0

    reliable = True

    for s in steps:

        if s.kind == REPEAT:

            child_m, child_ok = _distance_and_reliable(s.steps)

            total += (s.reps or 0) * child_m

            reliable = reliable and child_ok

        elif s.kind == REST:

            continue  # parado não percorre distância

        elif s.distance_m:

            total += s.distance_m

        else:

            reliable = False  # executável por tempo/aberto -> soma incompleta

    return total, reliable


def total_distance_km(steps: list[WorkoutStep]) -> float | None:
    """Distância REAL do treino a partir dos passos — INCLUI aquecimento,
    recuperações entre tiros e desaquecimento (que o número solto da IA às
    vezes esquece: p.ex. dá 6.5 quando os passos somam 7.5). Fonte de verdade
    pra distância/nome/volume. None quando o treino tem trecho por TEMPO (soma
    subestimaria) ou nenhum passo tem distância — aí vale o número da IA."""

    total, reliable = _distance_and_reliable(steps)

    if not reliable or total <= 0:

        return None

    return round(total / 1000, 1)


def has_open_cooldown(steps: list[WorkoutStep]) -> bool:
    """O treino tem desaquecimento ABERTO — sem distância nem duração, termina
    no botão lap? Aí o plano não fixou quanto o atleta solta no fim: a distância
    declarada da sessão cobre só o que vem ANTES, e os km do desaquecimento são
    extras legítimos (não estouro de volume)."""

    for step in steps or []:

        if step.kind == COOLDOWN and not step.distance_m and not step.duration_sec:

            return True

        if step.kind == REPEAT and has_open_cooldown(step.steps):

            return True

    return False


def steps_lost(raw) -> bool:
    """A leitura tolerante abaixo jogaria algum passo fora? Um bloco de tiros
    descartado calado deixa o treino pela metade (Fernanda 02/12: 1,5 km numa
    sessão de 4 km)."""

    if not isinstance(raw, list):

        return False

    if len(parse_steps(raw)) != len(raw):

        return True

    return any(
        steps_lost(item.get("steps"))
        for item in raw
        if str(item.get("kind", "")).strip().lower() == REPEAT
    )


def parse_steps(raw) -> list[WorkoutStep]:
    """Lê a lista de passos que a IA emitiu (tolerante a lixo). Passo
    inválido é descartado; nunca levanta."""

    if not isinstance(raw, list):

        return []

    steps: list[WorkoutStep] = []

    for item in raw:

        if not isinstance(item, dict):

            continue

        kind = str(item.get("kind", "")).strip().lower()

        if kind == REPEAT:

            children = parse_steps(item.get("steps"))

            reps = item.get("reps")

            if not children or not isinstance(reps, int) or reps < 1:

                continue

            steps.append(
                WorkoutStep(kind=REPEAT, reps=reps, steps=children)
            )

            continue

        if kind not in EXECUTABLE_KINDS:

            continue

        steps.append(
            WorkoutStep(
                kind=kind,
                distance_m=_to_meters(item),
                duration_sec=_to_seconds(item),
                pace_min=(
                    str(item["pace_min"]).strip()
                    if item.get("pace_min")
                    else None
                ),
                pace_max=(
                    str(item["pace_max"]).strip()
                    if item.get("pace_max")
                    else None
                ),
                hr_min=_hr(item, "hr_min"),
                hr_max=_hr(item, "hr_max"),
            )
        )

    return steps
