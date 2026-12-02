"""Usuários da área do TI do HelpDesk pela linha de comando (o mesmo banco que a tela Equipe usa).

    python usuarios.py criar ana.souza "Ana Souza"            técnico (pede a senha duas vezes)
    python usuarios.py criar carla.dias "Carla Dias" --admin   administrador
    python usuarios.py senha ana.souza
    python usuarios.py desativar ana.souza
    python usuarios.py ativar ana.souza
    python usuarios.py remover ana.souza
    python usuarios.py listar
    python usuarios.py redefinir-app ana.souza      tira o app autenticador (perdeu o celular e os códigos);
                                                    ela cadastra de novo no próximo login. Só pela linha de comando.

    python usuarios.py json      (para o painel do servidor: pedido JSON na entrada, resposta JSON na saída)

Contrato do modo json (o mesmo dos outros sistemas internos administrados pelo painel do servidor):
entrada {"acao": "listar|criar|alterar|senha|ativar|desativar|remover", "login", "nome", "senha"};
saída {"ok": true, "usuarios": [{"login", "nome", "ativo", "criado_em"}]} ou {"ok": false, "erro"}. Criado por lá =
técnico (administrador só por aqui com --admin ou pela tela Equipe). A senha vai pela entrada, nunca volta.
Mudanças valem na hora: o app confere o usuário a cada requisição. Toda mudança entra na auditoria como "painel".
"""
import getpass
import json
import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

from helpdesk.config import Config  # noqa: E402
from helpdesk.db import Banco  # noqa: E402
from helpdesk.db.migrador import migrar  # noqa: E402
from helpdesk.servicos import contas  # noqa: E402
from helpdesk.servicos.auditoria import PAINEL  # noqa: E402

ACOES = ('listar', 'criar', 'alterar', 'senha', 'ativar', 'desativar', 'remover')


def preparar_banco():
    """Garante o esquema (mesma migração que o app faz ao iniciar, com backup). Devolve o Banco."""
    cfg = Config.do_ambiente(BASE_DIR)  # HELPDESK_DB do .env, se houver
    migrar(cfg.db_path, cfg.backup_folder)
    return Banco(cfg.db_path)


def executar(banco, acao, login=None, nome=None, senha=None, perfil='tecnico'):
    """Uma ação da linha de comando ou do painel. Tudo auditado como 'painel'."""
    if acao not in ACOES:
        raise contas.Erro(f'Ação desconhecida: {acao}')
    if acao == 'listar':
        return
    login = contas.normalizar_login(login)
    with banco.conexao() as conn:
        if acao == 'criar':
            contas.criar(conn, PAINEL, login, nome or login.capitalize(), perfil, senha)
        elif acao == 'alterar':
            contas.alterar(conn, PAINEL, login, nome=nome)
        elif acao == 'senha':
            contas.alterar(conn, PAINEL, login, senha=senha)
        elif acao in ('ativar', 'desativar'):
            contas.alterar(conn, PAINEL, login, ativo=acao == 'ativar')
        else:
            contas.remover(conn, PAINEL, login)


def listar(banco):
    with banco.conexao() as conn:
        return contas.listar(conn)


def publicos(banco):
    return [{k: u[k] for k in ('login', 'nome', 'ativo', 'criado_em')} for u in listar(banco)]


def modo_json():
    sys.stdin.reconfigure(encoding='utf-8')
    sys.stdout.reconfigure(encoding='utf-8')
    try:
        pedido = json.loads(sys.stdin.read() or '{}')
        if not isinstance(pedido, dict):
            raise contas.Erro('Pedido inválido.')
        banco = preparar_banco()
        executar(banco, pedido.get('acao'), pedido.get('login'), pedido.get('nome'), pedido.get('senha'))
        print(json.dumps({'ok': True, 'usuarios': publicos(banco)}, ensure_ascii=False))
    except (contas.Erro, ValueError) as erro:
        print(json.dumps({'ok': False, 'erro': str(erro)}, ensure_ascii=False))
    except Exception as erro:  # banco travado, pasta sem permissão...: o painel mostra a mensagem
        print(json.dumps({'ok': False, 'erro': f'Falha ao acessar o banco do HelpDesk: {erro}'}, ensure_ascii=False))


def _pedir_senha():
    senha = getpass.getpass(f'Senha (mín. {contas.SENHA_MIN} caracteres): ')
    if senha != getpass.getpass('Repita a senha: '):
        sys.exit('As senhas não conferem.')
    return senha


def redefinir_app(login):
    """Recuperação de último recurso, só no servidor (não existe no modo json do painel)."""
    from helpdesk.servicos import dois_fatores
    banco = preparar_banco()
    with banco.conexao() as conn:
        login = contas.normalizar_login(login)
        if contas.obter(conn, login) is None:
            raise contas.Erro('Usuário não encontrado.')
        if not dois_fatores.desativar(conn, PAINEL, login, 'linha de comando no servidor (usuarios.py redefinir-app)'):
            raise contas.Erro(f'{login} não tem app autenticador cadastrado.')
    print(f'App autenticador de {login} redefinido. No próximo login, ele cadastra de novo.')


def main(argv):
    if argv and argv[0] == 'json':
        modo_json()
        return
    if argv and argv[0] == 'redefinir-app' and len(argv) == 2:
        try:
            redefinir_app(argv[1])
        except contas.Erro as erro:
            sys.exit(str(erro))
        return
    if not argv or argv[0] not in ACOES:
        sys.exit(__doc__)
    acao, resto = argv[0], argv[1:]
    admin = '--admin' in resto
    resto = [a for a in resto if a != '--admin']
    login = resto[0] if resto else None
    nome = resto[1] if len(resto) > 1 else None
    senha = _pedir_senha() if acao in ('criar', 'senha') else None
    try:
        banco = preparar_banco()
        executar(banco, acao, login, nome, senha, perfil='admin' if admin else 'tecnico')
    except contas.Erro as erro:
        sys.exit(str(erro))
    for u in listar(banco):
        print(f"{u['login']:<20} {u['nome']:<30} {contas.NOMES_PERFIL.get(u['perfil'], u['perfil']):<14} "
              f"{'ativo' if u['ativo'] else 'DESATIVADO'}")
    print(f'Banco: {banco.caminho}')


if __name__ == '__main__':
    main(sys.argv[1:])
