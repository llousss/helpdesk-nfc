"""Testes de comportamento do HelpDesk V1 (etiquetas QR/NFC, +1, área do TI, migração, usuários).

São os 42 testes da V1 (unittest) convertidos para pytest sem mudar o que verificam. O acesso ao app passa pela
fixture `hd` (tests/apoio.py), para os testes não dependerem da organização interna do código.

Rodar (da pasta HelpDesk):  python -m pytest
Usa banco e uploads temporários e EMAIL_MODO=log: nenhum e-mail é enviado e o helpdesk.db real não é tocado.
"""
import html as h
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest
from conftest import JPEG, RAIZ, SQL_ANTIGO


def _conteudo_previa(r):
    m = re.search(r'<textarea name="conteudo" hidden>(.*?)</textarea>', r.get_data(as_text=True), re.S)
    return h.unescape(m.group(1))


# ---------------------------------------------------------------- migração

class TestMigracao:
    def test_banco_antigo_migra_sem_perder_chamados_e_faz_backup(self, hd, pasta):
        caminho = str(pasta / 'antigo.db')
        with closing(sqlite3.connect(caminho)) as conn, conn:
            conn.execute(SQL_ANTIGO)
            conn.execute("INSERT INTO chamados (nome, email, descricao, status, data_hora) VALUES "
                         "('Zé', 'ze@x.com', 'não imprime', 'Concluído', '2025-12-01 10:00:00')")
        feito, backup = hd.migrar(caminho, str(pasta / 'bk'))
        assert feito
        assert backup and os.path.exists(backup)
        with closing(sqlite3.connect(backup)) as b:  # backup tem o esquema antigo
            assert 'equipamento_codigo' not in {r[1] for r in b.execute('PRAGMA table_info(chamados)')}
        with closing(sqlite3.connect(caminho)) as conn, conn:
            linha = conn.execute('SELECT nome, descricao, status, data_hora, equipamento_codigo FROM chamados').fetchone()
            assert linha == ('Zé', 'não imprime', 'Concluído', '2025-12-01 10:00:00', None)
            assert conn.execute('PRAGMA user_version').fetchone()[0] == hd.versao_esquema
        # Idempotente: segunda vez não faz nada nem cria outro backup.
        feito2, backup2 = hd.migrar(caminho, str(pasta / 'bk'))
        assert (feito2, backup2) == ([], None)
        assert len(os.listdir(pasta / 'bk')) == 1

    def test_banco_com_data_conclusao_ja_existente(self, hd, pasta):  # caso do HelpDesk-legado
        caminho = str(pasta / 'gr.db')
        with closing(sqlite3.connect(caminho)) as conn, conn:
            conn.execute(SQL_ANTIGO)
            conn.execute('ALTER TABLE chamados ADD COLUMN data_conclusao TIMESTAMP')
        feito, _ = hd.migrar(caminho, str(pasta / 'bk'))
        assert feito
        with closing(sqlite3.connect(caminho)) as conn:
            colunas = [r[1] for r in conn.execute('PRAGMA table_info(chamados)')]
        assert colunas.count('data_conclusao') == 1  # a coluna que já existia não é criada de novo
        assert 'equipamento_codigo' in colunas

    def test_banco_novo_nao_gera_backup(self, hd, pasta):
        _, backup = hd.migrar(str(pasta / 'novo.db'), str(pasta / 'bk'))
        assert backup is None


# ---------------------------------------------------------------- etiqueta (QR / NFC)

class TestEtiqueta:
    def test_fluxo_completo_qr(self, hd):
        tok = hd.entrar()
        cod = hd.cadastrar(tok)
        assert cod == 'TI-0001'
        anon = hd.cliente()
        r = anon.get(f'/e/{cod}')
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert 'Impressora Brother' in html
        assert 'Papel atolado' in html
        assert 'Também estou com esse problema' not in html

        r = hd.abrir(anon, cod, descricao='bandeja 2', foto=(io.BytesIO(JPEG), 'f.jpg'))
        assert r.status_code == 302
        cid = hd.ultimo_id()
        assert f'/e/ok/{cid}' in r.location
        ok = anon.get(r.location).get_data(as_text=True)
        assert f'#{cid}' in ok
        c = hd.chamado(cid)
        assert (c['equipamento_codigo'], c['problema'], c['origem'], c['status']) == \
            (cod, 'Papel atolado', 'etiqueta', 'Pendente')
        assert c['descricao'] == 'Papel atolado: bandeja 2'
        assert c['imagem_filename'].endswith('.jpg')
        destinos = [d for d, _ in hd.correio.enviados]
        assert destinos == ['ana@empresa.exemplo', hd.correio.admin]
        assert cod in hd.correio.enviados[1][1]

        # Outra pessoa: vê o aviso e dá +1 (sem e-mail para ninguém).
        outro = hd.cliente()
        html = outro.get(f'/e/{cod}').get_data(as_text=True)
        assert 'Também estou com esse problema' in html
        hd.correio.enviados.clear()
        r = outro.post(f'/e/{cod}/mais-um', data={'chamado': cid, 'nome': 'Bruno', 'email': 'bruno@empresa.exemplo'})
        assert r.status_code == 302
        assert 'mais_um=1' in r.location
        assert '2 pessoas' in outro.get(r.location).get_data(as_text=True)
        assert hd.correio.enviados == []

        # +1 repetido da mesma pessoa não conta de novo.
        r = outro.post(f'/e/{cod}/mais-um', data={'chamado': cid, 'nome': ' bruno ', 'email': ''})
        assert 'ja=1' in r.location
        # Terceira pessoa -> UM aviso de prioridade para o TI; a quarta não gera outro.
        hd.cliente().post(f'/e/{cod}/mais-um', data={'chamado': cid, 'nome': 'Carla'})
        assert len(hd.correio.enviados) == 1
        assert '3 pessoas' in hd.correio.enviados[0][1]
        hd.cliente().post(f'/e/{cod}/mais-um', data={'chamado': cid, 'nome': 'Davi'})
        assert len(hd.correio.enviados) == 1

        # Lista do TI mostra equipamento e +3.
        html = hd.c.get('/admin').get_data(as_text=True)
        assert 'Impressora Brother' in html
        assert '+3' in html

        # Concluir: quem abriu + quem deu +1 com e-mail (Bruno); Carla/Davi não deixaram e-mail.
        hd.correio.enviados.clear()
        r = hd.c.post(f'/status/{cid}', data={'_csrf': tok, 'status': 'Concluído', 'solucao': 'Rolete trocado'})
        assert r.status_code == 302
        assert sorted(d for d, _ in hd.correio.enviados) == ['ana@empresa.exemplo', 'bruno@empresa.exemplo']
        c = hd.chamado(cid)
        assert c['solucao'] == 'Rolete trocado'
        assert c['data_conclusao']

        # +1 em chamado concluído é recusado com mensagem; ficha mostra histórico e solução.
        r = hd.cliente().post(f'/e/{cod}/mais-um', data={'chamado': cid, 'nome': 'Eva'})
        assert r.status_code == 409
        ficha = hd.c.get(f'/admin/equipamentos/{cod}').get_data(as_text=True)
        assert 'Rolete trocado' in ficha
        assert 'Histórico de chamados' in ficha

    def test_dois_abertos_e_toque_duplo(self, hd):
        tok = hd.entrar()
        cod = hd.cadastrar(tok)
        anon = hd.cliente()
        hd.abrir(anon, cod, 'Papel atolado')
        primeiro = hd.ultimo_id()
        r = hd.abrir(anon, cod, 'Papel atolado')  # reenvio: devolve o mesmo
        assert f'/e/ok/{primeiro}' in r.location
        assert hd.ultimo_id() == primeiro
        hd.abrir(anon, cod, 'Sem toner ou tinta')
        html = hd.cliente().get(f'/e/{cod}').get_data(as_text=True)
        assert '2 chamados abertos' in html
        assert html.count('Também estou com esse problema') == 2

    def test_validacoes(self, hd):
        tok = hd.entrar()
        cod = hd.cadastrar(tok)
        anon = hd.cliente()
        r = hd.abrir(anon, cod, problema='inventado')
        assert r.status_code == 400
        r = hd.abrir(anon, cod, problema='Outro')
        assert 'Conte em poucas palavras' in r.get_data(as_text=True)
        r = hd.abrir(anon, cod, email='sem-arroba')
        assert r.status_code == 400
        r = hd.abrir(anon, cod, foto=(io.BytesIO(b'<html>oi</html>'), 'x.jpg'))
        assert 'não é uma foto' in r.get_data(as_text=True)
        assert hd.ultimo_id() is None

    def test_codigo_desconhecido_e_desativado(self, hd):
        r = hd.c.get('/e/TI-9999')
        assert r.status_code == 404
        html = r.get_data(as_text=True)
        assert 'Etiqueta não cadastrada' in html
        assert '/abrir-chamado?etiqueta=TI-9999' in html
        r = hd.c.post('/abrir-chamado', data={'etiqueta': 'TI-9999', 'nome': 'A', 'email': 'a@b.com', 'descricao': 'x'})
        assert r.status_code == 302
        assert '[Etiqueta TI-9999 não cadastrada]' in hd.chamado(hd.ultimo_id())['descricao']
        assert '<script>' not in hd.c.get('/e/%3Cscript%3E').get_data(as_text=True)

        tok = hd.entrar()
        cod = hd.cadastrar(tok)
        hd.c.post(f'/admin/equipamentos/{cod}/ativo', data={'_csrf': tok, 'ativo': '0'})
        html = hd.cliente().get(f'/e/{cod}').get_data(as_text=True)
        assert 'Equipamento desativado' in html
        assert hd.abrir(hd.cliente(), cod).status_code == 404

    def test_tecnico_logado_ve_atalho_da_ficha(self, hd):
        tok = hd.entrar()
        cod = hd.cadastrar(tok)
        assert 'Ver ficha e histórico' in hd.c.get(f'/e/{cod}').get_data(as_text=True)
        assert 'Ver ficha e histórico' not in hd.cliente().get(f'/e/{cod}').get_data(as_text=True)

    def test_sucesso_so_para_quem_abriu(self, hd):
        tok = hd.entrar()
        cod = hd.cadastrar(tok)
        hd.abrir(hd.cliente(), cod)
        r = hd.cliente().get(f'/e/ok/{hd.ultimo_id()}')
        assert r.status_code == 302

    def test_limite_por_ip(self, hd):
        tok = hd.entrar()
        cod = hd.cadastrar(tok)
        anon = hd.cliente()
        problemas = ['Não imprime', 'Papel atolado', 'Sem toner ou tinta', 'Impressão falhada ou manchada']
        codigos = [hd.abrir(anon, cod, problemas[i % 4], email=f'p{i}@x.com').status_code for i in range(7)]
        assert codigos[-1] == 429


# ---------------------------------------------------------------- área do TI

class TestAreaTI:
    def test_rotas_exigem_login(self, hd):
        for url in ('/admin', '/admin/equipamentos', '/admin/ranking', '/admin/etiquetas',
                    '/admin/equipamentos/novo', '/admin/equipamentos/exportar.csv'):
            r = hd.c.get(url)
            assert r.status_code == 302, url
            assert '/login' in r.location

    def test_login_volta_para_a_pagina_pedida_sem_redirecionamento_aberto(self, hd):
        hd.entrar(hd.cliente())  # primeiro acesso cria o admin e cadastra o app autenticador
        r = hd.logar(hd.c, proximo='/admin/ranking')  # senha + código do app
        assert r.location == '/admin/ranking'
        r = hd.logar(hd.cliente(), proximo='//evil.com')
        assert r.location == '/admin'

    def test_csrf(self, hd):
        hd.entrar()
        r = hd.c.post('/admin/equipamentos/novo', data={'tipo': 'impressora', 'nome': 'X', 'setor': 'Y'})
        assert r.status_code == 400
        r = hd.c.post('/status/1', data={'status': 'Concluído', '_csrf': 'errado'})
        assert r.status_code == 400

    def test_busca_nao_injeta_html(self, hd):
        hd.c.post('/abrir-chamado', data={'nome': 'A', 'email': 'a@b.com', 'descricao': '<img src=x onerror=alert(1)> teste'})
        hd.entrar()
        html = hd.c.get('/admin?q=teste').get_data(as_text=True)
        assert '<img src=x' not in html
        assert '<mark>teste</mark>' in html

    def test_cadastro_edicao_e_codigos(self, hd):
        tok = hd.entrar()
        assert hd.cadastrar(tok) == 'TI-0001'
        assert hd.cadastrar(tok, codigo='ti-0042') == 'TI-0042'
        assert hd.cadastrar(tok) == 'TI-0043'
        r = hd.c.post('/admin/equipamentos/novo', data={'_csrf': tok, 'tipo': 'impressora', 'nome': 'X',
                                                       'setor': 'Y', 'codigo': 'TI-0042'})
        assert 'já está em uso' in r.get_data(as_text=True)
        r = hd.c.post('/admin/equipamentos/novo', data={'_csrf': tok, 'nome': '', 'setor': ''})
        assert r.status_code == 400
        r = hd.c.post('/admin/equipamentos/TI-0001/editar', data={'_csrf': tok, 'tipo': 'computador', 'nome': 'PC',
                                                                  'setor': 'RH', 'garantia': '31/12/2030'})
        assert r.status_code == 302
        e = hd.equipamento('TI-0001')
        assert (e['tipo'], e['nome'], e['garantia']) == ('computador', 'PC', '2030-12-31')

    def test_inventario_busca_filtro_e_etiquetas(self, hd):
        tok = hd.entrar()
        hd.cadastrar(tok, nome='Impressora RH', setor='RH')
        hd.cadastrar(tok, tipo='computador', nome='PC Financeiro', setor='Financeiro', ip='198.51.100.108')
        html = hd.c.get('/admin/equipamentos?q=198.51.100.108').get_data(as_text=True)
        assert 'PC Financeiro' in html
        assert 'Impressora RH</b>' not in html
        html = hd.c.get('/admin/equipamentos?tipo=impressora').get_data(as_text=True)
        assert 'Impressora RH' in html
        assert 'PC Financeiro</b>' not in html
        r = hd.c.post('/admin/etiquetas', data={'_csrf': tok, 'c': ['TI-0001', 'TI-0002'], 'tamanho': 'p'})
        html = r.get_data(as_text=True)
        assert html.count('class="etq-impressa"') == 2
        assert 'http://helpdesk.teste/e/TI-0002' in html
        assert '<svg' in html
        assert 'folha-p' in html
        assert html.count('class="etq-alvo"') == 2  # área da tag NFC marcada, ao lado do QR
        assert 'Aproxime' in html and 'Câmera' in html

    def test_importacao_csv(self, hd):
        tok = hd.entrar()
        hd.cadastrar(tok, codigo='TI-0005')
        csv_txt = ('codigo;tipo;nome;setor;local;garantia\r\n'
                   ';Impressora;Impressora Térreo;Recepção;Térreo;15/03/2027\r\n'
                   'TI-0005;Computador;PC atualizado;TI;;\r\n'
                   ';Geladeira;Coisa;;;\r\n'
                   ';pc;PC Conferência;Armazém;Conferência;32/13/2027\r\n').encode('cp1252')
        r = hd.c.post('/admin/equipamentos/importar', data={'_csrf': tok, 'etapa': 'previa',
                                                            'arquivo': (io.BytesIO(csv_txt), 'inv.csv')},
                      content_type='multipart/form-data')
        html = r.get_data(as_text=True)
        assert r.status_code == 200
        assert 'Impressora Térreo' in html
        assert 'Importar 2 equipamento(s)' in html
        with hd.conexao() as conn:
            assert conn.execute('SELECT COUNT(*) FROM equipamentos').fetchone()[0] == 1  # nada gravado ainda
        r = hd.c.post('/admin/equipamentos/importar', data={'_csrf': tok, 'etapa': 'confirmar',
                                                            'conteudo': _conteudo_previa(r)})
        assert r.status_code == 302
        assert hd.equipamento('TI-0005')['nome'] == 'PC atualizado'
        assert hd.equipamento('TI-0006')['nome'] == 'Impressora Térreo'
        with hd.conexao() as conn:
            assert conn.execute('SELECT COUNT(*) FROM equipamentos').fetchone()[0] == 2
        r = hd.c.get('/admin/etiquetas?importados=1')
        assert r.get_data(as_text=True).count('class="etq-impressa"') == 2

    def test_exportar_csv_protege_formula(self, hd):
        tok = hd.entrar()
        hd.cadastrar(tok, nome='=HYPERLINK("x")')
        r = hd.c.get('/admin/equipamentos/exportar.csv')
        assert "'=HYPERLINK" in r.get_data(as_text=True)

    def test_ranking_e_ficha(self, hd):
        tok = hd.entrar()
        cod = hd.cadastrar(tok)
        hd.cadastrar(tok, nome='Sem problema')
        anon = hd.cliente()
        hd.abrir(anon, cod, 'Papel atolado')
        hd.abrir(anon, cod, 'Sem toner ou tinta')
        html = hd.c.get('/admin/ranking').get_data(as_text=True)
        assert 'Impressora Brother' in html
        assert 'Compensa trocar' in html
        assert '1 equipamento(s) sem nenhum chamado' in html
        ficha = hd.c.get(f'/admin/equipamentos/{cod}').get_data(as_text=True)
        assert '2 chamados' in ficha

    def test_formulario_comum_continua_funcionando(self, hd):
        r = hd.c.post('/abrir-chamado', data={'nome': 'Zé', 'email': 'ze@empresa.exemplo', 'descricao': 'sem rede',
                                              'anexos[]': (io.BytesIO(JPEG), 'print.png')},
                      content_type='multipart/form-data')
        assert r.status_code == 302
        assert 'Chamado #1' in hd.c.get(r.location).get_data(as_text=True)
        assert [d for d, _ in hd.correio.enviados] == ['ze@empresa.exemplo', hd.correio.admin]
        tok = hd.entrar()
        hd.correio.enviados.clear()
        hd.c.post('/status/1', data={'_csrf': tok, 'status': 'Em Andamento'})
        hd.c.post('/status/1', data={'_csrf': tok, 'status': 'Em Andamento'})  # repetir não reenvia
        assert len(hd.correio.enviados) == 1
        r = hd.c.post('/delete/1', data={'_csrf': tok})
        assert r.status_code == 302
        assert hd.ultimo_id() is None  # some da lista (ultimo_id ignora chamados excluídos)


# ---------------------------------------------------------------- regressões apontadas em revisões

class TestRegressoesRevisao:
    def _importar(self, hd, tok, texto):
        r = hd.c.post('/admin/equipamentos/importar', data={'_csrf': tok, 'etapa': 'previa',
                                                            'arquivo': (io.BytesIO(texto.encode('utf-8')), 'x.csv')},
                      content_type='multipart/form-data')
        return hd.c.post('/admin/equipamentos/importar', data={'_csrf': tok, 'etapa': 'confirmar',
                                                               'conteudo': _conteudo_previa(r)})

    def test_csv_codigo_automatico_nao_colide_com_explicito(self, hd):
        tok = hd.entrar()
        r = self._importar(hd, tok, 'codigo;tipo;nome;setor\n;Impressora;Imp A;Fat\nTI-0001;Impressora;Imp B;Fat\n')
        assert r.status_code == 302
        assert hd.equipamento('TI-0001')['nome'] == 'Imp B'
        assert hd.equipamento('TI-0002')['nome'] == 'Imp A'

    def test_csv_atualizacao_nao_apaga_colunas_ausentes(self, hd):
        tok = hd.entrar()
        hd.cadastrar(tok, ip='198.51.100.61', serie='ABC', garantia='31/12/2030')
        self._importar(hd, tok, 'codigo;tipo;nome;setor\nTI-0001;Impressora;Nome novo;Fat\n')
        e = hd.equipamento('TI-0001')
        assert (e['nome'], e['ip'], e['serie'], e['garantia']) == ('Nome novo', '198.51.100.61', 'ABC', '2030-12-31')

    def test_login_com_acento_nao_quebra(self, hd):
        r = hd.c.post('/login', data={'username': 'joão', 'password': 'senhaçã'})
        assert r.status_code == 200
        assert 'Usuário ou senha incorretos' in r.get_data(as_text=True)

    def test_homonimos_com_emails_diferentes_contam_dois(self, hd):
        tok = hd.entrar()
        cod = hd.cadastrar(tok)
        hd.abrir(hd.cliente(), cod, nome='Ana Souza', email='ana1@x.com')
        cid = hd.ultimo_id()
        r = hd.cliente().post(f'/e/{cod}/mais-um', data={'chamado': cid, 'nome': 'Ana Souza', 'email': 'ana2@x.com'})
        assert 'ja=1' not in r.location

    def test_reconcluir_mantem_data_de_conclusao(self, hd):
        tok = hd.entrar()
        cod = hd.cadastrar(tok)
        hd.abrir(hd.cliente(), cod)
        cid = hd.ultimo_id()
        hd.c.post(f'/status/{cid}', data={'_csrf': tok, 'status': 'Concluído', 'solucao': 'toner trocado'})
        with hd.conexao() as conn:
            conn.execute("UPDATE chamados SET data_conclusao = '2020-01-01 00:00:00' WHERE id = ?", (cid,))
        hd.c.post(f'/status/{cid}', data={'_csrf': tok, 'status': 'Concluído', 'solucao': 'nota depois'})
        c = hd.chamado(cid)
        assert (c['data_conclusao'], c['solucao']) == ('2020-01-01 00:00:00', 'nota depois')

    def test_redirecionamento_com_tab_bloqueado(self, hd):
        hd.entrar(hd.cliente())
        r = hd.logar(hd.c, proximo='/\t/evil.com')
        assert r.location == '/admin'

    def test_destaque_nao_quebra_entidade(self, hd):
        hd.c.post('/abrir-chamado', data={'nome': 'A', 'email': 'a@b.com', 'descricao': 'Tom & Jerry "x"'})
        hd.entrar()
        html = hd.c.get('/admin?q=amp').get_data(as_text=True)
        assert '&<mark>' not in html
        html = hd.c.get('/admin?q=jerry').get_data(as_text=True)
        assert 'Tom &amp; <mark>Jerry</mark>' in html

    def test_filtro_por_id_exato(self, hd):
        for i in range(12):
            hd.c.post('/abrir-chamado', data={'nome': 'A', 'email': f'a{i}@b.com', 'descricao': f'p{i}'})
            hd.resetar_limitador()
        hd.entrar()
        html = hd.c.get('/admin?id=1').get_data(as_text=True)
        assert '>#1<' in html
        assert '>#11<' not in html

    def test_mais_um_nao_ve_email_de_quem_abriu(self, hd):
        tok = hd.entrar()
        cod = hd.cadastrar(tok)
        hd.abrir(hd.cliente(), cod, email='dono@empresa.exemplo')
        cid = hd.ultimo_id()
        outro = hd.cliente()
        outro.post(f'/e/{cod}/mais-um', data={'chamado': cid, 'nome': 'Bia'})
        assert 'dono@empresa.exemplo' not in outro.get(f'/e/ok/{cid}').get_data(as_text=True)

    def test_email_externo_nao_recebe(self, hd):
        r = hd.c.post('/abrir-chamado', data={'nome': 'X', 'email': 'vitima@externo.com', 'descricao': 'phishing'})
        assert r.status_code == 302  # o chamado abre
        assert [d for d, _ in hd.correio.enviados] == [hd.correio.admin]  # só o TI é avisado

    def test_formulario_comum_valida_email_e_limita(self, hd):
        r = hd.c.post('/abrir-chamado', data={'nome': 'A', 'email': 'sem-arroba', 'descricao': 'x'})
        assert r.status_code == 400
        cod = [hd.c.post('/abrir-chamado', data={'nome': 'A', 'email': f'a{i}@b.com', 'descricao': 'x'}).status_code
               for i in range(7)]
        assert cod[-1] == 429


# ---------------------------------------------------------------- usuários do TI

class TestUsuarios:
    def _criar(self, hd, tok, login='ana.souza', nome='Ana Souza', perfil='tecnico', senha='girassol azul no telhado'):
        return hd.c.post('/admin/equipe', data={'_csrf': tok, 'acao': 'criar', 'login': login, 'nome': nome,
                                                'perfil': perfil, 'senha': senha, 'senha2': senha})

    def _login(self, hd, login, senha):
        cli = hd.cliente()
        return cli, hd.logar(cli, login, senha)  # senha + código do app, se a conta tiver

    def test_primeiro_acesso_vira_admin_e_env_deixa_de_valer(self, hd):
        assert not hd.contas.existe_algum()
        assert 'Primeiro acesso' in hd.c.get('/login').get_data(as_text=True)
        hd.entrar()
        u = hd.contas.obter('admin')
        assert u['admin'] and u['ativo']
        assert 'Primeiro acesso' not in hd.cliente().get('/login').get_data(as_text=True)
        hd.contas.alterar('admin', senha='montanha fria de julho')
        _, r = self._login(hd, 'admin', 'senha-teste')  # senha do .env não entra mais
        assert r.status_code == 200
        _, r = self._login(hd, 'admin', 'montanha fria de julho')
        assert r.status_code == 302

    def test_tecnico_entra_e_nao_ve_equipe(self, hd):
        tok = hd.entrar()
        hd.reautenticar(hd.c)  # criar/convidar/senha de outra pessoa pedem confirmação de identidade
        assert self._criar(hd, tok).status_code == 302
        cli, r = self._login(hd, 'Ana.Souza', 'girassol azul no telhado')
        assert r.status_code == 302
        html = cli.get('/admin').get_data(as_text=True)
        assert 'Ana' in html
        assert '/admin/equipe' not in html
        assert cli.get('/admin/equipe').status_code == 403
        assert cli.get('/admin/equipamentos').status_code == 200

    def test_desativar_e_trocar_senha_derrubam_sessao(self, hd):
        tok = hd.entrar()
        hd.reautenticar(hd.c)  # criar/convidar/senha de outra pessoa pedem confirmação de identidade
        self._criar(hd, tok)
        cli, _ = self._login(hd, 'ana.souza', 'girassol azul no telhado')
        assert cli.get('/admin').status_code == 200
        hd.c.post('/admin/equipe', data={'_csrf': tok, 'acao': 'senha', 'login': 'ana.souza',
                                         'senha': 'janela aberta pro quintal', 'senha2': 'janela aberta pro quintal'})
        assert cli.get('/admin').status_code == 302
        cli, r = self._login(hd, 'ana.souza', 'janela aberta pro quintal')
        assert r.status_code == 302
        hd.c.post('/admin/equipe', data={'_csrf': tok, 'acao': 'desativar', 'login': 'ana.souza'})
        assert cli.get('/admin').status_code == 302
        _, r = self._login(hd, 'ana.souza', 'janela aberta pro quintal')
        assert r.status_code == 200

    def test_validacoes_da_equipe(self, hd):
        tok = hd.entrar()
        hd.reautenticar(hd.c)  # criar/convidar/senha de outra pessoa pedem confirmação de identidade
        assert 'Login: minúsculas' in self._criar(hd, tok, login='Ana Souza').get_data(as_text=True)
        assert 'pelo menos 12' in self._criar(hd, tok, senha='curta').get_data(as_text=True)
        assert 'vazadas' in self._criar(hd, tok, senha='qwerty123456').get_data(as_text=True)
        assert 'empresa' in self._criar(hd, tok, senha='Helpdesk.Admin.2026').get_data(as_text=True)
        self._criar(hd, tok)
        assert 'Já existe' in self._criar(hd, tok).get_data(as_text=True)
        r = hd.c.post('/admin/equipe', data={'_csrf': tok, 'acao': 'desativar', 'login': 'admin'}, follow_redirects=True)
        assert 'próprio usuário' in r.get_data(as_text=True)
        with pytest.raises(hd.contas.Erro):
            hd.contas.alterar('admin', perfil='tecnico')  # último admin

    def test_minha_senha(self, hd):
        tok = hd.entrar()
        r = hd.c.post('/admin/minha-senha', data={'_csrf': tok, 'atual': 'errada', 'nova': 'caneca amarela de barro',
                                                  'nova2': 'caneca amarela de barro'}, follow_redirects=True)
        assert 'Senha atual incorreta' in r.get_data(as_text=True)
        r = hd.c.post('/admin/minha-senha', data={'_csrf': tok, 'atual': 'senha-teste', 'nova': 'caneca amarela de barro',
                                                  'nova2': 'caneca amarela de barro'})
        assert r.status_code == 302
        assert hd.c.get('/admin').status_code == 200  # continua logado neste navegador

    def test_quem_atendeu_fica_registrado(self, hd):
        tok = hd.entrar()
        hd.reautenticar(hd.c)  # criar/convidar/senha de outra pessoa pedem confirmação de identidade
        self._criar(hd, tok)
        hd.c.post('/abrir-chamado', data={'nome': 'Zé', 'email': 'ze@empresa.exemplo', 'descricao': 'sem rede'})
        cli, _ = self._login(hd, 'ana.souza', 'girassol azul no telhado')
        tok_ana = hd.token(cli)
        cli.post('/status/1', data={'_csrf': tok_ana, 'status': 'Em Andamento'})
        assert hd.chamado(1)['atendido_por'] == 'Ana Souza'
        assert hd.chamado(1)['responsavel'] == 'ana.souza'  # quem iniciou sem responsável vira o responsável
        assert 'Ana Souza' in cli.get('/admin').get_data(as_text=True)

    def test_login_recriado_nao_herda_sessao_antiga(self, hd):
        tok = hd.entrar()
        hd.reautenticar(hd.c)  # criar/convidar/senha de outra pessoa pedem confirmação de identidade
        self._criar(hd, tok)
        cli, _ = self._login(hd, 'ana.souza', 'girassol azul no telhado')
        hd.contas.alterar('ana.souza', ativo=False)
        hd.contas.remover('ana.souza')
        hd.contas.criar('ana.souza', 'Outra Ana', 'tecnico', 'tapete roxo na escada')
        assert cli.get('/admin').status_code == 302

    def test_tecnicos_criados_antes_do_primeiro_acesso_nao_trancam_o_sistema(self, hd):
        hd.contas.criar('bruno', 'Bruno', 'tecnico', 'bicicleta laranja ao sol')
        assert 'Primeiro acesso' in hd.c.get('/login').get_data(as_text=True)
        hd.entrar()
        assert hd.contas.obter('admin')['admin']

    def test_admin_redefine_propria_senha_na_equipe_e_continua_logado(self, hd):
        tok = hd.entrar()
        hd.c.post('/admin/equipe', data={'_csrf': tok, 'acao': 'senha', 'login': 'admin',
                                         'senha': 'pipoca doce no cinema', 'senha2': 'pipoca doce no cinema'})
        assert hd.c.get('/admin').status_code == 200

    def test_renomear_na_equipe(self, hd):
        tok = hd.entrar()
        hd.c.post('/admin/equipe', data={'_csrf': tok, 'acao': 'nome', 'login': 'admin', 'nome': 'Carla Dias'})
        assert hd.contas.obter('admin')['nome'] == 'Carla Dias'

    def test_usuarios_py_json_contrato_do_painel(self, hd):
        def chamar(pedido):
            r = subprocess.run([sys.executable, os.path.join(RAIZ, 'usuarios.py'), 'json'], cwd=RAIZ,
                               input=json.dumps(pedido), capture_output=True, text=True, encoding='utf-8',
                               env=dict(os.environ, PYTHONIOENCODING='utf-8'), timeout=60)
            return json.loads([linha for linha in r.stdout.splitlines() if linha.strip()][-1])

        r = chamar({'acao': 'criar', 'login': 'bruno', 'nome': 'Bruno Alves', 'senha': 'bicicleta laranja ao sol'})
        assert r['ok'], r
        assert [u['login'] for u in r['usuarios']] == ['bruno']
        assert 'senha' not in json.dumps(r)
        assert hd.contas.obter('bruno')['perfil'] == 'tecnico'
        assert not chamar({'acao': 'senha', 'login': 'bruno', 'senha': 'curta'})['ok']
        assert not chamar({'acao': 'desativar', 'login': 'bruno'})['usuarios'][0]['ativo']
        assert not chamar({'acao': 'inventada'})['ok']
