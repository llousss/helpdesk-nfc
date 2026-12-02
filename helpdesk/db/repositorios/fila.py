"""Consulta da fila do TI: filtros combináveis + busca de texto completo (FTS5, com LIKE de reserva).

Os trechos de SQL são fixos (montados aqui); valores só por parâmetro.
"""
import re

from .. import placeholders
from .chamados import SQL_ABERTOS, com_pessoas

BASE = '''
    SELECT c.*, e.nome AS eq_nome, e.tipo AS eq_tipo, e.setor AS eq_setor, e.local AS eq_local,
           p.setor AS colab_setor, u.nome AS resp_nome, g.nome AS grupo_nome
    FROM chamados c
    LEFT JOIN equipamentos e ON e.codigo = c.equipamento_codigo
    LEFT JOIN colaboradores p ON p.email = lower(c.email)
    LEFT JOIN usuarios u ON u.login = c.responsavel
    LEFT JOIN grupos g ON g.id = c.grupo_id
'''
ORDEM_TODOS = ("CASE WHEN c.status IN ('Pendente', 'Em Andamento', 'Aguardando Colaborador') THEN 0 ELSE 1 END, "
               "CASE c.prioridade WHEN 'critica' THEN 0 WHEN 'alta' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END, "
               "c.data_hora DESC, c.id DESC")


def tem_fts(conn):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'busca_chamados'").fetchone() is not None


def consulta_fts(texto):
    """'impressora nao imprime' -> '"impressora"* "nao"* "imprime"*' (todas as palavras, prefixo)."""
    palavras = re.findall(r'\w+', texto or '', flags=re.UNICODE)
    return ' '.join(f'"{p}"*' for p in palavras[:12])


def where(conn, f, eu=None):
    """f: dict de filtros já validados (servicos/fila.ler_filtros). -> (lista de trechos, parâmetros)."""
    w, p = ['c.excluido_em IS NULL'], []
    if f.get('id'):  # link direto para um chamado (e-mails antigos): ignora visão e filtros
        return w + ['c.id = ?'], [f['id']]
    visao = f.get('visao')
    if visao in ('abertos', 'meus', 'nao_atribuidos', 'atrasados', 'seguindo', 'meus_grupos'):
        w.append(f'c.status IN {SQL_ABERTOS}')
    if visao == 'meus':
        w.append('c.responsavel = ?')
        p.append(eu)
    elif visao == 'nao_atribuidos':
        w.append('c.responsavel IS NULL')
    elif visao == 'aguardando':
        w.append("c.status = 'Aguardando Colaborador'")
    elif visao == 'seguindo':
        w.append('c.id IN (SELECT chamado_id FROM seguidores WHERE login = ?)')
        p.append(eu)
    elif visao == 'meus_grupos':
        w.append('c.grupo_id IN (SELECT m.grupo_id FROM grupo_membros m JOIN grupos g2 ON g2.id = m.grupo_id '
                 'WHERE m.login = ? AND g2.ativo = 1)')
        p.append(eu)
    if f.get('status'):
        w.append(f'c.status IN ({placeholders(len(f["status"]))})')
        p += f['status']
    if f.get('prioridade'):
        w.append(f'c.prioridade IN ({placeholders(len(f["prioridade"]))})')
        p += f['prioridade']
    if f.get('categoria'):
        w.append('c.categoria = ?')
        p.append(f['categoria'])
    if f.get('setor'):
        w.append('COALESCE(e.setor, p.setor) = ?')
        p.append(f['setor'])
    if f.get('equip'):
        w.append('c.equipamento_codigo = ?')
        p.append(f['equip'])
    if f.get('tecnico') == '_nenhum':
        w.append('c.responsavel IS NULL')
    elif f.get('tecnico'):
        w.append('c.responsavel = ?')
        p.append(f['tecnico'])
    if f.get('grupo') == '_nenhum':
        w.append('c.grupo_id IS NULL')
    elif f.get('grupo'):
        w.append('c.grupo_id = ?')
        p.append(int(f['grupo']))
    if f.get('de'):
        w.append('c.data_hora >= ?')
        p.append(f['de'])
    if f.get('ate'):
        w.append('c.data_hora < ?')
        p.append(f['ate'])
    if f.get('incidente'):
        w.append('c.aviso_id = ?')
        p.append(f['incidente'])
    busca = (f.get('q') or '').strip()
    if busca:
        numero = busca.lstrip('#')
        termo = f'%{busca}%'
        partes = ['c.nome LIKE ?', 'c.email LIKE ?', 'c.equipamento_codigo LIKE ?', 'e.nome LIKE ?']
        p_busca = [termo] * 4
        if numero.isdigit():
            partes.append('c.id = ?')
            p_busca.append(int(numero))
        fts = consulta_fts(busca) if tem_fts(conn) else ''
        if fts:
            partes.append('c.id IN (SELECT rowid FROM busca_chamados WHERE busca_chamados MATCH ?)')
            p_busca.append(fts)
        else:  # sem FTS5: LIKE em descrição, solução e conversa
            partes += ['c.descricao LIKE ?', 'c.solucao LIKE ?', 'c.problema LIKE ?',
                       'c.id IN (SELECT m.chamado_id FROM mensagens m WHERE m.texto LIKE ?)']
            p_busca += [termo] * 4
        w.append('(' + ' OR '.join(partes) + ')')
        p += p_busca
    return w, p


def listar(conn, f, eu=None, limite=1000, offset=0, ordem=ORDEM_TODOS):
    w, p = where(conn, f, eu)
    linhas = conn.execute(f'{BASE} WHERE {" AND ".join(w)} ORDER BY {ordem} LIMIT ? OFFSET ?',
                          p + [limite, offset]).fetchall()
    return com_pessoas(conn, linhas)


def contar(conn, f, eu=None):
    w, p = where(conn, f, eu)
    return conn.execute(f'SELECT COUNT(*) FROM chamados c LEFT JOIN equipamentos e ON e.codigo = c.equipamento_codigo '
                        f'LEFT JOIN colaboradores p ON p.email = lower(c.email) WHERE {" AND ".join(w)}', p).fetchone()[0]


def por_ids(conn, ids):
    if not ids:
        return []
    linhas = conn.execute(f'{BASE} WHERE c.id IN ({placeholders(len(ids))}) AND c.excluido_em IS NULL', list(ids))
    return com_pessoas(conn, linhas.fetchall())


def setores(conn):
    return [r[0] for r in conn.execute(
        'SELECT setor FROM equipamentos WHERE setor IS NOT NULL AND setor <> \'\' UNION '
        'SELECT setor FROM colaboradores WHERE setor IS NOT NULL AND setor <> \'\' ORDER BY 1')]


def outros_abertos_da_pessoa(conn, email, exceto):
    return [dict(r) for r in conn.execute(
        f'SELECT c.id, c.problema, c.descricao, c.status, c.data_hora FROM chamados c WHERE lower(c.email) = lower(?) '
        f'AND c.id <> ? AND c.status IN {SQL_ABERTOS} AND c.excluido_em IS NULL ORDER BY c.id DESC LIMIT 10',
        (email, exceto))]


def mesclados_em(conn, principal_id):
    return [dict(r) for r in conn.execute(
        'SELECT * FROM chamados WHERE mesclado_em = ? AND excluido_em IS NULL ORDER BY id', (principal_id,))]
