"""Consultas de chamados e "+1". Chamado excluído (excluido_em preenchido) não aparece em nenhuma consulta daqui,
a não ser em `obter(..., incluir_excluidos=True)` (auditoria e futura lixeira)."""
from collections import Counter

from ...datas import agora, ha, horas_entre, mediana
from .. import placeholders

PENDENTE = 'Pendente'
ANDAMENTO = 'Em Andamento'
AGUARDANDO = 'Aguardando Colaborador'  # "Precisamos de você": o TI espera uma resposta do colaborador (fase 02)
CONCLUIDO = 'Concluído'
STATUS = (PENDENTE, ANDAMENTO, AGUARDANDO, CONCLUIDO)
ABERTOS = (PENDENTE, ANDAMENTO, AGUARDANDO)
SQL_ABERTOS = "('Pendente', 'Em Andamento', 'Aguardando Colaborador')"  # = ABERTOS, para os trechos de SQL fixos

VIVO = 'c.excluido_em IS NULL'  # filtro de exclusão lógica (alias c)
POR_PAGINA = 20
ORDEM_STATUS = ("CASE c.status WHEN 'Pendente' THEN 1 WHEN 'Em Andamento' THEN 2 WHEN 'Aguardando Colaborador' "
                "THEN 3 ELSE 4 END")


def com_pessoas(conn, linhas):
    """Dicts dos chamados com 'mais_um' (pessoas do +1) e 'anexos' ({'imagens': [...], 'videos': [...]})."""
    lista = [dict(r) for r in linhas]
    ids = [c['id'] for c in lista]
    pessoas = {i: [] for i in ids}
    anexos = {i: {'imagens': [], 'videos': []} for i in ids}
    for i in range(0, len(ids), 500):
        lote = ids[i:i + 500]
        for p in conn.execute(f'SELECT * FROM chamado_mais_um WHERE chamado_id IN ({placeholders(len(lote))}) '
                              'ORDER BY data_hora, id', lote):
            pessoas[p['chamado_id']].append(dict(p))
        for a in conn.execute(f'SELECT chamado_id, arquivo, tipo FROM anexos WHERE chamado_id IN '
                              f'({placeholders(len(lote))}) AND excluido_em IS NULL ORDER BY id', lote):
            anexos[a['chamado_id']]['imagens' if a['tipo'] == 'imagem' else 'videos'].append(a['arquivo'])
    for c in lista:
        c['mais_um'] = pessoas.get(c['id'], [])
        c['anexos'] = anexos.get(c['id'], {'imagens': [], 'videos': []})
    return lista


def obter(conn, chamado_id, incluir_excluidos=False):
    filtro = '' if incluir_excluidos else ' AND excluido_em IS NULL'
    r = conn.execute(f'SELECT * FROM chamados WHERE id = ?{filtro}', (chamado_id,)).fetchone()
    return com_pessoas(conn, [r])[0] if r else None


def abertos_do_equipamento(conn, codigo):
    """Abertos do equipamento, do mais antigo para o mais novo, com as pessoas do +1."""
    linhas = conn.execute(f'SELECT * FROM chamados c WHERE c.equipamento_codigo = ? AND c.status IN {SQL_ABERTOS} '
                          f'AND {VIVO} ORDER BY c.data_hora, c.id', (codigo,)).fetchall()
    return com_pessoas(conn, linhas)


def historico_equipamento(conn, codigo):
    linhas = conn.execute(f'SELECT * FROM chamados c WHERE c.equipamento_codigo = ? AND {VIVO} '
                          'ORDER BY c.data_hora DESC, c.id DESC', (codigo,)).fetchall()
    return com_pessoas(conn, linhas)


def inserir(conn, nome, email, descricao, imagens=None, videos=None, equipamento_codigo=None, problema=None,
            origem='formulario', categoria=None, originais=None):
    """imagens/videos: nomes de arquivo já salvos em uploads. originais: {arquivo: (nome original, bytes)}."""
    quando = agora()
    cur = conn.execute(
        'INSERT INTO chamados (nome, email, descricao, imagem_filename, video_filename, status, data_hora, '
        'equipamento_codigo, problema, origem, categoria) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        (nome, email, descricao, ';'.join(imagens) if imagens else None, ';'.join(videos) if videos else None,
         PENDENTE, quando, equipamento_codigo, problema, origem, categoria))
    novo_id = cur.lastrowid
    originais = originais or {}
    for tipo, nomes in (('imagem', imagens or ()), ('video', videos or ())):
        for arquivo in nomes:
            original, tamanho = originais.get(arquivo, (None, None))
            conn.execute('INSERT INTO anexos (chamado_id, arquivo, tipo, criado_em, nome_original, tamanho) '
                         'VALUES (?, ?, ?, ?, ?, ?)', (novo_id, arquivo, tipo, quando, original, tamanho))
    return novo_id


def recente_igual(conn, email, codigo, problema, minutos=10):
    """Chamado aberto pela mesma pessoa, no mesmo equipamento e problema, há pouco (duplo toque/reenvio)."""
    return conn.execute(f'''
        SELECT id FROM chamados c WHERE lower(c.email) = lower(?) AND c.equipamento_codigo = ? AND c.problema = ?
        AND c.status IN {SQL_ABERTOS} AND c.data_hora >= ? AND {VIVO} ORDER BY c.id DESC LIMIT 1''',
                        (email, codigo, problema, ha(minutos=minutos))).fetchone()


def inserir_mais_um(conn, chamado_id, nome, email):
    conn.execute('INSERT INTO chamado_mais_um (chamado_id, nome, email, data_hora) VALUES (?, ?, ?, ?)',
                 (chamado_id, nome, email or None, agora()))


def atualizar_status(conn, chamado_id, status, solucao=None, quem=None):
    """Atualiza status e datas (as regras de quais datas mudam ficam aqui, junto do SQL)."""
    agora_txt = agora()
    if quem:
        conn.execute('UPDATE chamados SET atendido_por = ? WHERE id = ?', (quem, chamado_id))
    if status == ANDAMENTO:
        conn.execute('UPDATE chamados SET status = ?, data_inicio = COALESCE(data_inicio, ?), data_conclusao = NULL, '
                     'fechado_em = NULL WHERE id = ?', (status, agora_txt, chamado_id))
    elif status == CONCLUIDO:
        conn.execute('UPDATE chamados SET status = ?, solucao = COALESCE(?, solucao), '
                     'data_conclusao = CASE WHEN status = ? AND data_conclusao IS NOT NULL THEN data_conclusao ELSE ? END '
                     'WHERE id = ?', (status, solucao or None, CONCLUIDO, agora_txt, chamado_id))
    elif status == AGUARDANDO:  # pedir informação conta como atendimento iniciado
        conn.execute('UPDATE chamados SET status = ?, data_inicio = COALESCE(data_inicio, ?), data_conclusao = NULL, '
                     'fechado_em = NULL WHERE id = ?', (status, agora_txt, chamado_id))
    else:
        conn.execute('UPDATE chamados SET status = ?, data_conclusao = NULL, fechado_em = NULL WHERE id = ?',
                     (status, chamado_id))
    if status != PENDENTE:  # iniciar, pedir resposta ou concluir conta como primeira resposta (SLA)
        conn.execute('UPDATE chamados SET primeira_resposta_em = COALESCE(primeira_resposta_em, ?) WHERE id = ?',
                     (agora_txt, chamado_id))
    ajustar_pausa(conn, chamado_id, status)


def ajustar_pausa(conn, chamado_id, status):
    """SLA parado enquanto aguarda o colaborador ou está resolvido; volta a correr nas outras situações."""
    from .console import abrir_pausa, fechar_pausa
    if status in (AGUARDANDO, CONCLUIDO):
        fechar_pausa(conn, chamado_id)  # Aguardando -> Concluído: troca o motivo da pausa sem buraco
        abrir_pausa(conn, chamado_id, status)
    else:
        fechar_pausa(conn, chamado_id)


def marcar_excluido(conn, chamado_id, quem):
    quando = agora()
    cur = conn.execute('UPDATE chamados SET excluido_em = ?, excluido_por = ? WHERE id = ? AND excluido_em IS NULL',
                       (quando, quem, chamado_id))
    conn.execute('UPDATE anexos SET excluido_em = ?, excluido_por = ? WHERE chamado_id = ? AND excluido_em IS NULL',
                 (quando, quem, chamado_id))
    return cur.rowcount


# ---------------------------------------------------------------- lista do TI

def listar(conn, busca='', filtro='todos', equip='', so_id=None, pagina=1):
    """Lista paginada com busca e filtros. Devolve dict com chamados, totais e página efetiva."""
    where, params = [VIVO], []
    if so_id:
        where.append('c.id = ?')
        params.append(so_id)
    if busca:
        termo = f'%{busca}%'
        where.append('(c.nome LIKE ? OR c.email LIKE ? OR c.descricao LIKE ? OR CAST(c.id AS TEXT) LIKE ? '
                     'OR c.equipamento_codigo LIKE ? OR e.nome LIKE ?)')
        params += [termo] * 6
    if equip:
        where.append('c.equipamento_codigo = ?')
        params.append(equip)
    base_where, base_params = list(where), list(params)
    if filtro == 'abertos':
        where.append(f'c.status IN {SQL_ABERTOS}')
    elif filtro == 'concluidos':
        where.append("c.status = 'Concluído'")
    juncao = 'FROM chamados c LEFT JOIN equipamentos e ON e.codigo = c.equipamento_codigo'
    sql_where = 'WHERE ' + ' AND '.join(where)  # trechos fixos acima; valores só por parâmetro

    total = conn.execute(f'SELECT COUNT(*) {juncao} {sql_where}', params).fetchone()[0]
    paginas = max(1, -(-total // POR_PAGINA))
    pagina = min(max(1, pagina), paginas)
    linhas = conn.execute(
        f'SELECT c.*, e.nome AS eq_nome, e.tipo AS eq_tipo, e.setor AS eq_setor {juncao} {sql_where} '
        f'ORDER BY {ORDEM_STATUS}, c.data_hora DESC, c.id DESC LIMIT ? OFFSET ?',
        params + [POR_PAGINA, (pagina - 1) * POR_PAGINA]).fetchall()
    contagem = conn.execute(
        f"SELECT COUNT(*), SUM(CASE WHEN c.status IN {SQL_ABERTOS} THEN 1 ELSE 0 END) {juncao} "
        f"WHERE {' AND '.join(base_where)}", base_params).fetchone()
    n_todos, n_abertos = contagem[0] or 0, contagem[1] or 0
    return {'chamados': com_pessoas(conn, linhas), 'pagina': pagina, 'paginas': paginas, 'total': total,
            'n_todos': n_todos, 'n_abertos': n_abertos, 'n_concluidos': n_todos - n_abertos}


# ---------------------------------------------------------------- indicadores

def horas_parado(c, ate=None):
    """Tempo entre a abertura e a conclusão (ou até agora, se ainda aberto). None sem data de conclusão
    num chamado já concluído (os anteriores à V1 não guardavam a data)."""
    if c['status'] == CONCLUIDO:
        return horas_entre(c['data_hora'], c['data_conclusao'])
    return horas_entre(c['data_hora'], ate or agora())


def resumo(conn, dias=30):
    lim = ha(dias)
    por_status = dict(conn.execute(f'SELECT status, COUNT(*) FROM chamados c WHERE {VIVO} GROUP BY status').fetchall())
    pend, andam, aguard, concl = (por_status.get(s, 0) for s in STATUS)
    mais_um = conn.execute(f'SELECT COUNT(*) FROM chamado_mais_um m JOIN chamados c ON c.id = m.chamado_id '
                           f'WHERE m.data_hora >= ? AND {VIVO}', (lim,)).fetchone()[0]
    duracoes = [horas_entre(a, b) for a, b in conn.execute(
        f'SELECT data_hora, data_conclusao FROM chamados c WHERE c.status = ? AND c.data_conclusao >= ? AND {VIVO}',
        (CONCLUIDO, lim))]
    return {'pendentes': pend, 'andamento': andam, 'aguardando': aguard, 'concluidos': concl,
            'abertos': pend + andam + aguard,
            'mais_um': mais_um, 'mediana_h': mediana(duracoes), 'n_duracoes': len([d for d in duracoes if d is not None])}


def ranking(conn, dias=180):
    """Equipamentos ativos (e inativos com chamado no período) ordenados por nº de chamados no período."""
    linhas = conn.execute(f'''
        SELECT c.*, e.nome AS eq_nome FROM chamados c JOIN equipamentos e ON e.codigo = c.equipamento_codigo
        WHERE c.data_hora >= ? AND {VIVO} ORDER BY c.data_hora DESC''', (ha(dias),)).fetchall()
    por_eq = {}
    for c in com_pessoas(conn, linhas):
        por_eq.setdefault(c['equipamento_codigo'], []).append(c)
    resultado = []
    for e in conn.execute('SELECT * FROM equipamentos ORDER BY codigo').fetchall():
        lista = por_eq.get(e['codigo'], [])
        if not lista and not e['ativo']:
            continue
        cont = Counter(c['problema'] or 'Sem categoria' for c in lista)
        prob, prob_n = cont.most_common(1)[0] if lista else (None, 0)
        abertos = [c for c in lista if c['status'] in ABERTOS]
        resultado.append({
            'equipamento': e, 'total': len(lista), 'problema': prob, 'problema_n': prob_n,
            'horas': sum(h for h in (horas_parado(c) for c in lista) if h is not None),
            'mais_um': sum(len(c['mais_um']) for c in lista),
            'ultimo': lista[0]['data_hora'] if lista else None,
            'abertos': abertos[::-1],
        })
    resultado.sort(key=lambda r: (-r['total'], -r['horas'], r['equipamento']['codigo']))
    return resultado


def problemas_mais_comuns(conn, dias=180, n=6):
    cont = Counter(p for (p,) in conn.execute(
        f"SELECT problema FROM chamados c WHERE c.equipamento_codigo IS NOT NULL AND c.problema IS NOT NULL "
        f"AND c.problema <> 'Outro' AND c.data_hora >= ? AND {VIVO}", (ha(dias),)))
    return cont.most_common(n)
