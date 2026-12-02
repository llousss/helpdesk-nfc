"""Configurações em telas (fase 04): histórico de versões, restauração, categorias, textos dos e-mails, domínios,
endereço das etiquetas e segurança (com reautenticação)."""
import json

import pytest

from helpdesk.servicos import categorias, dois_fatores, notificacoes
from helpdesk.servicos import configuracoes as cfg
from helpdesk.servicos.auditoria import PAINEL


@pytest.fixture(autouse=True)
def _limpa_memoria():
    """Categorias e textos vivem em memória do processo: cada teste começa e termina nos padrões."""
    categorias.redefinir()
    notificacoes.definir_textos({})
    yield
    categorias.redefinir()
    notificacoes.definir_textos({})


@pytest.fixture
def adm(hd):
    return hd.entrar_como('adm', 'admin', reautenticado=True)


def _post(adm, rota_='/admin/configuracoes', **dados):
    return adm.cliente.post(rota_, data={'_csrf': adm.token, **dados})


def _versoes(hd, secao):
    with hd.conexao() as conn:
        return cfg.historico(conn, secao)


def _restaurar(adm, secao, versao_id):
    return _post(adm, '/admin/configuracoes/historico', secao=secao, versao_id=versao_id)


# ---------------------------------------------------------------- histórico e restauração

def test_primeira_mudanca_guarda_original_e_restaurar_volta(hd, adm):
    r = _post(adm, secao='expediente', dias=['0', '1', '2', '3', '4', '5'], inicio='07:00', fim='17:00',
              almoco_inicio='', almoco_fim='')
    assert r.status_code == 302
    versoes = _versoes(hd, 'expediente')
    assert [v['acao'] for v in versoes] == ['config.expediente', 'config.original']
    original = versoes[1]
    assert original['valor']['inicio'] == '08:00' and versoes[0]['valor']['inicio'] == '07:00'
    assert versoes[0]['por'] == 'adm'

    tela = adm.cliente.get('/admin/configuracoes/historico?secao=expediente').get_data(as_text=True)
    assert 'valendo agora' in tela and f'name="versao_id" value="{original["id"]}"' in tela

    r = _restaurar(adm, 'expediente', original['id'])
    assert r.status_code == 302
    with hd.conexao() as conn:
        assert cfg.obter(conn, 'expediente')['inicio'] == '08:00'
    novas = _versoes(hd, 'expediente')
    assert novas[0]['acao'] == 'config.restaurar' and novas[0]['restaurada_de'] == original['id']
    aud = hd.auditoria('config.restaurar')[-1]
    assert aud['usuario'] == 'adm' and aud['alvo_id'] == 'expediente'
    # restaurar a que já vale não faz nada
    _restaurar(adm, 'expediente', novas[0]['id'])
    assert len(_versoes(hd, 'expediente')) == 3


def test_feriados_e_sla_entram_como_foto_da_tabela(hd, adm):
    _post(adm, secao='feriado', data='2026-12-25', nome='Natal')
    _post(adm, secao='politica', prioridade='alta', categoria='impressora', resposta='30min', resolucao='2h')
    fer = _versoes(hd, 'feriados')
    assert fer[0]['valor'] == [{'data': '2026-12-25', 'nome': 'Natal'}] and fer[1]['valor'] == []
    sla = _versoes(hd, 'sla')
    assert any(p['categoria'] == 'impressora' for p in sla[0]['valor'])
    assert not any(p['categoria'] == 'impressora' for p in sla[1]['valor'])
    _restaurar(adm, 'feriados', fer[1]['id'])
    _restaurar(adm, 'sla', sla[1]['id'])
    with hd.conexao() as conn:
        assert cfg.ler_secao(conn, 'feriados') == []
        assert not any(p['categoria'] == 'impressora' for p in cfg.ler_secao(conn, 'sla'))
        assert len(cfg.ler_secao(conn, 'sla')) == 4  # os 4 padrões continuam


def test_versao_de_outra_secao_ou_invalida_nao_restaura(hd, adm):
    _post(adm, secao='causas', causas='Hardware\nSoftware')
    v = _versoes(hd, 'causas')[0]
    r = _restaurar(adm, 'expediente', v['id'])  # id de outra seção
    assert r.status_code == 302
    assert not _versoes(hd, 'expediente')
    with hd.conexao() as conn, pytest.raises(cfg.Erro):
        cfg.restaurar(conn, PAINEL, 99999)


def test_tecnico_nao_ve_historico(hd):
    tec = hd.entrar_como('tec', 'tecnico')
    assert tec.cliente.get('/admin/configuracoes/historico?secao=sla').status_code == 403
    r = tec.cliente.post('/admin/configuracoes/historico', data={'_csrf': tec.token, 'secao': 'sla', 'versao_id': 1})
    assert r.status_code == 403


def test_tela_de_configuracoes_abre_com_todas_as_secoes(hd, adm):
    html = adm.cliente.get('/admin/configuracoes').get_data(as_text=True)
    for ancora in ('politica', 'expediente', 'feriado', 'conclusao', 'categorias', 'textos_email', 'dominios',
                   'etiquetas', 'seguranca'):
        assert f'id="{ancora}"' in html, ancora


# ---------------------------------------------------------------- categorias

def test_categorias_editaveis_novas_e_desativadas(hd, adm):
    lista = categorias.lista(incluir_inativas=True)
    dados = {'chave': [c['chave'] for c in lista] + [''],
             'rotulo': [('Impressora / scanner' if c['chave'] == 'impressora' else c['rotulo']) for c in lista]
             + ['Câmeras'],
             'icone': [c['icone'] for c in lista] + ['camera-video'],
             'dica': [c['dica'] for c in lista] + ['Ex.: câmera sem imagem'],
             'ativa': [c['chave'] for c in lista if c['chave'] != 'telefone']}
    r = _post(adm, secao='categorias', **dados)
    assert r.status_code == 302
    assert categorias.rotulo('impressora') == 'Impressora / scanner'
    assert categorias.rotulo('cameras') == 'Câmeras' and categorias.icone('cameras') == 'camera-video'
    chaves_ativas = [c['chave'] for c in categorias.lista()]
    assert 'telefone' not in chaves_ativas and 'cameras' in chaves_ativas
    assert categorias.rotulo('telefone') == 'Telefone'  # chamados antigos continuam com nome
    html = hd.cliente().get('/abrir-chamado').get_data(as_text=True)
    assert 'Câmeras' in html and 'Impressora / scanner' in html
    assert hd.auditoria('config.categorias')

    # outra instância (ou o processo reiniciado) carrega do banco na 1ª requisição
    categorias.redefinir()
    hd.ext.config_versao = None
    hd.cliente().get('/abrir-chamado')
    assert categorias.rotulo('cameras') == 'Câmeras'


def test_categorias_validacao(hd, adm):
    lista = categorias.lista(incluir_inativas=True)
    base = {'chave': [c['chave'] for c in lista], 'rotulo': [c['rotulo'] for c in lista],
            'icone': [c['icone'] for c in lista], 'dica': [c['dica'] for c in lista], 'ativa': ['outro']}
    _post(adm, secao='categorias', **base)  # só "Outro" ativa: recusado
    assert not hd.auditoria('config.categorias')
    ruim = dict(base, ativa=[c['chave'] for c in lista], icone=['<script>'] + base['icone'][1:])
    _post(adm, secao='categorias', **ruim)
    assert not hd.auditoria('config.categorias')
    sem_fabrica = {k: (v[1:] if k != 'ativa' else v) for k, v in base.items()}
    sem_fabrica['ativa'] = sem_fabrica['chave']
    _post(adm, secao='categorias', **sem_fabrica)  # apagar categoria de fábrica: recusado
    assert not hd.auditoria('config.categorias')


# ---------------------------------------------------------------- textos dos e-mails

def _textos_form(**mudar):
    dados = {}
    for tipo, t in notificacoes.TEXTOS_PADRAO.items():
        dados[f'{tipo}__assunto'] = t['assunto']
        dados[f'{tipo}__abertura'] = t['abertura']
    dados.update(mudar)
    return dados


def test_textos_dos_emails_com_marcadores(hd, adm):
    r = _post(adm, secao='textos_email', **_textos_form(
        confirmacao__assunto='Recebemos seu pedido #{id}, {primeiro_nome}',
        confirmacao__abertura='Oi {primeiro_nome}! O chamado #{id} ({titulo}) chegou no TI.'))
    assert r.status_code == 302
    hd.cliente().post('/abrir-chamado', data={'nome': 'Ana Souza', 'email': 'ana@empresa.exemplo',
                                              'descricao': 'impressora sem toner'})
    cid = hd.ultimo_id()
    assunto, corpo = next((a, c) for d, a, c in hd.correio.corpos if d == 'ana@empresa.exemplo')
    assert assunto == f'Recebemos seu pedido #{cid}, Ana'
    assert f'Oi Ana! O chamado #{cid} (impressora sem toner) chegou no TI.' in corpo
    with hd.conexao() as conn:
        salvos = cfg.obter(conn, 'textos_email')['textos']
    assert set(salvos) == {'confirmacao'}  # só guarda o que mudou


@pytest.mark.parametrize('modelo', ['Chamado {id.__class__}', 'Chamado {senha}', 'Chamado {id!r}', 'Chamado {',
                                    'Chamado {id:>99999}'])
def test_textos_dos_emails_recusam_marcador_perigoso(hd, adm, modelo):
    _post(adm, secao='textos_email', **_textos_form(confirmacao__assunto=modelo))
    assert not hd.auditoria('config.textos_email')
    assert notificacoes.texto_configurado('confirmacao', 'assunto', {'id': 7, 'nome': 'Ana'}) == 'Confirmacao de Chamado #7'


def test_assunto_numa_linha_so(hd, adm):
    _post(adm, secao='textos_email', **_textos_form(conclusao__assunto='Linha 1\nBcc: x@y.com'))
    assert not hd.auditoria('config.textos_email')


# ---------------------------------------------------------------- domínios

def test_dominios_da_tela_sobrepoem_o_env(hd, adm):
    _post(adm, secao='dominios', dominios='filial.exemplo\nempresa.exemplo')
    assert hd.correio.permitido('x@filial.exemplo') and hd.correio.permitido('y@empresa.exemplo')
    assert not hd.correio.permitido('z@gmail.com')
    assert hd.ext.config.email_dominios_ordem == ('filial.exemplo', 'empresa.exemplo')
    _post(adm, secao='dominios', dominios='', usar_env='1')
    assert not hd.correio.permitido('x@filial.exemplo')
    assert hd.ext.config.email_dominios_ordem == ('empresa.exemplo',)
    _post(adm, secao='dominios', dominios='')  # vazio: recusado (não libera qualquer endereço)
    _post(adm, secao='dominios', dominios='nao é domínio')
    assert len(hd.auditoria('config.dominios')) == 2


def test_mudanca_feita_por_outra_instancia_entra_em_uso(hd, adm):
    adm.cliente.get('/admin/configuracoes')  # carrega
    with hd.conexao() as conn:
        cfg.salvar_dominios(conn, PAINEL, 'outra.exemplo')
    hd.ext.config_checada = -1e9  # passou o intervalo de checagem
    adm.cliente.get('/admin/configuracoes')
    assert hd.correio.permitido('a@outra.exemplo')


# ---------------------------------------------------------------- etiquetas e segurança (reautenticação)

def test_endereco_das_etiquetas_pede_reautenticacao_e_confirmacao(hd):
    adm = hd.entrar_como('adm2', 'admin')  # sem reautenticação
    r = _post(adm, secao='etiquetas', url='https://suporte.empresa.exemplo', confirmacao=cfg.CONFIRMACAO_ETIQUETAS)
    assert r.status_code == 302 and '/conta/confirmar' in r.location
    assert not hd.auditoria('config.etiquetas')

    hd.reautenticar(adm.cliente)
    _post(adm, secao='etiquetas', url='https://suporte.empresa.exemplo', confirmacao='sim')
    assert not hd.auditoria('config.etiquetas')
    for ruim in ('javascript:alert(1)', 'https://x.com/caminho', 'http://a b', 'ftp://x.com', 'https://x.com?a=1'):
        _post(adm, secao='etiquetas', url=ruim, confirmacao=cfg.CONFIRMACAO_ETIQUETAS)
    assert not hd.auditoria('config.etiquetas')

    _post(adm, secao='etiquetas', url='https://suporte.empresa.exemplo/', confirmacao=cfg.CONFIRMACAO_ETIQUETAS.lower())
    assert hd.ext.config.url_etiquetas == 'https://suporte.empresa.exemplo'
    assert hd.correio.url_portal == 'https://suporte.empresa.exemplo'
    _post(adm, secao='etiquetas', usar_env='1', confirmacao=cfg.CONFIRMACAO_ETIQUETAS)
    assert hd.ext.config.url_etiquetas == 'http://helpdesk.teste'


def test_seguranca_totp_do_tecnico(hd):
    adm = hd.entrar_como('adm3', 'admin')
    r = _post(adm, secao='seguranca', totp_tecnico_obrigatorio='1')
    assert '/conta/confirmar' in r.location
    hd.reautenticar(adm.cliente)
    _post(adm, secao='seguranca', totp_tecnico_obrigatorio='1')
    with hd.conexao() as conn:
        assert dois_fatores.exigido(conn, {'perfil': 'tecnico'})
    v = _versoes(hd, 'seguranca')
    assert v[0]['valor'] == {'totp_tecnico_obrigatorio': True}
    # restaurar seção sensível também pede reautenticação
    sem = hd.entrar_como('adm4', 'admin')
    r = _restaurar(sem, 'seguranca', v[1]['id'])
    assert '/conta/confirmar' in r.location
    _restaurar(adm, 'seguranca', v[1]['id'])
    with hd.conexao() as conn:
        assert not dois_fatores.exigido(conn, {'perfil': 'tecnico'})


def test_historico_mostra_conteudo_sem_escapar_acentos(hd, adm):
    _post(adm, secao='causas', causas='Configuração\nOrientação')
    html = adm.cliente.get('/admin/configuracoes/historico?secao=causas').get_data(as_text=True)
    assert 'Orientação' in html
    assert json.loads(json.dumps(_versoes(hd, 'causas')[0]['valor'])) == ['Configuração', 'Orientação']
