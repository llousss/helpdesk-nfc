"""Migrações numeradas: banco novo, banco da V1 (dados fictícios), banco do HelpDesk original (GR) e falhas."""
import os
import shutil
import sqlite3
import sys
from contextlib import closing

import pytest
from conftest import RAIZ, SQL_ANTIGO

from helpdesk.db import migrador

sys.path.insert(0, os.path.join(RAIZ, 'scripts'))
import dados_ficticios  # noqa: E402

GR_REAL = os.path.join(os.path.dirname(RAIZ), 'HelpDesk-legado', 'helpdesk-legado.db')
COLUNAS_V1 = ('id', 'nome', 'email', 'descricao', 'imagem_filename', 'video_filename', 'status', 'data_hora',
              'equipamento_codigo', 'problema', 'origem', 'solucao', 'data_inicio', 'data_conclusao', 'atendido_por')


def _linhas(caminho, sql):
    with closing(sqlite3.connect(caminho)) as conn:
        return conn.execute(sql).fetchall()


def _registradas(caminho):
    return [r[0] for r in _linhas(caminho, 'SELECT numero FROM migracoes ORDER BY numero')]


def test_banco_novo_recebe_todas_as_migracoes(pasta):
    caminho = str(pasta / 'novo.db')
    feitas, backup = migrador.migrar(caminho, str(pasta / 'bk'))
    assert backup is None
    assert feitas == [m.rotulo for m in migrador.disponiveis()]
    assert _registradas(caminho) == [m.numero for m in migrador.disponiveis()]
    assert _linhas(caminho, 'PRAGMA user_version')[0][0] == migrador.VERSAO_ESQUEMA
    assert migrador.verificar(caminho) == []


def test_banco_da_v1_com_dados_ficticios(pasta):
    caminho = dados_ficticios.gerar(str(pasta / 'v1.db'), n_chamados=300, semente=7)
    antes = _linhas(caminho, f'SELECT {", ".join(COLUNAS_V1)} FROM chamados ORDER BY id')
    mais_um = _linhas(caminho, 'SELECT * FROM chamado_mais_um ORDER BY id')
    equip = _linhas(caminho, 'SELECT * FROM equipamentos ORDER BY codigo')
    usuarios = _linhas(caminho, 'SELECT * FROM usuarios ORDER BY login')
    arquivos = sum(len([n for n in (r[4] or '').split(';') if n]) + len([n for n in (r[5] or '').split(';') if n])
                   for r in antes)

    feitas, backup = migrador.migrar(caminho, str(pasta / 'bk'))
    assert feitas and backup and os.path.exists(backup)
    assert _linhas(backup, 'PRAGMA user_version')[0][0] == 2  # o backup é o banco como estava
    # nada dos dados antigos mudou
    assert _linhas(caminho, f'SELECT {", ".join(COLUNAS_V1)} FROM chamados ORDER BY id') == antes
    assert _linhas(caminho, 'SELECT * FROM chamado_mais_um ORDER BY id') == mais_um
    # colunas novas (ex.: inventário da fase 03) entram no fim; as antigas continuam iguais
    assert [r[:len(equip[0])] for r in _linhas(caminho, 'SELECT * FROM equipamentos ORDER BY codigo')] == equip
    assert [r[:len(usuarios[0])] for r in _linhas(caminho, 'SELECT * FROM usuarios ORDER BY login')] == usuarios
    # anexos antigos foram para a tabela nova, ninguém excluído
    assert _linhas(caminho, 'SELECT COUNT(*) FROM anexos')[0][0] == arquivos > 0
    assert _linhas(caminho, 'SELECT COUNT(*) FROM chamados WHERE excluido_em IS NOT NULL')[0][0] == 0
    assert migrador.verificar(caminho) == []
    assert migrador.migrar(caminho, str(pasta / 'bk')) == ([], None)  # idempotente
    assert len(os.listdir(pasta / 'bk')) == 1


def test_app_abre_banco_da_v1_e_os_logins_antigos_funcionam(pasta, monkeypatch):
    caminho = dados_ficticios.gerar(str(pasta / 'helpdesk.db'), n_chamados=50, semente=3)
    import apoio
    hd = apoio.Contexto(pasta, db_path=caminho)
    r = hd.c.post('/login', data={'username': 'ana.tecnica', 'password': 'tecnica-ficticia-1'})
    assert r.status_code == 302
    assert hd.c.get('/admin').status_code == 200
    assert hd.cliente().post('/login', data={'username': 'bruno', 'password': 'bruno-ficticio-1'}).status_code == 200


def test_banco_original_estilo_gr(pasta):
    caminho = str(pasta / 'gr.db')
    with closing(sqlite3.connect(caminho)) as conn, conn:
        conn.execute(SQL_ANTIGO)
        conn.execute('ALTER TABLE chamados ADD COLUMN data_conclusao TIMESTAMP')
        conn.execute("INSERT INTO chamados (nome, email, descricao, imagem_filename, status, data_hora, data_conclusao) "
                     "VALUES ('Zé', 'ze@x.com', 'não imprime', 'IMG_1_a.png;IMG_1_b.png', 'Concluído', "
                     "'2025-12-01 10:00:00', '2025-12-02 10:00:00')")
    migrador.migrar(caminho, str(pasta / 'bk'))
    assert [r[0] for r in _linhas(caminho, 'SELECT arquivo FROM anexos ORDER BY id')] == ['IMG_1_a.png', 'IMG_1_b.png']
    assert _linhas(caminho, 'SELECT data_conclusao FROM chamados')[0][0] == '2025-12-02 10:00:00'


@pytest.mark.skipif(not os.path.exists(GR_REAL), reason='cópia local do HelpDesk-legado não disponível (CI)')
def test_copia_do_helpdesk_legado_real(pasta):
    caminho = str(pasta / 'helpdesk-legado.db')
    shutil.copy(GR_REAL, caminho)
    antes = _linhas(caminho, 'SELECT * FROM chamados ORDER BY id')
    assert len(antes) >= 100
    feitas, backup = migrador.migrar(caminho, str(pasta / 'bk'))
    assert feitas and backup
    depois = _linhas(caminho, 'SELECT id, nome, email, descricao, imagem_filename, video_filename, status, data_hora, '
                              'data_conclusao FROM chamados ORDER BY id')
    assert depois == [tuple(r) for r in antes]
    assert migrador.verificar(caminho) == [] and migrador.verificar(backup) == []


def test_migracao_que_falha_nao_deixa_nada_pela_metade(pasta):
    caminho = str(pasta / 'x.db')
    migrador.migrar(caminho, str(pasta / 'bk'))
    with closing(sqlite3.connect(caminho)) as conn, conn:
        conn.execute("INSERT INTO chamados (nome, email, descricao) VALUES ('A', 'a@b.c', 'd')")
    extra = pasta / 'migracoes'
    shutil.copytree(migrador.PASTA_MIGRACOES, extra)
    (extra / '0099_quebrada.sql').write_text('CREATE TABLE nova (id INTEGER);\nINSERT INTO tabela_que_nao_existe '
                                             'VALUES (1);\n', encoding='utf-8')
    with pytest.raises(sqlite3.OperationalError):
        migrador.migrar(caminho, str(pasta / 'bk'), pasta_migracoes=str(extra))
    assert 'nova' not in {r[0] for r in _linhas(caminho, "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert 99 not in _registradas(caminho)
    assert len(os.listdir(pasta / 'bk')) == 1  # backup feito antes de tentar


def test_separador_de_comandos_respeita_gatilhos():
    texto = ("-- comentário\nCREATE TABLE a (x TEXT);\n\nCREATE TRIGGER t BEFORE DELETE ON a\nBEGIN\n"
             "    SELECT RAISE(ABORT, 'não; pode');\nEND;\nINSERT INTO a VALUES ('1;2');\n")
    comandos = migrador.comandos_sql(texto)
    assert len(comandos) == 3 and comandos[1].endswith('END;')
    with pytest.raises(ValueError):
        migrador.comandos_sql('CREATE TABLE b (x')


def test_numeros_repetidos_sao_recusados(pasta):
    (pasta / 'm').mkdir()
    (pasta / 'm' / '0001_a.sql').write_text('SELECT 1;', encoding='utf-8')
    (pasta / 'm' / '0001_b.sql').write_text('SELECT 1;', encoding='utf-8')
    with pytest.raises(RuntimeError):
        migrador.disponiveis(str(pasta / 'm'))


def test_comando_migrar(hd, capsys):
    from helpdesk.__main__ import main
    assert main(['migrar']) == 0
    assert 'nenhuma' in capsys.readouterr().out
    assert main(['rotas']) == 0
    saida = capsys.readouterr().out
    assert '/e/<codigo>' in saida and 'NÃO DECLARADA' not in saida
    assert main(['qualquer']) == 2


def test_mesmo_arquivo_em_dois_chamados_aparece_nos_dois(pasta):
    caminho = str(pasta / 'dup.db')
    with closing(sqlite3.connect(caminho)) as conn, conn:
        conn.execute(SQL_ANTIGO)
        for _ in range(2):
            conn.execute("INSERT INTO chamados (nome, email, descricao, imagem_filename) "
                         "VALUES ('A', 'a@b.c', 'x', 'IMG_igual.png;IMG_igual.png')")
    migrador.migrar(caminho, str(pasta / 'bk'))
    assert _linhas(caminho, 'SELECT chamado_id, arquivo FROM anexos ORDER BY id') == [(1, 'IMG_igual.png'),
                                                                                       (2, 'IMG_igual.png')]


def test_verificar_em_banco_ainda_nao_migrado(pasta, monkeypatch, capsys):
    import json

    from helpdesk.__main__ import main
    caminho = dados_ficticios.gerar(str(pasta / 'v1.db'), n_chamados=5)
    monkeypatch.setenv('HELPDESK_DB', caminho)
    assert main(['verificar']) == 0
    saida = json.loads(capsys.readouterr().out)
    assert '0002_auditoria' in saida['migracoes_pendentes'] and 'migrar' in saida['auditoria']
