"""Saúde do sistema (tela do administrador): só leitura de arquivos e do banco, nada de subprocesso nem internet."""
import os

from ..config import RAIZ
from ..datas import ha
from ..db.repositorios import sistema as repo
from ..observabilidade import ANEL
from . import backup, sessoes
from .auditoria import opcoes as opcoes_auditoria

NOMES_TAREFA = {
    'backup_diario': 'Backup diário do banco e dos uploads',
    'limpar_eventos': 'Limpeza da fila do painel ao vivo',
    'limpar_sessoes': 'Limpeza de sessões e bloqueios antigos',
    'notificacoes_limpar': 'Limpeza da fila de notificações e do sino',
    'resumo_diario': 'Resumo diário do TI (e-mail)',
    'entrada_email': 'Leitura da caixa de e-mail (respostas e abertura)',
}


def tamanho_arquivo(caminho):
    """Banco + arquivos -wal/-shm do SQLite, se existirem."""
    total = 0
    for sufixo in ('', '-wal', '-shm'):
        try:
            total += os.path.getsize(caminho + sufixo)
        except OSError:
            pass
    return total


def tamanho_pasta(pasta):
    total = qtd = 0
    for raiz, _pastas, arquivos in os.walk(pasta):
        for nome in arquivos:
            try:
                total += os.path.getsize(os.path.join(raiz, nome))
                qtd += 1
            except OSError:
                pass
    return total, qtd


def _ler(caminho):
    try:
        with open(caminho, encoding='utf-8') as f:
            return f.read().strip()
    except OSError:
        return None


def versao_publicada(raiz=RAIZ):
    """Commit publicado: HELPDESK_VERSAO, senão lido do .git (HEAD -> ref -> hash, inclusive packed-refs).
    Devolve {'commit', 'ramo', 'origem'} (commit None se não der para saber)."""
    if os.environ.get('HELPDESK_VERSAO'):
        return {'commit': os.environ['HELPDESK_VERSAO'].strip()[:40], 'ramo': None, 'origem': 'HELPDESK_VERSAO'}
    git = os.path.join(raiz, '.git')
    cabeca = _ler(os.path.join(git, 'HEAD'))
    if not cabeca:
        return {'commit': None, 'ramo': None, 'origem': 'sem .git'}
    if not cabeca.startswith('ref:'):
        return {'commit': cabeca[:40], 'ramo': None, 'origem': '.git (HEAD solto)'}
    ref = cabeca[4:].strip()
    if '..' in ref or not ref.startswith('refs/'):
        return {'commit': None, 'ramo': None, 'origem': '.git (HEAD inválido)'}
    ramo = ref.removeprefix('refs/heads/')
    commit = _ler(os.path.join(git, *ref.split('/')))
    if not commit:
        for linha in (_ler(os.path.join(git, 'packed-refs')) or '').splitlines():
            partes = linha.split()
            if len(partes) == 2 and partes[1] == ref:
                commit = partes[0]
                break
    return {'commit': commit[:40] if commit else None, 'ramo': ramo, 'origem': '.git'}


def notificacoes_saude(conn):
    from ..db.repositorios import notificacoes as repo_notif
    from . import central
    return dict(central.situacao(conn), falhas_lista=repo_notif.recentes(conn, 20, 'falhou'))


def coletar(conn, cfg):
    tam_uploads, qtd_uploads = tamanho_pasta(cfg.upload_folder)
    tarefas = [dict(t, nome_legivel=NOMES_TAREFA.get(t['nome'], t['nome'].replace('_', ' ')),
                    parada=t['ultima'] < ha(dias=2)) for t in repo.tarefas(conn)]
    ativas = sessoes.contar_ativas(conn, cfg.sessao_horas)
    ancoras = backup.ancoras(cfg)
    return {
        'banco': {'caminho': cfg.db_path, 'tamanho': tamanho_arquivo(cfg.db_path),
                  'versao_esquema': repo.versao_esquema(conn), 'contagens': repo.contagens(conn)},
        'uploads': {'caminho': cfg.upload_folder, 'tamanho': tam_uploads, 'arquivos': qtd_uploads},
        'backup': backup.situacao(cfg),
        'erros': ANEL.linhas(),
        'tarefas': tarefas,
        'versao': versao_publicada(),
        'modos': {'E-mail': cfg.email_modo, 'WhatsApp': cfg.wpp_modo, 'Caixa de entrada': cfg.email_entrada_modo,
                  'Agente': cfg.agente_modo},
        'notificacoes': notificacoes_saude(conn),
        'sessoes': {'total': sum(ativas.values()), 'pessoas': len(ativas)},
        'auditoria': {'linhas': opcoes_auditoria(conn)['total'], 'ultima_ancora': ancoras[-1] if ancoras else None},
        'porta': cfg.porta,
    }
