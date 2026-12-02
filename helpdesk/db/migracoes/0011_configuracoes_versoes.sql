-- 0011 — Configurações versionadas e LGPD (fase 04).
-- Cada gravação de uma seção das Configurações guarda a seção INTEIRA como ficou (JSON), quem e quando: o histórico
-- mostra as versões e "restaurar" grava uma versão antiga como nova (nada é apagado). Seções que vivem em tabelas
-- próprias (feriados, sla_politicas) entram como foto da tabela. A primeira mudança de uma seção guarda antes a
-- versão "original" (como estava), para dar para voltar a ela.
-- LGPD: chamados anonimizados (retenção automática ou a pedido) ficam marcados com a data.

CREATE TABLE config_versoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    secao TEXT NOT NULL,                       -- expediente | feriados | sla | categorias | textos_email | ...
    valor TEXT NOT NULL,                       -- JSON da seção inteira depois da mudança
    quando TEXT NOT NULL,                      -- UTC 'AAAA-MM-DD HH:MM:SS'
    por TEXT,                                  -- login (ou 'sistema' na versão original)
    acao TEXT NOT NULL,                        -- ação da auditoria que gerou a versão
    restaurada_de INTEGER REFERENCES config_versoes (id)
);
CREATE INDEX idx_config_versoes_secao ON config_versoes (secao, id);

ALTER TABLE chamados ADD COLUMN anonimizado_em TEXT;
