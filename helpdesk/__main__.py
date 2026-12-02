"""Manutenção pela linha de comando (na pasta do sistema):

    python -m helpdesk migrar       aplica as migrações pendentes (com backup), como o app faz ao subir
    python -m helpdesk verificar    integridade do SQLite + cadeia da auditoria (código de saída 1 se houver problema)
    python -m helpdesk rotas        lista as rotas e a permissão que cada uma exige
    python -m helpdesk backup       faz agora o backup do banco + uploads (como o automático das 01:30)
    python -m helpdesk conferir-backup ARQUIVO
                                    teste de restauração: abre a cópia só para leitura, confere integridade,
                                    cadeia da auditoria (e âncoras) e conta os registros (saída 1 se houver problema)

Usa o mesmo .env/empresa.env do app (HELPDESK_DB aponta outro banco, por exemplo uma cópia para teste).
"""
import json
import logging
import sys

from . import create_app
from .config import Config
from .db import Banco
from .db.migrador import migrar, verificar
from .db.migrador import pendentes as migracoes_pendentes
from .servicos import backup as svc_backup
from .servicos.auditoria import PAINEL, verificar_cadeia


def _verificar(cfg):
    problemas = verificar(cfg.db_path)
    with Banco(cfg.db_path).conexao() as conn:
        pendentes = [m.rotulo for m in migracoes_pendentes(conn)]
        cadeia = (verificar_cadeia(conn, svc_backup.ancoras(cfg))
                  if 'auditoria' not in ' '.join(pendentes) else None)
    resultado = {'banco': cfg.db_path, 'integridade': problemas or 'ok',
                 'migracoes_pendentes': pendentes or 'nenhuma',
                 'auditoria_linhas': cadeia.total if cadeia else 0,
                 'auditoria': (cadeia.problemas or 'ok') if cadeia else 'ainda não existe (rode: python -m helpdesk migrar)'}
    print(json.dumps(resultado, ensure_ascii=False, indent=2))
    return 0 if not problemas and (cadeia is None or cadeia.ok) else 1


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(name)s: %(message)s')
    comando = argv[0] if argv else ''
    cfg = Config.do_ambiente()
    if comando == 'migrar':
        feitas, backup = migrar(cfg.db_path, cfg.backup_folder)
        print(f'Migrações aplicadas: {", ".join(feitas) or "nenhuma (já estava em dia)"}'
              + (f'\nBackup: {backup}' if backup else ''))
        return 0
    if comando == 'verificar':
        return _verificar(cfg)
    if comando == 'backup':
        print(json.dumps(svc_backup.fazer(cfg, Banco(cfg.db_path), PAINEL), ensure_ascii=False, indent=2))
        return 0
    if comando == 'conferir-backup':
        if len(argv) < 2:
            print('Uso: python -m helpdesk conferir-backup CAMINHO-DO-ARQUIVO.db')
            return 2
        resultado = svc_backup.conferir(argv[1], svc_backup.pasta(cfg), svc_backup.instancia(cfg))
        print(json.dumps(resultado, ensure_ascii=False, indent=2, default=str))
        return 0 if resultado['ok'] else 1
    if comando == 'rotas':
        app = create_app(cfg, migrar=False)
        for regra in sorted(app.url_map.iter_rules(), key=lambda r: r.rule):
            if regra.endpoint == 'static':
                continue
            permissao = getattr(app.view_functions[regra.endpoint], 'permissao', '(NÃO DECLARADA)')
            metodos = ','.join(sorted(regra.methods - {'HEAD', 'OPTIONS'}))
            print(f'{metodos:<10} {regra.rule:<42} {regra.endpoint:<32} {permissao or "pública"}')
        return 0
    print(__doc__)
    return 2


if __name__ == '__main__':
    sys.exit(main())
