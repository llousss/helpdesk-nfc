"""Conversa do chamado (tabela `mensagens`) e anexos de mensagem.

tipo: 'colaborador' (quem abriu), 'ti' (resposta ao colaborador), 'nota' (nota interna: só o TI vê) e 'evento'
(mudança de situação). As consultas para o colaborador NUNCA trazem 'nota' nem anexo interno: o filtro fica aqui,
num lugar só (`PUBLICAS`).
"""
from ...datas import agora

TIPOS = ('colaborador', 'ti', 'nota', 'evento')
PUBLICAS = "m.tipo IN ('colaborador', 'ti', 'evento')"


def inserir(conn, chamado_id, tipo, texto, autor=None, autor_id=None):
    if tipo not in TIPOS:
        raise ValueError(f'tipo de mensagem inválido: {tipo!r}')
    cur = conn.execute('INSERT INTO mensagens (chamado_id, tipo, autor, autor_id, texto, criado_em) '
                       'VALUES (?, ?, ?, ?, ?, ?)', (chamado_id, tipo, autor, autor_id, texto, agora()))
    return cur.lastrowid


def anexar(conn, chamado_id, mensagem_id, arquivo, tipo, nome_original, tamanho, interno=False):
    conn.execute('INSERT INTO anexos (chamado_id, mensagem_id, arquivo, tipo, criado_em, nome_original, tamanho, interno) '
                 'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                 (chamado_id, mensagem_id, arquivo, tipo, agora(), nome_original, tamanho, 1 if interno else 0))


def _com_anexos(conn, linhas, publicas):
    lista = [dict(r) for r in linhas]
    if not lista:
        return lista
    por_msg = {m['id']: [] for m in lista}
    filtro = ' AND interno = 0' if publicas else ''
    chamado_id = lista[0]['chamado_id']
    for a in conn.execute('SELECT * FROM anexos WHERE chamado_id = ? AND mensagem_id IS NOT NULL AND excluido_em IS NULL'
                          f'{filtro} ORDER BY id', (chamado_id,)):
        if a['mensagem_id'] in por_msg:
            por_msg[a['mensagem_id']].append(dict(a))
    for m in lista:
        m['anexos'] = por_msg[m['id']]
    return lista


def do_chamado(conn, chamado_id, publicas=True):
    """Conversa em ordem. publicas=True (colaborador): sem notas internas nem anexos internos."""
    filtro = f' AND {PUBLICAS}' if publicas else ''
    linhas = conn.execute(f'SELECT m.* FROM mensagens m WHERE m.chamado_id = ? AND m.excluido_em IS NULL{filtro} '
                          'ORDER BY m.id', (chamado_id,)).fetchall()
    return _com_anexos(conn, linhas, publicas)


def contagem_publica(conn, chamado_id):
    return conn.execute(f'SELECT COUNT(*) FROM mensagens m WHERE m.chamado_id = ? AND m.excluido_em IS NULL AND {PUBLICAS}',
                        (chamado_id,)).fetchone()[0]


def anexos_de_abertura(conn, chamado_id):
    """Anexos enviados junto com o chamado (sem mensagem): foto da etiqueta, arquivos do formulário."""
    return [dict(a) for a in conn.execute(
        'SELECT a.* FROM anexos a JOIN chamados c ON c.id = a.chamado_id WHERE a.chamado_id = ? '
        'AND a.mensagem_id IS NULL AND a.excluido_em IS NULL AND c.excluido_em IS NULL ORDER BY a.id', (chamado_id,))]


def anexo_publico(conn, chamado_id, anexo_id):
    """Anexo que o colaborador dono pode ver: do chamado pedido, vivo e não interno."""
    return conn.execute('SELECT a.* FROM anexos a JOIN chamados c ON c.id = a.chamado_id WHERE a.id = ? '
                        'AND a.chamado_id = ? AND a.interno = 0 AND a.excluido_em IS NULL AND c.excluido_em IS NULL',
                        (anexo_id, chamado_id)).fetchone()


def total_anexos(conn, chamado_id):
    return conn.execute('SELECT COUNT(*) FROM anexos WHERE chamado_id = ? AND excluido_em IS NULL',
                        (chamado_id,)).fetchone()[0]
