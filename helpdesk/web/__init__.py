"""Camada web: blueprints finos por área + filtros de template, contexto comum e páginas de erro."""
import re
from datetime import date, timedelta

from flask import render_template
from markupsafe import Markup, escape

from ..datas import ler_data
from ..db.repositorios import chamados as repo_chamados
from ..db.repositorios import conhecimento as repo_kb
from ..seguranca.csrf import csrf_token
from ..seguranca.permissoes import NOMES_PAPEL, papel_de
from ..seguranca.permissoes import pode as _pode
from ..seguranca.sessao import colaborador_atual, ext, usuario_atual, usuario_ti
from ..servicos import categorias, contas, etiquetas, portal
from ..servicos import equipamentos as eqs

# ---------------------------------------------------------------- filtros


def _local(valor):
    dt = ler_data(valor)
    return dt.astimezone() if dt else None  # fuso do servidor (Brasília)


def f_data_hora(valor):
    dt = _local(valor)
    return dt.strftime('%d/%m/%Y %H:%M') if dt else ''


def f_quando(valor):
    dt = _local(valor)
    if not dt:
        return ''
    hoje = date.today()
    if dt.date() == hoje:
        return f'hoje, {dt:%H:%M}'
    if dt.date() == hoje - timedelta(days=1):
        return f'ontem, {dt:%H:%M}'
    if dt.date() == hoje + timedelta(days=1):  # previsão
        return f'amanhã, {dt:%H:%M}'
    if dt.year == hoje.year:
        return f'{dt:%d/%m}, {dt:%H:%M}'
    return f'{dt:%d/%m/%Y}'


def f_dia(valor):
    if not valor:
        return ''
    try:
        return date.fromisoformat(str(valor)[:10]).strftime('%d/%m/%Y')
    except ValueError:
        return str(valor)


def f_duracao(horas):
    if not horas:  # None ou nenhum tempo (ficha/ranking sem chamados)
        return '—'
    if horas < 1:
        return f'{max(1, round(horas * 60))} min'
    if horas < 24:
        return f'{round(horas)} h'
    dias = horas / 24
    texto = f'{dias:.1f}'.rstrip('0').rstrip('.').replace('.', ',')
    return texto + (' dia' if texto == '1' else ' dias')


def f_pessoas(n):
    return f'{n} pessoa' if n == 1 else f'{n} pessoas'


def f_destacar(texto, termo):
    """Marca o termo da busca sem abrir brecha para HTML vindo do chamado (escapa antes)."""
    texto = str(texto or '')
    termo = (termo or '').strip()
    if not termo:
        return escape(texto)
    partes = re.split(f'({re.escape(termo)})', texto, flags=re.IGNORECASE)  # ímpares = trechos que casaram
    return Markup(''.join(  # noqa: S704 (cada trecho já passou por escape)
        f'<mark>{escape(p)}</mark>' if i % 2 else str(escape(p)) for i, p in enumerate(partes)))


def f_tamanho(n):
    if not n:
        return ''
    if n < 1024 * 1024:
        return f'{max(1, round(n / 1024))} KB'
    return f'{n / 1024 / 1024:.1f} MB'.replace('.', ',')


def previsao_txt(c):
    """Previsão em linguagem simples: ('até hoje, 16:30', atrasado?) ou (None, False) quando não se aplica."""
    from datetime import UTC, datetime
    prev = categorias.previsao(c)
    if prev is None or c['status'] == repo_chamados.AGUARDANDO:
        return None, False
    return f_quando(prev), prev < datetime.now(UTC)


FILTROS = {'tamanho': f_tamanho,
           'data_hora': f_data_hora, 'quando': f_quando, 'dia': f_dia, 'duracao': f_duracao, 'pessoas': f_pessoas,
           'destacar': f_destacar}


# ---------------------------------------------------------------- contexto dos templates

def contexto():
    e = ext()
    u = usuario_atual()
    base = e.config.url_etiquetas

    def avisos_portal():
        with e.banco.conexao() as conn:
            return repo_kb.avisos_ativos(conn)

    def sino_nao_lidas():
        """Novidades não lidas do sino (fase 07) de quem está logado: TI pelo login, colaborador pelo e-mail."""
        from ..db.repositorios import notificacoes as repo_notif
        ti, colab = usuario_ti(), colaborador_atual()
        para = f"ti:{ti['login']}" if ti else (f"colab:{colab['email'].lower()}" if colab else None)
        if not para:
            return 0
        with e.banco.conexao() as conn:
            return repo_notif.internas_nao_lidas(conn, para)

    return {
        'sino_nao_lidas': sino_nao_lidas,
        'colaborador': colaborador_atual(), 'usuario_ti': usuario_ti(), 'avisos_portal': avisos_portal,
        'situacao': portal.situacao, 'titulo_chamado': portal.titulo, 'previsao_txt': previsao_txt,
        'rotulo_categoria': categorias.rotulo, 'icone_categoria': categorias.icone,
        'AGUARDANDO': repo_chamados.AGUARDANDO, 'url_portal': base,
        'TIPOS': eqs.TIPOS, 'tipo_info': eqs.tipo_info, 'csrf_token': csrf_token,
        'usuario': usuario_ti(), 'papel': papel_de(u), 'NOMES_PAPEL': NOMES_PAPEL,
        'NOMES_PERFIL': contas.NOMES_PERFIL,
        'pode': lambda acao, recurso=None: _pode(u, acao, recurso),
        'qr': lambda codigo: etiquetas.qr(base, codigo),
        'url_etiqueta': lambda codigo: etiquetas.url_etiqueta(base, codigo), 'URL_ETIQUETAS': base,
        'ABERTOS': repo_chamados.ABERTOS, 'garantia_vencida': eqs.garantia_vencida,
        'horas_parado': repo_chamados.horas_parado,
        'email_permitido': e.correio.permitido, 'EMAIL_DOMINIOS': sorted(e.correio.dominios),
        'PENDENTE': repo_chamados.PENDENTE, 'ANDAMENTO': repo_chamados.ANDAMENTO,
        'CONCLUIDO': repo_chamados.CONCLUIDO,
    }


# ---------------------------------------------------------------- erros

def requisicao_ruim(e):
    return render_template('erro.html', titulo='Não deu certo', texto=getattr(e, 'description', '') or
                           'A requisição veio incompleta. Volte e tente de novo.'), 400


def proibido(_):
    return render_template('erro.html', titulo='Só para administradores',
                           texto='Esta tela é dos administradores do TI. Peça a um deles se precisar.'), 403


def nao_encontrado(_):
    return render_template('erro.html', titulo='Página não encontrada',
                           texto='O endereço não existe ou o item foi removido.'), 404


def grande_demais(_):
    return render_template('erro.html', titulo='Arquivo grande demais',
                           texto='O envio passou do limite. Tente com um arquivo menor.'), 413


def registrar(app):
    for nome, funcao in FILTROS.items():
        app.add_template_filter(funcao, nome)
    app.context_processor(contexto)
    app.register_error_handler(400, requisicao_ruim)
    app.register_error_handler(403, proibido)
    app.register_error_handler(404, nao_encontrado)
    app.register_error_handler(413, grande_demais)

    from .admin import bp as bp_admin
    from .api import bp as bp_api
    from .api import bp_saude
    from .api.agente import bp as bp_agente
    from .colaborador import bp as bp_colaborador
    from .publico import bp as bp_publico
    from .ti import bp as bp_ti
    for bp in (bp_publico, bp_colaborador, bp_ti, bp_admin, bp_api, bp_agente, bp_saude):
        app.register_blueprint(bp)
