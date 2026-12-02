# ADR 0006 — HTTPS interno fica para a fase 04 (código já preparado)

- **Data:** 09/11/2026 · **Situação:** aceita; código pronto na fase 04 (10/11/2026), **implantado em 11/11/2026** (Caddy) · **Fase:** 01 → 04

## Contexto

Na LAN/Wi-Fi da empresa o HelpDesk roda em HTTP: quem estiver na mesma rede pode ver cookies de sessão e senhas da
TI. O risco cresce na fase 02 (código por e-mail no celular) e principalmente na 06 (ações remotas).

## Decisão (responsável pelo TI, 09/11/2026)

Implantar HTTPS interno (proxy reverso com certificado da empresa ou CA interna) **na fase 04**, junto com TOTP,
reautenticação e sessões. Nesta fase o código fica pronto para isso, desligado por padrão:

| Variável | Efeito |
|---|---|
| `COOKIE_SEGURO=1` | cookie de sessão só trafega em HTTPS (`Secure`) |
| `PROXY_CONFIAVEL=1` | número de proxies na frente; liga o `ProxyFix` (IP real do cliente na auditoria e no limitador, esquema https) |

## Consequências

- Até a fase 04, login do TI pelo celular no Wi-Fi continua exposto a quem estiver na rede. As ações remotas
  (fase 06) dependem desta decisão estar implantada.
- `PROXY_CONFIAVEL` só pode ser ligado com o proxy na frente: sem ele, qualquer um forjaria o IP pelo cabeçalho
  `X-Forwarded-For`.

## Fase 04 (10/11/2026)

Implementado e testado no app (`seguranca/cabecalhos.py`, `seguranca/proxy.py`): `HTTPS_URL` redireciona http → https
(308) menos `/e/<código>` e `/static` (`HTTPS_EXCETO_ETIQUETAS`), `HSTS_SEGUNDOS` só em resposta https, e os
cabeçalhos `X-Forwarded-*` só valem vindo de `PROXY_IPS` (o app continua respondendo na porta HTTP (PORTA) para as etiquetas).
Implantação: Caddy como proxy reverso com CA interna, a CA instalada nos celulares do TI e HSTS por último.
