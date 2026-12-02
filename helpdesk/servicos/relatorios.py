"""Relatórios do TI (fase 08): painel do dia ("Hoje"), "Onde dói", "Desempenho" e "Inventário e custo".

Cálculo puro sobre o banco (sem Flask): recebe `conn` e os filtros já validados (`ler_filtros`/`filtros`) e devolve
dicts prontos para a tela. As tabelas mostradas e as exportadas saem das MESMAS linhas: cada aba devolve
`tabelas = {chave: [linhas]}` e `TABELAS` diz o título, as colunas, se é restrita ao administrador e de onde vem.

Regras (docs da fase 08):
- período = janela [início, fim) em UTC calculada a partir de datas LOCAIS (fuso do expediente, −3 h), inclusive;
  atalho de N dias termina hoje; comparação sempre com o período anterior de mesmo tamanho, imediatamente antes;
- tempos em MINUTOS ÚTEIS (horário comercial e feriados), descontando as pausas do SLA ("Aguardando colaborador",
  resolvido); com política de SLA vale o `usado` de sla.calcular, sem política, minutos úteis − pausas;
- mediana e percentil 90 (posto mais próximo: datas.percentil); com menos de 5 chamados o número vem com aviso;
- SLA "no prazo" conta entre os que já têm desfecho: cumprido, violado, ou já estourado e ainda aberto (esse já é
  certo que sai fora do prazo);
- chamado excluído ou mesclado (duplicado juntado a outro) não conta em nada.
"""
from collections import Counter, defaultdict, namedtuple
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from ..datas import FORMATO, ler_data, mediana, percentil
from ..db.repositorios import console as repo_console
from ..db.repositorios import relatorios as repo
from . import atendimento, categorias, configuracoes, sla
from .equipamentos import tipo_info
from .portal import titulo

CONCLUIDO = 'Concluído'
AGUARDANDO = 'Aguardando Colaborador'
ATALHOS = (7, 30, 90, 180, 365)
NOMES_ATALHO = {7: '7 dias', 30: '30 dias', 90: '3 meses', 180: '6 meses', 365: '1 ano'}
PADRAO_DIAS = 30
MAX_DIAS = 731          # no máximo 2 anos por consulta
DATA_MINIMA = date(2000, 1, 1)  # datas de filtro anteriores a esta são ignoradas
POUCOS = 5              # abaixo disso, mediana/percentil vêm com aviso "poucos chamados"
SERIE_DIARIA_ATE = 31   # períodos maiores: série por semana
ATENCAO_MAX = 10
TOP_EQUIPAMENTOS = 10
RECORRENTE_MIN = 3
DIAS_SEMANA = ('Segunda', 'Terça', 'Quarta', 'Quinta', 'Sexta', 'Sábado', 'Domingo')
FAIXAS_IDADE = (('hoje', 'Abertos hoje'), ('1-3', 'De 1 a 3 dias'), ('4-7', 'De 4 a 7 dias'), ('8+', 'Mais de 7 dias'))


# ---------------------------------------------------------------- período e filtros

def _utc_meia_noite(dia, fuso_min):
    """Meia-noite local de `dia` em UTC, no formato das colunas."""
    return (datetime(dia.year, dia.month, dia.day) - timedelta(minutes=fuso_min)).strftime(FORMATO)


def _agora(agora=None):
    if agora is None:
        return datetime.now(UTC)
    dt = agora if isinstance(agora, datetime) else ler_data(agora)
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def hoje_local(agora=None, fuso_min=-180):
    return (_agora(agora) + timedelta(minutes=fuso_min)).date()


@dataclass(frozen=True)
class Periodo:
    """Dias LOCAIS de `de` a `ate` (inclusive). `inicio`/`fim`: a janela [início, fim) em UTC."""
    de: date
    ate: date
    fuso_min: int = -180
    atalho: int | None = None

    @property
    def dias(self):
        return (self.ate - self.de).days + 1

    @property
    def inicio(self):
        return _utc_meia_noite(self.de, self.fuso_min)

    @property
    def fim(self):
        return _utc_meia_noite(self.ate + timedelta(days=1), self.fuso_min)

    def anterior(self):
        """Período de mesmo tamanho imediatamente antes."""
        return Periodo(self.de - timedelta(days=self.dias), self.de - timedelta(days=1), self.fuso_min)

    @property
    def texto(self):
        return f'{self.de:%d/%m/%Y} a {self.ate:%d/%m/%Y}'

    @property
    def nome(self):
        """'6 meses' (atalho) ou '45 dias'."""
        return NOMES_ATALHO.get(self.atalho) or (f'{self.dias} dia' if self.dias == 1 else f'{self.dias} dias')


def _data(texto):
    try:
        return date.fromisoformat(str(texto or '').strip()[:10])
    except ValueError:
        return None


def _data_filtro(texto):
    """Data do filtro; antes de DATA_MINIMA vale como não informada (perto de 0001-01-01 o período anterior e a
    janela UTC estouram o limite de date: OverflowError e erro 500)."""
    d = _data(texto)
    return d if d and d >= DATA_MINIMA else None


def _inteiro(valor):
    try:
        return int(str(valor or '').strip())
    except ValueError:
        return None


def ler_filtros(args, setores_validos=(), agora=None, fuso_min=-180):
    """args: request.args (ou dict). Valor inválido cai no padrão (nunca vai para o SQL).
    Período: o atalho `dias` ∈ ATALHOS ou, sem atalho válido, `de`/`ate` (AAAA-MM-DD, datas locais, inclusive;
    `de` > `ate` troca; no máximo até hoje e 2 anos). Nada válido: últimos 30 dias.
    -> {'periodo': Periodo, 'setor', 'categoria'}."""
    hoje = hoje_local(agora, fuso_min)
    de, ate = _data_filtro(args.get('de')), _data_filtro(args.get('ate'))
    dias = _inteiro(args.get('dias'))
    if (de or ate) and dias not in ATALHOS:  # atalho escolhido vale mais que datas que vieram junto
        ate = ate or hoje
        de = de or ate - timedelta(days=PADRAO_DIAS - 1)
        if de > ate:
            de, ate = ate, de
        ate = min(ate, hoje)
        de = min(de, ate)
        if (ate - de).days + 1 > MAX_DIAS:
            de = ate - timedelta(days=MAX_DIAS - 1)
        periodo = Periodo(de, ate, fuso_min)
    else:
        dias = dias if dias in ATALHOS else PADRAO_DIAS
        periodo = Periodo(hoje - timedelta(days=dias - 1), hoje, fuso_min, dias)
    setor = ' '.join(str(args.get('setor') or '').split())[:60]
    categoria = args.get('categoria') or ''
    return {'periodo': periodo, 'setor': setor if setor in set(setores_validos) else '',
            'categoria': categoria if categoria in categorias.CATEGORIAS else ''}


def filtros(conn, args, agora=None):
    """ler_filtros com a lista de setores do banco (fica em f['setores'], para a tela) e o fuso do expediente."""
    setores = repo.setores(conn)
    return {**ler_filtros(args, setores, agora, configuracoes.expediente(conn).fuso_min), 'setores': setores}


def consulta(f, **mudar):
    """Parâmetros de URL dos filtros (para links entre abas e exportação). Só o que difere do padrão."""
    p = f['periodo']
    base = {'dias': p.atalho} if p.atalho else {'de': p.de.isoformat(), 'ate': p.ate.isoformat()}
    if p.atalho == PADRAO_DIAS:
        base = {}
    base.update({'setor': f.get('setor'), 'categoria': f.get('categoria')})
    base.update(mudar)
    return {k: v for k, v in base.items() if v not in (None, '')}


# ---------------------------------------------------------------- números e textos

def estatistica(valores):
    """{'n', 'mediana', 'p90', 'media', 'poucos'} de uma lista de minutos (None ignorado)."""
    v = [x for x in valores if x is not None]
    if not v:
        return {'n': 0, 'mediana': None, 'p90': None, 'media': None, 'poucos': False}
    return {'n': len(v), 'mediana': round(mediana(v)), 'p90': percentil(v, 90), 'media': round(sum(v) / len(v)),
            'poucos': len(v) < POUCOS}


def pct(parte, total):
    return round(100 * parte / total) if total else None


def numero(n):
    """1234 -> '1.234'; 4.25 -> '4,3'."""
    if n is None:
        return '—'
    if isinstance(n, float) and not n.is_integer():
        return f'{n:,.1f}'.replace(',', '_').replace('.', ',').replace('_', '.')
    return f'{int(n):,}'.replace(',', '.')


def texto_uteis(minutos):
    """Minutos úteis em texto curto: '45 min', '3 h', '13 h 20' (horas de expediente, nunca 'dias')."""
    if minutos is None:
        return '—'
    minutos = int(round(minutos))
    if minutos < 60:
        return f'{minutos} min'
    h, m = divmod(minutos, 60)
    return f'{numero(h)} h' + (f' {m:02d}' if m else '')


def reais(centavos, com_centavos=False):
    """126000 -> 'R$ 1.260' (ou 'R$ 1.260,00'). None -> '—'."""
    if centavos is None:
        return '—'
    if com_centavos:
        return 'R$ ' + f'{centavos / 100:,.2f}'.replace(',', '_').replace('.', ',').replace('_', '.')
    return 'R$ ' + numero(int(round(centavos / 100)))


def _em_reais(centavos):
    return None if centavos is None else round(centavos / 100, 2)


def texto_pct(n):
    return '—' if n is None else f'{n}%'


def variacao(atual, anterior, sentido=None, fmt=numero, pontos=False):
    """Comparação com o período anterior, em texto (nunca só cor): '▲ 12% (era 41)'.
    sentido: 'menor_melhor' (tempos, atrasos), 'maior_melhor' (no prazo, avaliação) ou None (neutro: volume).
    pontos: variação em pontos percentuais (para indicadores que já são %).
    -> {'texto', 'avaliacao' ('melhor'|'pior'|None), 'classe', 'leitor' (frase completa para leitor de tela)}."""
    if atual is None or anterior is None:
        return {'texto': 'sem comparação', 'avaliacao': None, 'classe': 'neutro',
                'leitor': 'Sem dados do período anterior para comparar.'}
    dif = atual - anterior
    era = f'(era {fmt(anterior)})'
    if pontos:
        delta = round(abs(dif))
        quanto = f'{delta} p.p.'
    elif anterior:
        delta = round(100 * abs(dif) / abs(anterior))
        quanto = f'{delta}%'
    else:
        delta = abs(dif)
        quanto = ''
    if not delta or abs(dif) < 1e-9:
        return {'texto': f'= igual {era}', 'avaliacao': None, 'classe': 'neutro',
                'leitor': f'Igual ao período anterior {era}.'}
    subiu = dif > 0
    avaliacao = None
    if sentido:
        avaliacao = 'melhor' if subiu == (sentido == 'maior_melhor') else 'pior'
    texto = ' '.join(x for x in ('▲' if subiu else '▼', quanto, era) if x)
    leitor = f'{"Subiu" if subiu else "Caiu"} {quanto or ""} em relação ao período anterior {era}'.replace('  ', ' ')
    return {'texto': texto, 'avaliacao': avaliacao, 'classe': avaliacao or 'neutro',
            'leitor': leitor + (f': {avaliacao}.' if avaliacao else '.')}


def _local(valor, tz):
    dt = ler_data(valor)
    return dt.astimezone(tz) if dt else None


def _local_txt(valor, tz):
    dt = _local(valor, tz)
    return dt.strftime('%d/%m/%Y %H:%M') if dt else ''


def _nomes_equipe(conn):
    return {t['login']: t['nome'] for t in repo.equipe(conn)}


# ---------------------------------------------------------------- tempos de cada chamado

def _uteis_menos_pausas(exp, inicio, fim, pausas):
    return max(0, exp.minutos_uteis(inicio, fim) - sla.pausado_em(pausas, inicio, fim, exp))


def anotar_tempos(conn, chamados, agora=None, exp=None):
    """Preenche em cada chamado: '_resp' (minutos úteis até a 1ª resposta, ou None), '_resol' (até a conclusão, só
    concluídos com data) e '_sla' (sla.calcular, ou None sem política). Uma consulta de pausas para todos."""
    if not chamados:
        return chamados
    exp = exp or configuracoes.expediente(conn)
    pols = repo_console.politicas(conn)
    pausas = repo_console.pausas(conn, [c['id'] for c in chamados])
    agora = _agora(agora)
    for c in chamados:
        ps = pausas.get(c['id'], [])
        pol = sla.politica(pols, c.get('prioridade') or 'normal', c.get('categoria'))
        s = sla.calcular(c, pol, ps, exp, agora) if pol else None
        c['_sla'] = s
        c['_resp'] = c['_resol'] = None
        if c.get('primeira_resposta_em'):
            c['_resp'] = s['resposta']['usado'] if s else _uteis_menos_pausas(exp, c['data_hora'],
                                                                              c['primeira_resposta_em'], ps)
        if c['status'] == CONCLUIDO and c.get('data_conclusao'):
            c['_resol'] = s['resolucao']['usado'] if s else _uteis_menos_pausas(exp, c['data_hora'],
                                                                                c['data_conclusao'], ps)
    return chamados


def cumprimento(chamados, prazo):
    """% no prazo de 'resposta' ou 'resolucao' entre os que já têm desfecho. -> {'n', 'no_prazo', 'pct'}."""
    no_prazo = fora = 0
    for c in chamados:
        s = c.get('_sla')
        if not s:
            continue
        estado = s[prazo]['estado']
        if estado == sla.CUMPRIDO:
            no_prazo += 1
        elif estado in (sla.VIOLADO, sla.ESTOURADO):
            fora += 1
    n = no_prazo + fora
    return {'n': n, 'no_prazo': no_prazo, 'pct': pct(no_prazo, n)}


# ---------------------------------------------------------------- 1. Hoje (painel do dia)

def hoje(conn, f, agora=None):
    """Situação agora (sem período; aceita setor e categoria)."""
    agora = _agora(agora)
    exp = configuracoes.expediente(conn)
    dia = hoje_local(agora, exp.fuso_min)
    ini, fim = _utc_meia_noite(dia, exp.fuso_min), _utc_meia_noite(dia + timedelta(days=1), exp.fuso_min)
    abertos = atendimento.anexar_sla(conn, repo.abertos_agora(conn, f), agora)

    def estado(c):
        return c['sla']['principal']['estado'] if c.get('sla') else None
    atrasados = [c for c in abertos if estado(c) == sla.ESTOURADO]
    em_risco = [c for c in abertos if estado(c) == sla.RISCO]
    incidentes = repo.incidentes_ativos(conn)
    n_abertos_hoje = len(repo.abertos_no_periodo(conn, f, ini, fim))
    n_resolvidos_hoje = len(repo.concluidos_no_periodo(conn, f, ini, fim))
    filtro = {k: f[k] for k in ('setor', 'categoria') if f.get(k)}
    kpis = [
        {'rotulo': 'Abertos', 'valor': numero(len(abertos)), 'icone': 'inbox', 'fila': {**filtro}},
        {'rotulo': 'Atrasados (SLA)', 'valor': numero(len(atrasados)), 'icone': 'alarm',
         'classe': 'kpi-erro' if atrasados else '', 'fila': {'visao': 'atrasados', **filtro},
         'sub': f'{len(em_risco)} em risco' if em_risco else 'nenhum em risco'},
        {'rotulo': 'Sem responsável', 'valor': numero(sum(1 for c in abertos if not c['responsavel'])),
         'icone': 'person-dash', 'fila': {'visao': 'nao_atribuidos', **filtro}},
        {'rotulo': 'Aguardando colaborador', 'valor': numero(sum(1 for c in abertos if c['status'] == AGUARDANDO)),
         'icone': 'chat-dots', 'fila': {'visao': 'aguardando', **filtro}, 'sub': 'SLA pausado'},
        {'rotulo': 'Incidentes ativos', 'valor': numero(len(incidentes)), 'icone': 'megaphone',
         'classe': 'kpi-alerta' if incidentes else '', 'destino': 'incidentes'},
        {'rotulo': 'Abertos hoje', 'valor': numero(n_abertos_hoje), 'icone': 'plus-circle',
         'fila': {'visao': 'todos', 'de': dia.isoformat(), 'ate': dia.isoformat(), **filtro}},
        {'rotulo': 'Resolvidos hoje', 'valor': numero(n_resolvidos_hoje), 'icone': 'check2-circle',
         'classe': 'kpi-ok' if n_resolvidos_hoje else ''},
    ]
    nomes = _nomes_equipe(conn)
    atencao = sorted(atrasados + em_risco, key=lambda c: (c['data_hora'], c['id']))[:ATENCAO_MAX]
    linhas_atencao = [{
        'id': c['id'], 'situacao': 'Atrasado' if estado(c) == sla.ESTOURADO else 'Em risco',
        'sla': sla.resumo(c['sla']), 'prioridade': sla.NOMES_PRIORIDADE.get(c['prioridade'], c['prioridade']),
        'prioridade_chave': c['prioridade'], 'aberto_em': _local_txt(c['data_hora'], exp.tz),
        'resumo': titulo(c), 'categoria': categorias.rotulo(c['categoria']), 'setor': c['setor'] or '',
        'responsavel': nomes.get(c['responsavel'], c['responsavel']) if c['responsavel'] else 'Sem responsável',
    } for c in atencao]
    cont_prio = Counter(c['prioridade'] or 'normal' for c in abertos)
    por_prioridade = [{'prioridade': sla.NOMES_PRIORIDADE[p], 'chave': p, 'n': cont_prio.get(p, 0)}
                      for p in sla.PRIORIDADES]
    idades = Counter()
    for c in abertos:
        d = (dia - _local(c['data_hora'], exp.tz).date()).days
        idades['hoje' if d <= 0 else '1-3' if d <= 3 else '4-7' if d <= 7 else '8+'] += 1
    por_idade = [{'idade': rotulo, 'chave': chave, 'n': idades.get(chave, 0)} for chave, rotulo in FAIXAS_IDADE]
    linhas_incidentes = [{'id': a['id'], 'incidente': a['titulo'], 'nivel': {'critico': 'Crítico', 'aviso': 'Aviso',
                                                                           'info': 'Informação'}.get(a['nivel'], a['nivel']),
                          'desde': _local_txt(a['criado_em'], exp.tz), 'chamados': a['n_chamados'],
                          'publico': 'Sim' if a['publico'] else 'Não (interno)'} for a in incidentes]
    mais_velho = max((r for r in por_idade if r['n']), key=lambda r: FAIXAS_IDADE.index((r['chave'], r['idade'])),
                     default=None)
    resumos = {
        'hoje_prioridade': _resumo_maior(por_prioridade, 'prioridade', 'n', len(abertos), 'dos abertos são de prioridade'),
        'hoje_idade': (f'{len(abertos)} chamados abertos; o grupo mais antigo com chamados é “{mais_velho["idade"]}”, '
                       f'com {mais_velho["n"]}.' if mais_velho else 'Nenhum chamado aberto.'),
    }
    return {'kpis': kpis, 'dia': dia, 'n_abertos': len(abertos), 'n_atrasados': len(atrasados),
            'n_risco': len(em_risco), 'resumos': resumos,
            'tabelas': {'atencao': linhas_atencao, 'hoje_prioridade': por_prioridade, 'hoje_idade': por_idade,
                        'incidentes': linhas_incidentes}}


def _resumo_maior(linhas, rotulo, valor, total, texto):
    """Frase do aria-label de um gráfico: o maior item e quanto ele pesa."""
    if not linhas or not total:
        return 'Sem chamados para mostrar.'
    maior = max(linhas, key=lambda r: r[valor])
    if not maior[valor]:
        return 'Sem chamados para mostrar.'
    return f'{maior[valor]} de {total} ({pct(maior[valor], total)}%) {texto} {maior[rotulo]}.'


# ---------------------------------------------------------------- 2. Desempenho

def _numeros_desempenho(conn, f, periodo, agora, exp):
    lista = anotar_tempos(conn, repo.abertos_no_periodo(conn, f, periodo.inicio, periodo.fim), agora, exp)
    concluidos = [c for c in lista if c['status'] == CONCLUIDO]
    resolvidos_alguma_vez = [c for c in lista if c['status'] == CONCLUIDO or (c['reaberturas'] or 0) > 0]
    reabertos = [c for c in lista if (c['reaberturas'] or 0) > 0]
    avaliados = [c for c in lista if c['avaliacao']]
    base_aval = max(len(concluidos), len(avaliados))
    dist = Counter(int(c['avaliacao']) for c in avaliados)
    return {
        'lista': lista, 'n': len(lista), 'n_concluidos': len(concluidos),
        'resposta': estatistica(c['_resp'] for c in lista), 'resolucao': estatistica(c['_resol'] for c in lista),
        'sla_resposta': cumprimento(lista, 'resposta'), 'sla_resolucao': cumprimento(lista, 'resolucao'),
        'reabertos': {'n': len(reabertos), 'base': len(resolvidos_alguma_vez),
                      'pct': pct(len(reabertos), len(resolvidos_alguma_vez))},
        'avaliacao': {'n': len(avaliados), 'base': base_aval, 'pct_respondidos': pct(len(avaliados), base_aval),
                      'media': round(sum(c['avaliacao'] for c in avaliados) / len(avaliados), 1) if avaliados else None,
                      'dist': dist},
    }


def _sub_tempo(e):
    if not e['n']:
        return 'nenhum chamado com esse tempo ainda'
    sub = f'90% em até {texto_uteis(e["p90"])} · média {texto_uteis(e["media"])} · {e["n"]} chamado(s)'
    return sub


def _serie(abertos, concluidos, periodo, tz):
    """Abertos × resolvidos por dia (até 31 dias) ou por semana (começando na segunda)."""
    semanal = periodo.dias > SERIE_DIARIA_ATE

    def chave(dia):
        return dia - timedelta(days=dia.weekday()) if semanal else dia
    cont_a, cont_r = Counter(), Counter()
    for c in abertos:
        cont_a[chave(_local(c['data_hora'], tz).date())] += 1
    for c in concluidos:
        cont_r[chave(_local(c['data_conclusao'], tz).date())] += 1
    linhas, dia = [], chave(periodo.de)
    passo = timedelta(days=7 if semanal else 1)
    while dia <= periodo.ate:
        linhas.append({'rotulo': (f'sem. {dia:%d/%m}' if semanal else f'{dia:%d/%m}'), 'inicio': dia.isoformat(),
                       'abertos': cont_a.get(dia, 0), 'resolvidos': cont_r.get(dia, 0)})
        dia += passo
    return linhas, semanal


def desempenho(conn, f, ver_tudo=False, agora=None):
    """Chamados ABERTOS no período. ver_tudo (relatorio.todos): também a carga por técnico e os comentários."""
    agora = _agora(agora)
    exp = configuracoes.expediente(conn)
    p = f['periodo']
    at = _numeros_desempenho(conn, f, p, agora, exp)
    an = _numeros_desempenho(conn, f, p.anterior(), agora, exp)
    kpis = [
        {'rotulo': 'Chamados abertos', 'valor': numero(at['n']), 'icone': 'inbox',
         'sub': f'{at["n_concluidos"]} já resolvido(s)', 'var': variacao(at['n'], an['n'])},
        {'rotulo': '1ª resposta (mediana, úteis)', 'valor': texto_uteis(at['resposta']['mediana']), 'icone': 'reply',
         'sub': _sub_tempo(at['resposta']), 'aviso': 'poucos chamados' if at['resposta']['poucos'] else None,
         'var': variacao(at['resposta']['mediana'], an['resposta']['mediana'], 'menor_melhor', texto_uteis)},
        {'rotulo': 'Resolução (mediana, úteis)', 'valor': texto_uteis(at['resolucao']['mediana']),
         'icone': 'check2-circle', 'sub': _sub_tempo(at['resolucao']),
         'aviso': 'poucos chamados' if at['resolucao']['poucos'] else None,
         'var': variacao(at['resolucao']['mediana'], an['resolucao']['mediana'], 'menor_melhor', texto_uteis)},
        {'rotulo': 'Resposta no prazo (SLA)', 'valor': texto_pct(at['sla_resposta']['pct']), 'icone': 'stopwatch',
         'sub': f'{at["sla_resposta"]["no_prazo"]} de {at["sla_resposta"]["n"]} com desfecho',
         'var': variacao(at['sla_resposta']['pct'], an['sla_resposta']['pct'], 'maior_melhor', texto_pct, True)},
        {'rotulo': 'Resolução no prazo (SLA)', 'valor': texto_pct(at['sla_resolucao']['pct']), 'icone': 'calendar-check',
         'sub': f'{at["sla_resolucao"]["no_prazo"]} de {at["sla_resolucao"]["n"]} com desfecho',
         'var': variacao(at['sla_resolucao']['pct'], an['sla_resolucao']['pct'], 'maior_melhor', texto_pct, True)},
        {'rotulo': 'Reabertos', 'valor': texto_pct(at['reabertos']['pct']), 'icone': 'arrow-counterclockwise',
         'sub': f'{at["reabertos"]["n"]} de {at["reabertos"]["base"]} resolvidos',
         'var': variacao(at['reabertos']['pct'], an['reabertos']['pct'], 'menor_melhor', texto_pct, True)},
        {'rotulo': 'Avaliação média', 'valor': (numero(at['avaliacao']['media']) + ' de 5') if at['avaliacao']['media']
         else '—', 'icone': 'star', 'sub': f'{texto_pct(at["avaliacao"]["pct_respondidos"])} responderam '
         f'({at["avaliacao"]["n"]} de {at["avaliacao"]["base"]})',
         'var': variacao(at['avaliacao']['media'], an['avaliacao']['media'], 'maior_melhor')},
    ]
    concluidos = anotar_tempos(conn, repo.concluidos_no_periodo(conn, f, p.inicio, p.fim), agora, exp)
    serie, semanal = _serie(at['lista'], concluidos, p, exp.tz)
    por_prioridade = []
    for prio in sla.PRIORIDADES:
        cs = [c for c in at['lista'] if (c['prioridade'] or 'normal') == prio]
        cump = cumprimento(cs, 'resolucao')
        por_prioridade.append({'prioridade': sla.NOMES_PRIORIDADE[prio], 'chave': prio, 'n': len(cs),
                               'mediana_resolucao_min': estatistica(c['_resol'] for c in cs)['mediana'],
                               'sla_resolucao_pct': cump['pct'], 'sla_resolucao_n': cump['n']})
    dist = at['avaliacao']['dist']
    n_aval = at['avaliacao']['n']
    avaliacoes = [{'nota': f'{nota} estrela' + ('s' if nota > 1 else ''), 'valor': nota, 'n': dist.get(nota, 0),
                   'pct': pct(dist.get(nota, 0), n_aval)} for nota in (5, 4, 3, 2, 1)]
    tot_a, tot_r = sum(r['abertos'] for r in serie), sum(r['resolvidos'] for r in serie)
    resumos = {
        'serie': (f'{tot_a} abertos e {tot_r} resolvidos no período, '
                  + ('por semana' if semanal else 'por dia') + '. '
                  + ('Resolveram-se mais do que se abriram: a fila diminuiu.' if tot_r > tot_a else
                     'Abriram-se mais do que se resolveram: a fila cresceu.' if tot_a > tot_r else
                     'Abertos e resolvidos empataram.')),
        'avaliacoes': (_resumo_maior(avaliacoes, 'nota', 'n', n_aval, 'das avaliações deram') if n_aval else
                       'Nenhuma avaliação no período.'),
    }
    tabelas = {'serie': serie, 'por_prioridade': por_prioridade, 'avaliacoes': avaliacoes}
    if ver_tudo:
        tabelas['por_tecnico'] = _carga_por_tecnico(conn, f, p, concluidos)
        tabelas['comentarios'] = _comentarios(at['lista'], exp.tz)
    return {'kpis': kpis, 'semanal': semanal, 'resumos': resumos, 'tabelas': tabelas, 'ver_tudo': ver_tudo,
            'atual': {k: v for k, v in at.items() if k != 'lista'}, 'anterior': {k: v for k, v in an.items() if k != 'lista'}}


def _carga_por_tecnico(conn, f, periodo, concluidos):
    """CARGA, não desempenho individual: ordem alfabética, sem posição. Abertos agora com a pessoa, resolvidos no
    período, tempo registrado (tempo_gasto) e mediana de resolução dos que ela resolveu."""
    equipe = {t['login']: t for t in repo.equipe(conn)}
    abertos = Counter(c['responsavel'] for c in repo.abertos_agora(conn, f) if c['responsavel'])
    resolvidos = defaultdict(list)
    for c in concluidos:
        if c['responsavel']:
            resolvidos[c['responsavel']].append(c['_resol'])
    tempo = repo.tempo_por_login(conn, f, periodo.inicio, periodo.fim)
    logins = {lg for lg, t in equipe.items() if t['ativo']} | set(abertos) | set(resolvidos) | set(tempo)
    linhas = []
    for login in logins:
        tempos = resolvidos.get(login, [])
        linhas.append({'tecnico': equipe[login]['nome'] if login in equipe else login, 'login': login,
                       'abertos_agora': abertos.get(login, 0), 'resolvidos': len(tempos),
                       'tempo_registrado_min': tempo.get(login, 0),
                       'mediana_resolucao_min': estatistica(tempos)['mediana']})
    return sorted(linhas, key=lambda r: r['tecnico'].casefold())


def _comentarios(lista, tz, limite=15):
    """Últimas avaliações com comentário (chamado anonimizado nunca entra)."""
    com = [c for c in lista if (c['avaliacao_comentario'] or '').strip() and not c['anonimizado_em']]
    com.sort(key=lambda c: (c['avaliado_em'] or '', c['id']), reverse=True)
    return [{'id': c['id'], 'nota': c['avaliacao'], 'comentario': c['avaliacao_comentario'].strip()[:500],
             'avaliado_em': _local_txt(c['avaliado_em'], tz)} for c in com[:limite]]


# ---------------------------------------------------------------- 3. Onde dói

def _contagem(lista, chave, total, nome, vazio):
    cont = Counter(chave(c) for c in lista)
    return [{nome: (k or vazio), 'chave': k or '', 'n': n, 'pct': pct(n, total)}
            for k, n in sorted(cont.items(), key=lambda kv: (-kv[1], str(kv[0] or '')))]


def _recorrentes(lista):
    por_eq = Counter((c['equipamento_codigo'], c['problema']) for c in lista
                     if c['equipamento_codigo'] and c['problema'])
    nomes = {c['equipamento_codigo']: c['eq_nome'] for c in lista if c['equipamento_codigo']}
    eq = [{'codigo': cod, 'equipamento': nomes.get(cod) or cod, 'problema': prob, 'n': n}
          for (cod, prob), n in por_eq.items() if n >= RECORRENTE_MIN]
    eq.sort(key=lambda r: (-r['n'], r['codigo'], r['problema']))
    por_causa = Counter(c['causa'] for c in lista if c['causa'])
    causa = [{'causa': k, 'n': n} for k, n in sorted(por_causa.items(), key=lambda kv: (-kv[1], kv[0]))
             if n >= RECORRENTE_MIN]
    return eq, causa


def onde_doi(conn, f, agora=None):
    """Chamados ABERTOS no período: categoria, equipamento, setor, causa, horários de pico, recorrentes e chamados
    evitados (estimativa: votos "ajudou" na Ajuda e +1 que viraram apoio em vez de chamado novo)."""
    exp = configuracoes.expediente(conn)
    p, ant = f['periodo'], f['periodo'].anterior()
    lista = repo.abertos_no_periodo(conn, f, p.inicio, p.fim)
    lista_ant = repo.abertos_no_periodo(conn, f, ant.inicio, ant.fim)
    total = len(lista)
    por_categoria = _contagem(lista, lambda c: c['categoria'], total, 'categoria', '')
    for r in por_categoria:
        r['categoria'] = categorias.rotulo(r['chave'])
    eqs = Counter(c['equipamento_codigo'] for c in lista if c['equipamento_codigo'])
    info = {c['equipamento_codigo']: c for c in lista if c['equipamento_codigo']}
    por_equipamento = [{'codigo': cod, 'equipamento': info[cod]['eq_nome'] or cod,
                        'tipo': tipo_info(info[cod]['eq_tipo'])['rotulo'], 'setor': info[cod]['setor'] or '', 'n': n}
                       for cod, n in sorted(eqs.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_EQUIPAMENTOS]]
    por_setor = _contagem(lista, lambda c: c['setor'], total, 'setor', 'Sem setor')
    resolvidos = [c for c in lista if c['status'] == CONCLUIDO and c['causa']]
    por_causa = _contagem(resolvidos, lambda c: c['causa'], len(resolvidos), 'causa', '')
    horas, dias = Counter(), Counter()
    matriz = [[0] * 24 for _ in range(7)]
    for c in lista:
        dt = _local(c['data_hora'], exp.tz)
        horas[dt.hour] += 1
        dias[dt.weekday()] += 1
        matriz[dt.weekday()][dt.hour] += 1
    pico_hora = [{'hora': f'{h:02d}h', 'valor': h, 'n': horas.get(h, 0)} for h in range(24)]
    pico_dia = [{'dia': DIAS_SEMANA[d], 'valor': d, 'n': dias.get(d, 0)} for d in range(7)]
    pico_matriz = [{'dia': DIAS_SEMANA[d], **{f'h{h:02d}': matriz[d][h] for h in range(24)}} for d in range(7)]
    rec_eq, rec_causa = _recorrentes(lista)
    rec_eq_ant, rec_causa_ant = _recorrentes(lista_ant)
    votos = repo.votos_ajudou(conn, p.inicio, p.fim, f.get('categoria'))
    votos_ant = repo.votos_ajudou(conn, ant.inicio, ant.fim, f.get('categoria'))
    n_votos, n_votos_ant = sum(v['n'] for v in votos), sum(v['n'] for v in votos_ant)
    mais_um = repo.mais_um_no_periodo(conn, f, p.inicio, p.fim)
    mais_um_ant = repo.mais_um_no_periodo(conn, f, ant.inicio, ant.fim)
    artigos = [{'id': v['id'], 'artigo': v['titulo'], 'n': v['n']} for v in votos[:10]]
    n_rec, n_rec_ant = len(rec_eq) + len(rec_causa), len(rec_eq_ant) + len(rec_causa_ant)
    kpis = [
        {'rotulo': 'Chamados abertos', 'valor': numero(total), 'icone': 'inbox', 'sub': f'no período ({p.nome})',
         'var': variacao(total, len(lista_ant))},
        {'rotulo': 'Problemas recorrentes', 'valor': numero(n_rec), 'icone': 'arrow-repeat',
         'sub': f'mesmo problema ou causa {RECORRENTE_MIN}+ vezes', 'classe': 'kpi-alerta' if n_rec else '',
         'var': variacao(n_rec, n_rec_ant, 'menor_melhor')},
        {'rotulo': 'Evitados pela Ajuda (estimativa)', 'valor': numero(n_votos), 'icone': 'journal-check',
         'sub': 'votos “isso ajudou” nos artigos', 'var': variacao(n_votos, n_votos_ant, 'maior_melhor')},
        {'rotulo': 'Evitados pelo +1 (estimativa)', 'valor': numero(mais_um), 'icone': 'people',
         'sub': '“também estou com esse problema”', 'var': variacao(mais_um, mais_um_ant)},
    ]
    hora_pico = max(pico_hora, key=lambda r: r['n'])
    dia_pico = max(pico_dia, key=lambda r: r['n'])
    resumos = {
        'por_categoria': _resumo_maior(por_categoria, 'categoria', 'n', total, 'dos chamados são da categoria'),
        'por_equipamento': (f'{por_equipamento[0]["equipamento"]} ({por_equipamento[0]["codigo"]}) lidera com '
                            f'{por_equipamento[0]["n"]} chamado(s).' if por_equipamento else
                            'Nenhum chamado ligado a equipamento.'),
        'por_setor': _resumo_maior(por_setor, 'setor', 'n', total, 'dos chamados vieram de'),
        'por_causa': _resumo_maior(por_causa, 'causa', 'n', len(resolvidos), 'dos resolvidos tiveram a causa'),
        'pico_hora': (f'O horário com mais chamados é {hora_pico["hora"]}, com {hora_pico["n"]}.' if total else
                      'Sem chamados no período.'),
        'pico_dia': (f'O dia com mais chamados é {dia_pico["dia"].lower()}, com {dia_pico["n"]}.' if total else
                     'Sem chamados no período.'),
    }
    return {'kpis': kpis, 'total': total, 'resumos': resumos, 'n_votos': n_votos, 'mais_um': mais_um,
            'tabelas': {'por_categoria': por_categoria, 'por_equipamento': por_equipamento, 'por_setor': por_setor,
                        'por_causa': por_causa, 'pico_hora': pico_hora, 'pico_dia': pico_dia,
                        'pico_matriz': pico_matriz, 'recorrentes_equipamento': rec_eq,
                        'recorrentes_causa': rec_causa, 'artigos_ajudaram': artigos},
            'matriz': matriz, 'maior_celula': max(max(linha) for linha in matriz)}


# ---------------------------------------------------------------- 4. Inventário e custo

def _meses_entre(a, b):
    """Meses completos de a até b (datas)."""
    meses = (b.year - a.year) * 12 + b.month - a.month
    return meses - 1 if b.day < a.day else meses


def _custo_equipamentos(conn, f, periodo, exp, cfg, agora):
    """Por equipamento com tempo parado na janela: chamados ABERTOS na janela e horas ÚTEIS parado (abertura até a
    conclusão, ou até agora se aberto), recortadas à janela. Horas "aguardando colaborador" contam: o equipamento
    continua parado. Concluído sem data de conclusão (V1) não entra no tempo (desconhecido)."""
    ini, fim = ler_data(periodo.inicio), min(ler_data(periodo.fim), agora)
    por_eq = defaultdict(list)
    for c in repo.com_equipamento_no_periodo(conn, f, periodo.inicio, periodo.fim):
        por_eq[c['equipamento_codigo']].append(c)
    dados = repo.equipamentos(conn, por_eq)
    hoje = hoje_local(agora, exp.fuso_min)
    custo_hora = cfg.get('hora_parado_centavos') or {}
    linhas = []
    for codigo, cs in por_eq.items():
        e = dados.get(codigo) or {'codigo': codigo, 'nome': cs[0]['eq_nome'] or codigo, 'tipo': cs[0]['eq_tipo'],
                                  'setor': cs[0]['setor'], 'garantia': None, 'custo_centavos': None,
                                  'data_compra': None, 'vida_util_meses': None}
        n = sum(1 for c in cs if periodo.inicio <= c['data_hora'] < periodo.fim)
        minutos = 0
        for c in cs:
            if c['status'] == CONCLUIDO:
                if not c['data_conclusao']:
                    continue
                termino = ler_data(c['data_conclusao'])
            else:
                termino = agora
            a, b = max(ler_data(c['data_hora']), ini), min(termino, fim)
            if b > a:
                minutos += exp.minutos_uteis(a, b)
        try:
            hora_c = max(0, int(custo_hora.get(e['tipo'], 0) or 0))
        except (TypeError, ValueError):
            hora_c = 0
        custo_c = round(minutos * hora_c / 60) if hora_c else None
        garantia, compra = _data(e['garantia']), _data(e['data_compra'])
        gar_vencida = bool(garantia and garantia < hoje)
        idade = _meses_entre(compra, hoje) if compra and compra <= hoje else None
        vida = e['vida_util_meses'] or None
        vida_vencida = bool(vida and idade is not None and idade >= vida)
        valor = e['custo_centavos'] or None
        pct_compra = pct(custo_c, valor) if custo_c is not None and valor else None
        regra_qtd = n >= int(cfg['troca_min_chamados']) and (gar_vencida or vida_vencida)
        regra_custo = pct_compra is not None and custo_c * 100 >= int(cfg['troca_pct_custo']) * valor
        partes = [f'{n} chamado' + ('s' if n != 1 else '') + f' em {periodo.nome}']
        if gar_vencida:
            partes.append(f'fora da garantia desde {garantia:%m/%Y}')
        if vida_vencida:
            partes.append(f'vida útil de {vida} meses vencida (comprado em {compra:%m/%Y})')
        partes.append(f'{texto_uteis(minutos)} úteis parado' + (f' ({reais(custo_c)})' if custo_c is not None else ''))
        if pct_compra is not None:
            partes.append(f'o que dá {pct_compra}% do valor de compra')
        if garantia:
            situacao = f'vencida desde {garantia:%m/%Y}' if gar_vencida else f'até {garantia:%d/%m/%Y}'
        else:
            situacao = 'não informada'
        linhas.append({
            'codigo': codigo, 'equipamento': e['nome'], 'tipo': tipo_info(e['tipo'])['rotulo'], 'tipo_chave': e['tipo'],
            'setor': e['setor'] or '', 'chamados': n, 'minutos_parado': minutos, 'horas_parado': round(minutos / 60, 1),
            'custo_hora': _em_reais(hora_c) if hora_c else None, 'custo_parado': _em_reais(custo_c),
            'custo_parado_centavos': custo_c, 'garantia': situacao, 'garantia_vencida': gar_vencida,
            'compra': f'{compra:%d/%m/%Y}' if compra else '', 'idade_meses': idade, 'vida_util_meses': vida,
            'vida_vencida': vida_vencida, 'valor_compra': _em_reais(valor), 'pct_compra': pct_compra,
            'sugerir_troca': regra_qtd or regra_custo, 'troca': 'Sim' if (regra_qtd or regra_custo) else 'Não',
            'justificativa': ', '.join(partes) if (regra_qtd or regra_custo) else '',
        })
    linhas.sort(key=lambda r: (-(r['custo_parado_centavos'] or 0), -r['minutos_parado'], -r['chamados'], r['codigo']))
    return linhas


def _consumo(conn, f, periodo):
    saidas = repo.saidas_suprimentos(conn, periodo.inicio, periodo.fim, f.get('setor'))
    fator = 30 / periodo.dias
    por_sup = {}
    for s in saidas:
        r = por_sup.setdefault(s['suprimento_id'], {'suprimento': s['suprimento'], 'unidade': s['unidade'],
                                                    'total': 0, 'saidas': 0, 'equipamentos': set()})
        r['total'] += s['total']
        r['saidas'] += s['saidas']
        if s['codigo']:
            r['equipamentos'].add(s['codigo'])
    por_suprimento = [{'suprimento': r['suprimento'], 'unidade': r['unidade'], 'total': r['total'],
                       'saidas': r['saidas'], 'equipamentos': len(r['equipamentos']),
                       'media_mensal': round(r['total'] * fator, 1)}
                      for r in sorted(por_sup.values(), key=lambda r: (-r['total'], r['suprimento']))]
    por_equipamento = [{'codigo': s['codigo'], 'equipamento': s['eq_nome'] or s['codigo'], 'setor': s['eq_setor'] or '',
                        'suprimento': s['suprimento'], 'unidade': s['unidade'], 'total': s['total'],
                        'media_mensal': round(s['total'] * fator, 1)}
                       for s in sorted(saidas, key=lambda s: (-s['total'], s['codigo'] or '')) if s['codigo']]
    return por_suprimento, por_equipamento


def custo(conn, f, agora=None):
    """Administrador: custo estimado do tempo parado, garantia/vida útil, sugestão de troca justificada e consumo de
    suprimentos. Custo/hora por tipo e a regra da troca vêm das Configurações (seção "custos")."""
    agora = _agora(agora)
    exp = configuracoes.expediente(conn)
    cfg = configuracoes.obter(conn, 'custos')
    p = f['periodo']
    linhas = _custo_equipamentos(conn, f, p, exp, cfg, agora)
    anteriores = _custo_equipamentos(conn, f, p.anterior(), exp, cfg, agora)
    total_c = sum(r['custo_parado_centavos'] or 0 for r in linhas)
    total_c_ant = sum(r['custo_parado_centavos'] or 0 for r in anteriores)
    minutos, minutos_ant = sum(r['minutos_parado'] for r in linhas), sum(r['minutos_parado'] for r in anteriores)
    minimo = int(cfg['troca_min_chamados'])
    fora_garantia = [r for r in linhas if r['garantia_vencida'] and r['chamados'] >= minimo]
    sugestoes = [r for r in linhas if r['sugerir_troca']]
    sem_custo = sorted({r['tipo'] for r in linhas if r['custo_hora'] is None})
    kpis = [
        {'rotulo': 'Custo estimado parado', 'valor': reais(total_c), 'icone': 'cash-coin',
         'sub': 'horas úteis × custo/hora do tipo', 'var': variacao(total_c, total_c_ant, 'menor_melhor', reais),
         'aviso': 'falta o custo/hora de algum tipo' if sem_custo else None},
        {'rotulo': 'Horas úteis paradas', 'valor': texto_uteis(minutos), 'icone': 'hourglass-split',
         'sub': f'{len(linhas)} equipamento(s) com chamado',
         'var': variacao(minutos, minutos_ant, 'menor_melhor', texto_uteis)},
        {'rotulo': f'Fora da garantia com {minimo}+ chamados', 'valor': numero(len(fora_garantia)),
         'icone': 'shield-x', 'classe': 'kpi-alerta' if fora_garantia else ''},
        {'rotulo': 'Sugestões de troca', 'valor': numero(len(sugestoes)), 'icone': 'arrow-left-right',
         'classe': 'kpi-alerta' if sugestoes else '', 'sub': 'com a justificativa abaixo'},
    ]
    por_suprimento, por_equipamento = _consumo(conn, f, p)
    return {'kpis': kpis, 'sugestoes': sugestoes, 'sem_custo': sem_custo, 'cfg': cfg, 'total_centavos': total_c,
            'minutos': minutos,
            'tabelas': {'custo_equipamentos': linhas, 'consumo_suprimento': por_suprimento,
                        'consumo_equipamento': por_equipamento}}


# ---------------------------------------------------------------- tabelas (tela e exportação)

Tabela = namedtuple('Tabela', 'titulo colunas restrita funcao')


def _de(aba, chave):
    def linhas(conn, f, agora=None):
        if aba == 'desempenho':
            return desempenho(conn, f, ver_tudo=True, agora=agora)['tabelas'][chave]
        return ABAS[aba](conn, f, agora=agora)['tabelas'][chave]
    return linhas


ABAS = {'hoje': hoje, 'desempenho': desempenho, 'onde_doi': onde_doi, 'custo': custo}
LOCAL = '(horário local)'

TABELAS = {
    # Hoje
    'atencao': Tabela('O que pede atenção agora', (
        ('id', 'Nº'), ('situacao', 'Situação do SLA'), ('sla', 'Prazo'), ('prioridade', 'Prioridade'),
        ('aberto_em', f'Aberto em {LOCAL}'), ('resumo', 'Resumo'), ('categoria', 'Categoria'), ('setor', 'Setor'),
        ('responsavel', 'Responsável')), False, _de('hoje', 'atencao')),
    'hoje_prioridade': Tabela('Abertos por prioridade', (('prioridade', 'Prioridade'), ('n', 'Abertos')), False,
                              _de('hoje', 'hoje_prioridade')),
    'hoje_idade': Tabela('Abertos por idade', (('idade', 'Há quanto tempo'), ('n', 'Abertos')), False,
                         _de('hoje', 'hoje_idade')),
    'incidentes': Tabela('Incidentes ativos', (
        ('incidente', 'Incidente'), ('nivel', 'Nível'), ('desde', f'Desde {LOCAL}'), ('chamados', 'Chamados ligados'),
        ('publico', 'No portal')), False, _de('hoje', 'incidentes')),
    # Desempenho
    'serie': Tabela('Abertos × resolvidos', (
        ('rotulo', f'Dia ou semana {LOCAL}'), ('inicio', 'Início (AAAA-MM-DD)'), ('abertos', 'Abertos'),
        ('resolvidos', 'Resolvidos')), False, _de('desempenho', 'serie')),
    'por_prioridade': Tabela('Desempenho por prioridade', (
        ('prioridade', 'Prioridade'), ('n', 'Chamados'), ('mediana_resolucao_min', 'Mediana de resolução (min úteis)'),
        ('sla_resolucao_pct', 'Resolução no prazo (%)'), ('sla_resolucao_n', 'Com desfecho')), False,
        _de('desempenho', 'por_prioridade')),
    'avaliacoes': Tabela('Avaliações (1 a 5)', (('nota', 'Nota'), ('n', 'Avaliações'), ('pct', '% das avaliações')),
                         False, _de('desempenho', 'avaliacoes')),
    'por_tecnico': Tabela('Carga por técnico', (
        ('tecnico', 'Técnico'), ('abertos_agora', 'Abertos agora com a pessoa'), ('resolvidos', 'Resolvidos no período'),
        ('tempo_registrado_min', 'Tempo registrado (min)'),
        ('mediana_resolucao_min', 'Mediana de resolução (min úteis)')), True, _de('desempenho', 'por_tecnico')),
    'comentarios': Tabela('Avaliações com comentário', (
        ('id', 'Nº'), ('nota', 'Nota'), ('comentario', 'Comentário'), ('avaliado_em', f'Avaliado em {LOCAL}')), True,
        _de('desempenho', 'comentarios')),
    # Onde dói
    'por_categoria': Tabela('Chamados por categoria', (('categoria', 'Categoria'), ('n', 'Chamados'), ('pct', '%')),
                            False, _de('onde_doi', 'por_categoria')),
    'por_equipamento': Tabela('Equipamentos com mais chamados', (
        ('codigo', 'Código'), ('equipamento', 'Equipamento'), ('tipo', 'Tipo'), ('setor', 'Setor'), ('n', 'Chamados')),
        False, _de('onde_doi', 'por_equipamento')),
    'por_setor': Tabela('Chamados por setor', (('setor', 'Setor'), ('n', 'Chamados'), ('pct', '%')), False,
                        _de('onde_doi', 'por_setor')),
    'por_causa': Tabela('Causas (dos resolvidos)', (('causa', 'Causa'), ('n', 'Chamados'), ('pct', '%')), False,
                        _de('onde_doi', 'por_causa')),
    'pico_hora': Tabela('Chamados por hora do dia', (('hora', f'Hora {LOCAL}'), ('n', 'Chamados')), False,
                        _de('onde_doi', 'pico_hora')),
    'pico_dia': Tabela('Chamados por dia da semana', (('dia', 'Dia'), ('n', 'Chamados')), False,
                       _de('onde_doi', 'pico_dia')),
    'pico_matriz': Tabela('Dia da semana × hora', (('dia', 'Dia'), *((f'h{h:02d}', f'{h:02d}h') for h in range(24))),
                          False, _de('onde_doi', 'pico_matriz')),
    'recorrentes_equipamento': Tabela('Mesmo equipamento, mesmo problema', (
        ('codigo', 'Código'), ('equipamento', 'Equipamento'), ('problema', 'Problema'), ('n', 'Vezes')), False,
        _de('onde_doi', 'recorrentes_equipamento')),
    'recorrentes_causa': Tabela('Mesma causa', (('causa', 'Causa'), ('n', 'Vezes')), False,
                                _de('onde_doi', 'recorrentes_causa')),
    'artigos_ajudaram': Tabela('Artigos que mais ajudaram', (('artigo', 'Artigo'), ('n', 'Votos “ajudou”')), False,
                               _de('onde_doi', 'artigos_ajudaram')),
    # Inventário e custo (administrador)
    'custo_equipamentos': Tabela('Custo do tempo parado por equipamento', (
        ('codigo', 'Código'), ('equipamento', 'Equipamento'), ('tipo', 'Tipo'), ('setor', 'Setor'),
        ('chamados', 'Chamados no período'), ('horas_parado', 'Horas úteis parado'), ('custo_hora', 'Custo/hora (R$)'),
        ('custo_parado', 'Custo parado (R$)'), ('garantia', 'Garantia'), ('compra', 'Compra'),
        ('idade_meses', 'Idade (meses)'), ('vida_util_meses', 'Vida útil (meses)'), ('valor_compra', 'Valor de compra (R$)'),
        ('pct_compra', 'Custo parado / compra (%)'), ('troca', 'Sugerir troca'), ('justificativa', 'Justificativa')),
        True, _de('custo', 'custo_equipamentos')),
    'consumo_suprimento': Tabela('Consumo por suprimento', (
        ('suprimento', 'Suprimento'), ('unidade', 'Unidade'), ('total', 'Saídas no período'), ('saidas', 'Retiradas'),
        ('equipamentos', 'Equipamentos'), ('media_mensal', 'Média por mês (30 dias)')), True,
        _de('custo', 'consumo_suprimento')),
    'consumo_equipamento': Tabela('Consumo por equipamento', (
        ('codigo', 'Código'), ('equipamento', 'Equipamento'), ('setor', 'Setor'), ('suprimento', 'Suprimento'),
        ('unidade', 'Unidade'), ('total', 'Saídas no período'), ('media_mensal', 'Média por mês (30 dias)')), True,
        _de('custo', 'consumo_equipamento')),
}


def filtros_auditoria(f):
    """Filtros em texto para a auditoria da exportação."""
    p = f['periodo']
    return {'de': p.de.isoformat(), 'ate': p.ate.isoformat(), 'setor': f.get('setor') or None,
            'categoria': f.get('categoria') or None}
