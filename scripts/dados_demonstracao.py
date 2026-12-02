"""Preenche os campos da V2 num banco de TESTE já migrado, para os Relatórios (fase 08) terem o que mostrar.

Fluxo:
    python scripts/dados_ficticios.py C:\\temp\\demo.db
    set HELPDESK_DB=C:\\temp\\demo.db && python -m helpdesk migrar
    python scripts/dados_demonstracao.py C:\\temp\\demo.db --confirmo-banco-de-teste [--semente 42] [--meses 8]

Determinístico (mesma semente = mesmos dados). Tudo fictício: técnicos e comentários inventados, e-mails do domínio
que o dados_ficticios.py já usa. Mexe nos chamados dos últimos N meses: prioridade, categoria, responsável, 1ª
resposta e conclusão em horário comercial, pausas "Aguardando", reaberturas, avaliações, causa, tempo gasto;
acrescenta votos na Ajuda, incidentes, chamados repetidos em 3 equipamentos, dados de compra dos equipamentos,
suprimentos com movimentos e a configuração "custos" (gravada direto, sem histórico).

Recusa: o helpdesk.db da raiz do projeto, banco sem migração e banco já preenchido por este script.
"""
import argparse
import json
import os
import random
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, date, datetime, timedelta

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)

from werkzeug.security import generate_password_hash  # noqa: E402

from helpdesk.servicos.sla import Expediente  # noqa: E402

FORMATO = '%Y-%m-%d %H:%M:%S'
EXP = Expediente()
TECNICOS = (('carla.suporte', 'Carla Suporte (fictícia)'), ('diego.redes', 'Diego Redes (fictício)'),
            ('elisa.campo', 'Elisa Campo (fictícia)'))
CAUSAS = ['Defeito de hardware', 'Sistema / software', 'Rede / internet', 'Configuração', 'Orientação de uso',
          'Fornecedor externo', 'Outro']
COMENTARIOS = {5: ['Resolveram rapidinho, obrigado!', 'Atendimento excelente.', 'Muito atenciosos.'],
               4: ['Bom, só demorou um pouco para começar.', 'Resolvido, obrigado.'],
               3: ['Resolveu, mas precisei ligar para cobrar.'],
               2: ['Voltou a dar problema no dia seguinte.'], 1: ['Ficou dois dias parado.']}
POR_TIPO = {'impressora': 'impressora', 'computador': 'computador', 'notebook': 'computador', 'coletor': 'outro',
            'telefone': 'telefone', 'monitor': 'computador', 'rede': 'internet'}
COMPRA = {'impressora': (180000, 450000, 48), 'computador': (350000, 600000, 60), 'notebook': (400000, 700000, 48),
          'coletor': (250000, 500000, 36), 'telefone': (30000, 80000, 60), 'monitor': (70000, 150000, 72),
          'rede': (50000, 300000, 60), 'outro': (20000, 100000, 48)}
CUSTO_HORA = {'impressora': 3000, 'computador': 4500, 'notebook': 4500, 'monitor': 1500, 'telefone': 1500,
              'coletor': 6000, 'rede': 9000, 'outro': 2000}


def txt(dt):
    return dt.astimezone(UTC).strftime(FORMATO)


def ler(texto):
    return datetime.fromisoformat(str(texto)[:19]).replace(tzinfo=UTC)


def em_horario(rnd, dia_local):
    """Instante (UTC) dentro do expediente de um dia útil local, com pico às 8-10 h e 13-15 h."""
    while dia_local.weekday() >= 5:
        dia_local -= timedelta(days=1)
    hora = rnd.choices([8, 9, 10, 11, 13, 14, 15, 16, 17], weights=[14, 16, 10, 7, 12, 13, 9, 6, 4])[0]
    local = datetime(dia_local.year, dia_local.month, dia_local.day, hora, rnd.randint(0, 59), tzinfo=EXP.tz)
    return local.astimezone(UTC)


def somar(inicio, minutos):
    return EXP.somar_uteis(inicio, minutos) or inicio + timedelta(minutes=minutos)


def conferir(caminho, confirmado):
    alvo = os.path.normcase(os.path.abspath(caminho))
    if alvo == os.path.normcase(os.path.join(RAIZ, 'helpdesk.db')):
        sys.exit('Recusado: este é o helpdesk.db do projeto. Use uma cópia/banco de teste.')
    # Servidor: os apps ficam em C:\Servicos\apps\... (produção e homologação). Nunca ali.
    if 'servicos' in {p.lower() for p in alvo.replace('/', os.sep).split(os.sep)}:
        sys.exit('Recusado: o banco está numa pasta de serviços do servidor (Servicos). Copie para outro lugar antes.')
    banco_do_app = os.environ.get('HELPDESK_DB')
    if banco_do_app and os.path.normcase(os.path.abspath(banco_do_app)) == alvo:
        sys.exit('Recusado: é o banco que HELPDESK_DB aponta (o do app em uso). Use uma cópia.')
    if not confirmado:
        sys.exit('Recusado: confirme que é um banco de teste com --confirmo-banco-de-teste.')
    if not os.path.exists(caminho):
        sys.exit(f'{caminho} não existe.')


def preencher(caminho, semente=42, meses=8):
    rnd = random.Random(semente)
    agora = datetime.now(UTC).replace(microsecond=0)
    hoje = agora.astimezone(EXP.tz).date()
    desde = agora - timedelta(days=int(meses * 30.4))
    with closing(sqlite3.connect(caminho)) as conn:
        conn.row_factory = sqlite3.Row
        colunas = {r[1] for r in conn.execute('PRAGMA table_info(chamados)')}
        tabelas = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if not {'prioridade', 'anonimizado_em'} <= colunas or not {'suprimentos', 'configuracoes'} <= tabelas:
            sys.exit('Banco sem as migrações da V2. Rode antes: python -m helpdesk migrar (com HELPDESK_DB apontando para ele).')
        if conn.execute("SELECT 1 FROM usuarios WHERE login = 'carla.suporte'").fetchone():
            sys.exit('Este banco já foi preenchido por este script.')
        with conn:
            for login, nome in TECNICOS:
                conn.execute('INSERT INTO usuarios (login, nome, hash, perfil, ativo, versao, criado_em) '
                             "VALUES (?, ?, ?, 'tecnico', 1, 1, ?)",
                             (login, nome, generate_password_hash(os.urandom(16).hex()), txt(agora)))
            logins = [t[0] for t in TECNICOS] + [r[0] for r in conn.execute(
                "SELECT login FROM usuarios WHERE perfil IN ('tecnico', 'admin') AND ativo = 1 AND login NOT IN "
                "('carla.suporte', 'diego.redes', 'elisa.campo')")]
            equip = {r['codigo']: dict(r) for r in conn.execute('SELECT * FROM equipamentos')}
            setores = sorted({e['setor'] for e in equip.values() if e['setor']}) or ['Administrativo']

            # equipamentos: compra, garantia e vida útil
            for e in equip.values():
                minimo, maximo, vida = COMPRA.get(e['tipo'], COMPRA['outro'])
                compra = hoje - timedelta(days=rnd.randint(150, 2200))
                garantia = compra + timedelta(days=365 * rnd.choice([1, 2, 3]))
                conn.execute('UPDATE equipamentos SET custo_centavos = ?, data_compra = ?, garantia = ?, '
                             'vida_util_meses = ? WHERE codigo = ?',
                             (rnd.randrange(minimo, maximo, 1000), compra.isoformat(), garantia.isoformat(), vida,
                              e['codigo']))

            # chamados extras: 3 equipamentos "problemáticos" com o mesmo problema várias vezes
            problematicos = rnd.sample(sorted(equip), min(3, len(equip)))
            for cod in problematicos:
                for _ in range(rnd.randint(4, 6)):
                    dia = hoje - timedelta(days=rnd.randint(1, 85))
                    aberto = em_horario(rnd, dia)
                    conn.execute("INSERT INTO chamados (nome, email, descricao, status, data_hora, equipamento_codigo, "
                                 "problema, origem) VALUES ('Íris Prado', 'iris@empresa.exemplo', 'De novo o mesmo "
                                 "problema', 'Concluído', ?, ?, 'Não funciona', 'etiqueta')", (txt(aberto), cod))

            # colaboradores (setor de quem abre sem equipamento)
            for (email, nome) in conn.execute('SELECT DISTINCT lower(email), nome FROM chamados').fetchall():
                conn.execute('INSERT OR IGNORE INTO colaboradores (email, nome, setor, confirmado, criado_em) '
                             'VALUES (?, ?, ?, 1, ?)', (email, nome, rnd.choice(setores), txt(agora)))

            chamados = conn.execute('SELECT * FROM chamados WHERE data_hora >= ? AND excluido_em IS NULL ORDER BY id',
                                    (txt(desde),)).fetchall()
            concluidos = []
            for c in chamados:
                dia = ler(c['data_hora']).astimezone(EXP.tz).date()
                aberto = em_horario(rnd, dia)
                if aberto > agora:
                    aberto = agora - timedelta(minutes=rnd.randint(5, 120))
                eq = equip.get(c['equipamento_codigo'])
                categoria = POR_TIPO.get(eq['tipo'], 'outro') if eq else rnd.choice(
                    ['sistemas', 'acesso', 'email', 'internet', 'computador', 'outro'])
                prioridade = rnd.choices(['baixa', 'normal', 'alta', 'critica'], weights=[15, 60, 20, 5])[0]
                status = c['status'] if aberto < agora - timedelta(days=2) else rnd.choice(
                    ['Pendente', 'Em Andamento', 'Aguardando Colaborador', 'Concluído'])
                if status != 'Concluído' and aberto < agora - timedelta(days=10):
                    status = 'Concluído'
                responsavel = rnd.choice(logins) if status != 'Pendente' else None
                resposta = somar(aberto, rnd.choice([5, 15, 30, 45, 90, 180, 400])) if status != 'Pendente' else None
                if resposta and resposta > agora:
                    resposta = agora
                campos = {'data_hora': txt(aberto), 'status': status, 'prioridade': prioridade, 'categoria': categoria,
                          'responsavel': responsavel, 'primeira_resposta_em': txt(resposta) if resposta else None,
                          'data_inicio': txt(resposta) if resposta else None, 'data_conclusao': None,
                          'fechado_em': None, 'causa': None, 'reaberturas': 0, 'avaliacao': None,
                          'avaliacao_comentario': None, 'avaliado_em': None}
                conn.execute('DELETE FROM sla_pausas WHERE chamado_id = ?', (c['id'],))
                if status == 'Concluído':
                    inicio_pausa = somar(resposta, rnd.randint(10, 240))
                    fim = somar(resposta, rnd.choice([30, 60, 120, 240, 480, 900, 1500, 2600]))
                    if rnd.random() < 0.15:  # esperou o colaborador
                        espera = rnd.randint(30, 600)
                        fim_pausa = somar(inicio_pausa, espera)
                        conn.execute("INSERT INTO sla_pausas (chamado_id, inicio, fim, motivo) VALUES (?, ?, ?, "
                                     "'Aguardando Colaborador')", (c['id'], txt(inicio_pausa), txt(fim_pausa)))
                        fim = max(fim, somar(fim_pausa, rnd.randint(15, 120)))
                    fim = min(fim, agora)
                    campos.update(data_conclusao=txt(fim), causa=rnd.choice(CAUSAS),
                                  reaberturas=1 if rnd.random() < 0.06 else 0)
                    if fim + timedelta(days=3) < agora:
                        campos['fechado_em'] = txt(fim + timedelta(days=3))
                    conn.execute("INSERT INTO sla_pausas (chamado_id, inicio, motivo) VALUES (?, ?, 'Concluído')",
                                 (c['id'], txt(fim)))
                    if rnd.random() < 0.55:
                        nota = rnd.choices([5, 4, 3, 2, 1], weights=[45, 30, 12, 8, 5])[0]
                        campos.update(avaliacao=nota, avaliado_em=txt(min(agora, fim + timedelta(hours=rnd.randint(1, 30)))),
                                      avaliacao_comentario=rnd.choice(COMENTARIOS[nota]) if rnd.random() < 0.4 else None)
                    concluidos.append((c['id'], responsavel, aberto, fim))
                elif status == 'Aguardando Colaborador':
                    conn.execute("INSERT INTO sla_pausas (chamado_id, inicio, motivo) VALUES (?, ?, "
                                 "'Aguardando Colaborador')", (c['id'], txt(resposta)))
                conn.execute(f'UPDATE chamados SET {", ".join(f"{k} = ?" for k in campos)} WHERE id = ?',
                             [*campos.values(), c['id']])

            # tempo gasto
            for cid, login, aberto, fim in concluidos:
                if login and rnd.random() < 0.6:
                    for _ in range(rnd.randint(1, 3)):
                        quando = aberto + (fim - aberto) * rnd.random()
                        conn.execute('INSERT INTO tempo_gasto (chamado_id, login, minutos, nota, quando) VALUES '
                                     "(?, ?, ?, 'Atendimento', ?)", (cid, login, rnd.randint(10, 120), txt(quando)))

            # votos na Ajuda
            artigos = [r[0] for r in conn.execute('SELECT id FROM artigos WHERE excluido_em IS NULL')]
            for n in range(min(400, 40 * meses) if artigos else 0):
                quando = desde + (agora - desde) * rnd.random()
                conn.execute('INSERT OR IGNORE INTO artigo_votos (artigo_id, eleitor, voto, criado_em) VALUES '
                             '(?, ?, ?, ?)', (rnd.choice(artigos), f'demo-{n}', 1 if rnd.random() < 0.75 else 0,
                                              txt(quando)))

            # incidentes: um ativo (com 3 chamados ligados) e dois encerrados
            abertos = [r[0] for r in conn.execute("SELECT id FROM chamados WHERE status <> 'Concluído' "
                                                  'AND excluido_em IS NULL ORDER BY id DESC LIMIT 3')]
            for titulo, nivel, dias, encerrado in (('Internet lenta no armazém', 'aviso', 1, False),
                                                   ('ERP fora do ar', 'critico', 40, True),
                                                   ('Impressora do faturamento sem rede', 'aviso', 90, True)):
                criado = agora - timedelta(days=dias, hours=2)
                aid = conn.execute('INSERT INTO avisos (titulo, nivel, criado_em, criado_por, encerrado_em, '
                                   'resolvido_em) VALUES (?, ?, ?, ?, ?, ?)',
                                   (titulo, nivel, txt(criado), 'carla.suporte',
                                    txt(criado + timedelta(hours=5)) if encerrado else None,
                                    txt(criado + timedelta(hours=5)) if encerrado else None)).lastrowid
                if not encerrado and abertos:
                    conn.executemany('UPDATE chamados SET aviso_id = ? WHERE id = ?', [(aid, i) for i in abertos])

            # suprimentos com entradas e saídas
            impressoras = [cod for cod, e in equip.items() if e['tipo'] == 'impressora'] or [None]
            for nome, unidade, consumo in (('Toner TN-3472 (demo)', 'un', 0.5), ('Cilindro DR-3440 (demo)', 'un', 0.15),
                                           ('Papel A4 (demo)', 'resma', 3.0), ('Ribbon de etiqueta (demo)', 'rolo', 1.0)):
                sid = conn.execute('INSERT INTO suprimentos (nome, unidade, estoque, minimo, criado_em) VALUES '
                                   '(?, ?, 0, 2, ?)', (nome, unidade, txt(desde))).lastrowid
                estoque = 0
                for semana in range(int(meses * 4.3)):
                    quando = desde + timedelta(days=7 * semana, hours=rnd.randint(11, 20))
                    if estoque < 4:
                        entrada = rnd.randint(6, 12)
                        conn.execute('INSERT INTO suprimento_movimentos (suprimento_id, quantidade, quando, por, nota) '
                                     "VALUES (?, ?, ?, 'carla.suporte', 'Compra')", (sid, entrada, txt(quando)))
                        estoque += entrada
                    saidas = int(consumo) + (1 if rnd.random() < consumo - int(consumo) else 0)  # média = consumo
                    for _ in range(min(saidas, estoque)):
                        cod = rnd.choice(impressoras) if unidade == 'un' else None
                        conn.execute('INSERT INTO suprimento_movimentos (suprimento_id, quantidade, equipamento_codigo, '
                                     "quando, por, nota) VALUES (?, -1, ?, ?, 'diego.redes', 'Troca')",
                                     (sid, cod, txt(quando + timedelta(hours=1))))
                        estoque -= 1
                conn.execute('UPDATE suprimentos SET estoque = ? WHERE id = ?', (estoque, sid))

            conn.execute('INSERT INTO configuracoes (chave, valor, atualizado_em, atualizado_por) VALUES (?, ?, ?, ?) '
                         'ON CONFLICT (chave) DO UPDATE SET valor = excluded.valor',
                         ('custos', json.dumps({'hora_parado_centavos': CUSTO_HORA, 'troca_min_chamados': 3,
                                                'troca_pct_custo': 50}), txt(agora), 'dados_demonstracao'))
    return {'chamados_ajustados': len(chamados), 'concluidos': len(concluidos), 'equipamentos': len(equip),
            'tecnicos_criados': [t[0] for t in TECNICOS]}


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('banco')
    ap.add_argument('--semente', type=int, default=42)
    ap.add_argument('--meses', type=int, default=8)
    ap.add_argument('--confirmo-banco-de-teste', action='store_true')
    a = ap.parse_args()
    conferir(a.banco, a.confirmo_banco_de_teste)
    print(json.dumps(preencher(a.banco, a.semente, max(1, min(a.meses, 24))), ensure_ascii=False, indent=2))
    print(f'Hoje: {date.today():%d/%m/%Y}. Os técnicos criados não têm senha conhecida: defina pela tela Equipe.')
