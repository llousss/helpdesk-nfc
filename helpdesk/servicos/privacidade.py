"""LGPD (fase 04): exportar os dados de uma pessoa, anonimizar a pedido e retenção automática.

- Exportar: tudo o que o HelpDesk guarda ligado ao e-mail (conta do portal, chamados que abriu com a conversa
  pública, +1, avaliações, lista de anexos, pedidos de código, registros da auditoria), em JSON. Motivo obrigatório;
  auditado como 'lgpd.exportar'.
- Anonimizar a pedido: troca nome/e-mail por "Anonimizado" nos chamados, +1 e mensagens, apaga a conta do portal,
  os pedidos de código e as leituras. O chamado continua (relatórios, SLA, histórico do equipamento). Motivo
  obrigatório; auditado como 'lgpd.anonimizar' SEM o e-mail (vai só um resumo SHA-256, para conferir um pedido).
- Retenção: chamados encerrados (ou excluídos) há mais de N meses (Configurações > Retenção; 0 = desligado) têm os
  dados pessoais anonimizados pela tarefa diária; auditado como 'lgpd.retencao' com a contagem.
Ficam (documentado em docs/decisoes/0010): textos livres (descrição, conversa, solução, comentário da avaliação) e
a auditoria, que é somente-inclusão (registro de segurança).
"""
import hashlib
import json
import re
from datetime import UTC, datetime

from ..datas import agora, ha
from ..db import travar
from ..db.repositorios import privacidade as repo
from .auditoria import SISTEMA, auditar

RE_EMAIL = re.compile(r'^[^@\s]{1,64}@[^@\s]{1,190}\.[a-z]{2,}$')
CONFIRMACAO_ANONIMIZAR = 'ANONIMIZAR'
MESES_DIAS = 30


class Erro(Exception):
    """Mensagem para a tela."""


def _email(texto):
    email = (texto or '').strip().lower()
    if not RE_EMAIL.match(email):
        raise Erro('Informe o e-mail completo da pessoa (ex.: ana.souza@empresa.exemplo).')
    return email


def _motivo(texto):
    motivo = ' '.join((texto or '').split())[:300]
    if len(motivo) < 5:
        raise Erro('Escreva o motivo (ex.: “pedido da própria pessoa por e-mail em 10/11”). Ele fica na auditoria.')
    return motivo


def resumo_email(email):
    return 'sha256:' + hashlib.sha256(email.encode('utf-8')).hexdigest()[:16]


def dados_da_pessoa(conn, email):
    email = _email(email)
    chamados = repo.chamados(conn, email)
    ids = [c['id'] for c in chamados]
    return {
        'email': email,
        'gerado_em': datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S UTC'),
        'conta_portal': repo.conta(conn, email),
        'chamados': chamados,
        'mensagens': repo.mensagens(conn, ids),
        'anexos': repo.anexos(conn, ids),
        'mais_um': repo.mais_um(conn, email),
        'pedidos_de_codigo': repo.codigos(conn, email),
        'votos_em_artigos': repo.votos(conn, email),
        'registros_da_auditoria': repo.auditoria(conn, email),
    }


def contagem(dados):
    return {'chamados': len(dados['chamados']), 'mais_um': len(dados['mais_um']),
            'mensagens': len(dados['mensagens']), 'anexos': len(dados['anexos']),
            'conta_portal': bool(dados['conta_portal'])}


def exportar(conn, ator, email, motivo):
    """JSON (bytes) com os dados da pessoa. Auditado com o motivo."""
    motivo = _motivo(motivo)
    dados = dados_da_pessoa(conn, email)
    auditar(conn, ator, 'lgpd.exportar', 'pessoa', dados['email'], None, {'motivo': motivo, **contagem(dados)})
    return json.dumps(dados, ensure_ascii=False, indent=2, default=str).encode('utf-8'), dados


def anonimizar(conn, ator, email, motivo, confirmacao):
    if (confirmacao or '').strip().upper() != CONFIRMACAO_ANONIMIZAR:
        raise Erro(f'Para confirmar, digite {CONFIRMACAO_ANONIMIZAR}. Não dá para desfazer.')
    motivo = _motivo(motivo)
    email = _email(email)
    travar(conn)
    n = repo.anonimizar_pessoa(conn, email, 'anon-' + hashlib.sha256(email.encode()).hexdigest()[:12] + '-', agora())
    if not any(n.values()):
        raise Erro('Não há nada guardado com esse e-mail.')
    auditar(conn, ator, 'lgpd.anonimizar', 'pessoa', resumo_email(email), None, {'motivo': motivo, **n})
    return n


def aplicar_retencao(conn, meses, ator=SISTEMA):
    """Anonimiza os chamados vencidos (em lotes de 500). Devolve quantos."""
    if not meses or meses <= 0:
        return 0
    travar(conn)
    ids = repo.vencidos_para_retencao(conn, ha(dias=meses * MESES_DIAS))
    if ids:
        repo.anonimizar_chamados(conn, ids, agora())
        auditar(conn, ator, 'lgpd.retencao', 'chamado', None, None,
                {'meses': meses, 'chamados': len(ids), 'ids': ids})
    return len(ids)


def pendentes_retencao(conn, meses):
    """Quantos chamados a retenção anonimizaria agora (mostra na tela antes de ligar)."""
    if not meses or meses <= 0:
        return 0
    return len(repo.vencidos_para_retencao(conn, ha(dias=meses * MESES_DIAS), limite=100000))
