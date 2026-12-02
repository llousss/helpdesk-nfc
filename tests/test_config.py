"""Configuração: modos validados, valores padrão e chave da sessão."""
import pytest

from helpdesk.config import Config, ConfigErro


def _env(pasta, **extra):
    env = {'HELPDESK_DB': str(pasta / 'h.db'), 'SECRET_KEY': 'k'}
    env.update(extra)
    return env


def test_padroes(pasta):
    cfg = Config.do_ambiente(env=_env(pasta))
    assert (cfg.email_modo, cfg.wpp_modo, cfg.agente_modo, cfg.porta) == ('smtp', 'desligado', 'desligado', 8000)
    assert cfg.email_dominios == frozenset({'empresa.exemplo'})
    assert cfg.backup_folder.endswith('backups') and not cfg.cookie_seguro and cfg.proxy_confiavel == 0


@pytest.mark.parametrize('chave,valor', [('EMAIL_MODO', 'enviar-tudo'), ('WPP_MODO', 'sim'), ('AGENTE_MODO', 'x'),
                                         ('PORTA', 'oitenta'), ('PORTA', '70000'), ('URL_ETIQUETAS', '198.51.100.10'),
                                         ('PROXY_CONFIAVEL', '9')])
def test_valores_invalidos_impedem_de_subir(pasta, chave, valor):
    with pytest.raises(ConfigErro, match=chave):
        Config.do_ambiente(env=_env(pasta, **{chave: valor}))


def test_modos_e_dominios(pasta):
    cfg = Config.do_ambiente(env=_env(pasta, EMAIL_MODO=' LOG ', WPP_MODO='log', AGENTE_MODO='simulacao',
                                      EMAIL_DOMINIOS='@empresa.exemplo, outra.com', COOKIE_SEGURO='sim',
                                      PROXY_CONFIAVEL='1', URL_ETIQUETAS='http://helpdesk.empresa.exemplo/'))
    assert (cfg.email_modo, cfg.wpp_modo, cfg.agente_modo) == ('log', 'log', 'simulacao')
    assert cfg.email_dominios == frozenset({'empresa.exemplo', 'outra.com'})
    assert cfg.cookie_seguro and cfg.proxy_confiavel == 1 and cfg.url_etiquetas == 'http://helpdesk.empresa.exemplo'
    assert Config.do_ambiente(env=_env(pasta, EMAIL_DOMINIOS='')).email_dominios == frozenset()


def test_chave_da_sessao_gerada_uma_vez_e_guardada(pasta):
    env = {'HELPDESK_DB': str(pasta / 'h.db')}
    a = Config.do_ambiente(env=env)
    b = Config.do_ambiente(env=env)
    assert a.secret_key == b.secret_key and len(a.secret_key) >= 32 and a.secret_key_gerada
    assert (pasta / '.secret_key').exists()
    assert any('SECRET_KEY' in aviso for aviso in a.avisos())
    assert any('EMAIL_SENHA' in aviso for aviso in a.avisos())
    assert Config.do_ambiente(env=_env(pasta, EMAIL_MODO='log')).avisos() == []


def test_proxy_confiavel_usa_ip_real(hd, pasta):
    import apoio
    hd2 = apoio.Contexto(pasta, proxy_confiavel=1, cookie_seguro=True)
    hd2.cliente().post('/login', data={'username': 'ninguem', 'password': 'x'},
                       headers={'X-Forwarded-For': '203.0.113.23'})
    assert hd2.auditoria('login.falha')[0]['ip'] == '203.0.113.23'
    assert hd2.app.config['SESSION_COOKIE_SECURE'] is True


def test_saude(hd):
    r = hd.c.get('/api/saude')
    assert r.status_code == 200 and r.get_json()['ok'] is True
