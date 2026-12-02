"""Limite simples de tentativas por chave (IP + ação), em memória do processo."""
import threading
import time
from collections import deque


class Limitador:
    def __init__(self, relogio=time.monotonic):
        self._eventos = {}
        self._lock = threading.Lock()
        self._relogio = relogio

    def permitir(self, chave, maximo, janela_s):
        agora_s = self._relogio()
        with self._lock:
            fila = self._eventos.setdefault(chave, deque())
            while fila and agora_s - fila[0] > janela_s:
                fila.popleft()
            if len(fila) >= maximo:
                return False
            fila.append(agora_s)
            if len(self._eventos) > 5000:  # não deixa crescer sem limite
                self._eventos = {k: v for k, v in self._eventos.items() if v}
            return True

    def limpar(self):
        with self._lock:
            self._eventos.clear()
