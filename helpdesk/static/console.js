/* Console do TI (fase 03): fila ao vivo (SSE), atalhos de teclado, ações em massa, quadro arrastável e a tela do
   chamado (respostas prontas, rascunho guardado, Ctrl+Enter). Sem dependências; funciona sem ele (formulários). */
(function () {
  'use strict';

  var fila = document.querySelector('[data-fila]');
  var tela = document.querySelector('[data-chamado]');
  var raiz = fila || tela;
  if (!raiz) return;
  var csrf = raiz.getAttribute('data-csrf');
  var CHAVE_ORDEM = 'hd-fila-ordem';
  var CHAVE_SOM = 'hd-fila-som';

  function guardar(chave, valor) { try { localStorage.setItem(chave, valor); } catch (e) { /* sem armazenamento */ } }
  function ler(chave) { try { return localStorage.getItem(chave); } catch (e) { return null; } }
  function sessaoGuardar(chave, valor) { try { sessionStorage.setItem(chave, valor); } catch (e) { /* idem */ } }
  function sessaoLer(chave) { try { return sessionStorage.getItem(chave); } catch (e) { return null; } }

  function digitando(ev) {
    var t = ev.target;
    return t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName));
  }

  function aviso(texto, erro) {
    var caixa = document.querySelector('[data-novidades]');
    if (!caixa) return;
    caixa.hidden = false;
    caixa.className = 'novidades' + (erro ? ' novidades-erro' : '');
    caixa.textContent = texto;
    clearTimeout(aviso.t);
    aviso.t = setTimeout(function () { caixa.hidden = true; }, 6000);
  }

  function enviar(url, dados) {
    var corpo = new FormData();
    corpo.append('_csrf', csrf);
    Object.keys(dados).forEach(function (k) {
      [].concat(dados[k]).forEach(function (v) { corpo.append(k, v); });
    });
    return fetch(url, { method: 'POST', body: corpo, credentials: 'same-origin', headers: { 'X-HD-Fetch': '1' } })
      .then(function (r) {
        return r.json().catch(function () { return { ok: false, msg: 'A sessão expirou: recarregue a página.' }; });
      });
  }

  // ---------------------------------------------------------------- diálogos
  function abrirDialogo(id) {
    var d = document.getElementById(id);
    if (!d || d.open) return;
    if (typeof d.showModal === 'function') d.showModal(); else d.setAttribute('open', '');
    var campo = d.querySelector('textarea, input:not([type=hidden]), select');
    if (campo) campo.focus();
  }
  document.addEventListener('click', function (ev) {
    var b = ev.target.closest('[data-abrir-dialogo]');
    if (b) { ev.preventDefault(); abrirDialogo(b.getAttribute('data-abrir-dialogo')); }
  });
  // Ctrl+Enter dentro de um diálogo (concluir, juntar, dividir) envia o formulário dele
  document.addEventListener('keydown', function (ev) {
    if (ev.key !== 'Enter' || !(ev.ctrlKey || ev.metaKey)) return;
    var form = ev.target.closest && ev.target.closest('dialog form:not([method="dialog"])');
    if (form) { ev.preventDefault(); form.requestSubmit(); }
  });

  // ---------------------------------------------------------------- atualização ao vivo (SSE)
  function aoVivo(aoChegar) {
    var url = raiz.getAttribute('data-eventos-url');
    if (!url || !window.EventSource) return;
    var marca = document.querySelector('[data-ao-vivo]');
    var fonte = null;
    var ultimoId = null;
    // Só a aba visível fica conectada (cada conexão ocupa uma thread do servidor). Ao voltar, retoma do último evento.
    var ligar = function () {
      if (fonte) return;
      fonte = new EventSource(url + (ultimoId ? '?desde=' + encodeURIComponent(ultimoId) : ''));
      fonte.addEventListener('chamados', function (ev) {
        ultimoId = ev.lastEventId || ultimoId;
        var lista = [];
        try { lista = JSON.parse(ev.data); } catch (e) { return; }
        aoChegar(lista);
      });
      fonte.onopen = function () { if (marca) marca.classList.add('ligado'); };
      fonte.onerror = function () { if (marca) marca.classList.remove('ligado'); };
    };
    var desligar = function () {
      if (!fonte) return;
      if (fonte.lastEventId) ultimoId = fonte.lastEventId;
      fonte.close();
      fonte = null;
      if (marca) marca.classList.remove('ligado');
    };
    document.addEventListener('visibilitychange', function () { if (document.hidden) desligar(); else ligar(); });
    if (!document.hidden) ligar();
  }

  function bip() {
    try {
      var Ctx = window.AudioContext || window.webkitAudioContext;
      var ctx = new Ctx();
      var osc = ctx.createOscillator();
      var vol = ctx.createGain();
      osc.frequency.value = 880;
      vol.gain.setValueAtTime(0.12, ctx.currentTime);
      vol.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.35);
      osc.connect(vol); vol.connect(ctx.destination);
      osc.start(); osc.stop(ctx.currentTime + 0.35);
    } catch (e) { /* sem áudio */ }
  }

  // ================================================================ FILA
  if (fila) {
    var conteudo = fila.querySelector('[data-fila-conteudo]');
    var massa = document.querySelector('[data-massa]');
    var atual = -1;

    var linhas = function () { return Array.prototype.slice.call(conteudo.querySelectorAll('[data-id]')); };
    var marcados = function () {
      return Array.prototype.slice.call(document.querySelectorAll('input[name="ids"]:checked')).map(function (c) { return c.value; });
    };

    var guardarOrdem = function () {
      sessaoGuardar(CHAVE_ORDEM, JSON.stringify({
        ids: linhas().map(function (l) { return l.getAttribute('data-id'); }),
        url: window.location.pathname + window.location.search
      }));
    };

    var focar = function (i) {
      var ls = linhas();
      if (!ls.length) return;
      atual = Math.max(0, Math.min(ls.length - 1, i));
      ls.forEach(function (l) { l.classList.remove('foco'); });
      var l = ls[atual];
      l.classList.add('foco');
      l.focus({ preventScroll: true });
      l.scrollIntoView({ block: 'nearest' });
    };
    var focada = function () { var ls = linhas(); return atual >= 0 ? ls[atual] : null; };

    // ---- ações em massa
    var principal = massa ? massa.querySelector('[data-massa-principal]') : null;
    var acaoSel = massa ? massa.querySelector('[data-massa-acao]') : null;
    var statusSel = massa ? massa.querySelector('select[name="status"]') : null;
    var atualizarMassa = function () {
      if (!massa) return;
      var ids = marcados();
      massa.hidden = ids.length === 0;
      massa.querySelector('[data-massa-n]').textContent = ids.length;
      var acao = acaoSel ? acaoSel.value : '';
      massa.querySelectorAll('[data-massa-campo]').forEach(function (c) {
        var tipo = c.getAttribute('data-massa-campo');
        c.hidden = !(tipo === acao || (tipo === 'concluir' && acao === 'status' && statusSel && statusSel.value === 'Concluído'));
      });
      if (principal) {
        var antes = principal.value;
        principal.innerHTML = '';
        ids.forEach(function (id) {
          var o = document.createElement('option');
          o.value = id; o.textContent = 'Principal: #' + id;
          principal.appendChild(o);
        });
        if (antes && ids.indexOf(antes) >= 0) principal.value = antes;
      }
    };
    if (massa) {
      massa.addEventListener('change', atualizarMassa);
      massa.querySelector('[data-massa-limpar]').addEventListener('click', function () {
        document.querySelectorAll('input[name="ids"]:checked').forEach(function (c) { c.checked = false; });
        atualizarMassa();
      });
      massa.addEventListener('submit', function (ev) {
        if (acaoSel && acaoSel.value === 'mesclar' && !window.confirm('Juntar os marcados no principal escolhido? Os outros são encerrados.')) ev.preventDefault();
      });
    }
    document.addEventListener('change', function (ev) {
      if (ev.target.matches('[data-selecionar-todos]')) {
        conteudo.querySelectorAll('input[name="ids"]').forEach(function (c) { c.checked = ev.target.checked; });
      }
      if (ev.target.matches('input[name="ids"], [data-selecionar-todos]')) atualizarMassa();
    });

    // ---- troca do miolo (ao vivo), sem perder marcação nem foco
    var recarregando = false;
    var recarregar = function (novos) {
      if (recarregando) return;
      if (document.querySelector('.quadro .arrastando')) return;
      recarregando = true;
      var marcadosAntes = marcados();
      var focoAntes = focada() ? focada().getAttribute('data-id') : null;
      var idsAntes = linhas().map(function (l) { return l.getAttribute('data-id'); });
      fetch(fila.getAttribute('data-parcial-url'), { credentials: 'same-origin' })
        .then(function (r) { if (!r.ok) throw new Error(r.status); return r.text(); })
        .then(function (html) {
          conteudo.innerHTML = html;
          marcadosAntes.forEach(function (id) {
            var c = conteudo.querySelector('input[name="ids"][value="' + id + '"]');
            if (c) c.checked = true;
          });
          linhas().forEach(function (l, i) {
            var id = l.getAttribute('data-id');
            if (idsAntes.indexOf(id) < 0 || (novos && novos.indexOf(Number(id)) >= 0)) l.classList.add('destaque');
            if (id === focoAntes) { atual = i; l.classList.add('foco'); }
          });
          var miolo = conteudo.querySelector('.fila-miolo');
          var cont = miolo ? JSON.parse(miolo.getAttribute('data-contagens') || '{}') : {};
          var res = miolo ? JSON.parse(miolo.getAttribute('data-resumo') || '{}') : {};
          var marca = /^• /.test(document.title) ? '• ' : '';
          document.title = marca + (res.nao_atribuidos ? '(' + res.nao_atribuidos + ') ' : '') +
            document.title.replace(/^• /, '').replace(/^\(\d+\) /, '');
          document.querySelectorAll('[data-visao]').forEach(function (a) {
            var n = cont[a.getAttribute('data-visao')];
            var span = a.querySelector('.cont');
            if (span && n !== null && n !== undefined) span.textContent = n;
          });
          guardarOrdem();
          atualizarMassa();
        })
        .catch(function () { /* tenta de novo no próximo evento */ })
        .then(function () { recarregando = false; });
    };

    var somLigado = ler(CHAVE_SOM) === '1';
    var botaoSom = document.querySelector('[data-som]');
    var mostrarSom = function () {
      if (!botaoSom) return;
      botaoSom.setAttribute('aria-pressed', somLigado ? 'true' : 'false');
      botaoSom.querySelector('i').className = 'bi ' + (somLigado ? 'bi-bell-fill' : 'bi-bell-slash');
    };
    if (botaoSom) {
      botaoSom.addEventListener('click', function () {
        somLigado = !somLigado;
        guardar(CHAVE_SOM, somLigado ? '1' : '0');
        mostrarSom();
        if (somLigado) bip();
      });
      mostrarSom();
    }

    var espera = null;
    aoVivo(function (lista) {
      var novos = lista.filter(function (e) { return e.tipo === 'novo'; }).map(function (e) { return e.chamado; });
      var doColab = lista.filter(function (e) { return e.tipo === 'colaborador' || e.tipo === 'mais_um'; });
      if (novos.length) {
        aviso(novos.length === 1 ? 'Chamado novo: #' + novos[0] : novos.length + ' chamados novos');
        if (somLigado) bip();
        document.title = '• ' + document.title.replace(/^• /, '');
      } else if (doColab.length) {
        aviso('Novidade em #' + doColab.map(function (e) { return e.chamado; }).join(', #'));
      }
      clearTimeout(espera);
      espera = setTimeout(function () { recarregar(novos); }, 400); // junta rajadas de eventos
    });
    window.addEventListener('focus', function () { document.title = document.title.replace(/^• /, ''); });

    // ---- quadro (kanban): arrastar entre colunas; "Mover para" para quem usa teclado
    var mover = function (id, status, cartao) {
      if (status === 'Concluído') {
        var dlg = document.getElementById('dlg-concluir');
        var form = dlg.querySelector('form');
        form.action = fila.getAttribute('data-status-url').replace(/\/0$/, '/' + id);
        dlg.querySelector('[data-concluir-n]').textContent = '#' + id;
        abrirDialogo('dlg-concluir');
        return;
      }
      if (cartao) cartao.classList.add('enviando');
      enviar(fila.getAttribute('data-status-url').replace(/\/0$/, '/' + id), { status: status })
        .then(function (r) { aviso(r.msg, !r.ok); recarregar(); });
    };
    var formConcluir = document.querySelector('[data-concluir-quadro]');
    if (formConcluir) {
      formConcluir.addEventListener('submit', function (ev) {
        if (ev.submitter && ev.submitter.getAttribute('formmethod') === 'dialog') return;
        ev.preventDefault();
        var dados = {};
        new FormData(formConcluir).forEach(function (v, k) { if (k !== '_csrf') dados[k] = v; });
        enviar(formConcluir.action, dados).then(function (r) {
          aviso(r.msg, !r.ok);
          if (r.ok) { formConcluir.reset(); document.getElementById('dlg-concluir').close(); recarregar(); }
        });
      });
    }
    var arrastado = null;
    conteudo.addEventListener('dragstart', function (ev) {
      var c = ev.target.closest('.cartao[draggable="true"]');
      if (!c) return;
      arrastado = c;
      c.classList.add('arrastando');
      ev.dataTransfer.effectAllowed = 'move';
      ev.dataTransfer.setData('text/plain', c.getAttribute('data-id'));
    });
    conteudo.addEventListener('dragend', function () {
      if (arrastado) arrastado.classList.remove('arrastando');
      arrastado = null;
      conteudo.querySelectorAll('.soltar-aqui').forEach(function (z) { z.classList.remove('soltar-aqui'); });
    });
    conteudo.addEventListener('dragover', function (ev) {
      var zona = ev.target.closest('[data-soltar]');
      if (!zona || !arrastado) return;
      ev.preventDefault();
      zona.classList.add('soltar-aqui');
    });
    conteudo.addEventListener('dragleave', function (ev) {
      var zona = ev.target.closest('[data-soltar]');
      if (zona && !zona.contains(ev.relatedTarget)) zona.classList.remove('soltar-aqui');
    });
    conteudo.addEventListener('drop', function (ev) {
      var zona = ev.target.closest('[data-soltar]');
      if (!zona || !arrastado) return;
      ev.preventDefault();
      zona.classList.remove('soltar-aqui');
      var status = zona.getAttribute('data-soltar');
      if (status !== arrastado.getAttribute('data-status')) mover(arrastado.getAttribute('data-id'), status, arrastado);
    });
    conteudo.addEventListener('change', function (ev) {
      var s = ev.target.closest('[data-mover]');
      if (!s || !s.value) return;
      var destino = s.value;
      s.value = ''; // cancelar o diálogo e escolher de novo precisa funcionar
      mover(s.getAttribute('data-mover'), destino, s.closest('.cartao'));
    });

    // ---- teclado da fila
    var prefixoG = false;
    document.addEventListener('keydown', function (ev) {
      if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
      if (document.querySelector('dialog[open]')) return;
      if (digitando(ev)) {
        if (ev.key === 'Escape') ev.target.blur();
        return;
      }
      var tecla = ev.key;
      if (prefixoG) {
        prefixoG = false;
        var destinos = { m: 'meus', n: 'nao_atribuidos', t: 'todos', a: 'abertos', r: 'atrasados' };
        if (destinos[tecla]) { window.location.href = '?visao=' + destinos[tecla]; ev.preventDefault(); return; }
        if (tecla === 'q') { window.location.href = '?modo=quadro'; ev.preventDefault(); return; }
      }
      var l = focada();
      if (tecla === 'g') { prefixoG = true; setTimeout(function () { prefixoG = false; }, 1200); return; }
      if (tecla === 'j' || tecla === 'ArrowDown' && l) { focar(atual + 1); ev.preventDefault(); }
      else if (tecla === 'k' || tecla === 'ArrowUp' && l) { focar(atual - 1); ev.preventDefault(); }
      else if ((tecla === 'Enter' || tecla === 'o') && l) { guardarOrdem(); window.location.href = l.getAttribute('data-href'); }
      else if (tecla === 'x' && l) {
        var c = l.querySelector('input[name="ids"]');
        if (c) { c.checked = !c.checked; atualizarMassa(); }
        ev.preventDefault();
      } else if (tecla === 'a' && l && fila.getAttribute('data-assumir-url')) {
        var id = l.getAttribute('data-id');
        enviar(fila.getAttribute('data-assumir-url').replace(/\/0\/assumir$/, '/' + id + '/assumir'), {})
          .then(function (r) { aviso(r.msg, !r.ok); recarregar(); });
        ev.preventDefault();
      } else if (tecla === '/') { var b = document.getElementById('busca'); if (b) { b.focus(); b.select(); } ev.preventDefault(); }
      else if (tecla === '?') { abrirDialogo('dlg-atalhos'); ev.preventDefault(); }
    });
    conteudo.addEventListener('click', function (ev) {
      if (ev.target.closest('a[href]')) guardarOrdem();
    });
    guardarOrdem();
    atualizarMassa();
  }

  // ================================================================ TELA DO CHAMADO
  if (tela) {
    var id = tela.getAttribute('data-chamado');
    var form = document.querySelector('form[data-resposta-ti]');
    var texto = form ? form.querySelector('textarea[name="texto"]') : null;

    // ---- anterior / próximo da fila (ordem guardada quando a pessoa abriu a partir da fila)
    var ordem = null;
    try { ordem = JSON.parse(sessaoLer(CHAVE_ORDEM) || 'null'); } catch (e) { ordem = null; }
    var vizinho = function (passo) {
      if (!ordem || !ordem.ids) return null;
      var i = ordem.ids.indexOf(id);
      if (i < 0) return null;
      return ordem.ids[i + passo] || null;
    };
    var base = window.location.pathname.replace(/\/\d+$/, '/');
    [['[data-anterior]', -1], ['[data-proximo]', 1]].forEach(function (par) {
      var a = document.querySelector(par[0]);
      var v = vizinho(par[1]);
      if (a && v) { a.hidden = false; a.href = base + v; }
    });
    var voltar = document.querySelector('[data-voltar-fila]');
    if (voltar && ordem && ordem.url) voltar.href = ordem.url;

    // ---- responder / nota interna
    var irResponder = function (nota) {
      if (!form) return;
      var r = form.querySelector('input[name="interna"][value="' + (nota ? '1' : '0') + '"]');
      if (r) { r.checked = true; r.dispatchEvent(new Event('change', { bubbles: true })); }
      form.scrollIntoView({ block: 'center' });
      texto.focus();
    };
    document.querySelectorAll('[data-ir-responder]').forEach(function (b) {
      b.addEventListener('click', function () { irResponder(b.getAttribute('data-ir-responder') === '1'); });
    });

    if (form) {
      // rascunho guardado neste navegador (nunca perder o que está escrevendo)
      var chaveRascunho = 'hd-rascunho-' + texto.getAttribute('data-rascunho');
      if (!texto.value) texto.value = ler(chaveRascunho) || '';
      texto.addEventListener('input', function () { guardar(chaveRascunho, texto.value); });
      form.addEventListener('submit', function () { try { localStorage.removeItem(chaveRascunho); } catch (e) { /* ok */ } });
      texto.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) { ev.preventDefault(); form.requestSubmit(); }
      });
      // resposta pronta: preenche o texto (variáveis já trocadas pelo servidor), o tipo e a situação
      var macro = form.querySelector('[data-macro]');
      var statusDepois = form.querySelector('[data-status-depois]');
      var causa = form.querySelector('[data-causa-resposta]');
      var mostrarCausa = function () { if (causa && statusDepois) causa.hidden = statusDepois.value !== 'Concluído'; };
      if (statusDepois) statusDepois.addEventListener('change', mostrarCausa);
      mostrarCausa();
      if (macro) {
        macro.addEventListener('change', function () {
          var o = macro.selectedOptions[0];
          if (!o || !o.value) return;
          var t = o.getAttribute('data-texto');
          texto.value = texto.value.trim() ? texto.value.replace(/\s*$/, '\n\n') + t : t;
          guardar(chaveRascunho, texto.value);
          irResponder(o.getAttribute('data-interna') === '1');
          var st = o.getAttribute('data-status');
          if (statusDepois && st) {
            var op = statusDepois.querySelector('option[value="' + st + '"]');
            statusDepois.value = op && !op.disabled ? st : '';
            mostrarCausa();
          }
          macro.value = '';
        });
      }
    }

    // ---- teclado
    document.addEventListener('keydown', function (ev) {
      if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
      if (document.querySelector('dialog[open]')) return;
      if (digitando(ev)) { if (ev.key === 'Escape') ev.target.blur(); return; }
      var t = ev.key;
      var clicar = function (sel) { var b = document.querySelector(sel); if (b) { b.click(); ev.preventDefault(); } };
      if (t === 'r') { irResponder(false); ev.preventDefault(); }
      else if (t === 'n') { irResponder(true); ev.preventDefault(); }
      else if (t === 'a') clicar('[data-atalho-assumir]');
      else if (t === 'c') { abrirDialogo('dlg-concluir'); ev.preventDefault(); }
      else if (t === 'm') { abrirDialogo('dlg-mesclar'); ev.preventDefault(); }
      else if (t === 'j') clicar('[data-proximo]:not([hidden])');
      else if (t === 'k') clicar('[data-anterior]:not([hidden])');
      else if (t === 'u') clicar('[data-voltar-fila]');
      else if (t === '?') { abrirDialogo('dlg-atalhos'); ev.preventDefault(); }
    });

    // ---- ao vivo: novidade NESTE chamado vira um aviso com botão (nunca recarrega sozinho: pode ter texto sendo escrito)
    aoVivo(function (lista) {
      var meus = lista.filter(function (e) { return String(e.chamado) === id; });
      if (!meus.length) return;
      var caixa = document.querySelector('[data-novidades]');
      if (!caixa) return;
      var doColab = meus.some(function (e) { return e.tipo === 'colaborador'; });
      caixa.hidden = false;
      caixa.className = 'novidades';
      caixa.innerHTML = '';
      var span = document.createElement('span');
      span.textContent = doColab ? 'O colaborador escreveu neste chamado.' : 'Este chamado mudou (outra pessoa do TI ou uma regra).';
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'btn btn-sm btn-primary ms-2';
      b.textContent = 'Atualizar';
      b.addEventListener('click', function () { if (texto) guardar('hd-rascunho-' + texto.getAttribute('data-rascunho'), texto.value); window.location.reload(); });
      caixa.appendChild(span);
      caixa.appendChild(b);
    });
  }
})();
