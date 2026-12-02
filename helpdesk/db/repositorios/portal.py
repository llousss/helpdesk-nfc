"""Consultas do portal do colaborador: "meus chamados", leituras (ponto de novidade), parecidos, fechamento.

Dono de um chamado = mesmo e-mail (sem diferenciar maiúsculas). Assim os chamados antigos abertos pela etiqueta
ou pelo formulário com aquele e-mail aparecem na conta no primeiro acesso, sem copiar nada.
"""
from ...datas import agora, agora_preciso
from .. import placeholders
from .chamados import CONCLUIDO, SQL_ABERTOS, VIVO, com_pessoas


def meus(conn, email, limite=100):
    """Chamados que a pessoa abriu ou em que deu +1, com 'papel' ('dono'|'apoio') e 'visto_em'."""
    email = email.lower()
    linhas = conn.execute(f'''
        SELECT c.*, e.nome AS eq_nome, e.tipo AS eq_tipo,
               CASE WHEN lower(c.email) = ? THEN 'dono' ELSE 'apoio' END AS papel,
               l.visto_em
        FROM chamados c
        LEFT JOIN equipamentos e ON e.codigo = c.equipamento_codigo
        LEFT JOIN leituras l ON l.chamado_id = c.id AND l.email = ?
        WHERE {VIVO} AND (lower(c.email) = ? OR EXISTS (
            SELECT 1 FROM chamado_mais_um m WHERE m.chamado_id = c.id AND lower(m.email) = ?))
        ORDER BY c.data_hora DESC, c.id DESC LIMIT ?''', (email, email, email, email, limite)).fetchall()
    return com_pessoas(conn, linhas)


def obter_para(conn, chamado_id, email):
    """O chamado, se a pessoa é dona ou deu +1 nele (senão None), com 'papel'."""
    email = (email or '').lower()
    r = conn.execute(f'''
        SELECT c.*, e.nome AS eq_nome, e.tipo AS eq_tipo, e.setor AS eq_setor, e.local AS eq_local,
               CASE WHEN lower(c.email) = ? THEN 'dono' ELSE 'apoio' END AS papel
        FROM chamados c LEFT JOIN equipamentos e ON e.codigo = c.equipamento_codigo
        WHERE c.id = ? AND {VIVO} AND (lower(c.email) = ? OR EXISTS (
            SELECT 1 FROM chamado_mais_um m WHERE m.chamado_id = c.id AND lower(m.email) = ?))''',
                     (email, chamado_id, email, email)).fetchone()
    return com_pessoas(conn, [r])[0] if r else None


def marcar_visto(conn, chamado_id, email):
    conn.execute('INSERT INTO leituras (chamado_id, email, visto_em) VALUES (?, ?, ?) '
                 'ON CONFLICT (chamado_id, email) DO UPDATE SET visto_em = excluded.visto_em',
                 (chamado_id, email.lower(), agora_preciso()))


def marcar_novidade(conn, chamado_id):
    conn.execute('UPDATE chamados SET novidade_em = ? WHERE id = ?', (agora_preciso(), chamado_id))


def marcar_resposta(conn, chamado_id, de_quem):
    coluna = {'colaborador': 'resposta_colab_em', 'ti': 'resposta_ti_em'}[de_quem]
    conn.execute(f'UPDATE chamados SET {coluna} = ? WHERE id = ?', (agora_preciso(), chamado_id))
    if de_quem == 'ti':  # primeira resposta pública do TI cumpre o SLA de resposta
        conn.execute('UPDATE chamados SET primeira_resposta_em = COALESCE(primeira_resposta_em, ?) WHERE id = ?',
                     (agora(), chamado_id))


def abertos_hoje_por(conn, email, desde):
    return conn.execute(f'SELECT COUNT(*) FROM chamados c WHERE lower(c.email) = ? AND c.data_hora >= ? AND {VIVO}',
                        (email.lower(), desde)).fetchone()[0]


def parecidos(conn, equipamento=None, categoria=None, setor=None, desde=None, excluir_email=None, limite=5):
    """Chamados abertos que talvez sejam o mesmo problema: mesmo equipamento; ou, sem equipamento, mesma categoria
    aberta por alguém do mesmo setor desde `desde`. Quem abriu nunca sai daqui (só nº, problema e nº de pessoas)."""
    if equipamento:
        where, params = ['c.equipamento_codigo = ?'], [equipamento]
    elif categoria and setor and desde:
        where = ['c.categoria = ?', 'c.data_hora >= ?',
                 'EXISTS (SELECT 1 FROM colaboradores p WHERE p.email = lower(c.email) AND p.setor = ?)']
        params = [categoria, desde, setor]
    else:
        return []
    if excluir_email:
        where.append('lower(c.email) <> ?')
        params.append(excluir_email.lower())
    linhas = conn.execute(f'''SELECT c.* FROM chamados c WHERE {" AND ".join(where)} AND c.status IN {SQL_ABERTOS}
                              AND {VIVO} ORDER BY c.data_hora DESC LIMIT ?''', params + [limite]).fetchall()
    return com_pessoas(conn, linhas)


def resolvidos_vencidos(conn, antes_de):
    return [r[0] for r in conn.execute(
        f'SELECT c.id FROM chamados c WHERE c.status = ? AND c.fechado_em IS NULL AND c.data_conclusao IS NOT NULL '
        f'AND c.data_conclusao < ? AND {VIVO}', (CONCLUIDO, antes_de))]


def fechar(conn, chamado_id, automatico=False):
    return conn.execute('UPDATE chamados SET fechado_em = ?, fechado_auto = ? WHERE id = ? AND status = ? '
                        'AND fechado_em IS NULL', (agora(), 1 if automatico else 0, chamado_id, CONCLUIDO)).rowcount


def avaliar(conn, chamado_id, nota, comentario):
    conn.execute('UPDATE chamados SET avaliacao = ?, avaliacao_comentario = ?, avaliado_em = ? WHERE id = ?',
                 (nota, comentario, agora(), chamado_id))


def reabrir(conn, chamado_id):
    """Volta para a fila do TI (Pendente) mantendo a data de início; conta a reabertura."""
    conn.execute("UPDATE chamados SET status = 'Pendente', data_conclusao = NULL, fechado_em = NULL, "
                 'reaberturas = reaberturas + 1, sla_alertas = NULL WHERE id = ?', (chamado_id,))
    from .chamados import PENDENTE, ajustar_pausa
    ajustar_pausa(conn, chamado_id, PENDENTE)  # o SLA volta a correr de onde parou


def ligar_aviso(conn, chamado_id, aviso_id):
    conn.execute('UPDATE chamados SET aviso_id = ? WHERE id = ?', (aviso_id, chamado_id))


def ligados_ao_aviso(conn, aviso_id, so_abertos=True):
    filtro = f' AND c.status IN {SQL_ABERTOS}' if so_abertos else ''
    return com_pessoas(conn, conn.execute(f'SELECT * FROM chamados c WHERE c.aviso_id = ? AND {VIVO}{filtro} '
                                          'ORDER BY c.id', (aviso_id,)).fetchall())


def equipamentos_sugeridos(conn, tipos, setor=None, nome=None, etiqueta=None, limite=8):
    """Equipamentos ativos para o passo 2: o da etiqueta, os do responsável (nome) e os do setor.
    tipos=None: qualquer tipo; tipos vazio: nenhum (só a etiqueta)."""
    vistos, saida = set(), []

    def juntar(linhas, motivo):
        for e in linhas:
            if e['codigo'] not in vistos and len(saida) < limite:
                vistos.add(e['codigo'])
                saida.append({**dict(e), 'motivo': motivo})

    if etiqueta:
        juntar(conn.execute('SELECT * FROM equipamentos WHERE codigo = ? AND ativo = 1', (etiqueta,)).fetchall(), 'etiqueta')
    if tipos is not None and not tipos:
        return saida
    filtro_tipo, params_tipo = '', []
    if tipos:
        filtro_tipo = f' AND tipo IN ({placeholders(len(tipos))})'
        params_tipo = list(tipos)
    if nome:
        juntar(conn.execute(f'SELECT * FROM equipamentos WHERE ativo = 1 AND lower(responsavel) = lower(?){filtro_tipo} '
                            'ORDER BY codigo', [nome] + params_tipo).fetchall(), 'meu')
    if setor:
        juntar(conn.execute(f'SELECT * FROM equipamentos WHERE ativo = 1 AND setor = ?{filtro_tipo} ORDER BY tipo, codigo',
                            [setor] + params_tipo).fetchall(), 'setor')
    return saida
