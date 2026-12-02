"""Área do administrador (blueprint `admin`). Cada tela num módulo, todos no mesmo blueprint:
equipe.py (Equipe, convites, grupos, sessões), configuracoes.py (configurações versionadas, regras),
auditoria.py (consulta e verificação da auditoria), saude.py (saúde do sistema e backups),
privacidade.py (LGPD: retenção, exportação e anonimização), agente.py (agente das máquinas)."""
from flask import Blueprint, flash, redirect, request, url_for

from ...seguranca.permissoes import exige
from ...seguranca.sessao import ator_atual, destino_seguro, ext
from ...servicos import chamados as svc

bp = Blueprint('admin', __name__)


@bp.route('/delete/<int:id>', methods=['POST'])
@exige('chamado.excluir')
def excluir_chamado(id):
    """Exclusão lógica: o chamado sai das listas, mas fica no banco e na auditoria (arquivos continuam na pasta)."""
    volta = destino_seguro(request.form.get('volta'), url_for('ti.chamados'))
    with ext().banco.conexao() as conn:
        svc.excluir(conn, ator_atual(), id)
    flash(f'Chamado #{id} excluído.', 'ok')
    return redirect(volta)


from . import acoes, agente, auditoria, configuracoes, equipe, grupos, privacidade, saude  # noqa: E402,F401
