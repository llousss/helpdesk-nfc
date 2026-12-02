"""API JSON (agente das máquinas, fase 05; atualização ao vivo, fase 03) e a saúde do serviço (/api/saude e, na
fase 07, /saude para o health do painel do servidor)."""
from flask import Blueprint, jsonify

from ...db.migrador import aplicadas
from ...seguranca.permissoes import publica
from ...seguranca.sessao import ext

bp = Blueprint('api', __name__, url_prefix='/api')


@bp.get('/saude')
@publica
def saude():
    """Para monitoramento: responde se o banco abre e se o esquema está em dia (sem dados de negócio)."""
    from ...db.migrador import VERSAO_ESQUEMA
    with ext().banco.conexao() as conn:
        em_dia = VERSAO_ESQUEMA in aplicadas(conn)
    return jsonify(ok=em_dia, esquema=VERSAO_ESQUEMA), 200 if em_dia else 503


bp_saude = Blueprint('saude', __name__)


@bp_saude.get('/saude')
@publica
def saude_painel():
    """Health para o painel do servidor: 200 se o banco abre e o esquema está em dia, 503 se não. Traz a versão
    publicada e os números da fila de notificações (sem nome, e-mail nem texto de ninguém). Fila com falhas não
    derruba o health: aparece em `avisos` para o painel mostrar."""
    from ...db.migrador import VERSAO_ESQUEMA
    from ...servicos import central
    from ...servicos.saude import versao_publicada
    e = ext()
    corpo = {'ok': False, 'servico': 'helpdesk', 'versao': (versao_publicada().get('commit') or '')[:12] or None,
             'esquema': VERSAO_ESQUEMA, 'banco': 'erro', 'notificacoes': None, 'avisos': []}
    try:
        with e.banco.conexao() as conn:
            em_dia = VERSAO_ESQUEMA in aplicadas(conn)
            fila = central.situacao(conn)
    except Exception:  # noqa: BLE001 (banco fora: 503, sem detalhe)
        return jsonify(corpo), 503
    corpo['banco'] = 'ok' if em_dia else 'esquema desatualizado'
    corpo['ok'] = em_dia
    corpo['notificacoes'] = {'pendentes': fila['pendentes'], 'falhas': fila['falhas'],
                             'espera_min': fila['espera_min'], 'enviadas_24h': fila['enviadas_24h']}
    corpo['modos'] = {'email': e.config.email_modo, 'whatsapp': e.config.wpp_modo,
                      'caixa_entrada': e.config.email_entrada_modo}
    if fila['falhas']:
        corpo['avisos'].append(f"{fila['falhas']} notificação(ões) desistida(s): veja Admin > Sistema.")
    if fila['espera_min'] and fila['espera_min'] > 30:
        corpo['avisos'].append(f"Fila de notificações parada há {fila['espera_min']} min.")
    return jsonify(corpo), 200 if em_dia else 503
