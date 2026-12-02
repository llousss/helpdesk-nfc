"""Auditoria somente-inclusão com encadeamento por hash.

Uma função só grava: `auditar(conn, ator, acao, ...)`, chamada pelos SERVIÇOS (não pelas rotas), dentro da mesma
transação da mudança: se a mudança falha, a linha de auditoria some junto; se a auditoria falha, a mudança não vale.

hash = SHA-256 do JSON canônico [id, quando, usuario, papel, ip, acao, alvo_tipo, alvo_id, antes, depois,
hash_anterior]. A primeira linha encadeia em GENESE. `verificar_cadeia` recalcula tudo e aponta:
- linha alterada (hash não bate com o conteúdo);
- linha apagada no meio (hash_anterior não bate ou buraco nos ids);
- últimas linhas apagadas (sqlite_sequence maior que o último id).
Limite conhecido: quem tem o arquivo pode recalcular a cadeia inteira. Por isso, uma vez por dia, a última linha
(id + hash) é gravada fora do banco, num arquivo de âncoras na pasta de backups e no log (`gravar_ancora`); a
verificação confere cada âncora contra a cadeia e acusa quem recalculou tudo (docs/decisoes/0009).
"""
import csv
import hashlib
import io
import json
import logging
import os
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

from ..datas import FORMATO, agora
from ..db import travar
from ..db.repositorios import auditoria as repo

log = logging.getLogger(__name__)

GENESE = '0' * 64
LIMITE_TEXTO = 200
SENSIVEIS = ('senha', 'hash', 'token', 'secret', 'chave')


@dataclass(frozen=True)
class Ator:
    """Quem fez: login, papel (da matriz de permissões) e IP. Montado pela camada web ou pelo script que chamou."""
    usuario: str | None
    papel: str
    ip: str | None = None
    nome: str | None = None


SISTEMA = Ator('sistema', 'sistema')
PAINEL = Ator('painel', 'painel')  # usuarios.py json (botão Usuários do painel do servidor) e linha de comando


def _curto(valor):
    if isinstance(valor, str) and len(valor) > LIMITE_TEXTO:
        return valor[:LIMITE_TEXTO] + '…'
    if isinstance(valor, (list, tuple)):
        return [_curto(v) for v in list(valor)[:50]]
    return valor


def resumir(dados):
    """dict -> dict pronto para a auditoria: textos cortados, campos sensíveis mascarados."""
    if dados is None:
        return None
    saida = {}
    for chave, valor in dict(dados).items():
        if any(s in chave.lower() for s in SENSIVEIS):
            saida[chave] = '***' if valor else valor
        else:
            saida[chave] = _curto(valor)
    return saida


def diferenca(antes, depois, campos=None):
    """Só os campos que mudaram: (antes, depois). `campos` limita quais olhar."""
    antes, depois = dict(antes or {}), dict(depois or {})
    chaves = campos or sorted(set(antes) | set(depois))
    mudou = [k for k in chaves if antes.get(k) != depois.get(k)]
    return {k: antes.get(k) for k in mudou}, {k: depois.get(k) for k in mudou}


def _json(dados):
    return None if dados is None else json.dumps(resumir(dados), ensure_ascii=False, sort_keys=True,
                                                 separators=(',', ':'), default=str)


def calcular_hash(linha):
    corpo = [linha['id'], linha['quando'], linha['usuario'], linha['papel'], linha['ip'], linha['acao'],
             linha['alvo_tipo'], linha['alvo_id'], linha['antes'], linha['depois'], linha['hash_anterior']]
    return hashlib.sha256(json.dumps(corpo, ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest()


def auditar(conn, ator, acao, alvo_tipo=None, alvo_id=None, antes=None, depois=None):
    """Grava uma linha na auditoria (na transação de `conn`). Devolve o id."""
    if not acao or not isinstance(acao, str):
        raise ValueError('auditar: ação obrigatória')
    travar(conn)  # a leitura do último hash e a inclusão ficam atômicas entre instâncias
    ultima = repo.ultima(conn)
    linha = {
        'id': repo.sequencia(conn) + 1,
        'quando': agora(),
        'usuario': (ator.usuario or '')[:60] or None,
        'papel': ator.papel,
        'ip': (ator.ip or '')[:45] or None,
        'acao': acao,
        'alvo_tipo': alvo_tipo,
        'alvo_id': None if alvo_id is None else str(alvo_id)[:60],
        'antes': _json(antes),
        'depois': _json(depois),
        'hash_anterior': ultima['hash'] if ultima else GENESE,
    }
    linha['hash'] = calcular_hash(linha)
    repo.inserir(conn, linha)
    log.info('auditoria #%s %s por %s (%s) alvo=%s:%s', linha['id'], acao, linha['usuario'], ator.papel,
             alvo_tipo, linha['alvo_id'])
    return linha['id']


@dataclass
class Verificacao:
    total: int = 0
    problemas: list = field(default_factory=list)
    primeiro_id: int | None = None  # primeiro registro afetado ("alterada a partir do registro X")
    ancoras: int = 0                # âncoras externas conferidas

    @property
    def ok(self):
        return not self.problemas

    def _acusar(self, texto, registro):
        self.problemas.append(texto)
        if registro is not None and (self.primeiro_id is None or registro < self.primeiro_id):
            self.primeiro_id = max(1, registro)


def verificar_cadeia(conn, ancoras=None):
    """Recalcula a cadeia inteira. Verificacao.ok == True quando nada foi alterado ou apagado.
    `ancoras`: lista de {'id', 'hash', 'quando'} gravadas fora do banco (ler_ancoras); cada uma tem de bater."""
    v = Verificacao()
    anterior, esperado = GENESE, 1
    hashes = {}
    for r in repo.todas(conn):
        linha = dict(r)
        v.total += 1
        if linha['id'] != esperado:
            v._acusar(f'linhas {esperado} a {linha["id"] - 1} sumiram (apagadas)', esperado)
        if linha['hash_anterior'] != anterior:
            v._acusar(f'linha {linha["id"]}: não encadeia na anterior (linha anterior alterada ou apagada)',
                      linha['id'] - 1)
        if calcular_hash(linha) != linha['hash']:
            v._acusar(f'linha {linha["id"]}: conteúdo alterado depois de gravado', linha['id'])
        if ancoras:
            hashes[linha['id']] = linha['hash']
        anterior, esperado = linha['hash'], linha['id'] + 1
    seq = repo.sequencia(conn)
    if seq >= esperado:
        v._acusar(f'linhas {esperado} a {seq} sumiram do fim da auditoria (apagadas)', esperado)
    for a in ancoras or ():
        v.ancoras += 1
        atual = hashes.get(a['id'])
        if atual is None:
            v._acusar(f'âncora de {a.get("quando", "?")}: a linha {a["id"]} não existe mais no banco', a['id'])
        elif atual != a['hash']:
            v._acusar(f'âncora de {a.get("quando", "?")}: a linha {a["id"]} não tem o hash guardado fora do banco '
                      '(cadeia recalculada)', a['id'])
    return v


# ---------------------------------------------------------------- âncora externa (fora do banco)

ARQUIVO_ANCORAS = 'auditoria-ancoras.jsonl'


def arquivo_ancoras(pasta, instancia=''):
    """Um arquivo por instância (ex.: 'p8000' produção, 'p18000' teste): o banco do teste nasce como cópia do da
    produção e depois segue outra cadeia, então as âncoras de um não servem para o outro."""
    nome = ARQUIVO_ANCORAS if not instancia else ARQUIVO_ANCORAS.replace('.jsonl', f'-{instancia}.jsonl')
    return os.path.join(pasta, nome)


def gravar_ancora(conn, pasta, instancia=''):
    """Acrescenta (id, hash, quando) da última linha ao arquivo de âncoras e ao log. Devolve a âncora ou None
    (auditoria vazia ou igual à última âncora)."""
    ultima = repo.ultima(conn)
    if ultima is None:
        return None
    ancora = {'id': ultima['id'], 'hash': ultima['hash'], 'quando': agora()}
    existentes = ler_ancoras(pasta, instancia)
    if existentes and existentes[-1]['id'] == ancora['id'] and existentes[-1]['hash'] == ancora['hash']:
        return None
    os.makedirs(pasta, exist_ok=True)
    with open(arquivo_ancoras(pasta, instancia), 'a', encoding='utf-8') as f:
        f.write(json.dumps(ancora, sort_keys=True) + '\n')
    log.info('Âncora da auditoria: linha %s hash %s', ancora['id'], ancora['hash'])
    return ancora


def ler_ancoras(pasta, instancia=''):
    """Âncoras gravadas (linhas inválidas são ignoradas, com aviso no log)."""
    caminho = arquivo_ancoras(pasta, instancia)
    try:
        with open(caminho, encoding='utf-8') as f:
            linhas = f.read().splitlines()
    except OSError:
        return []
    saida = []
    for n, linha in enumerate(linhas, 1):
        if not linha.strip():
            continue
        try:
            d = json.loads(linha)
            saida.append({'id': int(d['id']), 'hash': str(d['hash']), 'quando': str(d.get('quando', ''))})
        except (ValueError, KeyError, TypeError):
            log.warning('Âncora inválida em %s, linha %s: ignorada', caminho, n)
    return saida


# ---------------------------------------------------------------- consulta (tela do administrador, fase 04)

POR_PAGINA = 50
LIMITE_CSV = 50000
CAMPOS_FILTRO = ('usuario', 'acao', 'alvo_tipo', 'alvo_id', 'de', 'ate', 'desde_id')


def _dia_local_utc(texto, mais_um=False):
    """'AAAA-MM-DD' (dia no horário do servidor) -> início do dia (ou do dia seguinte) em UTC, formato das colunas."""
    try:
        dia = date.fromisoformat((texto or '').strip()[:10])
    except ValueError:
        return None
    if mais_um:
        dia += timedelta(days=1)
    return datetime.combine(dia, time.min).astimezone().astimezone(UTC).strftime(FORMATO)


def filtros_de(args):
    """Filtros da tela (query string) validados: textos curtos, datas e id. Chaves desconhecidas são ignoradas."""
    f = {k: ' '.join((args.get(k) or '').split())[:60] for k in CAMPOS_FILTRO}
    f['usuario'] = f['usuario'].lower()
    f['acao'] = f['acao'].lower()
    f['de_utc'] = _dia_local_utc(f['de']) if f['de'] else None
    f['ate_utc'] = _dia_local_utc(f['ate'], mais_um=True) if f['ate'] else None
    f['desde_id'] = int(f['desde_id']) if f['desde_id'].isdigit() else None
    return f


def consulta(filtros):
    """Só os filtros preenchidos, para montar links (paginação, CSV) com os mesmos parâmetros."""
    return {k: filtros[k] for k in CAMPOS_FILTRO if filtros.get(k) not in (None, '')}


def _campos(texto):
    if not texto:
        return {}
    try:
        valor = json.loads(texto)
    except ValueError:
        return {'(texto)': texto}
    return valor if isinstance(valor, dict) else {'(valor)': valor}


def _mostrar(valor):
    if valor is None:
        return '—'
    if isinstance(valor, bool):
        return 'sim' if valor else 'não'
    if isinstance(valor, (dict, list)):
        return json.dumps(valor, ensure_ascii=False, indent=1)
    return str(valor)


def detalhar(linha):
    """Linha da auditoria + lista de mudanças [(campo, antes, depois)] legível."""
    antes, depois = _campos(linha.get('antes')), _campos(linha.get('depois'))
    linha = dict(linha)
    linha['mudancas'] = [(k, _mostrar(antes.get(k)) if k in antes else '—', _mostrar(depois.get(k)) if k in depois
                          else '—') for k in sorted(set(antes) | set(depois))]
    return linha


def buscar(conn, filtros, pagina=1):
    """(linhas detalhadas da página, total, nº de páginas). Mais recentes primeiro."""
    pagina = max(1, int(pagina or 1))
    linhas, total = repo.buscar(conn, filtros, POR_PAGINA, (pagina - 1) * POR_PAGINA)
    return [detalhar(r) for r in linhas], total, max(1, -(-total // POR_PAGINA))


def opcoes(conn):
    return {'acoes': repo.acoes(conn), 'tipos': repo.tipos_alvo(conn), 'total': repo.contar(conn)}


def _celula(valor):
    """Célula de CSV que o Excel não executa como fórmula (=, +, -, @ no começo)."""
    texto = '' if valor is None else str(valor)
    return "'" + texto if texto[:1] in ('=', '+', '-', '@', '\t', '\r') else texto


def exportar_csv(conn, ator, filtros):
    """CSV (separador ';', UTF-8 com BOM, para o Excel) com os filtros da tela. A exportação também é auditada."""
    linhas, total = repo.buscar(conn, filtros, LIMITE_CSV, 0)
    saida = io.StringIO()
    w = csv.writer(saida, delimiter=';', lineterminator='\r\n')
    w.writerow(['id', 'quando (UTC)', 'usuario', 'papel', 'ip', 'acao', 'alvo_tipo', 'alvo_id', 'antes', 'depois',
                'hash'])
    for r in linhas:
        w.writerow([_celula(r[c]) for c in ('id', 'quando', 'usuario', 'papel', 'ip', 'acao', 'alvo_tipo', 'alvo_id',
                                            'antes', 'depois', 'hash')])
    auditar(conn, ator, 'auditoria.exportar', 'auditoria', None, None,
            {'filtros': consulta(filtros), 'linhas': len(linhas), 'total': total})
    return '﻿' + saida.getvalue(), len(linhas), total
