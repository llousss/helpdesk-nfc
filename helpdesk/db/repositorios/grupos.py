"""Tabelas `grupos` e `grupo_membros` (filas da equipe de TI) e o grupo do chamado. Regras em servicos/grupos.py."""
from .. import placeholders
from .chamados import SQL_ABERTOS


def listar(conn, so_ativos=False):
    """Grupos com nº de membros e de chamados abertos."""
    filtro = 'WHERE g.ativo = 1' if so_ativos else ''
    return [dict(r) for r in conn.execute(
        f'SELECT g.*, (SELECT COUNT(*) FROM grupo_membros m WHERE m.grupo_id = g.id) AS n_membros, '
        f'(SELECT COUNT(*) FROM chamados c WHERE c.grupo_id = g.id AND c.excluido_em IS NULL '
        f'AND c.status IN {SQL_ABERTOS}) AS n_abertos '
        f'FROM grupos g {filtro} ORDER BY g.ativo DESC, g.nome COLLATE NOCASE')]


def obter(conn, grupo_id):
    r = conn.execute('SELECT * FROM grupos WHERE id = ?', (grupo_id,)).fetchone()
    return dict(r) if r else None


def por_nome(conn, nome):
    r = conn.execute('SELECT * FROM grupos WHERE nome = ? COLLATE NOCASE', (nome,)).fetchone()
    return dict(r) if r else None


def inserir(conn, nome, descricao, quando, quem):
    return conn.execute('INSERT INTO grupos (nome, descricao, ativo, criado_em, criado_por) VALUES (?, ?, 1, ?, ?)',
                        (nome, descricao, quando, quem)).lastrowid


def atualizar(conn, grupo_id, nome, descricao, ativo, quando):
    conn.execute('UPDATE grupos SET nome = ?, descricao = ?, ativo = ?, atualizado_em = ? WHERE id = ?',
                 (nome, descricao, 1 if ativo else 0, quando, grupo_id))


def membros(conn, grupo_id):
    return [r[0] for r in conn.execute('SELECT login FROM grupo_membros WHERE grupo_id = ? ORDER BY login',
                                       (grupo_id,))]


def todos_membros(conn):
    """{grupo_id: [logins]}"""
    saida = {}
    for r in conn.execute('SELECT grupo_id, login FROM grupo_membros ORDER BY login'):
        saida.setdefault(r[0], []).append(r[1])
    return saida


def trocar_membros(conn, grupo_id, logins, quando):
    atuais = set(membros(conn, grupo_id))
    novos = set(logins)
    for login in atuais - novos:
        conn.execute('DELETE FROM grupo_membros WHERE grupo_id = ? AND login = ?', (grupo_id, login))
    conn.executemany('INSERT INTO grupo_membros (grupo_id, login, desde) VALUES (?, ?, ?)',
                     [(grupo_id, login, quando) for login in sorted(novos - atuais)])


def do_membro(conn, login):
    """Ids dos grupos ATIVOS de que o login é membro."""
    return [r[0] for r in conn.execute(
        'SELECT m.grupo_id FROM grupo_membros m JOIN grupos g ON g.id = m.grupo_id WHERE m.login = ? AND g.ativo = 1 '
        'ORDER BY m.grupo_id', (login,))]


def definir_do_chamado(conn, chamado_id, grupo_id):
    conn.execute('UPDATE chamados SET grupo_id = ? WHERE id = ?', (grupo_id, chamado_id))


def nomes(conn, ids):
    if not ids:
        return {}
    return {r[0]: r[1] for r in conn.execute(f'SELECT id, nome FROM grupos WHERE id IN ({placeholders(len(ids))})',
                                             list(ids))}
