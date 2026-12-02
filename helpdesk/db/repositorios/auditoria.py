"""Tabela `auditoria` (somente-inclusão). O cálculo do hash e as regras ficam em servicos/auditoria.py."""
COLUNAS = ('id', 'quando', 'usuario', 'papel', 'ip', 'acao', 'alvo_tipo', 'alvo_id', 'antes', 'depois',
           'hash_anterior', 'hash')


def ultima(conn):
    return conn.execute('SELECT id, hash FROM auditoria ORDER BY id DESC LIMIT 1').fetchone()


def sequencia(conn):
    """Maior id já entregue pelo AUTOINCREMENT (continua valendo mesmo se a última linha for apagada)."""
    r = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'auditoria'").fetchone()
    return r[0] if r else 0


def inserir(conn, linha):
    conn.execute(f'INSERT INTO auditoria ({", ".join(COLUNAS)}) VALUES ({", ".join("?" * len(COLUNAS))})',
                 [linha[c] for c in COLUNAS])


def todas(conn):
    return conn.execute(f'SELECT {", ".join(COLUNAS)} FROM auditoria ORDER BY id')


def do_alvo(conn, alvo_tipo, alvo_id):
    return conn.execute(f'SELECT {", ".join(COLUNAS)} FROM auditoria WHERE alvo_tipo = ? AND alvo_id = ? ORDER BY id',
                        (alvo_tipo, str(alvo_id))).fetchall()


# ---------------------------------------------------------------- consulta (tela da auditoria, fase 04)

def _like(texto):
    """Prefixo para LIKE com os curingas do próprio texto escapados."""
    return texto.replace('!', '!!').replace('%', '!%').replace('_', '!_') + '%'


def _onde(filtros):
    """WHERE parametrizado a partir dos filtros já validados no serviço (chaves fixas)."""
    partes, valores = [], []
    if filtros.get('usuario'):
        partes.append("(usuario LIKE ? ESCAPE '!' OR usuario = ?)")
        valores += [_like(filtros['usuario']), filtros['usuario']]
    if filtros.get('acao'):
        partes.append("acao LIKE ? ESCAPE '!'")
        valores.append(_like(filtros['acao']))
    if filtros.get('alvo_tipo'):
        partes.append('alvo_tipo = ?')
        valores.append(filtros['alvo_tipo'])
    if filtros.get('alvo_id'):
        partes.append('alvo_id = ?')
        valores.append(filtros['alvo_id'])
    if filtros.get('de_utc'):
        partes.append('quando >= ?')
        valores.append(filtros['de_utc'])
    if filtros.get('ate_utc'):
        partes.append('quando < ?')
        valores.append(filtros['ate_utc'])
    if filtros.get('desde_id'):
        partes.append('id >= ?')
        valores.append(filtros['desde_id'])
    return (' WHERE ' + ' AND '.join(partes)) if partes else '', valores


def buscar(conn, filtros, limite, deslocamento=0):
    onde, valores = _onde(filtros)
    total = conn.execute(f'SELECT COUNT(*) FROM auditoria{onde}', valores).fetchone()[0]
    linhas = conn.execute(f'SELECT {", ".join(COLUNAS)} FROM auditoria{onde} ORDER BY id DESC LIMIT ? OFFSET ?',
                          (*valores, limite, deslocamento)).fetchall()
    return [dict(r) for r in linhas], total


def acoes(conn):
    return [r[0] for r in conn.execute('SELECT DISTINCT acao FROM auditoria ORDER BY acao')]


def tipos_alvo(conn):
    return [r[0] for r in conn.execute('SELECT DISTINCT alvo_tipo FROM auditoria WHERE alvo_tipo IS NOT NULL '
                                       'ORDER BY alvo_tipo')]


def contar(conn):
    return conn.execute('SELECT COUNT(*) FROM auditoria').fetchone()[0]
