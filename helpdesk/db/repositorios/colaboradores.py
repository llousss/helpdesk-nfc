"""Tabelas `colaboradores` (conta por e-mail) e `codigos_acesso` (código de 6 dígitos, só o HMAC)."""
from ...datas import agora
from .. import placeholders

CAMPOS_EDITAVEIS = {'nome', 'setor', 'confirmado', 'notif_email', 'notif_wpp', 'telefone', 'ultimo_acesso', 'ativo'}


def obter(conn, email):
    return conn.execute('SELECT * FROM colaboradores WHERE email = ?', ((email or '').lower(),)).fetchone()


def inserir(conn, email, nome):
    conn.execute('INSERT INTO colaboradores (email, nome, criado_em) VALUES (?, ?, ?)', (email.lower(), nome, agora()))


def atualizar(conn, email, campos):
    if not campos or set(campos) - CAMPOS_EDITAVEIS:
        raise ValueError(f'Colunas inválidas: {set(campos) - CAMPOS_EDITAVEIS}')
    sets = ', '.join(f'{c} = ?' for c in campos)  # nomes validados acima
    conn.execute(f'UPDATE colaboradores SET {sets} WHERE email = ?', (*campos.values(), email.lower()))


def nova_versao(conn, email):
    conn.execute('UPDATE colaboradores SET versao = versao + 1 WHERE email = ?', (email.lower(),))


def sem_avisos_por_email(conn, emails):
    """Dos e-mails dados, os que desligaram os avisos de chamado por e-mail nas Preferências."""
    emails = sorted({(e or '').strip().lower() for e in emails if e})
    if not emails:
        return set()
    return {r[0] for r in conn.execute(
        f'SELECT email FROM colaboradores WHERE notif_email = 0 AND email IN ({placeholders(len(emails))})', emails)}


def existentes(conn, emails):
    """Dos e-mails dados, os que têm conta ativa no portal."""
    emails = sorted({(e or '').strip().lower() for e in emails if e})
    if not emails:
        return set()
    return {r[0] for r in conn.execute(
        f'SELECT email FROM colaboradores WHERE ativo = 1 AND email IN ({placeholders(len(emails))})', emails)}


# ---------------------------------------------------------------- códigos de acesso

def ultimo_pedido(conn, email):
    return conn.execute('SELECT MAX(criado_em) FROM codigos_acesso WHERE email = ?', (email,)).fetchone()[0]


def pedidos_desde(conn, campo, valor, desde):
    coluna = {'email': 'email', 'ip': 'ip'}[campo]
    return conn.execute(f'SELECT COUNT(*) FROM codigos_acesso WHERE {coluna} = ? AND criado_em >= ?',
                        (valor, desde)).fetchone()[0]


def novo_codigo(conn, email, hash_codigo, ip, criado_em, expira_em):
    conn.execute('UPDATE codigos_acesso SET usado = 1 WHERE email = ? AND usado = 0', (email,))
    conn.execute('INSERT INTO codigos_acesso (email, hash, ip, criado_em, expira_em) VALUES (?, ?, ?, ?, ?)',
                 (email, hash_codigo, ip, criado_em, expira_em))


def codigo_vigente(conn, email):
    return conn.execute('SELECT * FROM codigos_acesso WHERE email = ? AND usado = 0 ORDER BY id DESC LIMIT 1',
                        (email,)).fetchone()


def marcar_usado(conn, codigo_id):
    conn.execute('UPDATE codigos_acesso SET usado = 1 WHERE id = ?', (codigo_id,))


def somar_tentativa(conn, codigo_id):
    conn.execute('UPDATE codigos_acesso SET tentativas = tentativas + 1 WHERE id = ?', (codigo_id,))


def descartar_pendentes(conn, email):
    conn.execute('DELETE FROM codigos_acesso WHERE email = ? AND usado = 0', (email,))


def limpar_antigos(conn, antes_de):
    conn.execute('DELETE FROM codigos_acesso WHERE criado_em < ?', (antes_de,))
