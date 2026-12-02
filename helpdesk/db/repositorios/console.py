"""Consultas do console do TI (fase 03): configurações, SLA (políticas, feriados, pausas), seguidores, tempo gasto,
filtros salvos, respostas prontas, regras de automação e a fila de eventos da atualização ao vivo."""
import json

from ...datas import agora, ha
from .. import placeholders

# ---------------------------------------------------------------- configurações (valor em JSON)


def config(conn, chave, padrao=None):
    r = conn.execute('SELECT valor FROM configuracoes WHERE chave = ?', (chave,)).fetchone()
    if not r:
        return padrao
    try:
        return json.loads(r[0])
    except ValueError:
        return padrao


def salvar_config(conn, chave, valor, quem):
    conn.execute('INSERT INTO configuracoes (chave, valor, atualizado_em, atualizado_por) VALUES (?, ?, ?, ?) '
                 'ON CONFLICT (chave) DO UPDATE SET valor = excluded.valor, atualizado_em = excluded.atualizado_em, '
                 'atualizado_por = excluded.atualizado_por', (chave, json.dumps(valor, ensure_ascii=False), agora(), quem))


# ---------------------------------------------------------------- SLA

def politicas(conn):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM sla_politicas ORDER BY CASE prioridade WHEN 'critica' THEN 1 WHEN 'alta' THEN 2 "
        "WHEN 'normal' THEN 3 ELSE 4 END, categoria")]


def salvar_politica(conn, prioridade, categoria, resposta_min, resolucao_min):
    conn.execute('INSERT INTO sla_politicas (prioridade, categoria, resposta_min, resolucao_min) VALUES (?, ?, ?, ?) '
                 'ON CONFLICT (prioridade, categoria) DO UPDATE SET resposta_min = excluded.resposta_min, '
                 'resolucao_min = excluded.resolucao_min', (prioridade, categoria, resposta_min, resolucao_min))


def excluir_politica(conn, politica_id):
    return conn.execute("DELETE FROM sla_politicas WHERE id = ? AND categoria <> ''", (politica_id,)).rowcount


def feriados(conn):
    return [dict(r) for r in conn.execute('SELECT * FROM feriados ORDER BY data')]


def salvar_feriado(conn, data, nome):
    conn.execute('INSERT INTO feriados (data, nome) VALUES (?, ?) ON CONFLICT (data) DO UPDATE SET nome = excluded.nome',
                 (data, nome))


def excluir_feriado(conn, data):
    return conn.execute('DELETE FROM feriados WHERE data = ?', (data,)).rowcount


def pausas(conn, ids):
    """{chamado_id: [pausas]} para vários chamados."""
    saida = {i: [] for i in ids}
    ids = list(ids)
    for i in range(0, len(ids), 500):
        lote = ids[i:i + 500]
        for p in conn.execute(f'SELECT * FROM sla_pausas WHERE chamado_id IN ({placeholders(len(lote))}) '
                              'ORDER BY inicio', lote):
            saida[p['chamado_id']].append(dict(p))
    return saida


def abrir_pausa(conn, chamado_id, motivo):
    if not conn.execute('SELECT 1 FROM sla_pausas WHERE chamado_id = ? AND fim IS NULL', (chamado_id,)).fetchone():
        conn.execute('INSERT INTO sla_pausas (chamado_id, inicio, motivo) VALUES (?, ?, ?)', (chamado_id, agora(), motivo))


def fechar_pausa(conn, chamado_id):
    conn.execute('UPDATE sla_pausas SET fim = ? WHERE chamado_id = ? AND fim IS NULL', (agora(), chamado_id))


def marcar_alertas(conn, chamado_id, estagios):
    conn.execute('UPDATE chamados SET sla_alertas = ? WHERE id = ?', (','.join(sorted(estagios)) or None, chamado_id))


# ---------------------------------------------------------------- seguidores e tempo gasto

def seguidores(conn, chamado_id):
    return [dict(r) for r in conn.execute(
        'SELECT s.login, s.desde, COALESCE(u.nome, s.login) AS nome FROM seguidores s '
        'LEFT JOIN usuarios u ON u.login = s.login WHERE s.chamado_id = ? ORDER BY s.desde', (chamado_id,))]


def seguir(conn, chamado_id, login, sim=True):
    if sim:
        conn.execute('INSERT OR IGNORE INTO seguidores (chamado_id, login, desde) VALUES (?, ?, ?)',
                     (chamado_id, login, agora()))
    else:
        conn.execute('DELETE FROM seguidores WHERE chamado_id = ? AND login = ?', (chamado_id, login))


def seguidos_por(conn, login):
    return {r[0] for r in conn.execute('SELECT chamado_id FROM seguidores WHERE login = ?', (login,))}


def registrar_tempo(conn, chamado_id, login, minutos, nota):
    return conn.execute('INSERT INTO tempo_gasto (chamado_id, login, minutos, nota, quando) VALUES (?, ?, ?, ?, ?)',
                        (chamado_id, login, minutos, nota, agora())).lastrowid


def tempos(conn, chamado_id):
    return [dict(r) for r in conn.execute(
        'SELECT t.*, COALESCE(u.nome, t.login) AS nome FROM tempo_gasto t LEFT JOIN usuarios u ON u.login = t.login '
        'WHERE t.chamado_id = ? ORDER BY t.id', (chamado_id,))]


# ---------------------------------------------------------------- filtros salvos

def filtros(conn, login):
    return [dict(r) for r in conn.execute('SELECT * FROM filtros_salvos WHERE login = ? ORDER BY nome', (login,))]


def salvar_filtro(conn, login, nome, consulta):
    conn.execute('INSERT INTO filtros_salvos (login, nome, consulta, criado_em) VALUES (?, ?, ?, ?) '
                 'ON CONFLICT (login, nome) DO UPDATE SET consulta = excluded.consulta', (login, nome, consulta, agora()))


def excluir_filtro(conn, login, filtro_id):
    return conn.execute('DELETE FROM filtros_salvos WHERE id = ? AND login = ?', (filtro_id, login)).rowcount


# ---------------------------------------------------------------- respostas prontas

def macros(conn, login):
    """As da equipe e as da pessoa."""
    return [dict(r) for r in conn.execute(
        'SELECT * FROM macros WHERE excluido_em IS NULL AND (dono IS NULL OR dono = ?) '
        'ORDER BY dono IS NOT NULL, titulo', (login,))]


def macro(conn, macro_id):
    r = conn.execute('SELECT * FROM macros WHERE id = ? AND excluido_em IS NULL', (macro_id,)).fetchone()
    return dict(r) if r else None


def inserir_macro(conn, dados, dono):
    return conn.execute('INSERT INTO macros (titulo, texto, interna, status_depois, dono, criado_em) '
                        'VALUES (?, ?, ?, ?, ?, ?)', (dados['titulo'], dados['texto'], dados['interna'],
                                                      dados['status_depois'], dono, agora())).lastrowid


def atualizar_macro(conn, macro_id, dados):
    conn.execute('UPDATE macros SET titulo = ?, texto = ?, interna = ?, status_depois = ?, atualizado_em = ? '
                 'WHERE id = ?', (dados['titulo'], dados['texto'], dados['interna'], dados['status_depois'], agora(),
                                  macro_id))


def excluir_macro(conn, macro_id):
    conn.execute('UPDATE macros SET excluido_em = ? WHERE id = ?', (agora(), macro_id))


# ---------------------------------------------------------------- regras de automação

def regras(conn, so_ativas=False):
    filtro = ' AND ativo = 1' if so_ativas else ''
    lista = [dict(r) for r in conn.execute(f'SELECT * FROM regras WHERE excluido_em IS NULL{filtro} ORDER BY ordem, id')]
    for r in lista:
        r['condicoes'] = json.loads(r['condicoes'] or '{}')
        r['acoes'] = json.loads(r['acoes'] or '{}')
    return lista


def regra(conn, regra_id):
    return next((r for r in regras(conn) if r['id'] == regra_id), None)


def inserir_regra(conn, nome, condicoes, acoes, ordem, quem):
    return conn.execute('INSERT INTO regras (nome, condicoes, acoes, ordem, criado_em, criado_por) '
                        'VALUES (?, ?, ?, ?, ?, ?)', (nome, json.dumps(condicoes, ensure_ascii=False),
                                                      json.dumps(acoes, ensure_ascii=False), ordem, agora(), quem)).lastrowid


def atualizar_regra(conn, regra_id, nome, condicoes, acoes, ordem):
    conn.execute('UPDATE regras SET nome = ?, condicoes = ?, acoes = ?, ordem = ?, atualizado_em = ? WHERE id = ?',
                 (nome, json.dumps(condicoes, ensure_ascii=False), json.dumps(acoes, ensure_ascii=False), ordem, agora(),
                  regra_id))


def ativar_regra(conn, regra_id, ativo):
    conn.execute('UPDATE regras SET ativo = ?, atualizado_em = ? WHERE id = ?', (1 if ativo else 0, agora(), regra_id))


def excluir_regra(conn, regra_id):
    conn.execute('UPDATE regras SET excluido_em = ?, ativo = 0 WHERE id = ?', (agora(), regra_id))


def ja_executou(conn, regra_id, chamado_id):
    return conn.execute('SELECT 1 FROM regra_execucoes WHERE regra_id = ? AND chamado_id = ?',
                        (regra_id, chamado_id)).fetchone() is not None


def registrar_execucao(conn, regra_id, chamado_id, resumo, motivo):
    conn.execute('INSERT OR IGNORE INTO regra_execucoes (regra_id, chamado_id, quando, resumo, motivo) '
                 'VALUES (?, ?, ?, ?, ?)', (regra_id, chamado_id, agora(), resumo, motivo))


def execucoes(conn, chamado_id):
    return [dict(r) for r in conn.execute(
        'SELECT x.*, r.nome FROM regra_execucoes x JOIN regras r ON r.id = x.regra_id WHERE x.chamado_id = ? '
        'ORDER BY x.id', (chamado_id,))]


# ---------------------------------------------------------------- atualização ao vivo e tarefas

def ultimo_evento(conn):
    return conn.execute('SELECT COALESCE(MAX(id), 0) FROM eventos_ti').fetchone()[0]


def eventos_depois(conn, ultimo, limite=200):
    return [dict(r) for r in conn.execute('SELECT * FROM eventos_ti WHERE id > ? ORDER BY id LIMIT ?',
                                          (ultimo, limite))]


def limpar_eventos(conn, dias=2):
    conn.execute('DELETE FROM eventos_ti WHERE quando < ?', (ha(dias),))


def reservar_tarefa(conn, nome, intervalo_min):
    """True se a tarefa pode rodar agora (e marca o horário). Chamar com a trava de escrita (BEGIN IMMEDIATE)."""
    r = conn.execute('SELECT ultima FROM tarefas_execucao WHERE nome = ?', (nome,)).fetchone()
    if r and r[0] > ha(minutos=intervalo_min):
        return False
    conn.execute('INSERT INTO tarefas_execucao (nome, ultima) VALUES (?, ?) '
                 'ON CONFLICT (nome) DO UPDATE SET ultima = excluded.ultima', (nome, agora()))
    return True
