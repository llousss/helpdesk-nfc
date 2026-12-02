"""Consultas da tabela `usuarios` (contas da equipe de TI). Regras e validação ficam em servicos/contas.py."""
COLUNAS_PUBLICAS = ('login', 'nome', 'perfil', 'versao', 'criado_em', 'alterado_em', 'ultimo_login', 'email',
                    'totp_ativado_em', 'senha_alterada_em', 'convite_ate', 'desativado_em')


def obter(conn, login):
    return conn.execute('SELECT * FROM usuarios WHERE login = ?', (login,)).fetchone()


def listar(conn):
    return conn.execute('SELECT * FROM usuarios ORDER BY ativo DESC, nome').fetchall()


def existe_algum(conn):
    return conn.execute('SELECT 1 FROM usuarios LIMIT 1').fetchone() is not None


def admins_ativos(conn, exceto=None):
    return conn.execute("SELECT COUNT(*) FROM usuarios WHERE perfil = 'admin' AND ativo = 1 AND login != ?",
                        (exceto or '',)).fetchone()[0]


def inserir(conn, login, nome, hash_senha, perfil, versao, criado_em, ultimo_login=None, email=None,
            convite_hash=None, convite_ate=None):
    conn.execute('INSERT INTO usuarios (login, nome, hash, perfil, ativo, versao, criado_em, ultimo_login, email, '
                 'senha_alterada_em, convite_hash, convite_ate) VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?)',
                 (login, nome, hash_senha, perfil, versao, criado_em, ultimo_login, email,
                  None if convite_hash else criado_em, convite_hash, convite_ate))


def por_convite(conn, convite_hash):
    return conn.execute('SELECT * FROM usuarios WHERE convite_hash = ?', (convite_hash,)).fetchone()


def atualizar(conn, login, campos):
    """campos: dict coluna -> valor (colunas fixas, validadas no serviço). 'versao' = None incrementa."""
    permitidas = {'nome', 'hash', 'perfil', 'ativo', 'versao', 'alterado_em', 'ultimo_login', 'email', 'totp_segredo',
                  'totp_pendente', 'totp_ativado_em', 'totp_ultimo_passo', 'senha_alterada_em', 'convite_hash',
                  'convite_ate', 'desativado_em'}
    if not campos or set(campos) - permitidas:
        raise ValueError(f'Colunas inválidas: {set(campos) - permitidas}')
    sets, valores = [], []
    for coluna, valor in campos.items():
        if coluna == 'versao' and valor is None:
            sets.append('versao = versao + 1')
        else:
            sets.append(f'{coluna} = ?')
            valores.append(valor)
    conn.execute(f'UPDATE usuarios SET {", ".join(sets)} WHERE login = ?', (*valores, login))


def remover(conn, login):
    conn.execute('DELETE FROM usuarios WHERE login = ?', (login,))


# ---------------------------------------------------------------- códigos de recuperação do TOTP

def trocar_codigos(conn, login, hashes, quando):
    conn.execute('DELETE FROM codigos_recuperacao WHERE login = ?', (login,))
    conn.executemany('INSERT INTO codigos_recuperacao (login, hash, criado_em) VALUES (?, ?, ?)',
                     [(login, h, quando) for h in hashes])


def usar_codigo(conn, login, hash_codigo, quando):
    """Marca o código como usado; True se ele existia, era desse login e ainda não tinha sido usado."""
    return conn.execute('UPDATE codigos_recuperacao SET usado_em = ? WHERE login = ? AND hash = ? AND usado_em IS NULL',
                        (quando, login, hash_codigo)).rowcount == 1


def codigos_restantes(conn, login):
    return conn.execute('SELECT COUNT(*) FROM codigos_recuperacao WHERE login = ? AND usado_em IS NULL',
                        (login,)).fetchone()[0]


def apagar_codigos(conn, login):
    conn.execute('DELETE FROM codigos_recuperacao WHERE login = ?', (login,))


# ---------------------------------------------------------------- chamados sob responsabilidade (tela Equipe)

def abertos_por_responsavel(conn, abertos):
    return dict(conn.execute(
        f'SELECT responsavel, COUNT(*) FROM chamados WHERE responsavel IS NOT NULL AND excluido_em IS NULL '
        f'AND status IN ({",".join("?" * len(abertos))}) GROUP BY responsavel', tuple(abertos)).fetchall())


def transferir_abertos(conn, de_login, para_login, abertos):
    """Passa os chamados abertos de `de_login` para `para_login` (None = sem responsável). Devolve os ids."""
    ids = [r[0] for r in conn.execute(
        f'SELECT id FROM chamados WHERE responsavel = ? AND excluido_em IS NULL AND status IN '
        f'({",".join("?" * len(abertos))})', (de_login, *abertos))]
    if ids:
        conn.execute(f'UPDATE chamados SET responsavel = ? WHERE id IN ({",".join("?" * len(ids))})',
                     (para_login, *ids))
    return ids
