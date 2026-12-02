"""Pastas e arquivos do agente.

C:\\Program Files\\AgenteTI\\           serviço (WinSW), versoes\\<versão>\\ e a junção atual\\ -> versão em uso
C:\\ProgramData\\AgenteTI\\             só SYSTEM e Administradores (instalar.ps1 tira a herança)
    agente.json      servidor, chave pública do servidor e, até registrar, o código de registro
    estado.json      id do dispositivo e versões recusadas
    chave.dpapi      chave privada da máquina, protegida pela DPAPI da conta LocalSystem
    atualizacao.json troca de versão em andamento (vigia volta para a anterior se a nova não reportar)
    logs\\agente.log
"""
import json
import os
from dataclasses import dataclass

PASTA_PROGRAMA = os.path.join(os.environ.get('PROGRAMFILES', r'C:\Program Files'), 'AgenteTI')
PASTA_DADOS = os.path.join(os.environ.get('PROGRAMDATA', r'C:\ProgramData'), 'AgenteTI')


@dataclass
class Pastas:
    programa: str = PASTA_PROGRAMA
    dados: str = PASTA_DADOS

    @property
    def config(self):
        return os.path.join(self.dados, 'agente.json')

    @property
    def estado(self):
        return os.path.join(self.dados, 'estado.json')

    @property
    def chave(self):
        return os.path.join(self.dados, 'chave.dpapi')

    @property
    def atualizacao(self):
        return os.path.join(self.dados, 'atualizacao.json')

    @property
    def logs(self):
        return os.path.join(self.dados, 'logs')

    @property
    def versoes(self):
        return os.path.join(self.programa, 'versoes')

    @property
    def atual(self):
        return os.path.join(self.programa, 'atual')


class ConfigErro(Exception):
    pass


def ler_json(caminho, padrao=None):
    try:
        with open(caminho, encoding='utf-8-sig') as f:
            return json.load(f)
    except FileNotFoundError:
        return padrao
    except ValueError as e:
        raise ConfigErro(f'{caminho} corrompido: {e}') from None


def gravar_json(caminho, dados):
    """Grava em arquivo temporário e troca (nunca deixa meio arquivo se a máquina desligar no meio)."""
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    temp = caminho + '.tmp'
    with open(temp, 'w', encoding='utf-8') as f:
        json.dump(dados, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, caminho)


def carregar(pastas):
    cfg = ler_json(pastas.config)
    if not cfg:
        raise ConfigErro(f'{pastas.config} não existe: rode o instalar.ps1.')
    servidor = str(cfg.get('servidor') or '').rstrip('/')
    if not servidor.startswith(('http://', 'https://')):
        raise ConfigErro('agente.json: "servidor" precisa começar com http:// ou https://.')
    if not cfg.get('chave_servidor'):
        raise ConfigErro('agente.json: falta "chave_servidor" (chave pública do HelpDesk, mostrada na área do TI).')
    cfg['servidor'] = servidor
    return cfg
