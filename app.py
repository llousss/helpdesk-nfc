"""HelpDesk do TI de uma transportadora — ponto de entrada do serviço (o painel do servidor roda `python app.py`).

Só cria o app e serve com o Waitress. A lógica fica no pacote helpdesk/ (docs/arquitetura.md).

Iniciar:  python app.py            (porta da variável PORTA, padrão 8000; PORTA=18000 para uma instância de teste)
"""
import logging
import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from helpdesk import create_app, registrar_inicio  # noqa: E402


def main():
    for fluxo in (sys.stdout, sys.stderr):  # console do Windows (cp1252) não quebra o log com acento/emoji
        if hasattr(fluxo, 'reconfigure'):
            fluxo.reconfigure(encoding='utf-8', errors='replace')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    app = create_app()
    registrar_inicio(app)
    from helpdesk import tarefas
    tarefas.iniciar(app)  # alertas de SLA, encerrar resolvidos vencidos, limpeza (thread em segundo plano)
    porta = app.extensions['helpdesk'].config.porta
    try:
        from waitress import serve
    except ImportError:  # sem waitress instalado: servidor de desenvolvimento do Flask
        app.run(host='0.0.0.0', port=porta, debug=False)  # noqa: S104 (rede local: outras máquinas acessam)
    else:
        # 32 threads: cada aba VISÍVEL do TI mantém uma conexão ao vivo (SSE); abas escondidas fecham a dela (console.js)
        from helpdesk.seguranca.proxy import opcoes_waitress  # proxy reverso (HTTPS interno): esquema e IP reais
        serve(app, host='0.0.0.0', port=porta, threads=32,  # noqa: S104
              **opcoes_waitress(app.extensions['helpdesk'].config))


if __name__ == '__main__':
    main()
