"""Backup do próprio HelpDesk (fase 04), complementar ao backup diário do painel do servidor.

- Banco: cópia CONSISTENTE pela API de backup do SQLite (mesma função das migrações, que confere a cópia com
  `quick_check`), em `<pasta>/helpdesk-diario-pPORTA-vNNNN-AAAAMMDD-HHMMSS.db`. Retenção: BACKUP_DIAS (padrão 14); a cópia
  mais recente nunca é apagada. Só arquivos `*-diario-*` entram na retenção (os de migração ficam).
- Uploads: espelho incremental em `<pasta>/uploads-pPORTA/` (copia arquivo novo ou alterado; nunca apaga: anexo excluído
  no app continua na cópia).
- Âncora da auditoria: depois do backup, (id, hash) da última linha vai para `<pasta>/auditoria-ancoras-pPORTA.jsonl` e
  para o log (servicos/auditoria.gravar_ancora).
- Agenda: uma vez por dia a partir de 01:30 (antes do zip do painel, 02:00), pela thread de tarefas; a trava fica em
  tarefas_execucao ('backup_diario'), então duas instâncias no mesmo banco não repetem.
"""
import logging
import os
import re
import shutil
import sqlite3
import time as relogio
from contextlib import closing
from datetime import UTC, datetime, timedelta
from datetime import time as hora
from pathlib import Path

from ..datas import ler_data
from ..db import travar
from ..db.migrador import fazer_backup
from ..db.repositorios import auditoria as repo_auditoria
from ..db.repositorios import sistema as repo
from .auditoria import SISTEMA, auditar, gravar_ancora, ler_ancoras, verificar_cadeia

log = logging.getLogger(__name__)

TAREFA = 'backup_diario'
HORARIO = hora(1, 30)  # horário local do servidor
# helpdesk-diario-p8000-v0010-20261110-013000.db: a porta separa as instâncias (o teste copia o .env da produção e
# poderia apontar para a mesma pasta; cada uma só lista, apaga e confere as próprias cópias e âncoras)
RE_DIARIO = re.compile(r'^.+-diario-(p\d+)-v\d{4}-(\d{8}-\d{6})(?:-\d+)?\.db$')


def pasta(cfg):
    return cfg.backups_folder or cfg.backup_folder


def instancia(cfg):
    return f'p{cfg.porta}'


def espelho_uploads(cfg):
    return os.path.join(pasta(cfg), f'uploads-{instancia(cfg)}')


def ancoras(cfg):
    """Âncoras da auditoria desta instância (para verificar_cadeia)."""
    return ler_ancoras(pasta(cfg), instancia(cfg))


def listar(pasta_backup, inst=None):
    """Cópias diárias do banco (da instância `inst`, ou todas), mais recentes primeiro:
    [{'nome', 'caminho', 'tamanho', 'quando', 'instancia'}]."""
    try:
        nomes = os.listdir(pasta_backup)
    except OSError:
        return []
    saida = []
    for nome in nomes:
        m = RE_DIARIO.match(nome)
        if not m or (inst and m.group(1) != inst):
            continue
        caminho = os.path.join(pasta_backup, nome)
        try:
            tamanho = os.path.getsize(caminho)
        except OSError:
            continue
        quando = datetime.strptime(m.group(2), '%Y%m%d-%H%M%S').astimezone()
        saida.append({'nome': nome, 'caminho': caminho, 'tamanho': tamanho, 'quando': quando, 'instancia': m.group(1)})
    return sorted(saida, key=lambda b: (b['quando'], b['nome']), reverse=True)


def aplicar_retencao(pasta_backup, dias, agora_local=None, inst=None):
    """Apaga cópias diárias mais velhas que `dias` (a mais recente fica sempre). Devolve os nomes apagados."""
    limite = (agora_local or datetime.now().astimezone()) - timedelta(days=dias)
    apagados = []
    for b in listar(pasta_backup, inst)[1:]:
        if b['quando'] < limite:
            try:
                os.remove(b['caminho'])
                apagados.append(b['nome'])
            except OSError:
                log.warning('Não consegui apagar o backup antigo %s', b['caminho'])
    return apagados


def espelhar_uploads(origem, destino):
    """Copia para `destino` o que é novo ou mudou (tamanho/data) em `origem`. Nunca apaga. Devolve (copiados, total)."""
    copiados = total = 0
    if not os.path.isdir(origem):
        return 0, 0
    for raiz, _pastas, arquivos in os.walk(origem):
        rel = os.path.relpath(raiz, origem)
        alvo_dir = os.path.normpath(os.path.join(destino, rel))
        for nome in arquivos:
            total += 1
            de = os.path.join(raiz, nome)
            para = os.path.join(alvo_dir, nome)
            try:
                st = os.stat(de)
                if os.path.exists(para):
                    st2 = os.stat(para)
                    if st2.st_size == st.st_size and int(st2.st_mtime) >= int(st.st_mtime):
                        continue
                os.makedirs(alvo_dir, exist_ok=True)
                shutil.copy2(de, para)
                copiados += 1
            except OSError:
                log.warning('Backup dos uploads: não consegui copiar %s', de)
    return copiados, total


def fazer(cfg, banco, ator=SISTEMA):
    """Faz o backup agora (banco + uploads + retenção + âncora). Devolve um resumo (dict). Erros sobem."""
    inicio = relogio.monotonic()
    destino = pasta(cfg)
    os.makedirs(destino, exist_ok=True)
    with closing(sqlite3.connect(cfg.db_path, timeout=15)) as conn:
        arquivo = fazer_backup(conn, destino, f'diario-{instancia(cfg)}')
    copiados, total = espelhar_uploads(cfg.upload_folder, espelho_uploads(cfg))
    apagados = aplicar_retencao(destino, cfg.backup_dias, inst=instancia(cfg))
    resumo = {'arquivo': os.path.basename(arquivo), 'tamanho': os.path.getsize(arquivo),
              'uploads_copiados': copiados, 'uploads_total': total, 'apagados': len(apagados),
              'segundos': round(relogio.monotonic() - inicio, 1)}
    with banco.conexao() as conn:
        auditar(conn, ator, 'sistema.backup', 'backup', resumo['arquivo'], None, resumo)
    with banco.conexao() as conn:
        gravar_ancora(conn, destino, instancia(cfg))
    log.info('Backup feito: %s (%s bytes), uploads %s/%s copiados, %s cópia(s) antiga(s) apagada(s), %ss',
             resumo['arquivo'], resumo['tamanho'], copiados, total, len(apagados), resumo['segundos'])
    return resumo


def _ja_fez_hoje(ultima_utc, agora_local):
    ultima = ler_data(ultima_utc)
    return bool(ultima) and ultima.astimezone(agora_local.tzinfo).date() == agora_local.date()


def tarefa_diaria(cfg, banco, agora_local=None):
    """Chamada a cada minuto pela thread de tarefas: faz o backup uma vez por dia, a partir de HORARIO.
    A trava é marcada antes (uma falha não fica repetindo a cada minuto: aparece nos erros recentes e o próximo
    tenta amanhã, ou o administrador usa "Fazer backup agora")."""
    agora_local = agora_local or datetime.now().astimezone()
    if agora_local.time() < HORARIO:
        return None
    with banco.conexao() as conn:
        travar(conn)
        if _ja_fez_hoje(repo.ultima_tarefa(conn, TAREFA), agora_local):
            return None
        repo.marcar_tarefa(conn, TAREFA, agora_local.astimezone(UTC).strftime('%Y-%m-%d %H:%M:%S'))
    try:
        return fazer(cfg, banco)
    except Exception:
        log.exception('Backup diário falhou (pasta %s)', pasta(cfg))
        return None


def situacao(cfg):
    """Para a tela Saúde: última cópia, quantas, espaço, retenção, pasta e se está atrasado (> 36 h)."""
    destino = pasta(cfg)
    copias = listar(destino, instancia(cfg))
    ultima = copias[0] if copias else None
    atrasado = ultima is None or ultima['quando'] < datetime.now().astimezone() - timedelta(hours=36)
    lista = ancoras(cfg)
    return {'pasta': destino, 'copias': len(copias), 'ultima': ultima, 'espaco': sum(c['tamanho'] for c in copias),
            'dias': cfg.backup_dias, 'atrasado': atrasado, 'ultima_ancora': lista[-1] if lista else None,
            'ancoras': len(lista), 'uploads_espelho': espelho_uploads(cfg), 'instancia': instancia(cfg)}


def conferir(caminho, pasta_ancoras=None, inst=''):
    """Teste de restauração: abre a cópia SÓ PARA LEITURA, roda integrity_check, recalcula a cadeia da auditoria
    (e as âncoras, se a pasta for dada) e conta as tabelas principais. Devolve um dict (ok = tudo certo)."""
    if not os.path.isfile(caminho):
        return {'arquivo': caminho, 'ok': False, 'erro': 'arquivo não encontrado'}
    uri = Path(os.path.abspath(caminho)).as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        integridade = [r[0] for r in conn.execute('PRAGMA integrity_check')]
        tem_auditoria = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'auditoria'").fetchone() is not None
        cadeia = None
        if tem_auditoria:
            # só as âncoras até a última linha da cópia (as gravadas depois são de dias que a cópia não tem)
            ultima = repo_auditoria.ultima(conn)
            maior = ultima['id'] if ultima else 0
            lista = [a for a in ler_ancoras(pasta_ancoras, inst) if a['id'] <= maior] if pasta_ancoras else None
            cadeia = verificar_cadeia(conn, lista)
        resultado = {
            'arquivo': caminho, 'tamanho': os.path.getsize(caminho), 'versao_esquema': repo.versao_esquema(conn),
            'integridade': 'ok' if integridade == ['ok'] else integridade,
            'auditoria': ('ok' if cadeia.ok else cadeia.problemas) if cadeia else 'sem tabela de auditoria',
            'auditoria_linhas': cadeia.total if cadeia else 0, 'contagens': repo.contagens(conn),
        }
    resultado['ok'] = resultado['integridade'] == 'ok' and (cadeia is None or cadeia.ok)
    return resultado

