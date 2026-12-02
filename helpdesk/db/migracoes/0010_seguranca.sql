-- 0010 — Segurança da área do TI (fase 04): e-mail e convite das contas, app autenticador (TOTP) com códigos de
-- recuperação, sessões guardadas no servidor (listáveis e revogáveis) e bloqueio progressivo por conta e por IP.
-- Só acrescenta. Contas antigas ficam sem TOTP: o administrador cadastra no próximo login (obrigatório).

ALTER TABLE usuarios ADD COLUMN email TEXT;                    -- convite, aviso de login novo de administrador
ALTER TABLE usuarios ADD COLUMN totp_segredo TEXT;             -- base32; NULL = sem app autenticador
ALTER TABLE usuarios ADD COLUMN totp_pendente TEXT;            -- segredo do cadastro em andamento (ainda não confirmado)
ALTER TABLE usuarios ADD COLUMN totp_ativado_em TEXT;
ALTER TABLE usuarios ADD COLUMN totp_ultimo_passo INTEGER NOT NULL DEFAULT 0;  -- código já usado não vale de novo
ALTER TABLE usuarios ADD COLUMN senha_alterada_em TEXT;
ALTER TABLE usuarios ADD COLUMN convite_hash TEXT;             -- SHA-256 do link do convite (o link só vai no e-mail)
ALTER TABLE usuarios ADD COLUMN convite_ate TEXT;
ALTER TABLE usuarios ADD COLUMN desativado_em TEXT;

CREATE UNIQUE INDEX idx_usuarios_convite ON usuarios (convite_hash) WHERE convite_hash IS NOT NULL;

-- Códigos de recuperação do TOTP: mostrados uma vez; aqui só o SHA-256. Cada um vale uma vez.
CREATE TABLE codigos_recuperacao (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    login TEXT NOT NULL,
    hash TEXT NOT NULL UNIQUE,
    criado_em TEXT NOT NULL,
    usado_em TEXT
);
CREATE INDEX idx_codigos_recuperacao_login ON codigos_recuperacao (login);

-- Sessões do TI guardadas no servidor. O cookie leva só um token aleatório; aqui fica o SHA-256 dele.
CREATE TABLE sessoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash TEXT NOT NULL UNIQUE,
    login TEXT NOT NULL,
    versao INTEGER NOT NULL,                   -- versao da conta no login (trocar senha/perfil derruba)
    criada_em TEXT NOT NULL,
    ultimo_uso TEXT NOT NULL,                  -- expira por inatividade (SESSAO_HORAS)
    expira_em TEXT NOT NULL,                   -- prazo máximo, mesmo em uso
    ip TEXT,
    navegador TEXT,
    mfa_em TEXT,                               -- quando o código do app autenticador foi confirmado nesta sessão
    reauth_ate TEXT,                           -- reautenticação (senha + código) vale até
    encerrada_em TEXT,
    encerrada_por TEXT,
    motivo TEXT                                -- sair | encerrada | senha | perfil | desativada | expirou | totp
);
CREATE INDEX idx_sessoes_login ON sessoes (login, encerrada_em);

-- Bloqueio progressivo de login: chave 'conta:<login digitado>' ou 'ip:<endereço>'.
CREATE TABLE bloqueios (
    chave TEXT PRIMARY KEY,
    falhas INTEGER NOT NULL DEFAULT 0,
    ultima_falha TEXT,
    bloqueado_ate TEXT
);
