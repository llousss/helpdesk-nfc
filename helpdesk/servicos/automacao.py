"""Regras simples de automação: "categoria Impressora -> técnico X", "3+ pessoas no +1 -> prioridade Alta".

Cada regra tem condições (TODAS precisam bater) e ações. Roda ao abrir o chamado, a cada +1 e quando o TI muda a
categoria. Cada regra age no máximo UMA vez por chamado (regra_execucoes), e o chamado mostra por que ela agiu
(nota interna "Automação" + linha no cabeçalho). Limites para não brigar com o TI:
- prioridade só SOBE, e nunca mexe se alguém do TI ajustou a prioridade à mão;
- responsável só é definido se o chamado ainda não tem um;
- conta do TI inativa ou removida é ignorada (a regra fica registrada, mas sem atribuir).
"""
import unicodedata

from ..db.repositorios import chamados as repo
from ..db.repositorios import console as repo_console
from ..db.repositorios import equipamentos as repo_eq
from ..db.repositorios import mensagens as repo_msg
from . import categorias
from .auditoria import SISTEMA, auditar
from .sla import NOMES_PRIORIDADE, PESO_PRIORIDADE

CONDICOES = {
    'categoria': 'Categoria é',
    'tipo_equipamento': 'Tipo do equipamento é',
    'setor': 'Setor é',
    'pessoas_min': 'Pessoas afetadas (quem abriu + “+1”) pelo menos',
    'palavras': 'Título/descrição contém alguma palavra',
    'origem': 'Aberto por',
}
ACOES = {'responsavel': 'Atribuir a', 'prioridade': 'Mudar prioridade para', 'seguidor': 'Adicionar seguidor'}
ORIGENS = {'etiqueta': 'etiqueta QR/NFC', 'formulario': 'formulário', 'portal': 'portal do colaborador',
           'agente': 'alerta do agente das máquinas', 'email': 'e-mail (caixa de suporte)'}


class Erro(Exception):
    """Regra inválida: a mensagem vai para a tela."""


def _normal(texto):
    return ''.join(ch for ch in unicodedata.normalize('NFD', (texto or '').lower()) if not unicodedata.combining(ch))


def _setor_do_colaborador(conn, email):
    r = conn.execute('SELECT setor FROM colaboradores WHERE email = lower(?)', (email or '',)).fetchone()
    return r[0] if r else None


def bate(cond, c, eq, setor_pessoa):
    """(bateu?, motivo legível). c: chamado com 'mais_um'; eq: equipamento ou None."""
    motivos = []
    for chave, valor in cond.items():
        if valor in (None, '', []):
            continue
        if chave == 'categoria':
            if c.get('categoria') != valor:
                return False, ''
            motivos.append(f'categoria {categorias.rotulo(valor)}')
        elif chave == 'tipo_equipamento':
            if not eq or eq['tipo'] != valor:
                return False, ''
            motivos.append(f'equipamento do tipo {valor}')
        elif chave == 'setor':
            setores = {s for s in ((eq['setor'] if eq else None), setor_pessoa) if s}
            if _normal(valor) not in {_normal(s) for s in setores}:
                return False, ''
            motivos.append(f'setor {valor}')
        elif chave == 'pessoas_min':
            n = 1 + len(c.get('mais_um') or [])
            if n < int(valor):
                return False, ''
            motivos.append(f'{n} pessoas afetadas (regra: {int(valor)} ou mais)')
        elif chave == 'palavras':
            texto = _normal(f'{c.get("problema") or ""} {c.get("descricao") or ""}')
            achou = [p for p in valor if _normal(p) and _normal(p) in texto]
            if not achou:
                return False, ''
            motivos.append(f'texto com “{achou[0]}”')
        elif chave == 'origem':
            if (c.get('origem') or 'formulario') != valor:
                return False, ''
            motivos.append(f'aberto pelo {ORIGENS.get(valor, valor)}')
        else:
            return False, ''  # condição desconhecida: não age (negar por padrão)
    return bool(motivos), '; '.join(motivos)


def _conta_ativa(conn, login):
    r = conn.execute('SELECT nome FROM usuarios WHERE login = ? AND ativo = 1', (login or '',)).fetchone()
    return r[0] if r else None


def avaliar(conn, chamado_id):
    """Aplica as regras ativas que ainda não agiram neste chamado. -> lista de resumos ('atribuído a Ana; ...')."""
    c = repo.obter(conn, chamado_id)
    if not c or c['status'] == repo.CONCLUIDO or c.get('mesclado_em'):
        return []
    eq = repo_eq.obter(conn, c['equipamento_codigo']) if c['equipamento_codigo'] else None
    setor_pessoa = _setor_do_colaborador(conn, c['email'])
    feitos = []
    for regra in repo_console.regras(conn, so_ativas=True):
        if repo_console.ja_executou(conn, regra['id'], chamado_id):
            continue
        ok, motivo = bate(regra['condicoes'], c, eq, setor_pessoa)
        if not ok:
            continue
        partes, antes, depois = [], {}, {}
        acoes = regra['acoes']
        nova = acoes.get('prioridade')
        if (nova in PESO_PRIORIDADE and not c['prioridade_manual']
                and PESO_PRIORIDADE[nova] > PESO_PRIORIDADE.get(c['prioridade'], 0)):
            conn.execute('UPDATE chamados SET prioridade = ?, prioridade_motivo = ?, sla_alertas = NULL WHERE id = ?',
                         (nova, f'Regra “{regra["nome"]}”', chamado_id))
            antes['prioridade'], depois['prioridade'] = c['prioridade'], nova
            partes.append(f'prioridade {NOMES_PRIORIDADE[nova]}')
            c['prioridade'] = nova
        login = acoes.get('responsavel')
        if login and not c['responsavel']:
            nome = _conta_ativa(conn, login)
            if nome:
                conn.execute('UPDATE chamados SET responsavel = ? WHERE id = ?', (login, chamado_id))
                antes['responsavel'], depois['responsavel'] = None, login
                partes.append(f'atribuído a {nome}')
                c['responsavel'] = login
        seguidor = acoes.get('seguidor')
        if seguidor and _conta_ativa(conn, seguidor):
            repo_console.seguir(conn, chamado_id, seguidor)
            partes.append(f'{seguidor} seguindo')
        resumo = '; '.join(partes) or 'nada a mudar'
        repo_console.registrar_execucao(conn, regra['id'], chamado_id, resumo, motivo)
        if partes:
            repo_msg.inserir(conn, chamado_id, 'nota', f'Regra “{regra["nome"]}”: {resumo}.\nPor quê: {motivo}.',
                             'Automação', 'automacao')
            auditar(conn, SISTEMA, 'chamado.regra', 'chamado', chamado_id, antes or None,
                    {**depois, 'regra': regra['nome'], 'motivo': motivo})
            feitos.append(resumo)
    return feitos


# ---------------------------------------------------------------- cadastro (tela do admin)

def ler_form(form, tecnicos):
    """Formulário da tela de regras -> (nome, condicoes, acoes, ordem). tecnicos: logins válidos."""
    nome = ' '.join((form.get('nome') or '').split())[:80]
    if len(nome) < 3:
        raise Erro('Dê um nome à regra (ex.: “Impressoras com o Carlos”).')
    cond = {}
    if form.get('categoria') in categorias.CATEGORIAS:
        cond['categoria'] = form['categoria']
    if (form.get('tipo_equipamento') or '').strip():
        cond['tipo_equipamento'] = form['tipo_equipamento'].strip()[:30]
    if (form.get('setor') or '').strip():
        cond['setor'] = ' '.join(form['setor'].split())[:60]
    if (form.get('pessoas_min') or '').strip():
        try:
            n = int(form['pessoas_min'])
        except ValueError:
            raise Erro('“Pessoas afetadas” precisa ser um número.') from None
        if not 2 <= n <= 100:
            raise Erro('“Pessoas afetadas” vai de 2 a 100.')
        cond['pessoas_min'] = n
    palavras = [p.strip()[:40] for p in (form.get('palavras') or '').split(',') if p.strip()]
    if palavras:
        cond['palavras'] = palavras[:20]
    if form.get('origem') in ORIGENS:
        cond['origem'] = form['origem']
    if not cond:
        raise Erro('Escolha pelo menos uma condição (senão a regra agiria em todo chamado).')
    acoes = {}
    if form.get('responsavel'):
        if form['responsavel'] not in tecnicos:
            raise Erro('Escolha um técnico ativo para atribuir.')
        acoes['responsavel'] = form['responsavel']
    if form.get('prioridade') in NOMES_PRIORIDADE:
        acoes['prioridade'] = form['prioridade']
    if form.get('seguidor'):
        if form['seguidor'] not in tecnicos:
            raise Erro('Escolha um técnico ativo como seguidor.')
        acoes['seguidor'] = form['seguidor']
    if not acoes:
        raise Erro('Escolha o que a regra faz (atribuir, prioridade ou seguidor).')
    try:
        ordem = max(1, min(999, int(form.get('ordem') or 100)))
    except ValueError:
        ordem = 100
    return nome, cond, acoes, ordem


def salvar(conn, ator, regra_id, form, tecnicos):
    nome, cond, acoes, ordem = ler_form(form, tecnicos)
    if regra_id:
        antes = repo_console.regra(conn, regra_id)
        if not antes:
            raise Erro('Regra não encontrada.')
        repo_console.atualizar_regra(conn, regra_id, nome, cond, acoes, ordem)
        auditar(conn, ator, 'regra.editar', 'regra', regra_id,
                {'nome': antes['nome'], 'condicoes': antes['condicoes'], 'acoes': antes['acoes']},
                {'nome': nome, 'condicoes': cond, 'acoes': acoes})
        return regra_id
    novo = repo_console.inserir_regra(conn, nome, cond, acoes, ordem, ator.usuario)
    auditar(conn, ator, 'regra.criar', 'regra', novo, None, {'nome': nome, 'condicoes': cond, 'acoes': acoes})
    return novo


def ativar(conn, ator, regra_id, ativo):
    r = repo_console.regra(conn, regra_id)
    if not r:
        return False
    repo_console.ativar_regra(conn, regra_id, ativo)
    auditar(conn, ator, 'regra.ativar' if ativo else 'regra.desativar', 'regra', regra_id, {'ativo': r['ativo']},
            {'ativo': int(ativo)})
    return True


def excluir(conn, ator, regra_id):
    r = repo_console.regra(conn, regra_id)
    if not r:
        return False
    repo_console.excluir_regra(conn, regra_id)
    auditar(conn, ator, 'regra.excluir', 'regra', regra_id, {'nome': r['nome']}, {'excluida': True})
    return True


def descrever(regra, nomes_tecnicos=None):
    """'Se categoria = Impressora e 3+ pessoas -> atribuir a Carlos, prioridade Alta' para a tela."""
    nomes_tecnicos = nomes_tecnicos or {}
    c, a = regra['condicoes'], regra['acoes']
    se = []
    if c.get('categoria'):
        se.append(f'categoria {categorias.rotulo(c["categoria"])}')
    if c.get('tipo_equipamento'):
        se.append(f'equipamento {c["tipo_equipamento"]}')
    if c.get('setor'):
        se.append(f'setor {c["setor"]}')
    if c.get('pessoas_min'):
        se.append(f'{c["pessoas_min"]}+ pessoas afetadas')
    if c.get('palavras'):
        se.append('texto com ' + ' / '.join(f'“{p}”' for p in c['palavras']))
    if c.get('origem'):
        se.append(f'aberto pelo {ORIGENS.get(c["origem"], c["origem"])}')
    entao = []
    if a.get('responsavel'):
        entao.append(f'atribuir a {nomes_tecnicos.get(a["responsavel"], a["responsavel"])}')
    if a.get('prioridade'):
        entao.append(f'prioridade {NOMES_PRIORIDADE.get(a["prioridade"], a["prioridade"])}')
    if a.get('seguidor'):
        entao.append(f'{nomes_tecnicos.get(a["seguidor"], a["seguidor"])} segue')
    return 'Se ' + ' e '.join(se) + ' → ' + ', '.join(entao)
