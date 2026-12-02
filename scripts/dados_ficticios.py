"""Gera um helpdesk.db FICTÍCIO no esquema da V1 (o que o app de produção cria hoje, user_version 2).

Serve para testar migração, telas e desempenho sem dados reais (o HelpDesk ainda não foi usado em produção).
Usa SQL puro, independente do código do app, para continuar representando "um banco antigo" nas próximas fases.

    python scripts/dados_ficticios.py caminho/teste.db [--chamados 400] [--semente 42] [--uploads pasta]

Logins criados (só para teste local; nunca usar em produção):
    admin        senha admin-ficticio-1     administrador
    ana.tecnica  senha tecnica-ficticia-1   técnico
    bruno        senha bruno-ficticio-1     técnico desativado
"""
import argparse
import os
import random
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta

from werkzeug.security import generate_password_hash

FORMATO = '%Y-%m-%d %H:%M:%S'

ESQUEMA_V1 = '''
CREATE TABLE chamados (
    id INTEGER PRIMARY KEY AUTOINCREMENT, nome TEXT NOT NULL, email TEXT NOT NULL, descricao TEXT NOT NULL,
    imagem_filename TEXT, video_filename TEXT, status TEXT DEFAULT 'Pendente',
    data_hora TIMESTAMP DEFAULT CURRENT_TIMESTAMP, equipamento_codigo TEXT, problema TEXT, origem TEXT,
    solucao TEXT, data_inicio TIMESTAMP, data_conclusao TIMESTAMP, atendido_por TEXT);
CREATE TABLE equipamentos (
    codigo TEXT PRIMARY KEY, tipo TEXT NOT NULL, nome TEXT NOT NULL, modelo TEXT, serie TEXT, ip TEXT, setor TEXT,
    local TEXT, responsavel TEXT, garantia TEXT, suprimento TEXT, observacao TEXT, ativo INTEGER NOT NULL DEFAULT 1,
    criado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP, atualizado_em TIMESTAMP);
CREATE TABLE chamado_mais_um (
    id INTEGER PRIMARY KEY AUTOINCREMENT, chamado_id INTEGER NOT NULL, nome TEXT NOT NULL, email TEXT,
    data_hora TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE usuarios (
    login TEXT PRIMARY KEY, nome TEXT NOT NULL, hash TEXT NOT NULL, perfil TEXT NOT NULL,
    ativo INTEGER NOT NULL DEFAULT 1, versao INTEGER NOT NULL DEFAULT 1, criado_em TEXT NOT NULL,
    alterado_em TEXT, ultimo_login TEXT);
CREATE INDEX idx_chamados_equipamento ON chamados (equipamento_codigo);
CREATE INDEX idx_mais_um_chamado ON chamado_mais_um (chamado_id);
PRAGMA user_version = 2;
'''

SETORES = ['Faturamento', 'Financeiro', 'RH', 'Operacional', 'Armazém', 'Recepção', 'Comercial', 'TI', 'Frota']
PESSOAS = ['Ana Paula', 'Bruno Costa', 'Carla Mendes', 'Davi Rocha', 'Eva Lima', 'Fábio Nunes', 'Gabi Torres',
           'Hugo Alves', 'Íris Prado', 'João Pedro', 'Karen Dias', 'Luís Souza', 'Marta Reis', 'Nina Faria']
EQUIP = [('impressora', 'Impressora', ['Não imprime', 'Papel atolado', 'Sem toner ou tinta',
                                       'Impressão falhada ou manchada', 'Outro']),
         ('computador', 'Computador', ['Não liga', 'Lento ou travando', 'Sem internet ou rede', 'Monitor sem imagem',
                                       'Outro']),
         ('notebook', 'Notebook', ['Não liga', 'Lento ou travando', 'Sem internet ou Wi-Fi', 'Bateria não carrega',
                                   'Outro']),
         ('coletor', 'Coletor', ['Não liga', 'Não lê o código', 'Sem conexão', 'Bateria não carrega', 'Outro']),
         ('telefone', 'Telefone', ['Sem linha', 'Não toca', 'Chiado ou ruído', 'Outro'])]
TEXTOS_LIVRES = ['O sistema ERP não abre', 'Preciso de acesso à pasta do financeiro', 'E-mail não sincroniza',
                 'Senha do Windows expirou', 'Planilha travando ao salvar', 'Instalar o leitor de PDF',
                 'Internet caindo toda hora', 'Mouse parou de funcionar', 'Configurar a impressora nova',
                 'Erro <b>estranho</b> & "aspas" no sistema']
SOLUCOES = ['Reiniciado o spooler', 'Trocado o toner', 'Cabo de rede trocado', 'Senha redefinida',
            'Atualizado o driver', 'Limpeza do rolete', None]


def gerar(destino, n_chamados=400, semente=42, uploads=None):
    if os.path.exists(destino):
        sys.exit(f'{destino} já existe: escolha outro caminho (este script nunca sobrescreve um banco).')
    rnd = random.Random(semente)
    agora = datetime.now(UTC).replace(microsecond=0)
    txt = lambda dt: dt.strftime(FORMATO)  # noqa: E731
    with closing(sqlite3.connect(destino)) as conn:
        conn.executescript(ESQUEMA_V1)
        with conn:
            for login, nome, perfil, senha, ativo in (
                    ('admin', 'Administrador Fictício', 'admin', 'admin-ficticio-1', 1),
                    ('ana.tecnica', 'Ana Técnica', 'tecnico', 'tecnica-ficticia-1', 1),
                    ('bruno', 'Bruno Desligado', 'tecnico', 'bruno-ficticio-1', 0)):
                conn.execute('INSERT INTO usuarios (login, nome, hash, perfil, ativo, versao, criado_em) '
                             'VALUES (?, ?, ?, ?, ?, ?, ?)',
                             (login, nome, generate_password_hash(senha), perfil, ativo, rnd.randint(1, 2 ** 30),
                              txt(agora - timedelta(days=300))))
            codigos = []
            for i in range(1, 41):
                tipo, rotulo, _ = EQUIP[i % len(EQUIP)]
                setor = SETORES[i % len(SETORES)]
                cod = f'TI-{i:04d}'
                codigos.append((cod, tipo))
                garantia = (agora + timedelta(days=rnd.randint(-400, 900))).date().isoformat() if i % 3 else None
                conn.execute('INSERT INTO equipamentos (codigo, tipo, nome, modelo, serie, ip, setor, local, '
                             'responsavel, garantia, suprimento, observacao, ativo, criado_em) '
                             'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                             (cod, tipo, f'{rotulo} {setor} {i}', f'Modelo {rnd.randint(100, 999)}',
                              f'SN{rnd.randint(10 ** 7, 10 ** 8)}', f'198.51.100.{100 + i}', setor,
                              f'{rnd.randint(1, 3)}º andar', rnd.choice(PESSOAS), garantia,
                              'Toner TN-3472' if tipo == 'impressora' else None, None, 0 if i % 13 == 0 else 1,
                              txt(agora - timedelta(days=400))))
            for _ in range(n_chamados):
                aberto = agora - timedelta(days=rnd.uniform(0, 400), minutes=rnd.randint(0, 600))
                nome = rnd.choice(PESSOAS)
                email = nome.split()[0].lower().replace('í', 'i').replace('á', 'a') + '@empresa.exemplo'
                if rnd.random() < 0.55:
                    cod, tipo = rnd.choice(codigos)
                    problema = rnd.choice(next(p for t, _, p in EQUIP if t == tipo))
                    descricao = problema + (': ' + rnd.choice(TEXTOS_LIVRES) if rnd.random() < 0.4 else '')
                    origem = 'etiqueta'
                else:
                    cod, problema, descricao, origem = None, None, rnd.choice(TEXTOS_LIVRES), 'formulario'
                idade_dias = (agora - aberto).days
                status = 'Concluído' if idade_dias > 7 or rnd.random() < 0.5 else rnd.choice(['Pendente', 'Em Andamento'])
                inicio = conclusao = solucao = quem = None
                if status != 'Pendente':
                    inicio = aberto + timedelta(hours=rnd.uniform(0.1, 30))
                    quem = rnd.choice(['Ana Técnica', 'Administrador Fictício'])
                if status == 'Concluído':
                    conclusao = inicio + timedelta(hours=rnd.uniform(0.1, 72))
                    solucao = rnd.choice(SOLUCOES)
                imgs = vids = None
                if rnd.random() < 0.25:
                    nomes = [f'IMG_{aberto:%Y%m%d%H%M%S}{k:06d}_foto{k}.jpg' for k in range(rnd.randint(1, 3))]
                    imgs = ';'.join(nomes)
                    if uploads:
                        os.makedirs(uploads, exist_ok=True)
                        for n in nomes:
                            with open(os.path.join(uploads, n), 'wb') as f:
                                f.write(b'\xff\xd8\xff\xe0' + bytes(rnd.randrange(256) for _ in range(64)))
                if rnd.random() < 0.05:
                    vids = f'VID_{aberto:%Y%m%d%H%M%S}000000_video.mp4'
                cur = conn.execute(
                    'INSERT INTO chamados (nome, email, descricao, imagem_filename, video_filename, status, data_hora, '
                    'equipamento_codigo, problema, origem, solucao, data_inicio, data_conclusao, atendido_por) '
                    'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                    (nome, email, descricao, imgs, vids, status, txt(aberto), cod, problema, origem, solucao,
                     txt(inicio) if inicio else None, txt(conclusao) if conclusao else None, quem))
                if cod and rnd.random() < 0.3:
                    for p in rnd.sample(PESSOAS, rnd.randint(1, 4)):
                        if p != nome:
                            conn.execute('INSERT INTO chamado_mais_um (chamado_id, nome, email, data_hora) '
                                         'VALUES (?, ?, ?, ?)',
                                         (cur.lastrowid, p, None if rnd.random() < 0.5 else
                                          p.split()[0].lower() + '@empresa.exemplo',
                                          txt(aberto + timedelta(minutes=rnd.randint(5, 600)))))
    return destino


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('destino')
    ap.add_argument('--chamados', type=int, default=400)
    ap.add_argument('--semente', type=int, default=42)
    ap.add_argument('--uploads', help='pasta onde criar arquivos .jpg falsos dos anexos')
    a = ap.parse_args()
    print('Criado:', gerar(a.destino, a.chamados, a.semente, a.uploads))
