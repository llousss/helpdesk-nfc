"""SLA: prazos de primeira resposta e de resolução contados em horário comercial, com feriados e pausas.

Regras (docs/decisoes/0008-console-ti.md):
- a política vem de (prioridade, categoria); sem linha para a categoria, vale a da prioridade (categoria '');
- conta só minutos ÚTEIS: dias e horário de `Expediente` (com almoço opcional), fora feriados;
- pausa enquanto "Aguardando colaborador" e enquanto resolvido (reabriu: continua de onde parou);
- primeira resposta: cumprida na 1ª resposta pública do TI ou no início do atendimento;
- resolução: cumprida na conclusão;
- "em risco": falta 25% do prazo ou menos (no mínimo 15 min úteis).

Tudo aqui é cálculo puro (sem banco nem Flask): os testes de horário comercial, pausa e feriado batem direto.
O banco guarda UTC; o expediente é no horário de Brasília (fuso fixo: sem horário de verão desde 2019).
"""
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone

from ..datas import ler_data

PRIORIDADES = ('critica', 'alta', 'normal', 'baixa')  # da mais urgente para a menos
NOMES_PRIORIDADE = {'critica': 'Crítica', 'alta': 'Alta', 'normal': 'Normal', 'baixa': 'Baixa'}
PESO_PRIORIDADE = {'critica': 4, 'alta': 3, 'normal': 2, 'baixa': 1}
RISCO_FRACAO = 0.25
RISCO_MIN = 15
STATUS_PAUSA = ('Aguardando Colaborador', 'Concluído')

# estados de cada prazo
OK, RISCO, ESTOURADO, CUMPRIDO, VIOLADO, PAUSADO = 'ok', 'risco', 'estourado', 'cumprido', 'violado', 'pausado'
GRAVIDADE = {ESTOURADO: 0, RISCO: 1, PAUSADO: 3, OK: 2, VIOLADO: 4, CUMPRIDO: 5}


def _hm(texto):
    h, m = str(texto).split(':')
    minutos = int(h) * 60 + int(m)
    if not 0 <= minutos <= 24 * 60:
        raise ValueError(texto)
    return minutos


@dataclass(frozen=True)
class Expediente:
    """Horário comercial. dias: 0 = segunda ... 6 = domingo. intervalos: [(início, fim)] em minutos do dia."""
    dias: frozenset = frozenset({0, 1, 2, 3, 4})
    intervalos: tuple = ((8 * 60, 12 * 60), (13 * 60, 18 * 60))
    feriados: frozenset = field(default_factory=frozenset)
    fuso_min: int = -180

    @classmethod
    def de_config(cls, cfg, feriados=()):
        """cfg: {'dias': [0..6], 'inicio': '08:00', 'fim': '18:00', 'almoco_inicio': '12:00', 'almoco_fim': '13:00'}
        (almoço opcional). feriados: datas 'AAAA-MM-DD' ou date."""
        ini, fim = _hm(cfg.get('inicio', '08:00')), _hm(cfg.get('fim', '18:00'))
        if fim <= ini:
            raise ValueError('O fim do expediente precisa ser depois do início.')
        intervalos = [(ini, fim)]
        a_ini, a_fim = cfg.get('almoco_inicio'), cfg.get('almoco_fim')
        if a_ini and a_fim:
            a_ini, a_fim = _hm(a_ini), _hm(a_fim)
            if ini < a_ini < a_fim < fim:
                intervalos = [(ini, a_ini), (a_fim, fim)]
        dias = frozenset(int(d) for d in cfg.get('dias', (0, 1, 2, 3, 4)) if 0 <= int(d) <= 6)
        return cls(dias=dias, intervalos=tuple(intervalos),
                   feriados=frozenset(d if isinstance(d, date) else date.fromisoformat(str(d)[:10]) for d in feriados),
                   fuso_min=int(cfg.get('fuso_min', -180)))

    @property
    def tz(self):
        return timezone(timedelta(minutes=self.fuso_min))

    def minutos_por_dia(self):
        return sum(b - a for a, b in self.intervalos)

    def util(self, dia):
        return dia.weekday() in self.dias and dia not in self.feriados

    def _janelas(self, dia):
        """Janelas úteis do dia local, como datetimes UTC."""
        if not self.util(dia):
            return []
        base = datetime(dia.year, dia.month, dia.day, tzinfo=self.tz)
        return [(base + timedelta(minutes=a), base + timedelta(minutes=b)) for a, b in self.intervalos]

    def minutos_uteis(self, inicio, fim):
        """Minutos úteis entre dois instantes (datetime com fuso ou texto UTC do banco)."""
        a, b = _dt(inicio), _dt(fim)
        if not a or not b or b <= a:
            return 0
        if not self.dias or not self.minutos_por_dia():
            return 0
        total = 0.0
        dia = a.astimezone(self.tz).date()
        ultimo = b.astimezone(self.tz).date()
        while dia <= ultimo:
            for j_ini, j_fim in self._janelas(dia):
                ini, f = max(a, j_ini), min(b, j_fim)
                if f > ini:
                    total += (f - ini).total_seconds() / 60
            dia += timedelta(days=1)
        return int(total)

    def somar_uteis(self, inicio, minutos):
        """Instante em que se completam `minutos` úteis a partir de `inicio` (UTC). minutos <= 0: o próprio início
        (ou o próximo instante útil, se o início cair fora do expediente)."""
        a = _dt(inicio)
        if not self.dias or not self.minutos_por_dia():
            return None
        restante = max(0, minutos)
        dia = a.astimezone(self.tz).date()
        for _ in range(3700):  # no máximo ~10 anos de calendário (feriados demais não travam o laço)
            for j_ini, j_fim in self._janelas(dia):
                ini = max(a, j_ini)
                if j_fim <= ini:
                    continue
                disponivel = (j_fim - ini).total_seconds() / 60
                if restante <= disponivel:
                    return (ini + timedelta(minutes=restante)).astimezone(UTC)
                restante -= disponivel
            dia += timedelta(days=1)
        return None


def _dt(valor):
    if isinstance(valor, datetime):
        return valor if valor.tzinfo else valor.replace(tzinfo=UTC)
    return ler_data(valor)


# ---------------------------------------------------------------- política

def politica(politicas, prioridade, categoria):
    """politicas: lista de dicts {prioridade, categoria, resposta_min, resolucao_min}. -> dict ou None."""
    geral = None
    for p in politicas:
        if p['prioridade'] != prioridade:
            continue
        if categoria and p['categoria'] == categoria:
            return p
        if not p['categoria']:
            geral = p
    return geral


# ---------------------------------------------------------------- estado de um chamado

def pausado_em(pausas, inicio, fim, exp):
    """Minutos úteis pausados entre inicio e fim. pausas: [{'inicio', 'fim' (None = aberta)}]."""
    total = 0
    for p in pausas:
        a = max(_dt(p['inicio']), _dt(inicio))
        b = min(_dt(p['fim']) if p.get('fim') else _dt(fim), _dt(fim))
        if b > a:
            total += exp.minutos_uteis(a, b)
    return total


def _prazo(exp, abertura, alvo, fim_real, pausas, agora, pausa_aberta):
    """Estado de um prazo. fim_real: quando foi cumprido (None = ainda correndo)."""
    ref = _dt(fim_real) if fim_real else agora
    pausado = pausado_em(pausas, abertura, ref, exp)
    usado = max(0, exp.minutos_uteis(abertura, ref) - pausado)
    restante = alvo - usado
    if fim_real:
        estado = CUMPRIDO if usado <= alvo else VIOLADO
        prazo = None
    elif pausa_aberta:
        estado = ESTOURADO if restante < 0 else PAUSADO
        prazo = None
    else:
        estado = ESTOURADO if restante < 0 else (RISCO if restante <= max(RISCO_MIN, alvo * RISCO_FRACAO) else OK)
        prazo = exp.somar_uteis(abertura, alvo + pausado)
    return {'alvo': alvo, 'usado': usado, 'restante': restante, 'estado': estado, 'prazo': prazo,
            'pct': min(100, round(100 * usado / alvo)) if alvo else 100}


def calcular(c, pol, pausas, exp, agora=None):
    """SLA do chamado: {'resposta': {...}, 'resolucao': {...}, 'principal': {...}, 'tipo': 'resposta'|'resolucao'}
    ou None sem política. `principal` é o prazo que importa agora (o de resposta enquanto não houve resposta)."""
    if not pol:
        return None
    agora = _dt(agora) if agora else datetime.now(UTC)
    abertura = _dt(c['data_hora'])
    if not abertura:
        return None
    aberta = any(not p.get('fim') for p in pausas)
    concluido = c['status'] == 'Concluído'
    resp = _prazo(exp, abertura, pol['resposta_min'], c.get('primeira_resposta_em'), pausas, agora, aberta)
    resol = _prazo(exp, abertura, pol['resolucao_min'], c.get('data_conclusao') if concluido else None, pausas,
                   agora, aberta)
    tipo = 'resposta' if resp['estado'] in (OK, RISCO, ESTOURADO, PAUSADO) else 'resolucao'
    if tipo == 'resposta' and resol['estado'] == ESTOURADO:
        tipo = 'resolucao'
    return {'resposta': resp, 'resolucao': resol, 'tipo': tipo, 'principal': resp if tipo == 'resposta' else resol}


def texto_minutos(minutos):
    """'45 min', '3 h', '2 h 30', '2 d 4 h' (dias de expediente não: aqui são minutos úteis, mostrados em horas)."""
    minutos = abs(int(minutos))
    if minutos < 60:
        return f'{minutos} min'
    h, m = divmod(minutos, 60)
    if h < 24:
        return f'{h} h' + (f' {m:02d}' if m else '')
    d, h = divmod(h, 24)
    return f'{d} d' + (f' {h} h' if h else '')


def resumo(s):
    """Texto curto para a fila: 'resposta em 25 min', 'resolução atrasada 2 h', 'pausado'."""
    if not s:
        return ''
    p = s['principal']
    nome = 'resposta' if s['tipo'] == 'resposta' else 'resolução'
    if p['estado'] == ESTOURADO:
        return f'{nome} atrasada {texto_minutos(-p["restante"])}'
    if p['estado'] == PAUSADO:
        return 'pausado (aguardando colaborador)'
    if p['estado'] in (CUMPRIDO, VIOLADO):
        return 'no prazo' if p['estado'] == CUMPRIDO else 'fora do prazo'
    return f'{nome} em {texto_minutos(p["restante"])}'
