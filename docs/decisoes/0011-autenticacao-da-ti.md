# ADR 0011 — Autenticação do TI: app autenticador, sessões no servidor, reautenticação e bloqueio

- **Data:** 10/11/2026 · **Situação:** aceita · **Fase:** 04

## Decisão

- **TOTP (RFC 6238)** implementado com a biblioteca padrão (`hmac`), sem dependência nova; QR gerado no servidor
  com `segno` (data URI, permitido pela CSP). Obrigatório para administrador; técnico conforme a configuração
  "Segurança" (padrão: opcional). Janela de ±1 passo (30 s) e `totp_ultimo_passo` impede reuso.
- **Códigos de recuperação**: 10, alfabeto sem caracteres ambíguos, ~50 bits cada, mostrados uma vez; no banco só
  SHA-256 (aleatórios de alta entropia não precisam de hash lento). Uso auditado.
- **Login em duas etapas**: senha certa → `pre_login` no cookie assinado (5 min) → código. Conta que exige app e
  ainda não tem abre uma sessão **sem identidade**: só o cadastro do app funciona.
- **Sessões no servidor** (tabela `sessoes`): o cookie leva só um token aleatório; o banco guarda o SHA-256, a versão
  da conta, IP, navegador, último uso (inatividade = `SESSAO_HORAS`), prazo máximo de 7 dias, `mfa_em` e
  `reauth_ate`. Listáveis e revogáveis pela pessoa (Minha conta) e pelo admin (Equipe). Cookie antigo (antes da
  fase 04) não vale: todo mundo entra de novo uma vez.
- **Reautenticação** (`@exige_reautenticacao`): senha + código, 5 min, presa à sessão. Usada em: mudar perfil,
  redefinir app de outra pessoa, ver/exportar auditoria, exportar/anonimizar dados pessoais, trocar de celular,
  gerar códigos novos e (fase 06) ação remota de alto risco.
- **Senhas**: mínimo 12, sem regras de composição, lista local de vazadas/comuns, recusa senha baseada em
  login/nome/empresa. Vale para criação e troca; senhas antigas valem até a próxima troca.
- **Bloqueio progressivo** no banco, por conta digitada (5 → 1, 2, 4… até 15 min) e por IP (20 → até 60 min).
- **Convite por e-mail**: conta criada sem senha utilizável + link de uso único (72 h). O link aparece uma vez na tela
  para o admin quando o e-mail não sai (teste/`EMAIL_MODO=log`).
- **Aviso por e-mail** quando um administrador entra de IP + navegador não usados nos últimos 90 dias.
- **Proxy**: `X-Forwarded-*` só valem vindo de `PROXY_IPS` (o app continua exposto na porta HTTP (PORTA) para as etiquetas).

## Alternativas descartadas

- `pyotp`: resolveria o TOTP, mas é mais uma dependência para o servidor; o algoritmo cabe em 20 linhas testadas
  contra os vetores da RFC.
- Cifrar o segredo do TOTP com chave derivada da `SECRET_KEY`: a chave fica no mesmo servidor do banco; protege pouco
  e complica rotação. Risco aceito em `docs/seguranca.md`.
- WebAuthn/passkeys: melhor contra phishing, mas exige HTTPS em todos os aparelhos — reavaliar depois do HTTPS.

## Consequências

- No primeiro login depois da publicação, cada administrador cadastra o app; todo mundo entra de novo (sessões
  antigas não valem).
- Testes logam pelo caminho real (`tests/apoio.py`: `entrar`, `logar`) ou abrem sessão direto no banco
  (`entrar_como`, `sessao_ti`, `reautenticar`).
