"""Tabelas `sessoes` (sessões do TI no servidor) e `bloqueios` (tentativas de login). Regras em servicos/."""


def inserir(conn, token_hash, login, versao, criada_em, expira_em, ip, navegador, mfa_em):
    cur = conn.execute('INSERT INTO sessoes (token_hash, login, versao, criada_em, ultimo_uso, expira_em, ip, navegador, '
                       'mfa_em) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                       (token_hash, login, versao, criada_em, criada_em, expira_em, ip, navegador, mfa_em))
    return cur.lastrowid


def por_token(conn, token_hash):
    return conn.execute('SELECT * FROM sessoes WHERE token_hash = ?', (token_hash,)).fetchone()


def obter(conn, sessao_id):
    return conn.execute('SELECT * FROM sessoes WHERE id = ?', (sessao_id,)).fetchone()


def atualizar(conn, sessao_id, campos):
    permitidas = {'ultimo_uso', 'mfa_em', 'reauth_ate', 'versao'}
    if not campos or set(campos) - permitidas:
        raise ValueError(f'Colunas inválidas: {set(campos) - permitidas}')
    sets = ', '.join(f'{c} = ?' for c in campos)
    conn.execute(f'UPDATE sessoes SET {sets} WHERE id = ?', (*campos.values(), sessao_id))


def encerrar(conn, sessao_id, quando, por, motivo):
    return conn.execute('UPDATE sessoes SET encerrada_em = ?, encerrada_por = ?, motivo = ? '
                        'WHERE id = ? AND encerrada_em IS NULL', (quando, por, motivo, sessao_id)).rowcount


def encerrar_do_login(conn, login, quando, por, motivo, exceto=None):
    return conn.execute('UPDATE sessoes SET encerrada_em = ?, encerrada_por = ?, motivo = ? '
                        'WHERE login = ? AND encerrada_em IS NULL AND id != ?',
                        (quando, por, motivo, login, exceto or 0)).rowcount


def ativas(conn, login, limite_uso, agora):
    """Sessões abertas: não encerradas, dentro do prazo, usadas depois de `limite_uso` e da versão atual da conta."""
    return [dict(r) for r in conn.execute(
        'SELECT s.* FROM sessoes s JOIN usuarios u ON u.login = s.login AND u.versao = s.versao AND u.ativo = 1 '
        'WHERE s.login = ? AND s.encerrada_em IS NULL AND s.expira_em > ? AND s.ultimo_uso > ? '
        'ORDER BY s.ultimo_uso DESC', (login, agora, limite_uso))]


def contar_ativas(conn, limite_uso, agora):
    return {r[0]: r[1] for r in conn.execute(
        'SELECT s.login, COUNT(*) FROM sessoes s JOIN usuarios u ON u.login = s.login AND u.versao = s.versao '
        'WHERE s.encerrada_em IS NULL AND s.expira_em > ? AND s.ultimo_uso > ? GROUP BY s.login', (agora, limite_uso))}


def ja_usou(conn, login, ip, navegador, desde, exceto):
    """O login já teve sessão deste IP com este navegador desde `desde`? (aviso de login novo de administrador)"""
    return conn.execute('SELECT 1 FROM sessoes WHERE login = ? AND ip IS ? AND navegador = ? AND criada_em >= ? '
                        'AND id != ? LIMIT 1', (login, ip, navegador, desde, exceto)).fetchone() is not None


def limpar_antigas(conn, antes_de):
    """Apaga sessões encerradas/expiradas há muito tempo (a auditoria guarda os logins)."""
    return conn.execute('DELETE FROM sessoes WHERE (encerrada_em IS NOT NULL AND encerrada_em < ?) '
                        'OR expira_em < ? OR ultimo_uso < ?', (antes_de, antes_de, antes_de)).rowcount


# ---------------------------------------------------------------- bloqueios

def bloqueio(conn, chave):
    return conn.execute('SELECT * FROM bloqueios WHERE chave = ?', (chave,)).fetchone()


def salvar_bloqueio(conn, chave, falhas, ultima_falha, bloqueado_ate):
    conn.execute('INSERT INTO bloqueios (chave, falhas, ultima_falha, bloqueado_ate) VALUES (?, ?, ?, ?) '
                 'ON CONFLICT (chave) DO UPDATE SET falhas = excluded.falhas, ultima_falha = excluded.ultima_falha, '
                 'bloqueado_ate = excluded.bloqueado_ate', (chave, falhas, ultima_falha, bloqueado_ate))


def apagar_bloqueio(conn, chave):
    conn.execute('DELETE FROM bloqueios WHERE chave = ?', (chave,))


def limpar_bloqueios(conn, antes_de):
    return conn.execute('DELETE FROM bloqueios WHERE ultima_falha < ? AND (bloqueado_ate IS NULL OR bloqueado_ate < ?)',
                        (antes_de, antes_de)).rowcount
