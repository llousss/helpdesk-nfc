"""Regras de negócio testadas sem HTTP (camada de serviços)."""
import io
import os
import re
from types import SimpleNamespace

import pytest
from werkzeug.datastructures import FileStorage

from helpdesk import datas
from helpdesk.config import Config
from helpdesk.servicos import anexos, contas, etiquetas, notificacoes
from helpdesk.servicos import chamados as svc
from helpdesk.servicos import equipamentos as eqs
from helpdesk.servicos.auditoria import Ator

ADMIN = Ator('admin', 'admin', '127.0.0.1', 'Admin')


# ---------------------------------------------------------------- notificações

def _correio(pasta, **kw):
    env = {'HELPDESK_DB': str(pasta / 'h.db'), 'SECRET_KEY': 'k', 'EMAIL_ADMIN': 'ti@empresa.exemplo',
           'EMAIL_SENHA': 'x'}
    env.update(kw)
    return notificacoes.Correio(Config.do_ambiente(env=env))


def test_correio_respeita_dominios_e_modos(pasta):
    c = _correio(pasta, EMAIL_MODO='log')
    assert c.permitido('ana@empresa.exemplo') and c.permitido('TI@empresa.exemplo') and not c.permitido('x@gmail.com')
    assert not c.permitido('')
    c.enviar([('ana@empresa.exemplo', 'A', 'corpo'), ('x@gmail.com', 'B', 'corpo'), None, ('', 'C', 'c')])
    assert c.enviados == [('ana@empresa.exemplo', 'A')]
    d = _correio(pasta, EMAIL_MODO='desligado')
    d.enviar([('ana@empresa.exemplo', 'A', 'corpo')])
    assert d.enviados == []
    assert _correio(pasta, EMAIL_DOMINIOS='').permitido('x@gmail.com')


def test_correio_smtp_envia_numa_conexao_e_um_erro_nao_derruba_os_outros(pasta, monkeypatch):
    enviados = []

    class SMTPFalso:
        def __init__(self, host, porta, timeout):
            enviados.append(('conexao', host, porta))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self):
            pass

        def login(self, usuario, senha):
            enviados.append(('login', usuario))

        def send_message(self, msg):
            if msg['To'] == 'quebra@empresa.exemplo':
                raise RuntimeError('caixa cheia')
            enviados.append(('msg', msg['To'], msg['Subject']))

    monkeypatch.setattr(notificacoes.smtplib, 'SMTP', SMTPFalso)

    class ThreadNaHora:
        def __init__(self, target, args, daemon):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)

    monkeypatch.setattr(notificacoes.threading, 'Thread', ThreadNaHora)
    c = _correio(pasta, EMAIL_MODO='smtp')
    c.enviar([('quebra@empresa.exemplo', 'A', 'x'), ('ana@empresa.exemplo', 'B', 'y')])
    assert enviados == [('conexao', 'smtp.gmail.com', 587), ('login', 'responsavel.ti@empresa.exemplo'),
                        ('msg', 'ana@empresa.exemplo', 'B')]

    monkeypatch.setattr(notificacoes.smtplib, 'SMTP', lambda *a, **k: (_ for _ in ()).throw(OSError('sem rede')))
    c.enviar([('ana@empresa.exemplo', 'C', 'z')])  # falha de conexão só vai para o log


def test_textos_dos_emails():
    c = {'id': 7, 'nome': 'Ana', 'email': 'ana@empresa.exemplo', 'descricao': 'não imprime', 'problema': 'Não imprime',
         'status': 'Pendente', 'origem': 'etiqueta',
         'mais_um': [{'nome': 'Bia', 'email': 'BIA@empresa.exemplo'}, {'nome': 'Caio', 'email': None},
                     {'nome': 'Ana de novo', 'email': 'ana@empresa.exemplo'}]}
    eq = {'codigo': 'TI-0001', 'nome': 'Impressora RH', 'setor': 'RH', 'local': None}
    correio = SimpleNamespace(admin='ti@empresa.exemplo', url_painel='http://x')
    assert 'TI-0001' in notificacoes.confirmacao(c, eq)[2]
    assert 'etiqueta' in notificacoes.aviso_admin_novo(correio, c, eq)[2]
    assert '3 pessoas' in notificacoes.aviso_admin_prioridade(correio, c, eq, 3)[1]
    assert 'análise' in notificacoes.em_analise(c, None)[2]
    destinos = [m[0] for m in notificacoes.destinatarios_conclusao(c, eq, 'trocado o toner')]
    assert destinos == ['ana@empresa.exemplo', 'BIA@empresa.exemplo']


# ---------------------------------------------------------------- chamados

def test_formulario_valida():
    assert svc.validar_formulario('', 'a@b.c', 'x')
    assert 'e-mail' in svc.validar_formulario('A', 'sem-arroba', 'x')
    assert svc.validar_formulario('A', 'a@b.co', 'x') is None
    nome, email, desc = svc.ler_formulario({'nome': '  Ana   Paula ', 'email': ' a@b.co ', 'descricao': ' x '})
    assert (nome, email, desc) == ('Ana Paula', 'a@b.co', 'x')


def test_apoiar_e_status_pelo_servico(hd):
    tok = hd.entrar()
    cod = hd.cadastrar(tok)
    hd.abrir(hd.cliente(), cod, email='dono@empresa.exemplo')
    cid = hd.ultimo_id()
    from helpdesk.db.repositorios import equipamentos as repo_eq
    with hd.conexao() as conn:
        eq = repo_eq.obter(conn, cod)
        assert svc.apoiar(conn, hd.correio, 999, eq, 'Bia', '')[0] == 'inexistente'
        assert svc.apoiar(conn, hd.correio, cid, eq, 'Outro', 'DONO@empresa.exemplo')[0] == 'ja'
        assert svc.apoiar(conn, hd.correio, cid, eq, 'Bia', '')[0] == 'ok'
        situacao, _, msgs = svc.apoiar(conn, hd.correio, cid, eq, 'Caio', '')
        assert situacao == 'ok' and len(msgs) == 1  # terceira pessoa: aviso de prioridade
        with pytest.raises(svc.Erro):
            svc.mudar_status(conn, ADMIN, hd.correio, repo_eq.obter, cid, 'Inventado')
        assert svc.mudar_status(conn, ADMIN, hd.correio, repo_eq.obter, 999, svc.CONCLUIDO) == (None, [])
        antes, msgs = svc.mudar_status(conn, ADMIN, hd.correio, repo_eq.obter, cid, svc.ANDAMENTO)
        assert antes['status'] == svc.PENDENTE and [m[0] for m in msgs] == ['dono@empresa.exemplo']
        _, msgs = svc.mudar_status(conn, ADMIN, hd.correio, repo_eq.obter, cid, svc.PENDENTE)
        assert msgs == []  # voltar para Pendente não avisa ninguém
        assert svc.apoiar(conn, hd.correio, cid, eq, 'Davi', '')[0] == 'ok'
        svc.mudar_status(conn, ADMIN, hd.correio, repo_eq.obter, cid, svc.CONCLUIDO)
        assert svc.apoiar(conn, hd.correio, cid, eq, 'Eva', '')[0] == 'fechado'
        assert not svc.excluir(conn, ADMIN, 999)
    assert [r['acao'] for r in hd.auditoria()][-3:] == ['chamado.status', 'chamado.status', 'chamado.status']


# ---------------------------------------------------------------- contas

def test_contas_regras(hd):
    with hd.conexao() as conn:
        assert contas.criar_primeiro_admin(conn, 'Login Inválido!', 'senha-primeiro-1', '203.0.113.9')['login'] == 'admin'
        assert contas.criar_primeiro_admin(conn, 'admin', 'outra', None) is None  # já há admin
        contas.criar(conn, ADMIN, 'ana', 'Ana', 'tecnico', 'girassol azul no telhado')
        with pytest.raises(contas.Erro, match='Perfil'):
            contas.criar(conn, ADMIN, 'bia', 'Bia', 'gestor', 'senha-da-bia-1')  # gestor ainda sem cadastro
        with pytest.raises(contas.Erro, match='nome'):
            contas.criar(conn, ADMIN, 'bia', '   ', 'tecnico', 'senha-da-bia-1')
        with pytest.raises(contas.Erro, match='longa'):
            contas.criar(conn, ADMIN, 'bia', 'Bia', 'tecnico', 'x' * 201)
        with pytest.raises(contas.Erro, match='não encontrado'):
            contas.alterar(conn, ADMIN, 'ninguem', nome='X')
        with pytest.raises(contas.Erro, match='não encontrado'):
            contas.remover(conn, ADMIN, 'ninguem')
        with pytest.raises(contas.Erro, match='administrador'):
            contas.remover(conn, ADMIN, 'admin')
        with pytest.raises(contas.Erro, match='Senha atual'):
            contas.trocar_propria_senha(conn, ADMIN, 'ana', 'errada', 'caneca amarela de barro')
        u = contas.alterar(conn, ADMIN, 'ana', perfil='admin', nome='Ana Souza')
        assert u['admin'] and u['nome'] == 'Ana Souza'
    n = len(hd.auditoria())
    with hd.conexao() as conn:
        contas.alterar(conn, ADMIN, 'ana', nome='Ana Souza')  # nada mudou: não audita
    assert len(hd.auditoria()) == n
    linha = hd.auditoria('equipe.primeiro_admin')[0]
    assert linha['ip'] == '203.0.113.9'


def test_primeiro_admin_promove_conta_existente(hd):
    hd.contas.criar('admin', 'Era Técnico', 'tecnico', 'farol aceso na baia')
    with hd.conexao() as conn:
        u = contas.criar_primeiro_admin(conn, 'admin', 'senha-do-env-qualquer', None)
    assert u['admin'] and u['nome'] == 'Era Técnico'


# ---------------------------------------------------------------- equipamentos

def test_equipamentos_servico(hd):
    with hd.conexao() as conn:
        cod, erros = eqs.cadastrar(conn, ADMIN, {'tipo': 'Impressora', 'nome': 'Imp', 'setor': 'RH', 'codigo': 'x y'})
        assert cod is None and 'Código' in erros[0]
        cod, erros = eqs.cadastrar(conn, ADMIN, {'tipo': 'pc', 'nome': 'PC', 'setor': 'RH'})
        assert (cod, erros) == ('TI-0001', [])
        from helpdesk.db.repositorios import equipamentos as repo_eq
        eq = repo_eq.obter(conn, cod)
        assert eqs.editar(conn, ADMIN, eq, {'tipo': '', 'nome': '', 'setor': ''})  # erros: nada salvo
        assert eqs.editar(conn, ADMIN, eq, {'tipo': 'computador', 'nome': 'PC', 'setor': 'RH'}) == []
        assert not eqs.definir_ativo(conn, ADMIN, 'TI-9999', False)
        assert eqs.definir_ativo(conn, ADMIN, cod, True)  # já ativo: não audita
        assert eqs.importar(conn, ADMIN, [{'acao': 'erro'}]) == []
    assert [r['acao'] for r in hd.auditoria()] == ['equipamento.criar']  # edição sem mudança não audita
    assert eqs.interpretar_tipo('') is None and eqs.interpretar_tipo('Switch') == 'rede'
    assert eqs.interpretar_data('31/02/2027')[1]
    assert not eqs.garantia_vencida('não é data') and eqs.garantia_vencida('2000-01-01')
    assert eqs.ler_csv('') == ([], 'O arquivo está vazio.')
    assert 'títulos' in eqs.ler_csv('a;b\n1;2')[1]
    assert 'só tem o cabeçalho' in eqs.ler_csv('tipo;nome\n;\n')[1]
    linhas, aviso = eqs.ler_csv('tipo;nome\n' + 'pc;PC\n' * 5, limite_linhas=3)
    assert len(linhas) == 3 and 'primeiras 3' in aviso
    assert eqs.decodificar('ação'.encode('cp1252')) == 'ação' and eqs.decodificar(b'\x81\x8d') == '\x81\x8d'
    assert eqs.modelo_csv().startswith('﻿codigo;tipo')


# ---------------------------------------------------------------- anexos, etiquetas e datas

def _arquivo(nome, dados=b'x'):
    return FileStorage(stream=io.BytesIO(dados), filename=nome)


def test_anexos_do_formulario_e_foto(pasta):
    destino = pasta / 'up'
    destino.mkdir()
    png, mp4 = b'\x89PNG\r\n\x1a\n' + b'0' * 50, b'\x00\x00\x00\x18ftypmp42' + b'0' * 50
    _, erros = anexos.salvar_lote([_arquivo('a.png', png), _arquivo('x.exe', b'MZ')], str(destino))
    assert len(erros) == 1 and os.listdir(destino) == []  # tudo ou nada
    salvos, erros = anexos.salvar_lote([_arquivo('a.png', png), _arquivo('a.png', png), _arquivo('v.MP4', mp4),
                                        _arquivo(''), None], str(destino))
    imagens, videos, originais = anexos.separar(salvos)
    assert not erros and len(imagens) == 2 and imagens[0] != imagens[1] and len(videos) == 1  # não sobrescreve
    assert sorted(os.listdir(destino)) == sorted(imagens + videos)
    assert all(re.fullmatch(r'IMG_[0-9a-f]{32}\.png', n) for n in imagens) and videos[0].endswith('.mp4')  # aleatório
    assert originais[imagens[0]] == ('a.png', len(png))
    assert anexos.salvar_foto(None, str(destino)) == (None, None)
    assert 'não é uma foto' in anexos.salvar_foto(_arquivo('f.jpg', b'GIF00a'), str(destino))[1]
    grande = b'\xff\xd8\xff' + b'0' * anexos.FOTO_MAX_BYTES
    assert '15 MB' in anexos.salvar_foto(_arquivo('f.jpg', grande), str(destino))[1]
    for cabeca, ext in ((b'\x89PNG\r\n\x1a\n', 'png'), (b'GIF89a', 'gif'), (b'RIFF0000WEBP', 'webp'),
                        (b'0000ftypheic', 'heic')):
        assert anexos.tipo_imagem(cabeca) == ext


def test_qr_e_datas():
    assert etiquetas.url_etiqueta('http://x', 'TI-1') == 'http://x/e/TI-1'
    assert '<svg' in etiquetas.qr('http://x', 'TI-1')
    assert datas.ler_data(None) is None and datas.ler_data('lixo') is None
    assert datas.horas_entre('2026-01-01 00:00:00', None) is None
    assert datas.horas_entre('2026-01-01 00:00:00', '2026-01-01 02:00:00') == 2
    assert datas.mediana([]) is None and datas.mediana([3, 1, 2]) == 2 and datas.mediana([1, 2]) == 1.5


def test_filtros_de_template():
    from helpdesk import web
    assert web.f_duracao(None) == '—' and web.f_duracao(0.2) == '12 min' and web.f_duracao(5) == '5 h'
    assert web.f_duracao(24) == '1 dia' and web.f_duracao(36) == '1,5 dias'
    assert web.f_pessoas(1) == '1 pessoa' and web.f_pessoas(2) == '2 pessoas'
    assert web.f_dia(None) == '' and web.f_dia('2026-03-04') == '04/03/2026' and web.f_dia('x') == 'x'
    assert web.f_quando(None) == '' and web.f_data_hora(None) == ''
    assert web.f_quando(datas.agora()).startswith('hoje') and web.f_quando(datas.ha(1)).startswith('ontem')
    assert web.f_quando('2020-05-01 12:00:00') == '01/05/2020'
    assert str(web.f_destacar('<b>', '')) == '&lt;b&gt;'
