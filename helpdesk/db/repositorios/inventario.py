"""Consultas do inventário completo (fase 03): anexos do equipamento, movimentação, preventiva e suprimentos."""
from ...datas import agora

# ---------------------------------------------------------------- anexos do equipamento


def inserir_anexo(conn, codigo, arquivo, nome_original, tamanho, tipo, quem):
    return conn.execute('INSERT INTO equipamento_anexos (codigo, arquivo, nome_original, tamanho, tipo, criado_em, '
                        'criado_por) VALUES (?, ?, ?, ?, ?, ?, ?)',
                        (codigo, arquivo, nome_original, tamanho, tipo, agora(), quem)).lastrowid


def anexos(conn, codigo):
    return [dict(r) for r in conn.execute('SELECT * FROM equipamento_anexos WHERE codigo = ? AND excluido_em IS NULL '
                                          'ORDER BY id DESC', (codigo,))]


def anexo(conn, codigo, anexo_id):
    r = conn.execute('SELECT * FROM equipamento_anexos WHERE id = ? AND codigo = ? AND excluido_em IS NULL',
                     (anexo_id, codigo)).fetchone()
    return dict(r) if r else None


def excluir_anexo(conn, anexo_id, quem):
    return conn.execute('UPDATE equipamento_anexos SET excluido_em = ?, excluido_por = ? WHERE id = ? '
                        'AND excluido_em IS NULL', (agora(), quem, anexo_id)).rowcount


# ---------------------------------------------------------------- movimentação

def inserir_movimento(conn, codigo, campo, de, para, quem):
    conn.execute('INSERT INTO equipamento_movimentos (codigo, campo, de, para, quando, por) VALUES (?, ?, ?, ?, ?, ?)',
                 (codigo, campo, de, para, agora(), quem))


def movimentos(conn, codigo, limite=50):
    return [dict(r) for r in conn.execute('SELECT * FROM equipamento_movimentos WHERE codigo = ? ORDER BY id DESC '
                                          'LIMIT ?', (codigo, limite))]


# ---------------------------------------------------------------- manutenção preventiva

def inserir_plano(conn, codigo, descricao, intervalo_dias, ultima_em, quem):
    return conn.execute('INSERT INTO manutencao_planos (codigo, descricao, intervalo_dias, ultima_em, criado_em, '
                        'criado_por) VALUES (?, ?, ?, ?, ?, ?)',
                        (codigo, descricao, intervalo_dias, ultima_em, agora(), quem)).lastrowid


def plano(conn, plano_id):
    r = conn.execute('SELECT * FROM manutencao_planos WHERE id = ?', (plano_id,)).fetchone()
    return dict(r) if r else None


def planos(conn, codigo=None, so_ativos=True):
    """Planos (de um equipamento ou de todos os equipamentos ativos), com nome/tipo do equipamento."""
    where, params = [], []
    if codigo:
        where.append('p.codigo = ?')
        params.append(codigo)
    else:
        where.append('e.ativo = 1')
    if so_ativos:
        where.append('p.ativo = 1')
    return [dict(r) for r in conn.execute(
        'SELECT p.*, e.nome AS eq_nome, e.tipo AS eq_tipo FROM manutencao_planos p '
        f'JOIN equipamentos e ON e.codigo = p.codigo WHERE {" AND ".join(where)} ORDER BY p.id', params)]


def registrar_feita(conn, plano_id, codigo, feita_em, quem, nota):
    conn.execute('INSERT INTO manutencao_registros (plano_id, codigo, feita_em, por, nota, criado_em) '
                 'VALUES (?, ?, ?, ?, ?, ?)', (plano_id, codigo, feita_em, quem, nota, agora()))
    conn.execute('UPDATE manutencao_planos SET ultima_em = ?, alertado_em = NULL WHERE id = ?', (feita_em, plano_id))


def desativar_plano(conn, plano_id):
    return conn.execute('UPDATE manutencao_planos SET ativo = 0 WHERE id = ? AND ativo = 1', (plano_id,)).rowcount


def registros(conn, codigo, limite=20):
    return [dict(r) for r in conn.execute(
        'SELECT r.*, p.descricao FROM manutencao_registros r JOIN manutencao_planos p ON p.id = r.plano_id '
        'WHERE r.codigo = ? ORDER BY r.feita_em DESC, r.id DESC LIMIT ?', (codigo, limite))]


def marcar_plano_alertado(conn, plano_id):
    conn.execute('UPDATE manutencao_planos SET alertado_em = ? WHERE id = ?', (agora(), plano_id))


# ---------------------------------------------------------------- suprimentos

def inserir_suprimento(conn, nome, unidade, estoque, minimo):
    return conn.execute('INSERT INTO suprimentos (nome, unidade, estoque, minimo, criado_em) VALUES (?, ?, ?, ?, ?)',
                        (nome, unidade, estoque, minimo, agora())).lastrowid


def suprimento(conn, suprimento_id):
    r = conn.execute('SELECT * FROM suprimentos WHERE id = ?', (suprimento_id,)).fetchone()
    return dict(r) if r else None


def suprimentos(conn, so_ativos=False):
    filtro = 'WHERE ativo = 1 ' if so_ativos else ''
    return [dict(r) for r in conn.execute(f'SELECT * FROM suprimentos {filtro}ORDER BY ativo DESC, nome')]


def atualizar_suprimento(conn, suprimento_id, nome, unidade, minimo, ativo):
    conn.execute('UPDATE suprimentos SET nome = ?, unidade = ?, minimo = ?, ativo = ? WHERE id = ?',
                 (nome, unidade, minimo, 1 if ativo else 0, suprimento_id))


def movimentar(conn, suprimento_id, quantidade, equipamento_codigo, quem, nota):
    conn.execute('INSERT INTO suprimento_movimentos (suprimento_id, quantidade, equipamento_codigo, quando, por, nota) '
                 'VALUES (?, ?, ?, ?, ?, ?)', (suprimento_id, quantidade, equipamento_codigo, agora(), quem, nota))
    conn.execute('UPDATE suprimentos SET estoque = estoque + ? WHERE id = ?', (quantidade, suprimento_id))


def marcar_suprimento_alertado(conn, suprimento_id, alertado):
    conn.execute('UPDATE suprimentos SET alertado_em = ? WHERE id = ?', (agora() if alertado else None, suprimento_id))


def movimentos_suprimento(conn, limite=30):
    return [dict(r) for r in conn.execute(
        'SELECT m.*, s.nome AS sup_nome, s.unidade, e.nome AS eq_nome FROM suprimento_movimentos m '
        'JOIN suprimentos s ON s.id = m.suprimento_id LEFT JOIN equipamentos e ON e.codigo = m.equipamento_codigo '
        'ORDER BY m.id DESC LIMIT ?', (limite,))]


def consumo(conn, desde, codigo=None):
    """Saídas com equipamento desde `desde`, somadas por equipamento e suprimento (quantidade positiva)."""
    filtro, params = '', [desde]
    if codigo:
        filtro = ' AND m.equipamento_codigo = ?'
        params.append(codigo)
    return [dict(r) for r in conn.execute(
        'SELECT m.equipamento_codigo AS codigo, e.nome AS eq_nome, s.id AS suprimento_id, s.nome AS sup_nome, '
        's.unidade, -SUM(m.quantidade) AS total, MAX(m.quando) AS ultima FROM suprimento_movimentos m '
        'JOIN suprimentos s ON s.id = m.suprimento_id LEFT JOIN equipamentos e ON e.codigo = m.equipamento_codigo '
        f'WHERE m.quantidade < 0 AND m.equipamento_codigo IS NOT NULL AND m.quando >= ?{filtro} '
        'GROUP BY m.equipamento_codigo, s.id ORDER BY total DESC, m.equipamento_codigo', params)]
