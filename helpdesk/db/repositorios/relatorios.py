"""Consultas dos relatórios do TI (fase 08). Só SQL: o cálculo (minutos úteis, SLA, percentis, custo) fica em
servicos/relatorios.py.

Regras de toda consulta de chamados daqui: chamado excluído (exclusão lógica) e chamado mesclado (duplicado que foi
juntado a outro) não contam. Setor do chamado = o do equipamento; sem equipamento (ou sem setor), o do colaborador
(como em repositorios/fila.py). Os trechos de SQL são fixos; valores só por parâmetro.
"""
from .. import placeholders
from .chamados import SQL_ABERTOS

SETOR = "COALESCE(NULLIF(e.setor, ''), NULLIF(p.setor, ''))"
JUNCOES = '''
    FROM chamados c
    LEFT JOIN equipamentos e ON e.codigo = c.equipamento_codigo
    LEFT JOIN colaboradores p ON p.email = lower(c.email)
'''
COLUNAS = f'''
    SELECT c.id, c.nome, c.email, c.descricao, c.problema, c.data_hora, c.status, c.prioridade, c.categoria,
           c.responsavel, c.primeira_resposta_em, c.data_conclusao, c.fechado_em, c.reaberturas, c.avaliacao,
           c.avaliacao_comentario, c.avaliado_em, c.causa, c.equipamento_codigo, c.origem, c.aviso_id,
           c.anonimizado_em, {SETOR} AS setor, e.nome AS eq_nome, e.tipo AS eq_tipo
'''
VIVOS = ['c.excluido_em IS NULL', 'c.mesclado_em IS NULL']


def _filtros(f):
    """f: {'setor', 'categoria'} já validados. -> (trechos, parâmetros)."""
    w, p = list(VIVOS), []
    if f.get('setor'):
        w.append(f'{SETOR} = ?')
        p.append(f['setor'])
    if f.get('categoria'):
        w.append('c.categoria = ?')
        p.append(f['categoria'])
    return w, p


def _listar(conn, w, p, ordem='c.data_hora, c.id'):
    return [dict(r) for r in conn.execute(f'{COLUNAS} {JUNCOES} WHERE {" AND ".join(w)} ORDER BY {ordem}', p)]


def abertos_no_periodo(conn, f, inicio, fim):
    """Chamados ABERTOS (data_hora) na janela [inicio, fim) UTC."""
    w, p = _filtros(f)
    return _listar(conn, w + ['c.data_hora >= ?', 'c.data_hora < ?'], p + [inicio, fim])


def concluidos_no_periodo(conn, f, inicio, fim):
    """Chamados hoje Concluídos cuja conclusão caiu na janela (independente de quando foram abertos)."""
    w, p = _filtros(f)
    return _listar(conn, w + ["c.status = 'Concluído'", 'c.data_conclusao >= ?', 'c.data_conclusao < ?'],
                   p + [inicio, fim], 'c.data_conclusao, c.id')


def abertos_agora(conn, f):
    """Chamados em aberto (Pendente, Em Andamento, Aguardando Colaborador)."""
    w, p = _filtros(f)
    return _listar(conn, w + [f'c.status IN {SQL_ABERTOS}'], p)


def com_equipamento_no_periodo(conn, f, inicio, fim):
    """Chamados com equipamento cujo tempo parado cruza a janela: abertos antes do fim e ainda abertos, ou
    concluídos depois do início. Concluído sem data de conclusão (V1) entra só se foi aberto na janela."""
    w, p = _filtros(f)
    w += ['c.equipamento_codigo IS NOT NULL', 'c.data_hora < ?',
          "(c.status <> 'Concluído' OR c.data_conclusao >= ? OR (c.data_conclusao IS NULL AND c.data_hora >= ?))"]
    return _listar(conn, w, p + [fim, inicio, inicio])


def setores(conn):
    """Setores que aparecem em equipamentos ou colaboradores (lista do filtro)."""
    return [r[0] for r in conn.execute(
        "SELECT setor FROM equipamentos WHERE setor IS NOT NULL AND setor <> '' UNION "
        "SELECT setor FROM colaboradores WHERE setor IS NOT NULL AND setor <> '' ORDER BY 1")]


def incidentes_ativos(conn):
    """Avisos/incidentes não encerrados com o nº de chamados ligados (vivos e não mesclados)."""
    return [dict(r) for r in conn.execute(
        'SELECT a.id, a.titulo, a.nivel, a.criado_em, a.publico, '
        '(SELECT COUNT(*) FROM chamados c WHERE c.aviso_id = a.id AND c.excluido_em IS NULL '
        'AND c.mesclado_em IS NULL) AS n_chamados FROM avisos a WHERE a.encerrado_em IS NULL '
        "ORDER BY CASE a.nivel WHEN 'critico' THEN 1 WHEN 'aviso' THEN 2 ELSE 3 END, a.id DESC")]


def mais_um_no_periodo(conn, f, inicio, fim):
    """Registros de "+1" (também estou com esse problema) feitos na janela, em chamados que passam nos filtros."""
    w, p = _filtros(f)
    return conn.execute(f'SELECT COUNT(*) FROM chamado_mais_um m JOIN chamados c ON c.id = m.chamado_id '
                        f'LEFT JOIN equipamentos e ON e.codigo = c.equipamento_codigo '
                        f'LEFT JOIN colaboradores p ON p.email = lower(c.email) '
                        f'WHERE m.data_hora >= ? AND m.data_hora < ? AND {" AND ".join(w)}',
                        [inicio, fim] + p).fetchone()[0]


def votos_ajudou(conn, inicio, fim, categoria=''):
    """Votos "isso ajudou" (voto = 1) dados na janela, por artigo (o setor não se aplica: o voto é anônimo)."""
    w, p = ['v.voto = 1', 'v.criado_em >= ?', 'v.criado_em < ?', 'a.excluido_em IS NULL'], [inicio, fim]
    if categoria:
        w.append('a.categoria = ?')
        p.append(categoria)
    return [dict(r) for r in conn.execute(
        f'SELECT a.id, a.titulo, a.slug, a.categoria, COUNT(*) AS n FROM artigo_votos v JOIN artigos a ON '
        f'a.id = v.artigo_id WHERE {" AND ".join(w)} GROUP BY a.id ORDER BY n DESC, a.titulo', p)]


def tempo_por_login(conn, f, inicio, fim):
    """{login: minutos} registrados em tempo_gasto na janela, em chamados que passam nos filtros."""
    w, p = _filtros(f)
    return {r[0]: r[1] for r in conn.execute(
        f'SELECT t.login, SUM(t.minutos) FROM tempo_gasto t JOIN chamados c ON c.id = t.chamado_id '
        f'LEFT JOIN equipamentos e ON e.codigo = c.equipamento_codigo '
        f'LEFT JOIN colaboradores p ON p.email = lower(c.email) '
        f'WHERE t.quando >= ? AND t.quando < ? AND {" AND ".join(w)} GROUP BY t.login', [inicio, fim] + p)}


def equipe(conn):
    """Contas do TI (ativas ou não: quem saiu ainda pode ter chamados no período)."""
    return [dict(r) for r in conn.execute(
        "SELECT login, nome, ativo FROM usuarios WHERE perfil IN ('tecnico', 'admin') ORDER BY nome")]


def equipamentos(conn, codigos):
    if not codigos:
        return {}
    codigos = list(codigos)
    saida = {}
    for i in range(0, len(codigos), 500):
        lote = codigos[i:i + 500]
        for r in conn.execute(f'SELECT codigo, nome, tipo, setor, local, garantia, custo_centavos, data_compra, '
                              f'vida_util_meses, ativo FROM equipamentos WHERE codigo IN ({placeholders(len(lote))})',
                              lote):
            saida[r['codigo']] = dict(r)
    return saida


def saidas_suprimentos(conn, inicio, fim, setor=''):
    """Saídas (quantidade negativa) de suprimentos na janela, somadas por suprimento e equipamento (quantidade
    positiva). setor: só as saídas para equipamentos do setor."""
    w, p = ['m.quantidade < 0', 'm.quando >= ?', 'm.quando < ?'], [inicio, fim]
    if setor:
        w.append("NULLIF(e.setor, '') = ?")
        p.append(setor)
    return [dict(r) for r in conn.execute(
        'SELECT s.id AS suprimento_id, s.nome AS suprimento, s.unidade, m.equipamento_codigo AS codigo, '
        'e.nome AS eq_nome, e.setor AS eq_setor, -SUM(m.quantidade) AS total, COUNT(*) AS saidas '
        'FROM suprimento_movimentos m JOIN suprimentos s ON s.id = m.suprimento_id '
        f'LEFT JOIN equipamentos e ON e.codigo = m.equipamento_codigo WHERE {" AND ".join(w)} '
        'GROUP BY s.id, m.equipamento_codigo ORDER BY s.nome, total DESC', p)]
