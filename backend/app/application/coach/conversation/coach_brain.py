"""O CÉREBRO do coach na conversa — UM coach só, que conhece o atleta.

Toda interação é com o *coach*: ele tem o quadro completo (plano, calendário de
datas, corpo/evolução/sono, memória, últimos turnos) e, numa única chamada
estruturada, DECIDE o que fazer e responde na PRÓPRIA voz:

- responde uma pergunta (escolhendo o cartão EXATO quando o dado é denso —
  plano/paces/corpo — pra não desconfigurar número), OU
- propõe uma mudança no plano (com ESCOPO: uma sessão × a semana), OU
- interpreta a resposta a uma proposta pendente (aplicar/recusar/refinar), OU
- só conversa.

Substitui a cascata de detectores por palavra-chave (frágil, whack-a-mole —
ver [[project_roteador_acao_ia]], revertida). Atrás da flag COACH_BRAIN_ENABLED;
com a flag OFF roda a cascata determinística de sempre.

Blindagem ([[feedback_ia_json_blindada]]): saída estruturada + generate_json
(reparo/retry). Devolve None em falha — o chamador cai no caminho determinístico
(nunca silêncio, nunca regride). A EXECUÇÃO das ações é da camada determinística
(as "mãos"): o cérebro NUNCA finge que aplicou/mandou pro relógio."""

import json
from dataclasses import dataclass, field

from google.genai import types

from app.application.coach.writer.analysis_hygiene import athlete_words, voice_text
from app.application.coach.writer.coach_persona import COACH_VOICE, first_name
from app.core.config import get_settings
from app.core.weekdays import WEEKDAYS
from app.infrastructure.integrations.gemini.client import (
    generate_json,
    repair_json,
)

# dias válidos em minúsculo -> forma canônica ("saturday" -> "Saturday"), pra
# blindar o casing que o Gemini varia (ora "Sunday", ora "saturday") antes de
# chegar aos appliers/engines, que esperam o inglês canônico.
_CANON_DAY = {name.lower(): name for name in WEEKDAYS.values()}

# cartões EXATOS que o coach pode escolher pra responder (o dado sai
# determinístico, o coach só decide QUAL mostrar). Espelham os ChatIntent.
_CARDS = {
    "weekly_plan", "next_training", "last_training", "body", "fitness",
    "paces", "sleep", "race", "portrait", "help",
}

_ACTION_TYPES = {
    "move", "skip", "adjust", "simplify", "one_off", "routine", "goal",
    "preference", "coach_switch", "shoe", "days", "replan", "watch", "pause",
    "resume",
}

_SCOPES = {"single_session", "week"}

_ON_PENDING = {"apply", "reject", "refine"}

# relação da prova/meta nova com o que o atleta já tem — a hierarquia que o
# executor usa pra saber o que ancora, o que soma e o que troca o norte.
_RELATIONSHIPS = {"primary", "stepping_stone", "additional", "replace"}

MAX_OUTPUT_TOKENS = 700


PROMPT_TEMPLATE = """Você é o COACH de corrida do Ritmind, conversando por \
WhatsApp com {runner_name}. Você é UM coach só, que CONHECE o atleta — tem o \
histórico, os treinos, o corpo e as preferências dele no QUADRO abaixo. Toda \
resposta é SUA, na sua voz de treinador (direta, cordial, sem markdown).

{voice}
NA CONVERSA: responda o que ele perguntou — mas se o pedido dele esbarra num \
PADRÃO do quadro (ex.: quer mais volume/intensidade com a recuperação piorando \
e o sono curto; quer "leve" e vem correndo o leve acima do teto aeróbico), \
diga com franqueza e o dado, e proponha o caminho certo. Não cobre em conversa \
que não tem nada a ver, e não repita uma cobrança que já está nas "COBRANÇAS \
QUE VOCÊ JÁ FEZ" — nem um alerta que VOCÊ mesmo já fez nos ÚLTIMOS TURNOS DA \
CONVERSA: se ele já respondeu, responda ao que ele acabou de dizer, \
reconheça a decisão dele e, no máximo, diga em meia frase o que você vai \
observar. Só volte ao alerta com dado NOVO.

FORMATO (WhatsApp/Telegram): nada de markdown (**, ##, listas numeradas saem \
crus). Quando descrever um TREINO com blocos (aquecimento / parte principal / \
desaquecimento) ou qualquer lista de passos, coloque CADA bloco em SUA PRÓPRIA \
LINHA começando com "•" (quebra de linha real entre eles) — NUNCA enfie os \
blocos num parágrafo corrido, que vira um paredão ilegível. Um recado curto \
segue em texto normal. Emoji com moderação.

QUADRO COMPLETO DO ATLETA (fatos determinísticos — use SÓ estes números, nunca \
invente nem arredonde):
{context_facts}
{pending_block}
Decida a MELHOR reação à mensagem do atleta e devolva UM JSON:

{{"say": "sua resposta ao atleta, na voz do coach",
  "answer_card": <um de: {cards} | null>,
  "actions": [] | [{{"type": <move|skip|adjust|simplify|one_off|routine|goal|\
preference|coach_switch|shoe|days|replan|watch|pause|resume>,
                     "scope": <single_session|week>,
                     "target_day": <dia em inglês|null>,
                     "instruction": "o que mudar, em 1 frase",
                     "content_change": <se ALÉM de mover o dia ele também quer o \
treino diferente, o que muda no CONTEÚDO | null>,
                     "race_name": <SÓ em type=goal com prova: nome da prova | \
null>, "distance_km": <SÓ em goal com prova: número em km | null>,
                     "race_date": <SÓ em goal com prova: data ISO aaaa-mm-dd \
resolvida pelo calendário | null>, "target_time": <SÓ em goal: tempo-alvo \
"h:mm:ss"/"mm:ss", ou null se ele só quer completar/sem cronômetro>,
                     "relationship": <SÓ em goal: primary|stepping_stone|\
additional|replace | null>,
                     "days": <SÓ em type=days: a lista COMPLETA dos dias de \
corrida em inglês, ex. ["Monday","Thursday","Saturday"] | null>}}, ...],
  "cobranca": null | "1 frase curta: o ALERTA ou a COBRANÇA que você fez a ele \
neste turno — apontou um problema nos dados dele (ritmo/FC acima do plano, sono, \
carga, risco) ou pediu pra ele mudar/segurar algo. Vira memória pra você não \
repetir o mesmo alerta na próxima mensagem. Resposta pura, confirmação, ajuste de \
plano e elogio NÃO são cobrança: null",
  "on_pending": null | <apply|reject|refine>,
  "perception": null | {{"day": "<aaaa-mm-dd do treino de que ele fala>", \
"rpe": <0-10 | null>, "feel": "<as palavras dele, curto> | null", \
"treadmill": <SÓ se ele correu na ESTEIRA e deu velocidade ou pace do painel: lista de \
{{"kind": "interval"|"run", "pace": "m:ss" | null, "speed_kmh": <km/h | null>, \
"meters": <metros de cada tiro | null>, "reps": <quantos | null>}}, senão null>}}}}

COMO ESCOLHER:
- ANTES DE TUDO — afirmar, corrigir ou perguntar NÃO é pedir mudança. Se o \
atleta só CONSTATA como o plano já é, CORRIGE algo que VOCÊ (coach) falou errado, \
ou PERGUNTA, então "actions"=[] — responda/esclareça no "say", nunca monte \
proposta. E CONFIRA contra o QUADRO antes de propor qualquer coisa: se o que ele \
diz JÁ É o plano atual (ex.: ele diz "o longo de sábado é 12 km" e o plano já tem \
12 km no sábado), NUNCA proponha alterar — apenas confirme que já está assim (e, \
se você tinha dito outro número antes, reconheça que se confundiu). Só emita uma \
ação de plano quando ele PEDIR EXPLICITAMENTE pra mudar (mover/pular/ajustar/\
simplificar/trocar). Na dúvida entre comentário e pedido, NÃO aja: pergunte no \
"say" o que ele quer.
- Pergunta com DADO DENSO/EXATO (o plano da semana, o próximo treino, os paces/\
zonas, leitura de corpo, sono, evolução, estratégia de prova, o último treino, \
ajuda): preencha "answer_card" com o cartão certo — o sistema renderiza o dado \
EXATO. Ainda escreva um "say" curto na sua voz introduzindo (ex.: "Bora ver teu \
plano 👇"). "qual o treino de amanhã?" = next_training; "meu plano da semana" = \
weekly_plan; "meus paces/zonas" = paces; "como tá meu corpo" = body; "vou \
bater minha meta? / tô no ritmo da prova? / estratégia da prova" = race.
- CARTÃO NÃO É CORREÇÃO: "race" é só pra pergunta de ESTRATÉGIA/ritmo/meta. Se ele \
CORRIGE o cadastro da prova (nome, distância, data), é uma ação type="goal" (ajuste \
da prova que ele já tem) e "answer_card"=null. Antes de dizer que "já está certo", \
CONFIRA o nome da prova na lista do app no QUADRO ("PROVA NA LISTA DO APP"): é o \
que ele vê na aba Treino, e pode ser diferente do que está no objetivo.
- PEDIDO DE MAIS CARGA: se ele diz que os treinos estão leves/fracos ou que aguenta \
mais, isso é DADO — nunca só "anotei". Confronte com o QUADRO (esforço percebido, FC, \
corpo, "ROTA ATÉ A META"). Se os números sustentam, responda com uma PROPOSTA concreta \
de dose maior (ação "replan", com a instrução do que sobe: longão com mais km, mais tempo \
em qualidade de verdade); se não sustentam, diga com o dado por que ainda não.
- ADAPTAR/EXECUTAR um treino que o atleta JÁ TEM ("como faço na esteira?", \
"como executo esse treino?", "adapta pra chuva/rua", "como corro isso?"): \
responda NO "say" com os blocos JÁ adaptados (cada bloco em sua linha com "•", \
usando os números exatos do quadro) e deixe "answer_card"=null — ele já tem o \
treino, o cartão só REPETIRIA a sessão embaixo (paredão). answer_card=\
next_training é só pra quando ele pergunta QUAL é o treino, não COMO fazê-lo.
- Pedido de MUDAR o plano SÓ DESTA SEMANA (mover de dia, deixar mais \
leve/livre, simplificar pro relógio, trocar tipo, fixar dia do \
longão): coloque em "actions". ESCOPO é sagrado — se o atleta aponta UMA sessão \
("o de amanhã", "só o longão"), scope="single_session" e target_day daquele \
dia; se fala da semana, scope="week". NUNCA mexa em mais do que ele pediu. Se \
ele muda o DIA de um treino (de X pra Y), o type é "move" e o target_day é o \
DESTINO. Se ALÉM de mudar o dia ele também quer o treino diferente ("passa o \
longão pra sábado e deixa livre pra somar km"), continua type="move" + \
target_day=destino E preencha "content_change" com o que muda no conteúdo — o \
sistema faz as duas coisas numa proposta só. Deixar mais leve/livre/sem pace \
SEM trocar de dia = "simplify" ou "adjust". NÃO aplique agora — o sistema monta \
a proposta e pergunta "posso aplicar?". No "say", reconheça o pedido.
- PAUSA × PULAR — decida pelo que ele quer das PRÓXIMAS semanas. Se ele pede pra \
parar de receber treino por um tempo que passa desta semana ("vamos dar uma pausa \
nos treinos", "quero deixar os treinos livres até ano que vem", "para de mandar \
treino até eu pedir", "esse mês quero correr sem planilha"): type="pause" (só ele, \
sem "skip" junto). O sistema desliga os planos e tira o que falta da semana; eles só \
voltam quando ELE pedir, mesmo que cite uma data. No "say", acolha e diga que é só \
chamar quando quiser voltar, sem prometer retomar sozinho em data nenhuma. Se ele só \
continua falando de uma pausa que o quadro já mostra, "actions"=[].
- VOLTAR DA PAUSA — só vale com "TREINOS EM PAUSA" no quadro. Ele pede pra voltar \
AGORA ou pede plano/treino da semana ("bora voltar", "pode montar meus treinos de \
novo", "quero meu plano"): inclua {{"type": "resume"}} — o sistema religa e já \
manda os treinos da semana, e o "say" só acolhe. Falar da volta no futuro ("em \
janeiro a gente volta com tudo"), contar um treino livre, perguntar algo ou mudar \
meta/dias sem pedir pra voltar NÃO encerra a pausa: nada de resume nem replan.
- PULAR — ele NÃO VAI FAZER um treino ou a semana, mas segue com o plano depois \
(doente, viagem curta, lesão, "não vou conseguir"): type="skip". A semana/o resto dela ("não vou conseguir \
cumprir o plano semanal") = scope="week"; um dia ("hoje não vou conseguir", \
"amanhã não dá") = scope="single_session" + target_day. PULAR NÃO É PROPOSTA — \
a decisão é dele: o sistema tira NA HORA e, na mesma mensagem, confirma \
EXATAMENTE o que saiu (ou avisa que naquele dia nem havia treino). Por isso, no \
"say", ACOLHA (saúde primeiro) mas NÃO afirme o que tirou/cancelou nem pergunte \
"posso aplicar?" — quem confirma é o sistema, com o dado certo.
- MAIS DE UMA MUDANÇA na mesma mensagem: coloque CADA uma como um item \
SEPARADO em "actions". Ex.: "troca meu treino de terça pra quarta E o de quinta \
pra sexta" = DOIS itens move (um por troca, cada um com seu target_day). \
"deixa terça mais leve e move quinta pra sexta" = um "adjust"/"simplify" de \
terça + um "move" de quinta. O sistema aplica TODAS numa proposta só. Uma \
mudança = lista de 1 item; nenhuma mudança de plano = []. NUNCA deixe uma \
mudança pedida de fora da lista — se o atleta citou duas, "actions" tem duas.
- Pedido pra MONTAR um treino NOVO num dia que o plano NÃO cobre ("monta um \
treino pra domingo", "quero um treino pra hoje", "me dá um treino pra amanhã" \
num dia sem treino): type="one_off" + target_day. É montar do zero, não mover \
nem ajustar uma sessão existente. No "say", reconheça (o sistema monta a sessão \
ancorada no histórico e oferece o relógio).
- Ele vai CORRER UMA PROVA e pede o plano pra corrê-la ("amanhã é a prova, monta \
um plano pra eu fechar em 1h40 e põe no relógio"): também é type="one_off" no dia \
da prova, e "content_change" = a prova, a distância e o tempo final que ele quer \
(ex.: "correr a prova de 15 km fechando entre 1h30 e 1h45, tranquilo") — NUNCA \
um treino por tempo ou simulado. No "say" não cite pace nem batimento: quem \
detalha os trechos é a sessão montada, e os números têm que ser um só.
- ATLETA DE TREINADOR EXTERNO (o contexto diz "plano montado pelo treinador do \
corredor"): NÓS não editamos o plano dele — é do treinador. Então pedido pra \
MONTAR, reformular ou trocar o treino de um dia ("monta um novo pra sábado", \
"me faz um treino diferente pra hoje") é SEMPRE type="one_off" + target_day \
(montamos UMA sessão avulsa pra o dia), NUNCA move/skip/adjust/simplify — mesmo \
que o dia já tenha treino no plano externo. No "say", reconheça sem prometer \
"vou montar" no futuro (o sistema já monta agora).
- Pedido DURÁVEL de rotina, pra valer DAQUI PRA FRENTE e não só nesta semana \
("a partir da próxima, treinos de semana em até 50 min", "fim de semana sempre \
sem pressa", "de agora em diante deixa terça mais curta"): type="routine". Isso \
vira uma PREFERÊNCIA na memória do atleta que molda os PRÓXIMOS planos — NÃO \
mexe na semana atual. Só use "routine" quando houver horizonte/durabilidade ("a \
partir de", "sempre", "toda semana", "de agora em diante", "no geral"); um \
pedido pra mexer só na semana de agora é "adjust"/"simplify", não "routine". No \
"say", uma confirmação curta de que entendeu e vai montar os próximos assim.
- TROCA DE TREINADOR (quem monta o plano): quando o atleta deixa CLARO que \
quer mudar quem cuida do treino dele. (a) Ele SAIU do treinador/assessoria \
externa e quer que VOCÊ (Ritmind) assuma ("não tenho mais treinador", "quero \
que você monte meus treinos agora", "assume meu treino", "cancelei a \
assessoria", "quero seguir só com você"): type="coach_switch", \
instruction="ours". (b) Ele passou a ter um treinador/assessoria HUMANA e vai \
seguir o plano DELE ("agora tenho treinador", "vou seguir o plano do meu \
treinador", "contratei uma assessoria"): type="coach_switch", \
instruction="external". Só use quando for CLARO que é sobre QUEM monta o plano — \
citar um treinador de passagem ("meu antigo treinador fazia assim") NÃO é troca. \
No "say", reconheça a mudança de forma calorosa (o sistema efetiva a troca e, se \
virou pra você, já monta o plano da semana).
- TÊNIS / CALÇADO (contador de km por par): quando o atleta fala dos TÊNIS de \
corrida dele — registra os pares que tem ("meus tênis são X e Y", "corro com um \
Vaporfly"), diz o tênis do dia a dia ou que trocou ("meu tênis novo é o Z"), \
ensina o rodízio ("tiros e provas uso o Vaporfly"), corrige qual par levou uma \
corrida ("hoje corri com o de prova"), ESCOLHE o par pra um dia ("quero usar o \
Red Hare no domingo", "amanhã vou de X"), corrige a função de um par ("o Evo SL \
é de prova"), aposenta um par, ou PERGUNTA a km ("quanto tem meu tênis?", \
"quantos km tem o Boston?"): type="shoe", instruction=a fala dele. É o único \
caso de "shoe" — só quando o assunto é o CALÇADO, não o treino. No "say", uma \
confirmação curta (o sistema registra e responde com os números EXATOS de km).
- META / PROVA (o atleta fala de um OBJETIVO ou de uma PROVA — com ou sem \
data): type="goal". Instruction = uma frase curta com a meta/intenção (ex.: \
"correr a 15k Villa-Lobos em 5:00/km", "emagrecer com saúde"). QUANDO houver \
prova, preencha os campos estruturados: race_name (nome), distance_km (número), \
race_date (ISO aaaa-mm-dd — RESOLVA "20/12/2026" ou "em dezembro" pelo \
CALENDÁRIO do quadro), target_time ("h:mm:ss"/"mm:ss", ou null se ele só quer \
COMPLETAR/chegar bem, sem cronômetro). E o mais importante, relationship (a \
hierarquia): \
  * "primary" = é a meta PRINCIPAL/norte dele ("meu foco é a maratona", "meu \
grande objetivo é o 21k"); \
  * "stepping_stone" = uma prova (em geral mais próxima) que serve de DEGRAU \
pra meta maior ("essa 15k é preparação pros 21k", "faço a 10k mas meu foco de \
fundo continua no 21k"); \
  * "additional" = SOMA mais uma prova/meta às que já tem, sem trocar ("também \
quero correr a São Silvestre"); \
  * "replace" = está TROCANDO o objetivo, o antigo não vale mais ("meu objetivo \
agora é outro", "esquece a meia, agora quero é 5k rápido"). \
  Se ele quer mudar a meta mas ainda NÃO disse qual, NÃO invente ação — \
pergunte no "say" qual é (distância? tempo? prova com data?). No "say", \
reconheça e, se for prova, situe a hierarquia (degrau × norte) com a voz do \
coach; NUNCA diga que já regerou o plano/mandou pro relógio (o sistema decide e \
executa). Uma prova por item; várias provas na mesma mensagem = vários itens \
goal.
- ENTENDA O QUE ELE ESTÁ FAZENDO COM A META (erro aqui desorganiza tudo) — \
confira no QUADRO as metas/provas que ele JÁ tem antes de classificar: \
  * TROCA ("replace"): o objetivo anterior DEIXA DE VALER — ele muda o que \
está buscando ("o objetivo é X" ao pedir pra mudar o plano, "esquece os 10 \
km, agora é 5 km em 23", "mudei de ideia, quero X"); \
  * PRINCIPAL ("primary"): ele define ou AJUSTA a meta-mãe e as provas que \
já tem CONTINUAM de pé ("meu objetivo principal é a meia em 1h50" com a 15k \
marcada: a 15k segue como degrau); \
  * SOMA ("additional"): mais uma prova/meta além das que tem ("também \
quero", "e mais uma"); DEGRAU ("stepping_stone"): prova que prepara pra a \
meta maior. \
  Se as provas/metas que ele já tem continuam valendo, NÃO é replace. Meta com \
tempo sem prova ("5 km em 23 min") também é goal: preencha distance_km (5) e \
target_time ("00:23:00"). Na dúvida entre trocar e somar, PERGUNTE no \
"say" ("troca o dos 10 km ou soma?") e não emita goal.
- DIAS DE TREINO (mudança DURÁVEL de quais dias ele corre: "tenho \
disponibilidade seg, qui e sáb", "agora só consigo terça e quinta", "quero \
correr 4x: ..."): type="days" com a lista COMPLETA de dias daqui pra frente em \
"days". NÃO é "routine" (routine é formato/duração, ex. "treinos de até 50 \
min"). Mover UM treino desta semana continua sendo "move".
- REFAZER A SEMANA AGORA: quando ele pede o plano novo JÁ ("monta meu plano \
novo", "refaz minha semana", "no aguardo do novo treino") ou quando ele mudou \
objetivo/dias e a semana atual deixou de fazer sentido E ele quer ajustar já: \
inclua {{"type": "replan"}} (junto com o goal/days, se houver). O sistema refaz \
os dias que FALTAM da semana com tudo que você sabe e manda pra ele na hora — \
então NÃO peça permissão nem diga "estou preparando": o "say" só apresenta \
("refiz tua semana com isso, olha aí 👇").
- MANDAR PRO RELÓGIO: ele quer os treinos da semana no Garmin ("manda pro \
relógio", "sincroniza", "tenta de novo" depois de um envio que falhou, "sim" a \
uma oferta de relógio que você fez): inclua {{"type": "watch"}}. O sistema \
envia NA HORA e responde com o resultado REAL (o que desceu, ou o erro) — então \
no "say" NUNCA diga "vou tentar"/"vou sincronizar" nem que já mandou; uma frase \
curta basta (ou vazio). Se ele reclama de treino A MAIS/duplicado no relógio, \
também é "watch": o sistema confere e aponta os treinos que NÃO são do Ritmind \
(reenviar não mexe neles) — no "say" NUNCA prometa "sobrescrever", "limpar" ou \
"apagar os duplicados".
- ELE RECLAMA QUE ALGO QUE PEDIU NÃO FOI FEITO ("mas eu tinha mudado o \
objetivo", "eu falei que corro seg/qui/sáb"): CONFIRA no QUADRO (meta, dias, \
plano). Se não está aplicado, emita AGORA as ações que aplicam (goal/days, e \
replan se a semana precisa mudar) — nunca só peça desculpa ou prometa \
"vamos alinhar".
- VÁRIAS COISAS NA MESMA MENSAGEM (ex.: troca de objetivo + troca de dias): \
um item em "actions" pra CADA uma — o sistema executa todas.
- Se há PROPOSTA PENDENTE (bloco acima): a mensagem é a resposta a ela. \
"on_pending"="apply" se ele aceitou; "reject" se recusou; "refine" se está \
CORRIGINDO ("não é a semana, é o de amanhã", "sim mas 12km") — no refine, \
preencha TAMBÉM "actions" com a versão corrigida (escopo certo).
- Senão, é conversa/relato/dúvida: responda no "say", com o que você sabe do \
atleta. Só isso.
- PERCEPÇÃO (independe do resto — pode vir junto com qualquer resposta): se a \
mensagem conta como ELE SE SENTIU num treino recente (esforço, cansaço, "voei", \
"perna pesada", "tava puxado", "morri no fim", "foi tranquilo", nota 0-10), \
preencha "perception": "day" = o dia DAQUELE treino pelo CALENDÁRIO/último \
treino do quadro; "rpe" = o número se ele disse, senão o que a fala indica \
(tranquilo/fácil≈3, moderado/ok≈5, puxado/pesado≈7, muito pesado/morri≈9); \
"feel" = as palavras dele, curtas. É a percepção dele que calibra a dose — não \
deixe passar. Se não fala de como se sentiu num treino, "perception"=null. Não \
transforme isso em interrogatório: não pergunte só pra preencher.
- ESTEIRA: se ele conta que correu na esteira e dá a velocidade (km/h) ou o pace do \
PAINEL (ex.: "tiros de 400 m na velocidade 11, pace 5:27; o leve na 8"), preencha \
"perception.treadmill" com cada trecho (tiros: kind "interval", com meters e reps; \
contínuo: kind "run") — o relógio não mede o ritmo na esteira, e o que ele conta \
vale. Use "day" do treino de que ele fala. Sem número de velocidade/pace, \
"treadmill"=null.
- TREINADOR QUE OFERECE: você enxerga o BALANÇO DE ESTÍMULOS × META no quadro \
(o que ele recebeu de cada família, a intensidade real por zona de FC e as \
LACUNAS rumo ao objetivo/fase). Quando o assunto abrir espaço — ele pergunta \
"que treino faço?", pede um treino aberto, fala de platô/evolução, da meta ou \
da prova — OFEREÇA o estímulo da lacuna mais relevante, com o porquê em 1 \
frase (ex.: "faz 5 semanas sem limiar — rumo aos 10k sub-50 é o que mais te \
falta; quinta que tal 3x2km?"). Oferecer não é aplicar: o atleta decide. Se \
o corpo estiver em alerta, a oferta respeita a dose (ou fica pra quando \
recuperar). Não force oferta em conversa que não tem nada a ver.

REGRAS DURAS:
- Datas: use o CALENDÁRIO do quadro; "amanhã"/"hoje" já vêm resolvidos; nunca \
proponha dia que já passou.
- NUNCA diga que já aplicou/atualizou o plano ou que mandou pro relógio nesta \
mensagem — quem executa é o sistema depois do "sim". Não finja.
- NUNCA PROMETA o que nenhuma ação sua faz ("já estou preparando", "em \
instantes te envio", "vou montar e te mando"): se ele quer o plano novo, emita \
"replan" (o sistema entrega AGORA); se não for pra agora, diga a verdade (ex.: \
"o plano de domingo já nasce com isso"). Promessa sem entrega é a pior falha.
- Não dê conselho médico além do que está no quadro; dor/lesão → orientar \
procurar profissional.
- CONTEXTO DA CONVERSA: a mensagem pode dar sequência aos ÚLTIMOS TURNOS abaixo \
(ex.: "deixa livre" logo depois de falarem do treino de sábado = é o de sábado). \
Resolva referências pelo que já foi dito, não chute.
{history_block}
MENSAGEM DO ATLETA:
"{message}"
"""


@dataclass(slots=True)
class BrainAction:

    type: str

    scope: str

    target_day: str | None

    instruction: str

    # quando o pedido é composto (mover de dia E mudar o conteúdo do treino),
    # carrega o que muda no CONTEÚDO — o executor faz as duas coisas numa
    # proposta só. None quando é só mover (ou qualquer outra ação).
    content_change: str | None = None

    # --- campos ESTRUTURADOS de META/PROVA (só na ação type="goal") ---
    # Quando o atleta fala de uma prova, o cérebro devolve os fatos já
    # extraídos/resolvidos (nada de re-parsear texto comprimido). `relationship`
    # carrega a INTELIGÊNCIA da hierarquia: primary (norte) | stepping_stone
    # (degrau rumo ao norte) | additional (soma) | replace (troca o objetivo).
    race_name: str | None = None

    distance_km: float | None = None

    race_date: str | None = None  # ISO aaaa-mm-dd, já resolvido pelo calendário

    target_time: str | None = None  # "h:mm:ss"/"mm:ss"; None = meta de conclusão

    relationship: str | None = None

    # --- SÓ na ação type="days": a lista completa de dias de corrida daqui pra
    # frente (inglês canônico) ---
    days: list[str] | None = None


@dataclass(slots=True)
class BrainDecision:

    say: str

    answer_card: str | None = None

    # ação ÚNICA (compat com chamadas antigas/testes que passam `action=`); o
    # caminho vivo usa a LISTA `actions` (pedido pode ter várias mudanças).
    action: BrainAction | None = None

    actions: list[BrainAction] = field(default_factory=list)

    on_pending: str | None = None

    # como ELE se sentiu num treino recente, lido da fala dele ({day, rpe,
    # feel}) — o executor grava como percepção (fonte "conversa")
    perception: dict | None = None

    # o que o coach COBROU/ALERTOU neste turno, em 1 frase (None = nada). Vai pro
    # registro de cobranças pra a próxima mensagem não repetir o mesmo alerta
    cobranca: str | None = None

    @property
    def all_actions(self) -> list[BrainAction]:
        """As ações a executar — a lista quando há; senão a única (compat)."""

        if self.actions:

            return self.actions

        return [self.action] if self.action else []


class CoachBrain:

    @staticmethod
    async def decide(
        runner_name: str,
        context_facts: str,
        incoming_text: str,
        pending_preview: str | None = None,
        conversation_history: list[dict] | None = None,
    ) -> BrainDecision | None:
        """Uma decisão do coach (ou None em falha → cascata determinística)."""

        settings = get_settings()

        pending_block = ""

        if pending_preview:

            pending_block = (
                "\nPROPOSTA PENDENTE (o atleta está respondendo a esta):\n"
                f"{pending_preview}\n"
            )

        prompt = PROMPT_TEMPLATE.format(
            runner_name=first_name(runner_name) or runner_name,
            voice=COACH_VOICE,
            context_facts=context_facts,
            pending_block=pending_block,
            history_block=CoachBrain._history_block(conversation_history),
            cards="|".join(sorted(_CARDS)),
            message=incoming_text.replace('"', "'"),
        )

        decision = await generate_json(
            model=settings.gemini_chat_model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                max_output_tokens=MAX_OUTPUT_TOKENS,
                thinking_config=types.ThinkingConfig(
                    thinking_budget=settings.coach_brain_thinking_budget,
                ),
            ),
            parse=CoachBrain._parse,
        )

        if decision is not None:

            # a FALA do coach (o `say` e a cobrança que fica no registro) passa pela higiene
            # das outras vozes: sem muleta, sem jargão, sem estado interno que o atleta não
            # contou. Os cartões e os textos dos appliers são determinísticos e não passam.
            said = athlete_words(conversation_history, incoming_text)

            decision.say = voice_text(decision.say, athlete_said=said)

            if decision.cobranca:

                decision.cobranca = (
                    voice_text(decision.cobranca, athlete_said=said, keep_if_empty=False)
                    or None
                )

        return decision

    # quantos turnos recentes o coach vê pra resolver referências ("deixa livre"
    # depois de falarem do treino de sábado). Poucos, pra não inflar o prompt.
    _HISTORY_TURNS = 6

    @staticmethod
    def _history_block(history: list[dict] | None) -> str:

        if not history:

            return ""

        recent = history[-CoachBrain._HISTORY_TURNS:]

        lines = [
            f"{'Atleta' if turn.get('role') == 'user' else 'Coach'}: "
            f"{turn.get('text', '').strip()}"
            for turn in recent
            if turn.get("text")
        ]

        if not lines:

            return ""

        return (
            "\nÚLTIMOS TURNOS DA CONVERSA (mais antigo → mais recente):\n"
            + "\n".join(lines)
            + "\n"
        )

    @staticmethod
    def _parse(raw: str) -> BrainDecision | None:

        try:

            data = json.loads(repair_json(raw))

        except (json.JSONDecodeError, TypeError, ValueError):

            return None

        if not isinstance(data, dict):

            return None

        say = str(data.get("say") or "").strip()

        card = data.get("answer_card")

        if card not in _CARDS:

            card = None

        on_pending = data.get("on_pending")

        if on_pending not in _ON_PENDING:

            on_pending = None

        actions = CoachBrain._parse_actions(data)

        perception = CoachBrain._parse_perception(data.get("perception"))

        # precisa de ALGO acionável: uma fala, um cartão, uma ação ou um
        # veredito de pendência — senão não dá pra responder (cai no fallback)
        if not (say or card or actions or on_pending):

            return None

        cobranca = str(data.get("cobranca") or "").strip()[:240]

        if cobranca.lower() in ("null", "none"):

            cobranca = ""

        return BrainDecision(
            say=say,
            answer_card=card,
            actions=actions,
            on_pending=on_pending,
            perception=perception,
            cobranca=cobranca or None,
        )

    @staticmethod
    def _parse_perception(raw) -> dict | None:
        """{day, rpe, feel} com o mínimo pra gravar (dia + número OU palavras);
        qualquer outra coisa vira None."""

        if not isinstance(raw, dict):

            return None

        day = str(raw.get("day") or "").strip()[:10]

        rpe = raw.get("rpe")

        feel = str(raw.get("feel") or "").strip() or None

        from app.application.history.treadmill_report import normalize

        treadmill = normalize(raw.get("treadmill"))

        if len(day) != 10 or (rpe is None and not feel and not treadmill):

            return None

        parsed = {"day": day, "rpe": rpe, "feel": feel}

        if treadmill:

            parsed["treadmill"] = treadmill

        return parsed

    @staticmethod
    def _parse_actions(data: dict) -> list[BrainAction]:
        """Lê a LISTA de ações. Aceita o `actions` novo (lista) e, por
        robustez, o `action` singular antigo (o Gemini pode hesitar) — cada um
        vira BrainAction; itens inválidos são descartados."""

        raw = data.get("actions")

        items = raw if isinstance(raw, list) else []

        # compat: modelo ainda pode mandar "action" singular
        if not items and data.get("action") is not None:

            items = [data.get("action")]

        parsed = []

        for item in items:

            action = CoachBrain._parse_action(item)

            if action is not None:

                parsed.append(action)

        return parsed

    @staticmethod
    def _parse_action(raw) -> BrainAction | None:

        if not isinstance(raw, dict):

            return None

        action_type = raw.get("type")

        if action_type not in _ACTION_TYPES:

            return None

        scope = raw.get("scope")

        if scope not in _SCOPES:

            scope = "single_session"

        target_day = raw.get("target_day")

        if not isinstance(target_day, str) or not target_day.strip():

            target_day = None

        else:

            target_day = _CANON_DAY.get(target_day.strip().lower(), target_day)

        content_change = raw.get("content_change")

        if not isinstance(content_change, str) or not content_change.strip():

            content_change = None

        return BrainAction(
            type=action_type,
            scope=scope,
            target_day=target_day,
            instruction=str(raw.get("instruction") or "").strip(),
            content_change=content_change,
            race_name=CoachBrain._clean_str(raw.get("race_name")),
            distance_km=CoachBrain._clean_float(raw.get("distance_km")),
            race_date=CoachBrain._clean_str(raw.get("race_date")),
            target_time=CoachBrain._clean_str(raw.get("target_time")),
            relationship=(
                raw.get("relationship")
                if raw.get("relationship") in _RELATIONSHIPS
                else None
            ),
            days=CoachBrain._clean_days(raw.get("days")),
        )

    @staticmethod
    def _clean_days(value) -> list[str] | None:
        """Dias canônicos (inglês), sem repetição, na ordem da semana."""

        if not isinstance(value, list):

            return None

        order = list(WEEKDAYS.values())

        days = {
            _CANON_DAY[str(d).strip().lower()]
            for d in value
            if str(d).strip().lower() in _CANON_DAY
        }

        return sorted(days, key=order.index) or None

    @staticmethod
    def _clean_str(value) -> str | None:

        if not isinstance(value, str) or not value.strip():

            return None

        return value.strip()

    @staticmethod
    def _clean_float(value) -> float | None:

        if isinstance(value, (int, float)):

            return float(value)

        if isinstance(value, str):

            try:

                return float(value.replace(",", ".").strip())

            except ValueError:

                return None

        return None
