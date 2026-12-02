-- 0014 — Ações remotas nas máquinas (fase 06). Só acrescenta uma tabela: a fila de ações, do pedido ao resultado.
-- O catálogo (o que existe, risco, quem pode) fica no código (servicos/acoes.py e agente/agente_ti/acoes.py);
-- a política (chave geral, ações ligadas, sub-redes) fica em `configuracoes` (seção 'acoes', versionada e auditada).

CREATE TABLE acoes_remotas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    comando_id TEXT NOT NULL UNIQUE,      -- aleatório (32 hex): é o nonce do comando assinado; o agente nunca roda
                                          -- o mesmo id duas vezes
    dispositivo_id TEXT NOT NULL REFERENCES dispositivos (id),
    acao TEXT NOT NULL,                   -- chave do catálogo
    risco TEXT NOT NULL CHECK (risco IN ('baixo', 'medio', 'alto')),
    parametros TEXT NOT NULL,             -- JSON já validado no servidor (o agente valida de novo)
    resumo TEXT NOT NULL,                 -- prévia em texto ("TI-0042 · Ethernet: 198.51.100.61 → 198.51.100.70")
    motivo TEXT NOT NULL,
    chamado_id INTEGER REFERENCES chamados (id),
    situacao TEXT NOT NULL CHECK (situacao IN ('aguardando', 'entregue', 'executando', 'concluida', 'falhou',
                                               'revertida', 'recusada', 'expirada', 'cancelada')),
    simulacao INTEGER NOT NULL DEFAULT 0, -- AGENTE_MODO=simulacao na hora do pedido (o agente só registra)
    pedido_por TEXT NOT NULL,
    pedido_em TEXT NOT NULL,
    reautenticado INTEGER NOT NULL DEFAULT 0,
    agendada_para TEXT,                   -- não entrega antes disso (reinício agendado)
    expira_em TEXT NOT NULL,              -- não entregue até aqui: expirada
    entregue_em TEXT,
    entregas INTEGER NOT NULL DEFAULT 0,
    iniciada_em TEXT,
    terminada_em TEXT,
    resultado TEXT,                       -- frase curta (ex.: "Revertido: sem contato pelo IP novo em 90 s")
    saida TEXT,                           -- saída resumida do agente (cortada)
    dados TEXT,                           -- JSON pequeno do resultado (ex.: IP novo, arquivo do diagnóstico)
    cancelada_por TEXT,
    cancelada_em TEXT
);
CREATE INDEX idx_acoes_dispositivo ON acoes_remotas (dispositivo_id, id);
CREATE INDEX idx_acoes_situacao ON acoes_remotas (situacao, id);
CREATE INDEX idx_acoes_chamado ON acoes_remotas (chamado_id);
-- Nunca em massa: no máximo UMA alteração de rede em andamento no sistema todo.
CREATE UNIQUE INDEX idx_acoes_rede_uma_por_vez ON acoes_remotas (acao)
    WHERE acao = 'rede_ip' AND situacao IN ('aguardando', 'entregue', 'executando');
