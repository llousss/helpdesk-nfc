"""Erros recentes para a tela Saúde do sistema: um handler de logging que guarda em memória as últimas linhas de
WARNING/ERROR do processo (anel de tamanho fixo). Só a mensagem já formatada, cortada e com trechos que pareçam
segredo mascarados; nada de traceback inteiro nem corpo de requisição."""
import logging
import re
import threading
from collections import deque
from datetime import datetime

TAMANHO = 50
LIMITE_TEXTO = 300
_SEGREDO = re.compile(r'(?i)(senha|password|token|secret|chave|codigo|código)(\s*[=:]\s*)\S+')


class AnelDeLog(logging.Handler):
    def __init__(self, tamanho=TAMANHO):
        super().__init__(level=logging.WARNING)
        self._linhas = deque(maxlen=tamanho)
        self._trava = threading.Lock()

    def emit(self, record):
        try:
            texto = _SEGREDO.sub(r'\1\2***', record.getMessage())
            if record.exc_info and record.exc_info[0] is not None:
                texto += f' [{record.exc_info[0].__name__}]'
            with self._trava:
                self._linhas.append({'quando': datetime.fromtimestamp(record.created).astimezone(),
                                     'nivel': record.levelname, 'origem': record.name,
                                     'texto': texto[:LIMITE_TEXTO] + ('…' if len(texto) > LIMITE_TEXTO else '')})
        except Exception:  # noqa: BLE001 (logging nunca derruba quem logou)
            self.handleError(record)

    def linhas(self):
        """Mais recentes primeiro."""
        with self._trava:
            return list(reversed(self._linhas))

    def limpar(self):
        with self._trava:
            self._linhas.clear()


ANEL = AnelDeLog()


def instalar():
    """Põe o anel no logger raiz (uma vez por processo, mesmo criando vários apps, como nos testes)."""
    raiz = logging.getLogger()
    if ANEL not in raiz.handlers:
        raiz.addHandler(ANEL)
    return ANEL
