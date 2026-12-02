"""Tela Saúde do sistema (fase 04): permissão, conteúdo, erros recentes, versão publicada e backup manual."""
import logging

from helpdesk.observabilidade import ANEL, AnelDeLog
from helpdesk.servicos import saude


def test_so_admin_ve_e_tela_mostra_o_essencial(hd):
    assert hd.entrar_como('tec', 'tecnico').cliente.get('/admin/saude').status_code == 403
    adm = hd.entrar_como('adm', 'admin')
    ANEL.limpar()
    logging.getLogger('helpdesk.teste').warning('Algo estranho com senha=segredo123 aqui')
    html = adm.cliente.get('/admin/saude').get_data(as_text=True)
    for texto in ('Banco de dados', 'Anexos (uploads)', 'Último backup', 'Erros recentes', 'Tarefas em segundo plano',
                  'Versão publicada', 'Sessões do TI abertas'):
        assert texto in html, texto
    assert 'Algo estranho' in html and 'segredo123' not in html  # segredo mascarado


def test_backup_agora_pela_tela(hd, monkeypatch, tmp_path):
    adm = hd.entrar_como('adm', 'admin')
    from dataclasses import replace
    hd.ext.config = replace(hd.ext.config, backups_folder=str(tmp_path / 'bk'))
    r = adm.cliente.post('/admin/saude/backup', data={'_csrf': adm.token})
    assert r.status_code == 302
    assert len(list((tmp_path / 'bk').glob('*-diario-*.db'))) == 1
    linha = hd.auditoria('sistema.backup')[-1]
    assert linha['usuario'] == 'adm'
    assert adm.cliente.post('/admin/saude/backup', data={}).status_code == 400  # sem CSRF


def test_anel_guarda_so_aviso_e_erro_e_tem_limite():
    anel = AnelDeLog(tamanho=3)
    log = logging.getLogger('helpdesk.anel-teste')
    log.addHandler(anel)
    log.setLevel(logging.INFO)
    try:
        log.info('informativo')
        for i in range(5):
            log.error('erro %s token: abc', i)
    finally:
        log.removeHandler(anel)
    linhas = anel.linhas()
    assert [linha['texto'] for linha in linhas] == ['erro 4 token: ***', 'erro 3 token: ***', 'erro 2 token: ***']


def test_versao_publicada_le_o_git_sem_subprocesso(tmp_path, monkeypatch):
    monkeypatch.delenv('HELPDESK_VERSAO', raising=False)
    git = tmp_path / '.git'
    (git / 'refs' / 'heads').mkdir(parents=True)
    (git / 'HEAD').write_text('ref: refs/heads/main\n', encoding='utf-8')
    (git / 'refs' / 'heads' / 'main').write_text('a' * 40 + '\n', encoding='utf-8')
    assert saude.versao_publicada(str(tmp_path)) == {'commit': 'a' * 40, 'ramo': 'main', 'origem': '.git'}
    (git / 'refs' / 'heads' / 'main').unlink()
    (git / 'packed-refs').write_text('# pack\n' + 'b' * 40 + ' refs/heads/main\n', encoding='utf-8')
    assert saude.versao_publicada(str(tmp_path))['commit'] == 'b' * 40
    (git / 'HEAD').write_text('ref: ../../etc/passwd\n', encoding='utf-8')
    assert saude.versao_publicada(str(tmp_path))['commit'] is None
    monkeypatch.setenv('HELPDESK_VERSAO', 'abc123')
    assert saude.versao_publicada(str(tmp_path))['commit'] == 'abc123'
    assert saude.versao_publicada(str(tmp_path / 'sem-git'))['origem'] == 'HELPDESK_VERSAO'
