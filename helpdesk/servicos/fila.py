"""Fila do TI: visões prontas, filtros combináveis (lidos da URL), ordenação por urgência de SLA, quadro por situação
e filtros salvos por pessoa."""
from datetime import date, datetime, timedelta
from urllib.parse import urlencode

from ..datas import FORMATO, ha
from ..db.repositorios import chamados as repo
from ..db.repositorios import console as repo_console
from ..db.repositorios import fila as repo_fila
from . import atendimento, categorias, sla
from .auditoria import auditar

VISOES = {  # chave: (rótulo, ícone)
    'abertos': ('Abertos', 'inbox'),
    'meus': ('Meus', 'person-check'),
    'nao_atribuidos': ('Não atribuídos', 'person-dash'),
    'meus_grupos': ('Meus grupos', 'people'),  # abertos dos grupos de que eu sou membro (fase 04)
    'atrasados': ('Atrasados (SLA)', 'alarm'),
    'aguardando': ('Aguardando colaborador', 'chat-dots'),
    'seguindo': ('Seguindo', 'eye'),
    'todos': ('Todos', 'list-ul'),
}
PADRAO = 'abertos'
POR_PAGINA = 50
PARAMETROS = ('visao', 'q', 'status', 'prioridade', 'categoria', 'setor', 'equip', 'tecnico', 'grupo', 'de', 'ate',
              'modo', 'incidente', 'id')
QUADRO = (repo.PENDENTE, repo.ANDAMENTO, repo.AGUARDANDO, repo.CONCLUIDO)
QUADRO_CONCLUIDOS_DIAS = 3


class Erro(Exception):
    """Pedido inválido: a mensagem vai para a tela."""


def _data(texto):
    try:
        return date.fromisoformat((texto or '').strip()[:10])
    except ValueError:
        return None


def _utc_do_dia(dia, fuso_min=-180):
    """Meia-noite local de `dia` em UTC, no formato das colunas."""
    meia_noite = datetime(dia.year, dia.month, dia.day) - timedelta(minutes=fuso_min)
    return meia_noite.strftime(FORMATO)


def _grupo(valor, grupos_validos):
    if valor == '_nenhum':
        return valor
    return int(valor) if str(valor or '').isdigit() and int(valor) in grupos_validos else ''


def ler_filtros(args, tecnicos_validos=(), grupos_validos=()):
    """args: request.args (MultiDict). Valores fora do esperado são ignorados (nunca vão para o SQL).
    grupos_validos: ids dos grupos que podem ser filtrados ('_nenhum' = chamados sem grupo)."""
    visao = args.get('visao') if args.get('visao') in VISOES else PADRAO
    f = {'visao': visao, 'q': (args.get('q') or '').strip()[:100],
         'status': [s for s in args.getlist('status') if s in repo.STATUS],
         'prioridade': [p for p in args.getlist('prioridade') if p in sla.NOMES_PRIORIDADE],
         'categoria': args.get('categoria') if args.get('categoria') in categorias.CATEGORIAS else '',
         'setor': ' '.join((args.get('setor') or '').split())[:60],
         'equip': (args.get('equip') or '').strip().upper()[:20],
         'tecnico': args.get('tecnico') if args.get('tecnico') in (*tecnicos_validos, '_nenhum') else '',
         'grupo': _grupo(args.get('grupo'), set(grupos_validos)),
         'modo': 'quadro' if args.get('modo') == 'quadro' else 'lista',
         'incidente': args.get('incidente', type=int), 'id': args.get('id', type=int)}
    de, ate = _data(args.get('de')), _data(args.get('ate'))
    f['de_txt'], f['ate_txt'] = (de.isoformat() if de else ''), (ate.isoformat() if ate else '')
    f['de'] = _utc_do_dia(de) if de else ''
    f['ate'] = _utc_do_dia(ate + timedelta(days=1)) if ate else ''
    return f


def consulta(f, **mudar):
    """Query string dos filtros (para links, filtros salvos e paginação)."""
    base = {'visao': f['visao'], 'q': f['q'], 'status': f['status'], 'prioridade': f['prioridade'],
            'categoria': f['categoria'], 'setor': f['setor'], 'equip': f['equip'], 'tecnico': f['tecnico'],
            'grupo': f.get('grupo'), 'de': f['de_txt'], 'ate': f['ate_txt'], 'modo': f['modo'], 'incidente': f.get('incidente'),
            'id': f.get('id')}
    base.update(mudar)
    if base.get('visao') == PADRAO:
        base.pop('visao')
    if base.get('modo') == 'lista':
        base.pop('modo')
    return urlencode({k: v for k, v in base.items() if v not in (None, '', [])}, doseq=True)


def filtrando(f):
    return any(f.get(k) for k in ('q', 'status', 'prioridade', 'categoria', 'setor', 'equip', 'tecnico', 'grupo', 'de',
                                  'ate', 'incidente', 'id'))


def _ordem_urgencia(c):
    s = c.get('sla')
    p = s['principal'] if s else None
    gravidade = sla.GRAVIDADE.get(p['estado'], 9) if p else 9
    restante = p['restante'] if p else 10 ** 9
    return (gravidade, -sla.PESO_PRIORIDADE.get(c.get('prioridade'), 0), restante, c['id'])


def montar(conn, f, eu, pagina=1, agora=None):
    """Lista (ou quadro) + contagens das visões. Abertos: ordenados por urgência de SLA; Todos: abertos primeiro,
    depois os mais recentes."""
    from ..db.repositorios import grupos as repo_grupos
    meus_grupos = set(repo_grupos.do_membro(conn, eu))
    abertos = atendimento.anexar_sla(conn, repo_fila.listar(conn, {'visao': 'abertos'}, eu), agora)
    estourados = {c['id'] for c in abertos if c['sla'] and c['sla']['principal']['estado'] == sla.ESTOURADO}
    em_risco = {c['id'] for c in abertos if c['sla'] and c['sla']['principal']['estado'] == sla.RISCO}
    contagens = {
        'abertos': len(abertos),
        'meus': sum(1 for c in abertos if c['responsavel'] == eu),
        'nao_atribuidos': sum(1 for c in abertos if not c['responsavel']),
        'meus_grupos': sum(1 for c in abertos if c.get('grupo_id') in meus_grupos) if meus_grupos else None,
        'atrasados': len(estourados),
        'aguardando': sum(1 for c in abertos if c['status'] == repo.AGUARDANDO),
        'seguindo': None, 'todos': None,
    }
    resumo = {'risco': len(em_risco), 'estourados': len(estourados), 'abertos': len(abertos),
              'nao_atribuidos': contagens['nao_atribuidos'],
              'sem_grupos': not meus_grupos}

    if f['modo'] == 'quadro':
        # no quadro a coluna Concluído mostra os últimos dias: "Abertos" vira "Todos" (as outras visões mantêm o recorte)
        g = dict(f, visao='todos' if f['visao'] in ('todos', 'aguardando', 'abertos') else f['visao'], status=[])
        lista = repo_fila.listar(conn, g, eu, limite=600)
        limite_concl = ha(QUADRO_CONCLUIDOS_DIAS)
        lista = [c for c in lista if c['status'] != repo.CONCLUIDO or (c['data_conclusao'] or '') >= limite_concl]
        if f['visao'] == 'atrasados':
            lista = [c for c in lista if c['id'] in estourados]
        atendimento.anexar_sla(conn, lista, agora)
        colunas = {s: sorted([c for c in lista if c['status'] == s], key=_ordem_urgencia) for s in QUADRO}
        return {'modo': 'quadro', 'colunas': colunas, 'contagens': contagens, 'resumo': resumo, 'total': len(lista)}

    if (f['visao'] == 'todos' and not f['status']) or repo.CONCLUIDO in f['status'] or f.get('id'):
        total = repo_fila.contar(conn, f, eu)
        paginas = max(1, -(-total // POR_PAGINA))
        pagina = min(max(1, pagina), paginas)
        lista = repo_fila.listar(conn, f, eu, limite=POR_PAGINA, offset=(pagina - 1) * POR_PAGINA)
        atendimento.anexar_sla(conn, lista, agora)
    else:
        lista = atendimento.anexar_sla(conn, repo_fila.listar(conn, f, eu), agora)
        if f['visao'] == 'atrasados':
            lista = [c for c in lista if c['id'] in estourados]
        lista.sort(key=_ordem_urgencia)
        total = len(lista)
        paginas = max(1, -(-total // POR_PAGINA))
        pagina = min(max(1, pagina), paginas)
        lista = lista[(pagina - 1) * POR_PAGINA:pagina * POR_PAGINA]
    contagens[f['visao']] = total if contagens.get(f['visao']) is None else contagens[f['visao']]
    return {'modo': 'lista', 'chamados': lista, 'contagens': contagens, 'resumo': resumo, 'total': total,
            'pagina': pagina, 'paginas': paginas}


def respondido_pelo_colaborador(c):
    """O colaborador escreveu depois da última resposta do TI (e o chamado está aberto)."""
    return bool(c.get('resposta_colab_em')) and c['status'] != repo.CONCLUIDO and (
        not c.get('resposta_ti_em') or c['resposta_colab_em'] > c['resposta_ti_em'])


# ---------------------------------------------------------------- filtros salvos

def salvar_filtro(conn, ator, nome, consulta_txt):
    nome = ' '.join((nome or '').split())[:40]
    if len(nome) < 2:
        raise Erro('Dê um nome ao filtro (ex.: “Impressoras do armazém”).')
    if len(repo_console.filtros(conn, ator.usuario)) >= 20:
        raise Erro('Você já tem 20 filtros salvos: apague um antes.')
    consulta_txt = (consulta_txt or '')[:500]
    repo_console.salvar_filtro(conn, ator.usuario, nome, consulta_txt)
    auditar(conn, ator, 'filtro.salvar', 'filtro', nome, None, {'consulta': consulta_txt})


def excluir_filtro(conn, ator, filtro_id):
    if repo_console.excluir_filtro(conn, ator.usuario, filtro_id):
        auditar(conn, ator, 'filtro.excluir', 'filtro', filtro_id, {'existia': True}, None)
        return True
    return False


def limpar_consulta(texto):
    """Só os parâmetros conhecidos da fila (o filtro salvo nunca carrega outra coisa)."""
    from urllib.parse import parse_qsl
    pares = [(k, v) for k, v in parse_qsl(texto or '', keep_blank_values=False) if k in PARAMETROS]
    return urlencode(pares[:40])
