"""Tabelas da central de notificações (fase 07): fila de envio (`notificacoes`), deduplicação e sino (`internas`)."""
import json

from ...datas import agora

# ---------------------------------------------------------------- fila (e-mail e WhatsApp)


def inserir(conn, canal, destino, chamado_id, chave_grupo, parte, marca, urgente, liberar_em, limite_grupo):
    cur = conn.execute(
        'INSERT INTO notificacoes (canal, destino, chamado_id, chave_grupo, partes, marca, urgente, liberar_em, '
        'limite_grupo, criado_em) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        (canal, destino, chamado_id, chave_grupo, json.dumps([parte], ensure_ascii=False), marca, 1 if urgente else 0,
         liberar_em, limite_grupo, agora()))
    return cur.lastrowid


def grupo_aberto(conn, chave_grupo):
    """Mensagem ainda na fila (nem tentou enviar) do mesmo canal/destino/chamado: a próxima parte entra nela."""
    return conn.execute("SELECT * FROM notificacoes WHERE chave_grupo = ? AND estado = 'pendente' AND tentativas = 0 "
                        'ORDER BY id DESC LIMIT 1', (chave_grupo,)).fetchone()


def juntar(conn, notif_id, partes, liberar_em, urgente):
    conn.execute('UPDATE notificacoes SET partes = ?, liberar_em = ?, urgente = MAX(urgente, ?) WHERE id = ?',
                 (json.dumps(partes, ensure_ascii=False), liberar_em, 1 if urgente else 0, notif_id))


def dedup_novo(conn, hash_, desde, quando=None):
    """True se o hash não foi visto desde `desde` (e registra `quando`, padrão agora)."""
    r = conn.execute('SELECT criado_em FROM notificacoes_dedup WHERE hash = ?', (hash_,)).fetchone()
    if r and r[0] >= desde:
        return False
    conn.execute('INSERT INTO notificacoes_dedup (hash, criado_em) VALUES (?, ?) '
                 'ON CONFLICT (hash) DO UPDATE SET criado_em = excluded.criado_em', (hash_, quando or agora()))
    return True


def vencidas(conn, ate, limite=50):
    return conn.execute("SELECT * FROM notificacoes WHERE estado = 'pendente' AND liberar_em <= ? "
                        'ORDER BY urgente DESC, liberar_em, id LIMIT ?', (ate, limite)).fetchall()


def reservar(conn, notif_id):
    """Pega a mensagem para enviar. False se outra instância pegou antes."""
    cur = conn.execute("UPDATE notificacoes SET estado = 'enviando', reservado_em = ? "
                       "WHERE id = ? AND estado = 'pendente'", (agora(), notif_id))
    return cur.rowcount == 1


def terminar(conn, notif_id, estado, erro=None):
    conn.execute('UPDATE notificacoes SET estado = ?, ultimo_erro = ?, enviado_em = ?, tentativas = tentativas + 1, '
                 'reservado_em = NULL WHERE id = ?', (estado, erro, agora(), notif_id))


def redigir(conn, notif_id, partes):
    """Troca as partes já enviadas por uma versão sem segredo (código de acesso, link de convite)."""
    conn.execute('UPDATE notificacoes SET partes = ? WHERE id = ?', (json.dumps(partes, ensure_ascii=False), notif_id))


def reagendar(conn, notif_id, liberar_em, erro):
    conn.execute("UPDATE notificacoes SET estado = 'pendente', tentativas = tentativas + 1, liberar_em = ?, "
                 'ultimo_erro = ?, reservado_em = NULL WHERE id = ?', (liberar_em, erro, notif_id))


def devolver_presas(conn, antes):
    """'enviando' há muito tempo (processo caiu no meio): volta para a fila."""
    return conn.execute("UPDATE notificacoes SET estado = 'pendente', reservado_em = NULL "
                        "WHERE estado = 'enviando' AND reservado_em < ?", (antes,)).rowcount


def cancelar(conn, notif_id):
    return conn.execute("UPDATE notificacoes SET estado = 'cancelado' WHERE id = ? AND estado IN ('pendente', 'falhou')",
                        (notif_id,)).rowcount


def reenviar(conn, notif_id):
    return conn.execute("UPDATE notificacoes SET estado = 'pendente', liberar_em = ?, tentativas = 0 "
                        "WHERE id = ? AND estado = 'falhou'", (agora(), notif_id)).rowcount


def obter(conn, notif_id):
    return conn.execute('SELECT * FROM notificacoes WHERE id = ?', (notif_id,)).fetchone()


def resumo(conn):
    """Números da fila para a saúde: pendentes, falhas, a mais antiga esperando."""
    r = conn.execute(
        "SELECT SUM(estado IN ('pendente', 'enviando')), SUM(estado = 'falhou'), "
        "MIN(CASE WHEN estado IN ('pendente', 'enviando') THEN liberar_em END), "
        "SUM(estado IN ('enviado', 'registrado') AND enviado_em >= datetime('now', '-1 day')) FROM notificacoes"
    ).fetchone()
    return {'pendentes': r[0] or 0, 'falhas': r[1] or 0, 'mais_antiga': r[2], 'enviadas_24h': r[3] or 0}


def recentes(conn, limite=100, estado=None):
    if estado:
        return conn.execute('SELECT * FROM notificacoes WHERE estado = ? ORDER BY id DESC LIMIT ?',
                            (estado, limite)).fetchall()
    return conn.execute('SELECT * FROM notificacoes ORDER BY id DESC LIMIT ?', (limite,)).fetchall()


def limpar(conn, antes_fila, antes_dedup, antes_internas):
    conn.execute("DELETE FROM notificacoes WHERE estado IN ('enviado', 'registrado', 'cancelado') AND criado_em < ?",
                 (antes_fila,))
    conn.execute('DELETE FROM notificacoes_dedup WHERE criado_em < ?', (antes_dedup,))
    conn.execute('DELETE FROM notificacoes_internas WHERE lido_em IS NOT NULL AND atualizado_em < ?',
                 (antes_internas,))


# ---------------------------------------------------------------- sino (canal interno)

def interna_somar_ou_inserir(conn, para, chamado_id, evento, titulo, texto, link, janela_desde):
    """Novidade não lida do mesmo chamado nos últimos minutos: soma nela (agrupamento). Senão, cria."""
    agora_ = agora()
    if chamado_id is not None:
        r = conn.execute('SELECT id FROM notificacoes_internas WHERE para = ? AND chamado_id = ? AND lido_em IS NULL '
                         'AND atualizado_em >= ? ORDER BY id DESC LIMIT 1', (para, chamado_id, janela_desde)).fetchone()
        if r:
            conn.execute('UPDATE notificacoes_internas SET vezes = vezes + 1, evento = ?, titulo = ?, texto = ?, '
                         'link = ?, atualizado_em = ? WHERE id = ?', (evento, titulo, texto, link, agora_, r[0]))
            return r[0]
    cur = conn.execute('INSERT INTO notificacoes_internas (para, chamado_id, evento, titulo, texto, link, criado_em, '
                       'atualizado_em) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                       (para, chamado_id, evento, titulo, texto, link, agora_, agora_))
    return cur.lastrowid


def internas(conn, para, limite=50):
    return conn.execute('SELECT * FROM notificacoes_internas WHERE para = ? ORDER BY atualizado_em DESC, id DESC '
                        'LIMIT ?', (para, limite)).fetchall()


def internas_nao_lidas(conn, para):
    return conn.execute('SELECT COUNT(*) FROM notificacoes_internas WHERE para = ? AND lido_em IS NULL',
                        (para,)).fetchone()[0]


def interna(conn, para, interna_id):
    return conn.execute('SELECT * FROM notificacoes_internas WHERE para = ? AND id = ?', (para, interna_id)).fetchone()


def marcar_lidas(conn, para, interna_id=None):
    if interna_id is None:
        conn.execute('UPDATE notificacoes_internas SET lido_em = ? WHERE para = ? AND lido_em IS NULL', (agora(), para))
    else:
        conn.execute('UPDATE notificacoes_internas SET lido_em = ? WHERE para = ? AND id = ? AND lido_em IS NULL',
                     (agora(), para, interna_id))


# ---------------------------------------------------------------- preferências

def prefs_colaboradores(conn, emails):
    """{email: linha (notif_email, notif_wpp, telefone, notif_prefs, ativo)} dos e-mails com conta no portal."""
    from .. import placeholders
    emails = sorted({(e or '').strip().lower() for e in emails if e})
    if not emails:
        return {}
    return {r['email']: r for r in conn.execute(
        'SELECT email, nome, notif_email, notif_wpp, telefone, notif_prefs, ativo FROM colaboradores '
        f'WHERE email IN ({placeholders(len(emails))})', emails)}


def salvar_prefs_colaborador(conn, email, prefs_json):
    conn.execute('UPDATE colaboradores SET notif_prefs = ? WHERE email = ?', (prefs_json, email.lower()))


def usuarios_ti(conn):
    """Contas ativas do TI (técnico e admin) com as preferências."""
    return conn.execute("SELECT login, nome, email, perfil, notif_prefs FROM usuarios WHERE ativo = 1 "
                        "AND perfil IN ('tecnico', 'admin')").fetchall()


def prefs_usuario(conn, login):
    r = conn.execute('SELECT notif_prefs FROM usuarios WHERE login = ?', (login,)).fetchone()
    return r[0] if r else None


def salvar_prefs_usuario(conn, login, prefs_json):
    conn.execute('UPDATE usuarios SET notif_prefs = ? WHERE login = ?', (prefs_json, login))
