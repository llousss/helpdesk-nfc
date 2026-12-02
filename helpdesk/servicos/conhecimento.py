"""Base de conhecimento (artigos curtos com passos e imagens) e avisos do TI no portal.

Formato dos passos (campo `passos`): um passo por linha. "[foto 2]" na linha mostra a 2ª imagem do artigo naquele
passo; linha começando com "Dica:" vira um destaque. Nada de HTML: o texto é sempre escapado na tela.

Busca: poucos artigos (dezenas), então é em Python, sem acento e sem diferenciar maiúsculas, com peso maior para o
título e as palavras-chave. Serve à página Ajuda e à sugestão "talvez isto resolva" do Abrir chamado.
"""
import re

from ..db import travar
from ..db.repositorios import conhecimento as repo
from ..db.repositorios import mensagens as repo_msg
from ..db.repositorios import portal as repo_portal
from . import categorias as cats
from . import notificacoes as notif
from .auditoria import auditar
from .equipamentos import _sem_acento as sem_acento

RE_FOTO = re.compile(r'\[\s*foto\s+(\d{1,2})\s*\]', re.IGNORECASE)
PALAVRAS_VAZIAS = {'a', 'o', 'e', 'de', 'da', 'do', 'das', 'dos', 'em', 'no', 'na', 'nos', 'nas', 'um', 'uma', 'com',
                   'por', 'para', 'pra', 'que', 'nao', 'meu', 'minha', 'esta', 'ta', 'se', 'ao', 'os', 'as', 'eu'}
NIVEIS = {'info': 'Informação', 'aviso': 'Atenção', 'critico': 'Fora do ar'}
MAX_IMAGENS = 12


class Erro(Exception):
    """Mensagem para a tela."""


def termos(texto):
    return [t for t in re.findall(r'[a-z0-9]+', sem_acento(texto)) if len(t) > 1 and t not in PALAVRAS_VAZIAS]


def gerar_slug(titulo):
    s = re.sub(r'[^a-z0-9]+', '-', sem_acento(titulo)).strip('-')[:70].strip('-')
    return s or 'artigo'


# ---------------------------------------------------------------- leitura

def passos(artigo, imagens):
    """Texto -> lista de {'texto', 'imagem' (dict ou None), 'dica' (bool)}; imagens não citadas vão para o fim."""
    usadas, saida = set(), []
    for linha in (artigo.get('passos') or '').splitlines():
        linha = linha.strip()
        if not linha:
            continue
        imagem = None
        m = RE_FOTO.search(linha)
        if m:
            n = int(m.group(1))
            if 1 <= n <= len(imagens):
                imagem = imagens[n - 1]
                usadas.add(n - 1)
            linha = RE_FOTO.sub('', linha).strip()
        dica = sem_acento(linha).startswith('dica:')
        if dica:
            linha = linha[5:].strip()
        if linha or imagem:
            saida.append({'texto': linha, 'imagem': imagem, 'dica': dica})
    sobras = [img for i, img in enumerate(imagens) if i not in usadas]
    return saida, sobras


def buscar(conn, texto='', categoria=None, limite=None, so_publicados=True):
    """Artigos ordenados por relevância (sem texto: todos, por título)."""
    lista = repo.artigos(conn, so_publicados)
    if categoria:
        lista = [a for a in lista if a['categoria'] == categoria]
    pedidos = termos(texto)
    if pedidos:
        pontuados = []
        for a in lista:
            titulo, chaves = sem_acento(a['titulo']), sem_acento(a['palavras'] or '')
            resto = sem_acento(' '.join(filter(None, (a['resumo'], a['passos']))))
            pontos = 0
            for t in pedidos:
                pontos += 3 * (t in titulo) + 3 * (t in chaves) + (t in resto)
            if pontos:
                pontuados.append((pontos, a))
        pontuados.sort(key=lambda p: -p[0])
        lista = [a for _, a in pontuados]
    return lista[:limite] if limite else lista


def artigo_publico(conn, slug):
    a = repo.artigo(conn, slug=slug)
    if not a or not a['publicado']:
        return None
    return a


def imagens(conn, artigo_id):
    return repo.imagens(conn, artigo_id)


# ---------------------------------------------------------------- edição (TI)

def _validar(form):
    dados = {
        'titulo': ' '.join((form.get('titulo') or '').split())[:120],
        'resumo': ' '.join((form.get('resumo') or '').split())[:300] or None,
        'passos': (form.get('passos') or '').strip()[:8000],
        'categoria': form.get('categoria') if form.get('categoria') in cats.CATEGORIAS else None,
        'palavras': ' '.join((form.get('palavras') or '').split())[:300] or None,
        'publicado': 1 if form.get('publicado') in ('1', 'on', 'sim') else 0,
    }
    erros = []
    if len(dados['titulo']) < 5:
        erros.append('Escreva um título que diga o problema (ex.: “Impressora mostra papel atolado”).')
    if not dados['passos']:
        erros.append('Escreva os passos, um por linha.')
    return dados, erros


def salvar_artigo(conn, ator, artigo_id, form, imagens_salvas=()):
    """Cria (artigo_id=None) ou edita. -> (id, erros)."""
    dados, erros = _validar(form)
    if erros:
        return None, erros
    travar(conn)
    if artigo_id is None:
        base = slug = gerar_slug(dados['titulo'])
        n = 2
        while repo.slug_existe(conn, slug):
            slug, n = f'{base}-{n}', n + 1
        artigo_id = repo.inserir_artigo(conn, slug, dados, ator.usuario)
        auditar(conn, ator, 'artigo.criar', 'artigo', artigo_id, None, {**dados, 'slug': slug})
    else:
        antes = repo.artigo(conn, artigo_id)
        if not antes:
            return None, ['Artigo não encontrado.']
        repo.atualizar_artigo(conn, artigo_id, dados, ator.usuario)
        a = {k: antes[k] for k in dados if antes[k] != dados[k]}
        if a:
            auditar(conn, ator, 'artigo.editar', 'artigo', artigo_id, a, {k: dados[k] for k in a})
    if len(repo.imagens(conn, artigo_id)) + len(imagens_salvas) > MAX_IMAGENS:
        return artigo_id, [f'Cada artigo aceita até {MAX_IMAGENS} imagens; as novas não foram guardadas.']
    for s in imagens_salvas:
        repo.inserir_imagem(conn, artigo_id, s['arquivo'], s['nome_original'])
    if imagens_salvas:
        auditar(conn, ator, 'artigo.imagens', 'artigo', artigo_id, None, {'novas': len(imagens_salvas)})
    return artigo_id, []


def excluir_imagem(conn, ator, artigo_id, imagem_id):
    if repo.excluir_imagem(conn, artigo_id, imagem_id):
        auditar(conn, ator, 'artigo.excluir_imagem', 'artigo', artigo_id, {'imagem': imagem_id}, None)
        return True
    return False


def excluir_artigo(conn, ator, artigo_id):
    a = repo.artigo(conn, artigo_id)
    if a and repo.excluir_artigo(conn, artigo_id):
        auditar(conn, ator, 'artigo.excluir', 'artigo', artigo_id, {'titulo': a['titulo']}, {'excluido': True})
        return True
    return False


def votar(conn, artigo_id, eleitor, ajudou):
    return repo.votar(conn, artigo_id, eleitor, ajudou)


# ---------------------------------------------------------------- avisos do TI

def avisos_ativos(conn, so_publicos=True):
    return repo.avisos_ativos(conn, so_publicos)


def _codigos(conn, texto):
    """'TI-0001, TI-0002' -> códigos que existem no inventário (os outros são ignorados, com aviso)."""
    from ..db.repositorios import equipamentos as repo_eq
    pedidos = [repo_eq.normalizar_codigo(c) for c in re.split(r'[\s,;]+', texto or '') if c.strip()]
    validos = [c for c in dict.fromkeys(pedidos) if repo_eq.obter(conn, c)]
    return validos[:200], [c for c in pedidos if c not in validos]


def criar_aviso(conn, ator, titulo, texto, nivel, publico=True, equipamentos=''):
    """Incidente/aviso. publico: aparece no topo do portal e na etiqueta dos equipamentos afetados. -> id."""
    titulo = ' '.join((titulo or '').split())[:120]
    texto = (texto or '').strip()[:1000] or None
    if len(titulo) < 5:
        raise Erro('Escreva o aviso em uma frase (ex.: “ERP lento desde as 9h, já estamos vendo”).')
    if nivel not in NIVEIS:
        nivel = 'aviso'
    codigos, invalidos = _codigos(conn, equipamentos)
    if invalidos:
        raise Erro(f'Equipamento não encontrado no inventário: {", ".join(invalidos[:5])}.')
    aviso_id = repo.inserir_aviso(conn, titulo, texto, nivel, ator.usuario, publico)
    repo.definir_equipamentos(conn, aviso_id, codigos)
    auditar(conn, ator, 'aviso.criar', 'aviso', aviso_id, None,
            {'titulo': titulo, 'nivel': nivel, 'publico': bool(publico), 'equipamentos': codigos})
    return aviso_id


def definir_equipamentos(conn, ator, aviso_id, texto):
    if not repo.aviso(conn, aviso_id):
        raise Erro('Aviso não encontrado.')
    codigos, invalidos = _codigos(conn, texto)
    if invalidos:
        raise Erro(f'Equipamento não encontrado no inventário: {", ".join(invalidos[:5])}.')
    antes = [e['codigo'] for e in repo.equipamentos_do_aviso(conn, aviso_id)]
    repo.definir_equipamentos(conn, aviso_id, codigos)
    auditar(conn, ator, 'aviso.equipamentos', 'aviso', aviso_id, {'equipamentos': antes}, {'equipamentos': codigos})
    return codigos


def resolver_incidente(conn, ator, correio, aviso_id, mensagem):
    """Resolve de uma vez todos os chamados abertos ligados ao incidente, com a mesma mensagem como solução (cada
    um recebe o e-mail de conclusão, como no concluir normal), e encerra o aviso. -> (nº resolvidos, mensagens)."""
    from ..db.repositorios import equipamentos as repo_eq
    from . import chamados as svc
    aviso = repo.aviso(conn, aviso_id)
    if not aviso:
        raise Erro('Aviso não encontrado.')
    mensagem = (mensagem or '').strip()[:1000]
    if len(mensagem) < 5:
        raise Erro('Escreva a mensagem de resolução (vai para todos os chamados ligados).')
    travar(conn)
    msgs, ids = [], []
    for c in repo_portal.ligados_ao_aviso(conn, aviso_id):
        _, m = svc.mudar_status(conn, ator, correio, repo_eq.obter, c['id'], svc.CONCLUIDO, mensagem)
        msgs += m
        ids.append(c['id'])
    repo.atualizar_aviso(conn, aviso_id, mensagem)
    repo.resolver_aviso(conn, aviso_id, ator.usuario)
    auditar(conn, ator, 'aviso.resolver', 'aviso', aviso_id, None, {'mensagem': mensagem, 'chamados': ids})
    return len(ids), msgs


def atualizar_aviso(conn, ator, correio, aviso_id, texto, encerrar=False):
    """Publica uma atualização: muda o texto do aviso e escreve a mesma mensagem em TODOS os chamados abertos
    ligados a ele (uma vez só, com e-mail para quem abriu e para o +1). encerrar=True tira o aviso do portal.
    -> (nº de chamados atualizados, mensagens de e-mail)."""
    aviso = repo.aviso(conn, aviso_id)
    if not aviso:
        raise Erro('Aviso não encontrado.')
    texto = (texto or '').strip()[:1000]
    if not texto and not encerrar:
        raise Erro('Escreva a atualização.')
    travar(conn)
    msgs, ligados = [], []
    if texto:
        repo.atualizar_aviso(conn, aviso_id, texto)
        ligados = repo_portal.ligados_ao_aviso(conn, aviso_id)
        for c in ligados:
            repo_msg.inserir(conn, c['id'], 'ti', f'Atualização sobre “{aviso["titulo"]}”: {texto}', ator.nome,
                             ator.usuario)
            repo_portal.marcar_resposta(conn, c['id'], 'ti')
            repo_portal.marcar_novidade(conn, c['id'])
            vistos = set()
            for pessoa in [{'nome': c['nome'], 'email': c['email']}] + c['mais_um']:
                email = (pessoa['email'] or '').strip().lower()
                if email and email not in vistos:
                    vistos.add(email)
                    msgs.append(notif.atualizacao_aviso(correio, c, aviso, texto, pessoa))
    if encerrar:
        repo.encerrar_aviso(conn, aviso_id, ator.usuario)
    auditar(conn, ator, 'aviso.encerrar' if encerrar else 'aviso.atualizar', 'aviso', aviso_id, None,
            {'texto': texto or None, 'chamados': [c['id'] for c in ligados]})
    return len(ligados), notif.filtrar(conn, correio, msgs)


def chamados_do_aviso(conn, aviso_id):
    return repo_portal.ligados_ao_aviso(conn, aviso_id, so_abertos=False)
