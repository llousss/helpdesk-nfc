"""Tabela `config_versoes` (histórico das Configurações) e as fotos das seções que vivem em tabelas próprias
(feriados, sla_politicas). Regras em servicos/configuracoes.py."""
import json

COLUNAS = ('id', 'secao', 'valor', 'quando', 'por', 'acao', 'restaurada_de')


def _dict(r):
    d = dict(r)
    d['valor'] = json.loads(d['valor'])
    return d


def inserir(conn, secao, valor, quando, por, acao, restaurada_de=None):
    return conn.execute('INSERT INTO config_versoes (secao, valor, quando, por, acao, restaurada_de) '
                        'VALUES (?, ?, ?, ?, ?, ?)',
                        (secao, json.dumps(valor, ensure_ascii=False, sort_keys=True), quando, por, acao,
                         restaurada_de)).lastrowid


def existe(conn, secao):
    return conn.execute('SELECT 1 FROM config_versoes WHERE secao = ? LIMIT 1', (secao,)).fetchone() is not None


def da_secao(conn, secao, limite=100):
    return [_dict(r) for r in conn.execute(
        f'SELECT {", ".join(COLUNAS)} FROM config_versoes WHERE secao = ? ORDER BY id DESC LIMIT ?', (secao, limite))]


def obter(conn, versao_id):
    r = conn.execute(f'SELECT {", ".join(COLUNAS)} FROM config_versoes WHERE id = ?', (versao_id,)).fetchone()
    return _dict(r) if r else None


def ultima_id(conn):
    """Maior id do histórico: muda a cada gravação (checagem barata para recarregar o que fica em memória)."""
    return conn.execute('SELECT COALESCE(MAX(id), 0) FROM config_versoes').fetchone()[0]


# ---------------------------------------------------------------- fotos de seções em tabela própria

def foto_feriados(conn):
    return [{'data': r[0], 'nome': r[1]} for r in conn.execute('SELECT data, nome FROM feriados ORDER BY data')]


def trocar_feriados(conn, lista):
    conn.execute('DELETE FROM feriados')
    conn.executemany('INSERT INTO feriados (data, nome) VALUES (?, ?)', [(f['data'], f['nome']) for f in lista])


def foto_sla(conn):
    return [dict(r) for r in conn.execute(
        'SELECT prioridade, categoria, resposta_min, resolucao_min FROM sla_politicas ORDER BY prioridade, categoria')]


def trocar_sla(conn, lista):
    conn.execute('DELETE FROM sla_politicas')
    conn.executemany('INSERT INTO sla_politicas (prioridade, categoria, resposta_min, resolucao_min) '
                     'VALUES (?, ?, ?, ?)',
                     [(p['prioridade'], p['categoria'], p['resposta_min'], p['resolucao_min']) for p in lista])
