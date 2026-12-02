"""Acesso dos testes ao app (fixture `hd`): um app novo por teste, com banco e uploads na pasta temporária.

Os testes de comportamento falam com o app por aqui, não com módulos internos: se a organização do código mudar,
só este arquivo muda.
"""
import re
from contextlib import contextmanager
from types import SimpleNamespace

from helpdesk import create_app
from helpdesk.config import Config
from helpdesk.db.migrador import VERSAO_ESQUEMA, migrar
from helpdesk.db.repositorios import chamados as repo_chamados
from helpdesk.db.repositorios import equipamentos as repo_eq
from helpdesk.seguranca import totp
from helpdesk.servicos import contas, sessoes
from helpdesk.servicos.auditoria import PAINEL

SENHA_TESTE = 'cafe forte no armazem'  # senha das contas criadas por entrar_como


class Contas:
    """servicos.contas com a conexão do app de teste (as mudanças entram na auditoria como 'painel')."""
    Erro = contas.Erro

    def __init__(self, banco):
        self._banco = banco

    def _com(self, funcao, *a, **kw):
        with self._banco.conexao() as conn:
            return funcao(conn, *a, **kw)

    def obter(self, login):
        return self._com(contas.obter, login)

    def existe_algum(self):
        return self._com(contas.existe_algum)

    def criar(self, login, nome, perfil, senha):
        return self._com(contas.criar, PAINEL, login, nome, perfil, senha)

    def alterar(self, login, **campos):
        return self._com(contas.alterar, PAINEL, login, **campos)

    def remover(self, login):
        return self._com(contas.remover, PAINEL, login)


class Contexto:
    def __init__(self, pasta, **sobrepor):
        self.pasta = pasta
        self.config = Config.do_ambiente(**sobrepor)
        self.app = create_app(self.config)
        self.app.config['HD_SSE_SEGUNDOS'] = 0  # a atualização ao vivo responde e fecha (sem segurar o teste)
        self.ext = self.app.extensions['helpdesk']
        self.banco = self.ext.banco
        self.correio = self.ext.correio
        # Fase 07: os e-mails passam pela fila da central; ler `enviados`/`corpos` envia o que está na fila (sem
        # esperar o tempo de agrupamento), como a tarefa em segundo plano faria.
        self.correio.processar_ao_ler = self.processar_notificacoes
        self.db_path = self.config.db_path
        self.versao_esquema = VERSAO_ESQUEMA
        self.contas = Contas(self.banco)
        self.c = self.cliente()

    def cliente(self):
        return self.app.test_client()

    def processar_notificacoes(self, forcar=True):
        from helpdesk.servicos import central
        return central.processar(self.ext, forcar=forcar)

    def resetar_limitador(self):
        self.ext.limitador.limpar()

    @contextmanager
    def conexao(self):
        with self.banco.conexao() as conn:
            yield conn

    def chamado(self, cid, incluir_excluidos=False):
        with self.conexao() as conn:
            return repo_chamados.obter(conn, cid, incluir_excluidos)

    def equipamento(self, cod):
        with self.conexao() as conn:
            return repo_eq.obter(conn, cod)

    def ultimo_id(self):
        """Maior id entre os chamados visíveis (excluídos não contam)."""
        with self.conexao() as conn:
            return conn.execute('SELECT MAX(id) FROM chamados WHERE excluido_em IS NULL').fetchone()[0]

    def auditoria(self, acao=None):
        with self.conexao() as conn:
            linhas = [dict(r) for r in conn.execute('SELECT * FROM auditoria ORDER BY id')]
        return [r for r in linhas if acao is None or r['acao'] == acao]

    @staticmethod
    def migrar(caminho, pasta_backup):
        return migrar(caminho, pasta_backup)

    # ---- fluxos
    def token(self, cliente):
        cliente.get('/admin/equipamentos/novo')  # página que sempre tem formulário (gera o token)
        with cliente.session_transaction() as s:
            return s['_csrf']

    def codigo_totp(self, login, zerar_reuso=True):
        """Código atual do app autenticador do login. `zerar_reuso`: esquece o último passo usado (simula que o
        código anterior expirou; vários logins do mesmo usuário no mesmo teste caem no mesmo intervalo de 30 s)."""
        with self.conexao() as conn:
            if zerar_reuso:
                conn.execute('UPDATE usuarios SET totp_ultimo_passo = 0 WHERE login = ?', (login,))
            r = conn.execute('SELECT totp_segredo, totp_pendente FROM usuarios WHERE login = ?', (login,)).fetchone()
        return totp.codigo(r['totp_segredo'] or r['totp_pendente'], totp.passo_atual())

    def logar(self, cliente, login='admin', senha='senha-teste', **form):
        """POST /login e, se a conta tem app autenticador, o código (/login/codigo). Devolve a última resposta
        (o redirecionamento final, ou a tela com erro)."""
        r = cliente.post('/login', data={'username': login, 'password': senha, **form})
        if r.status_code == 302 and r.location.endswith('/login/codigo'):
            cliente.get('/login/codigo')
            with cliente.session_transaction() as s:
                tok = s['_csrf']
            r = cliente.post('/login/codigo', data={'_csrf': tok, 'codigo': self.codigo_totp(login)})
        return r

    def entrar(self, cliente=None, login='admin', senha='senha-teste'):
        """Login pelo caminho real: senha e, conforme a conta, cadastro do app autenticador (1º login do
        administrador) ou o código dele. Devolve o token de CSRF."""
        cliente = cliente or self.c
        r = cliente.post('/login', data={'username': login, 'password': senha})
        assert r.status_code == 302, r.data[:300]
        if '/conta/app-autenticador' in r.location:
            cliente.get(r.location)  # gera o segredo pendente (QR)
            with cliente.session_transaction() as s:
                tok = s['_csrf']
            r = cliente.post('/conta/app-autenticador', data={'_csrf': tok, 'codigo': self.codigo_totp(login)})
            assert r.status_code == 200 and b'ABCDEFGHJKLMNPQRSTUVWXYZ' not in r.data, r.data[:300]
        elif '/login/codigo' in r.location:
            cliente.get('/login/codigo')
            with cliente.session_transaction() as s:
                tok = s['_csrf']
            r = cliente.post('/login/codigo', data={'_csrf': tok, 'codigo': self.codigo_totp(login)})
            assert r.status_code == 302 and '/login' not in r.location, r.data[:300]
        return self.token(cliente)

    def sessao_ti(self, cliente, login, reautenticado=False, csrf=None):
        """Abre direto no banco uma sessão do TI (app autenticador já confirmado) e põe no cookie do cliente."""
        with self.conexao() as conn:
            u = contas.obter(conn, login)
            token, sid = sessoes.abrir(conn, u, '127.0.0.1', 'pytest', mfa=True)
            if reautenticado:
                sessoes.marcar_reautenticacao(conn, sid, 5)
        with cliente.session_transaction() as s:
            s['sid'] = token
            s['_csrf'] = csrf or 'tok-' + login
        return sid

    def reautenticar(self, cliente):
        """Marca a sessão do TI do cliente como reautenticada (senha + código) pelos próximos minutos."""
        with cliente.session_transaction() as s:
            token = s['sid']
        with self.conexao() as conn:
            sessao = conn.execute('SELECT id FROM sessoes WHERE token_hash = ?', (sessoes.hash_token(token),)).fetchone()
            sessoes.marcar_reautenticacao(conn, sessao['id'], 5)

    def entrar_como(self, login, perfil, nome=None, reautenticado=False):
        """Cria (direto no banco) um usuário com qualquer perfil da matriz e devolve um cliente logado + token.
        Colaborador: conta do portal (e-mail), sessão de colaborador. Os outros: conta do TI com sessão no servidor
        (app autenticador já confirmado)."""
        if perfil == 'colaborador':
            return self.colaborador(login if '@' in login else f'{login}@empresa.exemplo', nome)
        from werkzeug.security import generate_password_hash
        with self.conexao() as conn:
            conn.execute('INSERT INTO usuarios (login, nome, hash, perfil, ativo, versao, criado_em) '
                         "VALUES (?, ?, ?, ?, 1, 7, '2026-01-01 00:00:00')",
                         (login, nome or login.title(), generate_password_hash(SENHA_TESTE), perfil))
        cli = self.cliente()
        self.sessao_ti(cli, login, reautenticado)
        return SimpleNamespace(cliente=cli, token='tok-' + login)

    def colaborador(self, email, nome=None, setor='Faturamento', cliente=None):
        """Conta do portal já confirmada (direto no banco) + cliente com a sessão de colaborador."""
        import time
        with self.conexao() as conn:
            if not conn.execute('SELECT 1 FROM colaboradores WHERE email = ?', (email,)).fetchone():
                conn.execute("INSERT INTO colaboradores (email, nome, setor, confirmado, versao, criado_em) "
                             "VALUES (?, ?, ?, 1, 1, '2026-01-01 00:00:00')", (email, nome or email.split('@')[0].title(), setor))
        cli = cliente or self.cliente()
        with cli.session_transaction() as s:
            s['colab'], s['colab_versao'], s['colab_ate'] = email, 1, time.time() + 3600
            s['_csrf'] = 'tok-' + email
        return SimpleNamespace(cliente=cli, token='tok-' + email, email=email)

    def codigo_do_log(self, email):
        """Último código de acesso mandado para o e-mail (EMAIL_MODO=log guarda o corpo)."""
        for dest, assunto, corpo in reversed(self.correio.corpos):
            if dest == email and 'código' in assunto.lower():
                return re.search(r'\b(\d{6})\b', corpo).group(1)
        return None

    def cadastrar(self, tok, **campos):
        dados = {'_csrf': tok, 'tipo': 'impressora', 'nome': 'Impressora Brother', 'setor': 'Faturamento',
                 'local': '2º andar'}
        dados.update(campos)
        r = self.c.post('/admin/equipamentos/novo', data=dados)
        assert r.status_code == 302, r.data[:500]
        return re.search(r'/admin/equipamentos/([^?]+)', r.location).group(1)

    def abrir(self, cliente, codigo, problema='Papel atolado', nome='Ana', email='ana@empresa.exemplo', **extra):
        dados = {'problema': problema, 'nome': nome, 'email': email}
        dados.update(extra)
        return cliente.post(f'/e/{codigo}/chamado', data=dados, content_type='multipart/form-data')
