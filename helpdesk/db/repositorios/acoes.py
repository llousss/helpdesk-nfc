"""Consultas da fila de ações remotas (fase 06, migração 0014). Regras de negócio em servicos/acoes.py."""
import json

from ...datas import agora

ABERTAS = ('aguardando', 'entregue', 'executando')
FINAIS = ('concluida', 'falhou', 'revertida', 'recusada', 'expirada', 'cancelada')


def _dict(r):
    if r is None:
        return None
    d = dict(r)
    d['parametros'] = json.loads(d['parametros']) if d.get('parametros') else {}
    d['dados'] = json.loads(d['dados']) if d.get('dados') else {}
    return d


def inserir(conn, comando_id, dispositivo_id, acao, risco, parametros, resumo, motivo, chamado_id, simulacao,
            pedido_por, reautenticado, agendada_para, expira_em):
    cur = conn.execute(
        'INSERT INTO acoes_remotas (comando_id, dispositivo_id, acao, risco, parametros, resumo, motivo, chamado_id, '
        "situacao, simulacao, pedido_por, pedido_em, reautenticado, agendada_para, expira_em) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'aguardando', ?, ?, ?, ?, ?, ?)",
        (comando_id, dispositivo_id, acao, risco, json.dumps(parametros, ensure_ascii=False, sort_keys=True), resumo,
         motivo, chamado_id, 1 if simulacao else 0, pedido_por, agora(), 1 if reautenticado else 0, agendada_para,
         expira_em))
    return cur.lastrowid


def obter(conn, acao_id):
    return _dict(conn.execute('SELECT * FROM acoes_remotas WHERE id = ?', (acao_id,)).fetchone())


def por_comando(conn, comando_id, dispositivo_id):
    return _dict(conn.execute('SELECT * FROM acoes_remotas WHERE comando_id = ? AND dispositivo_id = ?',
                              (comando_id, dispositivo_id)).fetchone())


def para_entregar(conn, dispositivo_id, agora_txt, limite=5):
    """Aguardando (já na hora, se agendada) e ainda no prazo; a mais antiga primeiro."""
    return [_dict(r) for r in conn.execute(
        "SELECT * FROM acoes_remotas WHERE dispositivo_id = ? AND situacao = 'aguardando' AND expira_em > ? "
        'AND (agendada_para IS NULL OR agendada_para <= ?) ORDER BY id LIMIT ?',
        (dispositivo_id, agora_txt, agora_txt, limite))]


def tem_para_entregar(conn, dispositivo_id, agora_txt):
    return conn.execute(
        "SELECT 1 FROM acoes_remotas WHERE dispositivo_id = ? AND situacao = 'aguardando' AND expira_em > ? "
        'AND (agendada_para IS NULL OR agendada_para <= ?) LIMIT 1',
        (dispositivo_id, agora_txt, agora_txt)).fetchone() is not None


def marcar(conn, acao_id, situacao, de=ABERTAS, **campos):
    """Muda a situação só se a atual estiver em `de` (atômico). -> True se mudou."""
    sets = ['situacao = ?'] + [f'{c} = ?' for c in campos]
    valores = [situacao] + [json.dumps(v, ensure_ascii=False) if c == 'dados' and v is not None else v
                            for c, v in campos.items()]
    marcas = ', '.join('?' for _ in de)
    cur = conn.execute(f'UPDATE acoes_remotas SET {", ".join(sets)} WHERE id = ? AND situacao IN ({marcas})',  # noqa: S608
                       (*valores, acao_id, *de))  # nomes de coluna vêm do código (servicos/acoes.py), não da tela
    return cur.rowcount == 1


def entregar(conn, acao_id):
    cur = conn.execute("UPDATE acoes_remotas SET situacao = 'entregue', entregue_em = ?, entregas = entregas + 1 "
                       "WHERE id = ? AND situacao = 'aguardando'", (agora(), acao_id))
    return cur.rowcount == 1


def vencidas(conn, agora_txt):
    """Aguardando fora do prazo."""
    return [_dict(r) for r in conn.execute(
        "SELECT * FROM acoes_remotas WHERE situacao = 'aguardando' AND expira_em <= ?", (agora_txt,))]


def sem_resposta(conn, limite_entregue, limite_executando_rede, limite_executando):
    """Entregue e nunca começou; executando há tempo demais (a rede tem prazo próprio)."""
    return [_dict(r) for r in conn.execute(
        "SELECT * FROM acoes_remotas WHERE (situacao = 'entregue' AND entregue_em <= ?) "
        "OR (situacao = 'executando' AND acao = 'rede_ip' AND iniciada_em <= ?) "
        "OR (situacao = 'executando' AND acao <> 'rede_ip' AND iniciada_em <= ?)",
        (limite_entregue, limite_executando_rede, limite_executando))]


def rede_em_andamento(conn):
    return _dict(conn.execute("SELECT * FROM acoes_remotas WHERE acao = 'rede_ip' AND situacao IN "
                              "('aguardando', 'entregue', 'executando') LIMIT 1").fetchone())


def listar(conn, situacao=None, dispositivo_id=None, chamado_id=None, limite=200):
    where, args = [], []
    if situacao == 'abertas':
        where.append("a.situacao IN ('aguardando', 'entregue', 'executando')")
    elif situacao == 'problemas':
        where.append("a.situacao IN ('falhou', 'revertida', 'recusada', 'expirada')")
    elif situacao:
        where.append('a.situacao = ?')
        args.append(situacao)
    if dispositivo_id:
        where.append('a.dispositivo_id = ?')
        args.append(dispositivo_id)
    if chamado_id:
        where.append('a.chamado_id = ?')
        args.append(chamado_id)
    sql = ('SELECT a.*, d.hostname, d.equipamento_codigo, d.ultima_vida FROM acoes_remotas a '
           'JOIN dispositivos d ON d.id = a.dispositivo_id'
           + (' WHERE ' + ' AND '.join(where) if where else '') + ' ORDER BY a.id DESC LIMIT ?')
    return [_dict(r) for r in conn.execute(sql, (*args, limite))]  # noqa: S608 (filtros fixos acima, valores com ?)


def contagem(conn):
    return {r['situacao']: r['n'] for r in conn.execute('SELECT situacao, COUNT(*) AS n FROM acoes_remotas '
                                                        'GROUP BY situacao')}


def ips_em_uso(conn, exceto_dispositivo=None, exceto_equipamento=None):
    """IPs que outro equipamento/máquina já usa: {ip: 'TI-0042 · Impressora'}."""
    usados = {}
    for r in conn.execute('SELECT codigo, nome, ip FROM equipamentos WHERE ativo = 1 AND ip IS NOT NULL '
                          "AND trim(ip) <> '' AND (? IS NULL OR codigo <> ?)",
                          (exceto_equipamento, exceto_equipamento)):
        for ip in str(r['ip']).replace(';', ',').split(','):
            if ip.strip():
                usados.setdefault(ip.strip(), f'{r["codigo"]} · {r["nome"]}')
    for r in conn.execute('SELECT id, hostname, ultimo_ip, vida, inventario FROM dispositivos WHERE revogado_em IS NULL '
                          'AND (? IS NULL OR id <> ?)', (exceto_dispositivo, exceto_dispositivo)):
        ips = {r['ultimo_ip']} if r['ultimo_ip'] else set()
        try:
            ips |= set((json.loads(r['vida']) if r['vida'] else {}).get('ips') or ())
            for a in (json.loads(r['inventario']) if r['inventario'] else {}).get('rede') or ():
                ips |= set(a.get('ips') or ())
        except ValueError:
            pass
        for ip in ips:
            usados.setdefault(ip, f'máquina {r["hostname"]}')
    return usados


def atualizar_ip_equipamento(conn, codigo, ip):
    conn.execute('UPDATE equipamentos SET ip = ? WHERE codigo = ?', (ip, codigo))
