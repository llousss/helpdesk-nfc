"""Datas: o banco guarda UTC no formato 'AAAA-MM-DD HH:MM:SS' (o do CURRENT_TIMESTAMP do SQLite).
A conversão para o horário local fica só na hora de mostrar (filtros de template)."""
from datetime import UTC, datetime, timedelta

FORMATO = '%Y-%m-%d %H:%M:%S'


def agora():
    """Agora em UTC, no formato das colunas."""
    return datetime.now(UTC).strftime(FORMATO)


def agora_preciso():
    """Agora em UTC com microssegundos: para comparar "o que mudou" com "quando a pessoa viu" no mesmo segundo.
    Continua comparável (texto) com as colunas de segundos e é lido por ler_data."""
    return datetime.now(UTC).strftime(FORMATO + '.%f')


def ha(dias=0, minutos=0):
    """Momento UTC de `dias`/`minutos` atrás, no formato das colunas."""
    return (datetime.now(UTC) - timedelta(days=dias, minutes=minutos)).strftime(FORMATO)


def ler_data(valor):
    """Texto UTC do banco -> datetime com fuso (UTC). None se vazio/inválido."""
    if not valor:
        return None
    if isinstance(valor, datetime):
        dt = valor
    else:
        try:
            dt = datetime.fromisoformat(str(valor).strip().replace('T', ' ')[:19])
        except ValueError:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def horas_entre(inicio, fim):
    a, b = ler_data(inicio), ler_data(fim)
    if not a or not b:
        return None
    return max(0.0, (b - a).total_seconds() / 3600)


def mediana(valores):
    v = sorted(x for x in valores if x is not None)
    if not v:
        return None
    meio = len(v) // 2
    return v[meio] if len(v) % 2 else (v[meio - 1] + v[meio]) / 2


def percentil(valores, p):
    """Percentil `p` (0 < p <= 100) pelo método do POSTO MAIS PRÓXIMO (nearest-rank): o menor valor da amostra tal
    que pelo menos p% dos valores são menores ou iguais a ele (posto = teto(p/100 × n)). Sem interpolação: o
    resultado é sempre um valor que de fato aconteceu ("90% dos chamados foram resolvidos em até X").
    None sem valores; None nos valores é ignorado."""
    if not 0 < p <= 100:
        raise ValueError('percentil: use 0 < p <= 100')
    v = sorted(x for x in valores if x is not None)
    if not v:
        return None
    posto = -(-p * len(v) // 100)  # teto sem float
    return v[max(1, int(posto)) - 1]
