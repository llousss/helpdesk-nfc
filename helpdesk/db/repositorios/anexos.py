"""Consultas de anexos (arquivos em uploads/). Anexo excluído, ou de chamado excluído, não é servido."""
from ...datas import agora


def do_chamado(conn, chamado_id):
    return conn.execute('SELECT a.* FROM anexos a JOIN chamados c ON c.id = a.chamado_id '
                        'WHERE a.chamado_id = ? AND a.excluido_em IS NULL AND c.excluido_em IS NULL '
                        'ORDER BY a.tipo, a.id', (chamado_id,)).fetchall()


def por_arquivo(conn, arquivo):
    """Anexo vivo (e de chamado vivo) com esse nome de arquivo, ou None."""
    return conn.execute('SELECT a.* FROM anexos a JOIN chamados c ON c.id = a.chamado_id '
                        'WHERE a.arquivo = ? AND a.excluido_em IS NULL AND c.excluido_em IS NULL '
                        'LIMIT 1', (arquivo,)).fetchone()


def obter(conn, anexo_id):
    return conn.execute('SELECT * FROM anexos WHERE id = ?', (anexo_id,)).fetchone()


def marcar_excluido(conn, anexo_id, quem):
    return conn.execute('UPDATE anexos SET excluido_em = ?, excluido_por = ? WHERE id = ? AND excluido_em IS NULL',
                        (agora(), quem, anexo_id)).rowcount
