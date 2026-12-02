"""Base de conhecimento (artigos, imagens, votos "isso ajudou?") e avisos do TI."""
from ...datas import agora

CAMPOS_ARTIGO = ('titulo', 'resumo', 'passos', 'categoria', 'palavras', 'publicado')


def artigos(conn, so_publicados=True):
    filtro = ' AND publicado = 1' if so_publicados else ''
    return [dict(r) for r in conn.execute(
        f'SELECT * FROM artigos WHERE excluido_em IS NULL{filtro} ORDER BY titulo COLLATE NOCASE')]


def artigo(conn, artigo_id=None, slug=None):
    if slug is not None:
        r = conn.execute('SELECT * FROM artigos WHERE slug = ? AND excluido_em IS NULL', (slug,)).fetchone()
    else:
        r = conn.execute('SELECT * FROM artigos WHERE id = ? AND excluido_em IS NULL', (artigo_id,)).fetchone()
    return dict(r) if r else None


def slug_existe(conn, slug, exceto=None):
    return conn.execute('SELECT 1 FROM artigos WHERE slug = ? AND id IS NOT ?', (slug, exceto)).fetchone() is not None


def inserir_artigo(conn, slug, dados, quem):
    cur = conn.execute(f'INSERT INTO artigos (slug, {", ".join(CAMPOS_ARTIGO)}, criado_em, criado_por) '
                       f'VALUES (?, {", ".join("?" * len(CAMPOS_ARTIGO))}, ?, ?)',
                       [slug] + [dados.get(c) for c in CAMPOS_ARTIGO] + [agora(), quem])
    return cur.lastrowid


def atualizar_artigo(conn, artigo_id, dados, quem):
    sets = ', '.join(f'{c} = ?' for c in CAMPOS_ARTIGO)  # colunas fixas
    conn.execute(f'UPDATE artigos SET {sets}, atualizado_em = ?, atualizado_por = ? WHERE id = ?',
                 [dados.get(c) for c in CAMPOS_ARTIGO] + [agora(), quem, artigo_id])


def excluir_artigo(conn, artigo_id):
    return conn.execute('UPDATE artigos SET excluido_em = ?, publicado = 0 WHERE id = ? AND excluido_em IS NULL',
                        (agora(), artigo_id)).rowcount


def imagens(conn, artigo_id):
    return [dict(r) for r in conn.execute('SELECT * FROM artigo_imagens WHERE artigo_id = ? AND excluido_em IS NULL '
                                          'ORDER BY id', (artigo_id,))]


def imagem(conn, imagem_id):
    r = conn.execute('SELECT i.*, a.publicado FROM artigo_imagens i JOIN artigos a ON a.id = i.artigo_id '
                     'WHERE i.id = ? AND i.excluido_em IS NULL AND a.excluido_em IS NULL', (imagem_id,)).fetchone()
    return dict(r) if r else None


def inserir_imagem(conn, artigo_id, arquivo, nome_original):
    conn.execute('INSERT INTO artigo_imagens (artigo_id, arquivo, nome_original, criado_em) VALUES (?, ?, ?, ?)',
                 (artigo_id, arquivo, nome_original, agora()))


def excluir_imagem(conn, artigo_id, imagem_id):
    return conn.execute('UPDATE artigo_imagens SET excluido_em = ? WHERE id = ? AND artigo_id = ? AND excluido_em IS NULL',
                        (agora(), imagem_id, artigo_id)).rowcount


def votar(conn, artigo_id, eleitor, ajudou):
    """Um voto por pessoa (troca o voto se votar de novo). Devolve True se mudou alguma coisa."""
    antes = conn.execute('SELECT voto FROM artigo_votos WHERE artigo_id = ? AND eleitor = ?', (artigo_id, eleitor)).fetchone()
    voto = 1 if ajudou else 0
    if antes is not None and antes[0] == voto:
        return False
    if antes is None:
        conn.execute('INSERT INTO artigo_votos (artigo_id, eleitor, voto, criado_em) VALUES (?, ?, ?, ?)',
                     (artigo_id, eleitor, voto, agora()))
    else:
        conn.execute('UPDATE artigo_votos SET voto = ?, criado_em = ? WHERE artigo_id = ? AND eleitor = ?',
                     (voto, agora(), artigo_id, eleitor))
    conn.execute('UPDATE artigos SET ajudou = (SELECT COUNT(*) FROM artigo_votos WHERE artigo_id = ? AND voto = 1), '
                 'nao_ajudou = (SELECT COUNT(*) FROM artigo_votos WHERE artigo_id = ? AND voto = 0) WHERE id = ?',
                 (artigo_id, artigo_id, artigo_id))
    return True


# ---------------------------------------------------------------- avisos

def avisos_ativos(conn, so_publicos=True):
    """Avisos/incidentes em aberto. so_publicos: os que aparecem no portal (o TI vê também os internos)."""
    filtro = ' AND publico = 1' if so_publicos else ''
    return [dict(r) for r in conn.execute(f'SELECT * FROM avisos WHERE encerrado_em IS NULL{filtro} ORDER BY '
                                          "CASE nivel WHEN 'critico' THEN 1 WHEN 'aviso' THEN 2 ELSE 3 END, id DESC")]


def avisos_do_equipamento(conn, codigo):
    """Incidentes em aberto e públicos que afetam o equipamento (aparecem na página da etiqueta)."""
    return [dict(r) for r in conn.execute(
        'SELECT a.* FROM avisos a JOIN aviso_equipamentos ae ON ae.aviso_id = a.id WHERE ae.codigo = ? '
        'AND a.encerrado_em IS NULL AND a.publico = 1 ORDER BY a.id DESC', (codigo,))]


def equipamentos_do_aviso(conn, aviso_id):
    return [dict(r) for r in conn.execute(
        'SELECT ae.codigo, e.nome, e.tipo FROM aviso_equipamentos ae LEFT JOIN equipamentos e ON e.codigo = ae.codigo '
        'WHERE ae.aviso_id = ? ORDER BY ae.codigo', (aviso_id,))]


def definir_equipamentos(conn, aviso_id, codigos):
    conn.execute('DELETE FROM aviso_equipamentos WHERE aviso_id = ?', (aviso_id,))
    for codigo in codigos:
        conn.execute('INSERT OR IGNORE INTO aviso_equipamentos (aviso_id, codigo) VALUES (?, ?)', (aviso_id, codigo))


def resolver_aviso(conn, aviso_id, quem):
    conn.execute('UPDATE avisos SET resolvido_em = ? WHERE id = ?', (agora(), aviso_id))
    return encerrar_aviso(conn, aviso_id, quem)


def avisos_recentes(conn, limite=30):
    return [dict(r) for r in conn.execute('SELECT a.*, (SELECT COUNT(*) FROM chamados c WHERE c.aviso_id = a.id AND '
                                          'c.excluido_em IS NULL) AS n_chamados FROM avisos a ORDER BY '
                                          '(a.encerrado_em IS NOT NULL), a.id DESC LIMIT ?', (limite,))]


def aviso(conn, aviso_id):
    r = conn.execute('SELECT * FROM avisos WHERE id = ?', (aviso_id,)).fetchone()
    return dict(r) if r else None


def inserir_aviso(conn, titulo, texto, nivel, quem, publico=True):
    return conn.execute('INSERT INTO avisos (titulo, texto, nivel, criado_em, criado_por, publico) '
                        'VALUES (?, ?, ?, ?, ?, ?)', (titulo, texto, nivel, agora(), quem, 1 if publico else 0)).lastrowid


def atualizar_aviso(conn, aviso_id, texto):
    conn.execute('UPDATE avisos SET texto = ?, atualizado_em = ? WHERE id = ?', (texto, agora(), aviso_id))


def encerrar_aviso(conn, aviso_id, quem):
    return conn.execute('UPDATE avisos SET encerrado_em = ?, encerrado_por = ? WHERE id = ? AND encerrado_em IS NULL',
                        (agora(), quem, aviso_id)).rowcount
