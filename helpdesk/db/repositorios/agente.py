"""Consultas do agente das máquinas (fase 05): registros, dispositivos, nonces, mudanças, alertas, versões."""
import json

from ...datas import agora, ha

# ---------------------------------------------------------------- códigos de registro


def inserir_registro(conn, tipo, codigo_hash, final, rotulo, usos_max, expira_em, quem):
    cur = conn.execute('INSERT INTO agente_registros (tipo, codigo_hash, final, rotulo, usos_max, expira_em, criado_em,'
                       ' criado_por) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                       (tipo, codigo_hash, final, rotulo, usos_max, expira_em, agora(), quem))
    return cur.lastrowid


def registro_por_hash(conn, codigo_hash):
    return conn.execute('SELECT * FROM agente_registros WHERE codigo_hash = ?', (codigo_hash,)).fetchone()


def registro(conn, registro_id):
    return conn.execute('SELECT * FROM agente_registros WHERE id = ?', (registro_id,)).fetchone()


def usar_registro(conn, registro_id):
    """Consome um uso, só se ainda valer (atômico: dois agentes com o mesmo código único não entram os dois)."""
    cur = conn.execute('UPDATE agente_registros SET usos = usos + 1 WHERE id = ? AND usos < usos_max '
                       'AND revogado_em IS NULL AND expira_em > ?', (registro_id, agora()))
    return cur.rowcount == 1


def revogar_registro(conn, registro_id, quem):
    cur = conn.execute('UPDATE agente_registros SET revogado_em = ?, revogado_por = ? WHERE id = ? AND revogado_em '
                       'IS NULL', (agora(), quem, registro_id))
    return cur.rowcount == 1


def registros(conn, limite=50):
    return [dict(r) for r in conn.execute('SELECT * FROM agente_registros ORDER BY id DESC LIMIT ?', (limite,))]


# ---------------------------------------------------------------- dispositivos

def inserir_dispositivo(conn, dispositivo_id, chave_publica, registro_id, hostname, versao, ip):
    conn.execute('INSERT INTO dispositivos (id, chave_publica, registro_id, hostname, versao_agente, ultimo_ip, '
                 'criado_em) VALUES (?, ?, ?, ?, ?, ?, ?)',
                 (dispositivo_id, chave_publica, registro_id, hostname, versao, ip, agora()))


def dispositivo(conn, dispositivo_id):
    return conn.execute('SELECT * FROM dispositivos WHERE id = ?', (dispositivo_id,)).fetchone()


def dispositivo_do_equipamento(conn, codigo):
    return conn.execute('SELECT * FROM dispositivos WHERE equipamento_codigo = ?', (codigo,)).fetchone()


def chave_ja_usada(conn, chave_publica):
    return conn.execute('SELECT 1 FROM dispositivos WHERE chave_publica = ?', (chave_publica,)).fetchone() is not None


def gravar_vida(conn, dispositivo_id, vida, versao, ip, disco_livre_pct):
    conn.execute('UPDATE dispositivos SET ultima_vida = ?, vida = ?, versao_agente = ?, ultimo_ip = ?, '
                 'disco_livre_pct = COALESCE(?, disco_livre_pct) WHERE id = ?',
                 (agora(), json.dumps(vida, ensure_ascii=False), versao, ip, disco_livre_pct, dispositivo_id))


COLUNAS_INVENTARIO = ('hostname', 'serie', 'fabricante', 'modelo', 'so', 'usuario', 'disco_livre_pct', 'antivirus_ok')


def gravar_inventario(conn, dispositivo_id, inventario, colunas, versao, ip):
    sets = ', '.join(f'{c} = ?' for c in COLUNAS_INVENTARIO)  # nomes fixos
    agora_txt = agora()
    conn.execute(f'UPDATE dispositivos SET {sets}, inventario = ?, ultimo_inventario = ?, ultima_vida = ?, '
                 'versao_agente = ?, ultimo_ip = ? WHERE id = ?',
                 [colunas.get(c) for c in COLUNAS_INVENTARIO] +
                 [json.dumps(inventario, ensure_ascii=False), agora_txt, agora_txt, versao, ip, dispositivo_id])


def vincular(conn, dispositivo_id, codigo, quem):
    conn.execute('UPDATE dispositivos SET equipamento_codigo = ?, vinculado_em = ?, vinculado_por = ? WHERE id = ?',
                 (codigo, agora() if codigo else None, quem if codigo else None, dispositivo_id))


def revogar(conn, dispositivo_id, quem):
    cur = conn.execute('UPDATE dispositivos SET revogado_em = ?, revogado_por = ? WHERE id = ? AND revogado_em IS NULL',
                       (agora(), quem, dispositivo_id))
    return cur.rowcount == 1


def listar(conn, busca='', revogados=False):
    sql = ('SELECT d.*, e.nome AS eq_nome, e.setor AS eq_setor, e.tipo AS eq_tipo, '
           '(SELECT COUNT(*) FROM dispositivo_alertas a WHERE a.dispositivo_id = d.id AND a.fechado_em IS NULL) '
           'AS alertas FROM dispositivos d LEFT JOIN equipamentos e ON e.codigo = d.equipamento_codigo WHERE ')
    sql += 'd.revogado_em IS NOT NULL' if revogados else 'd.revogado_em IS NULL'
    args = []
    if busca:
        termo = f'%{busca}%'
        sql += (' AND (d.hostname LIKE ? OR d.serie LIKE ? OR d.usuario LIKE ? OR d.ultimo_ip LIKE ? OR '
                'd.equipamento_codigo LIKE ? OR e.nome LIKE ? OR d.modelo LIKE ?)')
        args += [termo] * 7
    sql += ' ORDER BY d.hostname COLLATE NOCASE'
    return [dict(r) for r in conn.execute(sql, args)]


def ativos(conn):
    return [dict(r) for r in conn.execute('SELECT * FROM dispositivos WHERE revogado_em IS NULL')]


# ---------------------------------------------------------------- nonces (anti-replay)

def usar_nonce(conn, dispositivo_id, nonce):
    """True na primeira vez; False se o nonce já foi usado por este dispositivo."""
    cur = conn.execute('INSERT OR IGNORE INTO agente_nonces (dispositivo_id, nonce, quando) VALUES (?, ?, ?)',
                       (dispositivo_id, nonce, agora()))
    return cur.rowcount == 1


def limpar_nonces(conn, minutos):
    conn.execute('DELETE FROM agente_nonces WHERE quando < ?', (ha(minutos=minutos),))


# ---------------------------------------------------------------- mudanças

def inserir_mudanca(conn, dispositivo_id, campo, de, para, texto):
    conn.execute('INSERT INTO dispositivo_mudancas (dispositivo_id, quando, campo, de, para, texto) '
                 'VALUES (?, ?, ?, ?, ?, ?)', (dispositivo_id, agora(), campo, de, para, texto))


def mudancas(conn, dispositivo_id, limite=100):
    return [dict(r) for r in conn.execute('SELECT * FROM dispositivo_mudancas WHERE dispositivo_id = ? '
                                          'ORDER BY id DESC LIMIT ?', (dispositivo_id, limite))]


# ---------------------------------------------------------------- alertas

def alerta_aberto(conn, dispositivo_id, regra):
    return conn.execute('SELECT * FROM dispositivo_alertas WHERE dispositivo_id = ? AND regra = ? AND fechado_em IS NULL',
                        (dispositivo_id, regra)).fetchone()


def alerta_recente_fechado(conn, dispositivo_id, regra, horas):
    """Alerta da mesma regra fechado há pouco: reabre ele em vez de criar outro (e outro chamado)."""
    return conn.execute('SELECT * FROM dispositivo_alertas WHERE dispositivo_id = ? AND regra = ? AND fechado_em >= ? '
                        'ORDER BY id DESC LIMIT 1', (dispositivo_id, regra, ha(minutos=horas * 60))).fetchone()


def abrir_alerta(conn, dispositivo_id, regra, texto):
    agora_txt = agora()
    cur = conn.execute('INSERT INTO dispositivo_alertas (dispositivo_id, regra, texto, aberto_em, atualizado_em) '
                       'VALUES (?, ?, ?, ?, ?)', (dispositivo_id, regra, texto, agora_txt, agora_txt))
    return cur.lastrowid


def reabrir_alerta(conn, alerta_id, texto):
    conn.execute('UPDATE dispositivo_alertas SET fechado_em = NULL, texto = ?, atualizado_em = ? WHERE id = ?',
                 (texto, agora(), alerta_id))


def atualizar_alerta(conn, alerta_id, texto):
    conn.execute('UPDATE dispositivo_alertas SET texto = ?, atualizado_em = ? WHERE id = ?', (texto, agora(), alerta_id))


def fechar_alerta(conn, alerta_id):
    conn.execute('UPDATE dispositivo_alertas SET fechado_em = ? WHERE id = ?', (agora(), alerta_id))


def ligar_chamado(conn, alerta_id, chamado_id):
    conn.execute('UPDATE dispositivo_alertas SET chamado_id = ? WHERE id = ?', (chamado_id, alerta_id))


def alertas_abertos(conn, dispositivo_id=None):
    sql = 'SELECT * FROM dispositivo_alertas WHERE fechado_em IS NULL'
    args = ()
    if dispositivo_id:
        sql += ' AND dispositivo_id = ?'
        args = (dispositivo_id,)
    return [dict(r) for r in conn.execute(sql + ' ORDER BY aberto_em', args)]


# ---------------------------------------------------------------- versões do agente

def inserir_versao(conn, versao, arquivo, sha256, tamanho, manifesto, assinatura, notas, quem):
    cur = conn.execute('INSERT INTO agente_versoes (versao, arquivo, sha256, tamanho, manifesto, assinatura, notas, '
                       'enviada_em, enviada_por) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                       (versao, arquivo, sha256, tamanho, manifesto, assinatura, notas, agora(), quem))
    return cur.lastrowid


def versao(conn, versao_id=None, versao_txt=None):
    if versao_txt is not None:
        return conn.execute('SELECT * FROM agente_versoes WHERE versao = ?', (versao_txt,)).fetchone()
    return conn.execute('SELECT * FROM agente_versoes WHERE id = ?', (versao_id,)).fetchone()


def versoes(conn):
    return [dict(r) for r in conn.execute('SELECT * FROM agente_versoes ORDER BY id DESC')]


def versao_alvo(conn):
    return conn.execute('SELECT * FROM agente_versoes WHERE alvo = 1 AND retirada_em IS NULL').fetchone()


def definir_alvo(conn, versao_id):
    conn.execute('UPDATE agente_versoes SET alvo = 0 WHERE alvo = 1')
    if versao_id:
        conn.execute('UPDATE agente_versoes SET alvo = 1 WHERE id = ? AND retirada_em IS NULL', (versao_id,))


def retirar_versao(conn, versao_id):
    conn.execute('UPDATE agente_versoes SET retirada_em = ?, alvo = 0 WHERE id = ?', (agora(), versao_id))


# ---------------------------------------------------------------- chave do servidor

def chave_servidor(conn):
    return conn.execute('SELECT * FROM agente_chave_servidor WHERE id = 1').fetchone()


def gravar_chave_servidor(conn, privada, publica):
    conn.execute('INSERT OR IGNORE INTO agente_chave_servidor (id, privada, publica, criada_em) VALUES (1, ?, ?, ?)',
                 (privada, publica, agora()))
