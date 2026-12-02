"""Consultas da LGPD: dados de uma pessoa (pelo e-mail) e anonimização. Regras em servicos/privacidade.py.

Onde há dado pessoal de colaborador no banco (migrações 0001–0009):
- chamados.nome / chamados.email (quem abriu); chamado_mais_um.nome / .email (+1);
- mensagens.autor / .autor_id (mensagens do colaborador na conversa);
- colaboradores (conta do portal: nome, setor, telefone, preferências, último acesso);
- codigos_acesso (e-mail + IP dos pedidos de código), leituras (e-mail), artigo_votos.eleitor (e-mail);
- auditoria.usuario/ip (somente-inclusão: não muda; ver docs/decisoes/0010).
Textos livres (descrição, conversa, solução, comentário da avaliação) podem citar dados pessoais: ficam.
"""
ANONIMO = 'Anonimizado'

CAMPOS_CHAMADO = ('id', 'data_hora', 'status', 'categoria', 'problema', 'descricao', 'nome', 'email',
                  'equipamento_codigo', 'origem', 'solucao', 'data_inicio', 'data_conclusao', 'fechado_em',
                  'avaliacao', 'avaliacao_comentario', 'avaliado_em', 'reaberturas', 'excluido_em')


def chamados(conn, email):
    return [dict(r) for r in conn.execute(
        f'SELECT {", ".join(CAMPOS_CHAMADO)} FROM chamados WHERE lower(email) = ? ORDER BY id', (email,))]


def mensagens(conn, ids):
    if not ids:
        return []
    return [dict(r) for r in conn.execute(
        f"SELECT chamado_id, tipo, autor, texto, criado_em FROM mensagens WHERE tipo <> 'nota' AND excluido_em IS NULL "
        f"AND chamado_id IN ({','.join('?' * len(ids))}) ORDER BY id", ids)]


def anexos(conn, ids):
    if not ids:
        return []
    return [dict(r) for r in conn.execute(
        f'SELECT chamado_id, nome_original, tipo, tamanho, criado_em FROM anexos WHERE interno = 0 '
        f'AND excluido_em IS NULL AND chamado_id IN ({",".join("?" * len(ids))}) ORDER BY id', ids)]


def mais_um(conn, email):
    return [dict(r) for r in conn.execute(
        'SELECT m.chamado_id, m.nome, m.email, m.data_hora, c.problema FROM chamado_mais_um m '
        'LEFT JOIN chamados c ON c.id = m.chamado_id WHERE lower(m.email) = ? ORDER BY m.id', (email,))]


def conta(conn, email):
    r = conn.execute('SELECT email, nome, setor, telefone, ativo, notif_email, notif_wpp, criado_em, ultimo_acesso '
                     'FROM colaboradores WHERE email = ?', (email,)).fetchone()
    return dict(r) if r else None


def codigos(conn, email):
    return [dict(r) for r in conn.execute(
        'SELECT criado_em, ip, usado FROM codigos_acesso WHERE email = ? ORDER BY id', (email,))]


def votos(conn, email):
    return conn.execute('SELECT COUNT(*) FROM artigo_votos WHERE eleitor = ?', (email,)).fetchone()[0]


def auditoria(conn, email):
    return [dict(r) for r in conn.execute(
        'SELECT quando, acao, ip, alvo_tipo, alvo_id FROM auditoria WHERE usuario = ? ORDER BY id', (email,))]


# ---------------------------------------------------------------- anonimização

def anonimizar_pessoa(conn, email, marcador_voto, quando):
    """Tudo o que liga o e-mail à pessoa. Devolve contagens."""
    n = {}
    n['chamados'] = conn.execute('UPDATE chamados SET nome = ?, email = ?, anonimizado_em = ? WHERE lower(email) = ?',
                                 (ANONIMO, '', quando, email)).rowcount
    n['mais_um'] = conn.execute('UPDATE chamado_mais_um SET nome = ?, email = NULL WHERE lower(email) = ?',
                                (ANONIMO, email)).rowcount
    n['mensagens'] = conn.execute("UPDATE mensagens SET autor = ?, autor_id = NULL WHERE lower(autor_id) = ? "
                                  "AND tipo = 'colaborador'", (ANONIMO, email)).rowcount
    tel = conn.execute('SELECT telefone FROM colaboradores WHERE email = ?', (email,)).fetchone()
    digitos = ''.join(ch for ch in ((tel[0] if tel else '') or '') if ch.isdigit())
    destinos = [email] + ([digitos, '55' + digitos] if digitos else [])
    n['notificacoes'] = conn.execute(f'DELETE FROM notificacoes WHERE destino IN ({",".join("?" * len(destinos))})',
                                     destinos).rowcount  # fase 07: fila (e-mail/WhatsApp) e sino
    conn.execute('DELETE FROM notificacoes_internas WHERE para = ?', ('colab:' + email,))
    n['conta'] = conn.execute('DELETE FROM colaboradores WHERE email = ?', (email,)).rowcount
    conn.execute('DELETE FROM codigos_acesso WHERE email = ?', (email,))
    conn.execute('DELETE FROM leituras WHERE email = ?', (email,))
    conn.execute('UPDATE artigo_votos SET eleitor = ? || artigo_id WHERE eleitor = ?', (marcador_voto, email))
    return n


def vencidos_para_retencao(conn, antes_de, limite=500):
    """Chamados encerrados (ou excluídos) antes de `antes_de` que ainda têm dados pessoais."""
    return [r[0] for r in conn.execute(
        "SELECT id FROM chamados WHERE anonimizado_em IS NULL AND ("
        "(status = 'Concluído' AND COALESCE(fechado_em, data_conclusao, data_hora) < ?) "
        "OR (excluido_em IS NOT NULL AND excluido_em < ?)) ORDER BY id LIMIT ?", (antes_de, antes_de, limite))]


def anonimizar_chamados(conn, ids, quando):
    if not ids:
        return 0
    marcas = ','.join('?' * len(ids))
    conn.execute(f'UPDATE chamados SET nome = ?, email = ?, anonimizado_em = ? WHERE id IN ({marcas})',
                 (ANONIMO, '', quando, *ids))
    conn.execute(f'UPDATE chamado_mais_um SET nome = ?, email = NULL WHERE chamado_id IN ({marcas})', (ANONIMO, *ids))
    conn.execute(f"UPDATE mensagens SET autor = ?, autor_id = NULL WHERE tipo = 'colaborador' "
                 f"AND chamado_id IN ({marcas})", (ANONIMO, *ids))
    conn.execute(f'DELETE FROM leituras WHERE chamado_id IN ({marcas})', ids)
    conn.execute(f"DELETE FROM notificacoes WHERE chamado_id IN ({marcas})", ids)  # fase 07
    conn.execute(f"DELETE FROM notificacoes_internas WHERE chamado_id IN ({marcas})", ids)
    return len(ids)
