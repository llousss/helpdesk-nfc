"""Backup do próprio app (fase 04): cópia consistente do banco, espelho dos uploads, retenção, agenda diária,
âncora da auditoria e o teste de restauração (conferir-backup)."""
import os
import sqlite3
from datetime import datetime, timedelta

from helpdesk.servicos import backup


def _cfg(hd, **mais):
    from dataclasses import replace
    return replace(hd.config, backups_folder=str(hd.pasta / 'bk'), **mais)


def test_fazer_copia_banco_uploads_audita_e_grava_ancora(hd):
    up = hd.pasta / 'uploads'
    (up / 'sub').mkdir(parents=True, exist_ok=True)
    (up / 'a.jpg').write_bytes(b'1' * 10)
    (up / 'sub' / 'b.pdf').write_bytes(b'2' * 20)
    cfg = _cfg(hd)
    r = backup.fazer(cfg, hd.banco)
    assert r['uploads_copiados'] == 2 and r['uploads_total'] == 2
    copia = os.path.join(cfg.backups_folder, r['arquivo'])
    with sqlite3.connect(copia) as c:
        assert c.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
    assert (hd.pasta / 'bk' / 'uploads-p8000' / 'sub' / 'b.pdf').read_bytes() == b'2' * 20
    assert [a['acao'] for a in hd.auditoria('sistema.backup')] == ['sistema.backup']
    ancoras = backup.ancoras(cfg)
    assert ancoras and ancoras[-1]['id'] == hd.auditoria()[-1]['id']
    # segunda vez: uploads sem mudança não são copiados de novo; apagado na origem continua na cópia
    os.remove(up / 'a.jpg')
    r2 = backup.fazer(cfg, hd.banco)
    assert r2['uploads_copiados'] == 0 and (hd.pasta / 'bk' / 'uploads-p8000' / 'a.jpg').exists()


def test_retencao_apaga_so_diarios_antigos_e_mantem_o_mais_recente(tmp_path):
    agora = datetime.now().astimezone()

    def criar(nome):
        (tmp_path / nome).write_bytes(b'x')

    velho = (agora - timedelta(days=20)).strftime('%Y%m%d-%H%M%S')
    novo = (agora - timedelta(days=1)).strftime('%Y%m%d-%H%M%S')
    criar(f'helpdesk-diario-p8000-v0010-{velho}.db')
    criar(f'helpdesk-diario-p8000-v0010-{novo}.db')
    criar(f'helpdesk-diario-p18000-v0010-{velho}.db')  # da instância de teste: não é desta
    criar(f'helpdesk-antes-migracao-v0010-{velho}.db')  # backup de migração: não é da retenção
    apagados = backup.aplicar_retencao(str(tmp_path), 14, agora, inst='p8000')
    assert apagados == [f'helpdesk-diario-p8000-v0010-{velho}.db']
    assert len(os.listdir(tmp_path)) == 3
    assert [b['instancia'] for b in backup.listar(str(tmp_path), 'p18000')] == ['p18000']
    # só sobrou uma cópia diária, mesmo velha: fica
    assert backup.aplicar_retencao(str(tmp_path), 0, agora + timedelta(days=30), inst='p8000') == []


def test_tarefa_diaria_roda_uma_vez_por_dia_depois_das_0130(hd):
    cfg = _cfg(hd)
    hoje = datetime.now().astimezone().replace(hour=1, minute=0, second=0, microsecond=0)
    assert backup.tarefa_diaria(cfg, hd.banco, hoje) is None  # antes do horário
    assert backup.tarefa_diaria(cfg, hd.banco, hoje.replace(hour=1, minute=31)) is not None
    assert backup.tarefa_diaria(cfg, hd.banco, hoje.replace(hour=3)) is None  # já fez hoje
    assert len(backup.listar(cfg.backups_folder)) == 1


def test_tarefa_diaria_que_falha_nao_derruba_e_registra_erro(hd, caplog):
    from dataclasses import replace
    cfg = replace(_cfg(hd), db_path=str(hd.pasta / 'nao' / 'existe' / 'x.db'))
    agora = datetime.now().astimezone().replace(hour=2)
    assert backup.tarefa_diaria(cfg, hd.banco, agora) is None
    assert 'Backup diário falhou' in caplog.text


def test_conferir_backup_teste_de_restauracao(hd):
    cfg = _cfg(hd)
    r = backup.fazer(cfg, hd.banco)
    caminho = os.path.join(cfg.backups_folder, r['arquivo'])
    res = backup.conferir(caminho, cfg.backups_folder, backup.instancia(cfg))
    assert res['ok'] and res['integridade'] == 'ok' and res['auditoria'] == 'ok'
    assert res['versao_esquema'] == hd.versao_esquema and 'chamados' in res['contagens']
    # âncoras gravadas depois da cópia não acusam a cópia (são de dias que ela não tem)
    backup.fazer(cfg, hd.banco)
    assert backup.conferir(caminho, cfg.backups_folder, backup.instancia(cfg))['ok']
    assert not backup.conferir(str(hd.pasta / 'nada.db'))['ok']


def test_comandos_backup_e_conferir_backup(hd, monkeypatch, capsys):
    from helpdesk.__main__ import main
    monkeypatch.setenv('HELPDESK_BACKUPS', str(hd.pasta / 'bk-cli'))
    assert main(['backup']) == 0
    arquivo = backup.listar(str(hd.pasta / 'bk-cli'))[0]['caminho']
    capsys.readouterr()
    assert main(['conferir-backup', arquivo]) == 0
    assert '"ok": true' in capsys.readouterr().out
    assert main(['conferir-backup']) == 2


def test_situacao_para_a_tela(hd):
    cfg = _cfg(hd)
    s = backup.situacao(cfg)
    assert s['ultima'] is None and s['atrasado'] and s['dias'] == 14
    backup.fazer(cfg, hd.banco)
    s = backup.situacao(cfg)
    assert s['copias'] == 1 and not s['atrasado'] and s['ultima_ancora']


def test_teste_e_producao_na_mesma_pasta_nao_se_misturam(hd):
    """A instância de teste copia o .env da produção: mesmo HELPDESK_BACKUPS, mas cópias e âncoras separadas."""
    from dataclasses import replace
    prod = _cfg(hd)
    teste = replace(prod, porta=18000)
    backup.fazer(prod, hd.banco)
    assert backup.situacao(teste)['copias'] == 0 and backup.ancoras(teste) == []
    backup.fazer(teste, hd.banco)
    assert backup.situacao(prod)['copias'] == 1 and backup.situacao(teste)['copias'] == 1
