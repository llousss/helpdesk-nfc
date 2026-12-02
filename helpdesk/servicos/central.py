"""Central de notificações (fase 07): uma porta de entrada, uma fila, três canais.

Fluxo:
1. As regras (chamados, portal, console...) devolvem `Mensagem`s; a rota chama `correio.enviar(msgs)` depois do commit,
   que chama `enfileirar` aqui.
2. `enfileirar` escolhe os canais de cada mensagem pelas preferências da pessoa (servicos/preferencias.py):
   - colaborador com conta no portal: e-mail / WhatsApp / sino, por evento, com horário de silêncio;
   - sem conta: só e-mail (como sempre foi);
   - caixa do TI (EMAIL_ADMIN): o mesmo e-mail de antes + o sino de cada pessoa do TI (e o e-mail da própria conta
     de quem pediu), conforme as preferências dela;
   - código de acesso e e-mails de conta: sempre por e-mail, urgentes.
   Deduplica (a mesma mensagem pedida de novo em DEDUP_MIN minutos é ignorada) e AGRUPA: enquanto uma mensagem do
   mesmo canal/destino/chamado ainda está na fila, a novidade entra nela como mais uma parte e a saída é adiada até
   AGRUPAR_MIN minutos depois da última novidade (nunca mais que AGRUPAR_MAX_MIN depois da primeira).
3. `processar` (tarefa em segundo plano, a cada poucos segundos) envia o que venceu, uma linha por vez, com reserva
   atômica (duas instâncias no mesmo banco não mandam duas vezes) e retentativa com espera crescente (ESPERAS); depois
   da última tentativa a mensagem fica 'falhou' (visível na tela Sistema, onde dá para reenviar ou cancelar).

O sino (canal interno) é gravado na hora, no mesmo commit da fila, e também agrupa (vezes += 1).
Teste nunca dispara: EMAIL_MODO=log e WPP_MODO=log só registram (estado 'registrado').
"""
import hashlib
import hmac
import json
import logging
import threading
from datetime import UTC, datetime, timedelta

from ..datas import FORMATO, agora, ha
from ..db import travar
from ..db.repositorios import notificacoes as repo
from . import canais
from . import preferencias as prefs
from .notificacoes import metadados

log = logging.getLogger(__name__)

AGRUPAR_MIN = 3
AGRUPAR_MAX_MIN = 10
DEDUP_MIN = 10
SINO_AGRUPAR_MIN = 30
ESPERAS_MIN = (1, 5, 15, 60, 180)  # retentativas: 6 tentativas em ~4,5 h
PRESA_MIN = 10
# Eventos que saem na hora (sem esperar o agrupamento): a confirmação de abertura e o aviso de chamado novo.
SEM_ESPERA = {'recebido', 'novo'}


def _utc(dt):
    return dt.astimezone(UTC).strftime(FORMATO)


def _hash(*partes):
    return hashlib.sha256(json.dumps(partes, ensure_ascii=False, default=str).encode()).hexdigest()


# ---------------------------------------------------------------- entrada

def enfileirar(conn, correio, mensagens, quando=None):
    """Escolhe os canais de cada mensagem e grava na fila (e no sino). Chamar depois do commit da regra de negócio,
    numa conexão própria. -> quantidade de entregas criadas ou somadas a um grupo."""
    agora_dt = quando or datetime.now(UTC)
    travar(conn)
    admin = (correio.admin or '').strip().lower()
    cfg = correio.cfg
    colabs = repo.prefs_colaboradores(conn, [m[0] for m in mensagens if m[0].strip().lower() != admin])
    ti = None
    total = 0
    for m in mensagens:
        evento, chamado, urgente, resumo, nome = metadados(m)
        dest = m[0].strip().lower()
        marca = m[3] if len(m) > 3 else None
        parte = {'evento': evento, 'assunto': m[1], 'corpo': m[2], 'quando': _utc(agora_dt), 'resumo': resumo,
                 'nome': nome}

        if not evento or evento in prefs.SEMPRE or evento == 'resumo':  # avulso, código, conta, resumo: só e-mail
            total += _email(conn, correio, dest, chamado, parte, marca, urgente or evento in prefs.SEMPRE, None,
                            agora_dt, m)
            continue

        if dest == admin:  # caixa do TI: e-mail como antes + sino/e-mail de cada pessoa do TI
            total += _email(conn, correio, dest, chamado, parte, marca, urgente, None, agora_dt, m)
            if ti is None:
                ti = repo.usuarios_ti(conn)
            total += _equipe(conn, correio, ti, evento, chamado, parte, urgente, agora_dt)
            continue

        p = colabs.get(dest)
        if p is None or not p['ativo']:  # sem conta no portal: só o e-mail, como antes da fase 07
            total += _email(conn, correio, dest, chamado, parte, marca, urgente, None, agora_dt, m)
            continue
        pref = prefs.colab(p['notif_prefs'])
        quer = set(pref['eventos'].get(evento, prefs.EVENTOS_COLAB.get(evento, ('', '', ('email',)))[2]))
        silencio = None if urgente else pref['silencio']
        if p['notif_email'] and 'email' in quer:
            total += _email(conn, correio, dest, chamado, parte, marca, urgente, silencio, agora_dt, m)
        if p['notif_wpp'] and 'wpp' in quer and cfg.wpp_modo != 'desligado' and chamado:
            tel = canais.telefone_valido(p['telefone'])
            if tel:
                total += _fila(conn, 'wpp', tel, chamado, parte, None, urgente, silencio, agora_dt)
        if 'interno' in quer and chamado:
            total += _sino(conn, f'colab:{dest}', chamado, evento, m[1], resumo, f'/chamado/{chamado}', agora_dt)
    return total


def _email(conn, correio, dest, chamado, parte, marca, urgente, silencio, agora_dt, m):
    if correio.modo == 'desligado' or not correio.aceita(m):
        return 0
    return _fila(conn, 'email', dest, chamado, parte, marca, urgente, silencio, agora_dt)


def _equipe(conn, correio, ti, evento, chamado, parte, urgente, agora_dt):
    """Sino (e e-mail da própria conta, se a pessoa pediu) para o TI. Novo/+1/SLA: todos; resposta do colaborador:
    o responsável e quem segue o chamado (ninguém: todos)."""
    alvo = None
    if evento == 'mensagem' and chamado:
        from ..db.repositorios import console as repo_console
        r = conn.execute('SELECT responsavel FROM chamados WHERE id = ?', (chamado,)).fetchone()
        alvo = {s['login'] for s in repo_console.seguidores(conn, chamado)} | ({r[0]} if r and r[0] else set())
    total = 0
    admin = (correio.admin or '').strip().lower()
    for u in ti:
        if alvo and u['login'] not in alvo:
            continue
        pref = prefs.ti(u['notif_prefs'])
        quer = set(pref['eventos'].get(evento, ()))
        link = f'/admin/chamado/{chamado}' if chamado else '/admin?visao=atrasados'
        if 'interno' in quer:
            total += _sino(conn, f"ti:{u['login']}", chamado, evento, parte['assunto'], parte['resumo'], link,
                           agora_dt)
        email = (u['email'] or '').strip().lower()
        if 'email' in quer and email and email != admin and correio.modo != 'desligado' and correio.permitido(email):
            total += _fila(conn, 'email', email, chamado, parte, None, urgente,
                           None if urgente else pref['silencio'], agora_dt)
    return total


def _fila(conn, canal, destino, chamado, parte, marca, urgente, silencio, agora_dt):
    if not repo.dedup_novo(conn, _hash(canal, destino, parte['evento'], chamado, parte['assunto'], parte['corpo']),
                           _utc(agora_dt - timedelta(minutes=DEDUP_MIN)), _utc(agora_dt)):
        log.info('Notificação repetida ignorada: canal=%s evento=%s chamado=%s', canal, parte['evento'], chamado)
        return 0
    espera = 0 if urgente or parte['evento'] in SEM_ESPERA else AGRUPAR_MIN
    liberar = agora_dt + timedelta(minutes=espera)
    if silencio and prefs.em_silencio(silencio, agora_dt.astimezone()):
        liberar = max(liberar, prefs.fim_do_silencio(silencio, agora_dt.astimezone()).astimezone(UTC))
    chave = f'{canal}|{destino}|{chamado}' if chamado and not urgente else None
    if chave:
        g = repo.grupo_aberto(conn, chave)
        if g:
            partes = json.loads(g['partes']) + [parte]
            limite = datetime.strptime(g['limite_grupo'], FORMATO).replace(tzinfo=UTC) if g['limite_grupo'] else liberar
            atual = datetime.strptime(g['liberar_em'], FORMATO).replace(tzinfo=UTC)
            # adia até AGRUPAR_MIN depois desta novidade, sem passar do limite do grupo (e nunca antecipa o silêncio)
            novo = max(atual, min(liberar, limite))
            repo.juntar(conn, g['id'], partes, _utc(novo), urgente)
            return 1
    limite = agora_dt + timedelta(minutes=AGRUPAR_MAX_MIN) if chave else None
    if limite and liberar > limite:
        limite = liberar  # silêncio: o grupo pode esperar até o fim dele
    repo.inserir(conn, canal, destino, chamado, chave, parte, marca, urgente, _utc(liberar),
                 _utc(limite) if limite else None)
    return 1


def _sino(conn, para, chamado, evento, titulo, resumo, link, agora_dt):
    repo.interna_somar_ou_inserir(conn, para, chamado, evento, titulo[:200], (resumo or '')[:300], link,
                                  _utc(agora_dt - timedelta(minutes=SINO_AGRUPAR_MIN)))
    return 1


def sino_equipe(conn, evento, titulo, texto, link):
    """Só o sino do TI (sem e-mail): ex.: chamado "em risco" de prioridade não crítica."""
    agora_dt = datetime.now(UTC)
    for u in repo.usuarios_ti(conn):
        if 'interno' in prefs.ti(u['notif_prefs'])['eventos'].get(evento, ()):
            _sino(conn, f"ti:{u['login']}", None, evento, titulo, texto, link, agora_dt)


# ---------------------------------------------------------------- resumo diário do TI

def resumo_diario(conn, correio, quando=None):
    """Mensagens do resumo diário para quem ligou nas preferências (e-mail da própria conta): abertos, atrasados e
    avaliações ruins (1–2 estrelas) das últimas 24 h. Ninguém ligou: lista vazia."""
    from ..db.repositorios import fila as repo_fila
    from . import atendimento, sla
    from .notificacoes import Mensagem
    from .portal import titulo
    pessoas = [u for u in repo.usuarios_ti(conn) if prefs.ti(u['notif_prefs'])['resumo_diario'] and u['email']]
    if not pessoas:
        return []
    abertos = atendimento.anexar_sla(conn, repo_fila.listar(conn, {'visao': 'abertos'}))
    atrasados = [c for c in abertos if c.get('sla') and any(c['sla'][t]['estado'] == sla.ESTOURADO
                                                          for t in ('resposta', 'resolucao'))]
    ruins = conn.execute('SELECT id, nome, avaliacao, avaliacao_comentario FROM chamados WHERE avaliacao <= 2 '
                         'AND avaliado_em >= ? AND excluido_em IS NULL ORDER BY id', (ha(dias=1),)).fetchall()
    sem_resp = [c for c in abertos if not c.get('responsavel')]
    dia = (quando or datetime.now().astimezone()).strftime('%d/%m')
    linhas = [f'Abertos: {len(abertos)} (sem responsável: {len(sem_resp)})', f'Fora do prazo (SLA): {len(atrasados)}',
              f'Avaliações ruins nas últimas 24 h: {len(ruins)}', '']
    if atrasados:
        linhas += ['Fora do prazo:'] + [f'- #{c["id"]} {titulo(c)} ({c.get("resp_nome") or "sem responsável"})'
                                       for c in atrasados[:30]] + ['']
    if ruins:
        linhas += ['Avaliações ruins:'] + [f'- #{r["id"]} {r["nome"]}: {r["avaliacao"]} estrela(s)'
                                          f'{" — " + r["avaliacao_comentario"][:120] if r["avaliacao_comentario"] else ""}'
                                          for r in ruins] + ['']
    linhas.append(f'Abrir a fila: {correio.url_painel}/admin')
    corpo = '\n' + '\n'.join(linhas) + '\n\nVocê recebe este resumo porque ligou em Minha conta > Notificações.\n'
    assunto = f'HelpDesk {dia}: {len(abertos)} abertos, {len(atrasados)} fora do prazo, {len(ruins)} avaliações ruins'
    return [Mensagem(u['email'], assunto, corpo, evento='resumo') for u in pessoas]


# ---------------------------------------------------------------- saída

def token_assunto(cfg):
    """Token do assunto para identificar a resposta por e-mail (só com a leitura da caixa ligada)."""
    if cfg.email_entrada_modo == 'desligado':
        return None
    chave = cfg.secret_key.encode()

    def gerar(chamado_id, destino):
        return f'[#{chamado_id}-{assinatura(chave, chamado_id, destino)}]'
    return gerar


def assinatura(chave, chamado_id, destino):
    return hmac.new(chave, f'{chamado_id}:{destino.strip().lower()}'.encode(), hashlib.sha256).hexdigest()[:10]


def adaptadores(e):
    cfg = e.config
    if not hasattr(e, 'canais'):
        e.canais = {'email': canais.Email(e.correio, token_assunto(cfg)),
                    'wpp': canais.WhatsApp(cfg, cfg.email_modo)}
    return e.canais


# Avisos com segredo no texto: depois de sair (ou desistir), a fila guarda só o evento e um assunto neutro.
COM_SEGREDO = {'codigo': 'Código de acesso', 'conta': None}


def _sem_segredo(partes):
    if not any(p.get('evento') in COM_SEGREDO for p in partes):
        return None
    return [dict(p, assunto=COM_SEGREDO.get(p['evento']) or p['assunto'], corpo='(removido depois do envio)')
            if p.get('evento') in COM_SEGREDO else p for p in partes]


_RODADA = threading.Lock()  # a thread de envio e o botão "Enviar a fila agora" usam a mesma conexão SMTP


def processar(e, forcar=False, limite=50):
    """Uma rodada de envio. `forcar` (testes, botão "enviar agora" da tela Sistema) ignora o horário de liberação.
    -> quantas mensagens saíram (enviadas ou registradas). Uma rodada por vez no processo."""
    with _RODADA:
        return _processar(e, forcar, limite)


def _processar(e, forcar, limite):
    with e.banco.conexao() as conn:
        travar(conn)
        repo.devolver_presas(conn, ha(minutos=PRESA_MIN))
        ate = '9999-12-31 23:59:59' if forcar else agora()
        lote = [n for n in repo.vencidas(conn, ate, limite) if repo.reservar(conn, n['id'])]
    if not lote:
        return 0
    feitos = 0
    ads = adaptadores(e)
    with e.correio.sessao():
        for n in lote:
            partes = json.loads(n['partes'])
            try:
                estado = ads[n['canal']].enviar(n, partes)
                erro = None
            except canais.ErroCanal as err:
                estado, erro = None, str(err)
                temporario = err.temporario
            except Exception as err:  # bug num adaptador: trata como temporário e registra
                log.exception('Canal %s falhou na notificação %s', n['canal'], n['id'])
                estado, erro, temporario = None, f'{type(err).__name__}: {str(err)[:200]}', True
            with e.banco.conexao() as conn:
                limpo = _sem_segredo(partes)
                if estado:
                    repo.terminar(conn, n['id'], estado)
                    feitos += 1
                    if limpo:
                        repo.redigir(conn, n['id'], limpo)
                elif temporario and n['tentativas'] < len(ESPERAS_MIN):
                    espera = ESPERAS_MIN[n['tentativas']]
                    repo.reagendar(conn, n['id'], _utc(datetime.now(UTC) + timedelta(minutes=espera)), erro)
                    log.warning('Notificação %s (%s) falhou, nova tentativa em %s min: %s', n['id'], n['canal'],
                                espera, erro)
                else:
                    repo.terminar(conn, n['id'], 'falhou', erro)
                    if limpo:  # código/convite vencem logo: reenviar não faz sentido, a pessoa pede outro
                        repo.redigir(conn, n['id'], limpo)
                    log.error('Notificação %s (%s) desistida depois de %s tentativa(s): %s', n['id'], n['canal'],
                              n['tentativas'] + 1, erro)
    return feitos


def limpar(conn):
    """Uma vez por dia: fila enviada há mais de 30 dias, hashes de deduplicação de ontem e sino lido há 90 dias."""
    repo.limpar(conn, ha(dias=30), ha(dias=1), ha(dias=90))


def situacao(conn):
    r = repo.resumo(conn)
    r['espera_min'] = None
    if r['mais_antiga']:
        antiga = datetime.strptime(r['mais_antiga'], FORMATO).replace(tzinfo=UTC)
        r['espera_min'] = max(0, int((datetime.now(UTC) - antiga).total_seconds() // 60))
    return r
