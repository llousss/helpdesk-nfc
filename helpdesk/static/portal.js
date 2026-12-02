/* Portal do colaborador: Abrir chamado em 3 passos, sugestões enquanto digita, anexos (arrastar, colar print,
   remover), atualização ao vivo da página do chamado, rascunho que não se perde e código de acesso.
   Sem dependências; sem script inline (CSP). Tudo funciona sem JS também (os passos aparecem juntos). */
(function () {
  'use strict';

  function el(tag, attrs, filhos) {
    var e = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === 'texto') e.textContent = attrs[k];
      else if (k === 'classe') e.className = attrs[k];
      else e.setAttribute(k, attrs[k]);
    });
    (filhos || []).forEach(function (f) { if (f) e.appendChild(typeof f === 'string' ? document.createTextNode(f) : f); });
    return e;
  }
  function icone(nome) { return el('i', { classe: 'bi bi-' + nome, 'aria-hidden': 'true' }); }
  function ler(k) { try { return window.localStorage.getItem(k) || ''; } catch (e) { return ''; } }
  function gravar(k, v) { try { if (v) window.localStorage.setItem(k, v); else window.localStorage.removeItem(k); } catch (e) { /* sem storage */ } }

  // ---------------------------------------------------------------- confirmação antes do irreversível
  document.addEventListener('submit', function (ev) {
    var msg = ev.target.getAttribute && ev.target.getAttribute('data-confirmar');
    if (msg && !window.confirm(msg)) ev.preventDefault();
  });

  // ---------------------------------------------------------------- anexos
  function Anexos(bloco) {
    var input = bloco.querySelector('[data-anexar-input]');
    var lista = bloco.querySelector('[data-anexar-lista]');
    var maximo = parseInt(bloco.getAttribute('data-maximo'), 10) || 5;
    var arquivos = [];
    var suporta = typeof DataTransfer === 'function';
    try { if (suporta) new DataTransfer(); } catch (e) { suporta = false; }

    function sincronizar() {
      if (!suporta) return;
      var dt = new DataTransfer();
      arquivos.forEach(function (f) { dt.items.add(f); });
      input.files = dt.files;
    }
    function desenhar(aviso) {
      lista.textContent = '';
      arquivos.forEach(function (f, i) {
        var previa;
        if (/^image\/(jpeg|png|gif|webp)$/.test(f.type)) {
          previa = el('img', { alt: '' });
          previa.src = URL.createObjectURL(f);
          previa.onload = function () { URL.revokeObjectURL(previa.src); };
        } else {
          previa = el('span', { classe: 'pt-arq-ic' }, [icone(f.type.indexOf('video') === 0 ? 'camera-reels' : 'file-earmark')]);
        }
        var remover = el('button', { type: 'button', 'aria-label': 'Remover ' + f.name, title: 'Remover' }, [icone('x-lg')]);
        remover.addEventListener('click', function () { arquivos.splice(i, 1); sincronizar(); desenhar(); });
        lista.appendChild(el('li', {}, [previa, el('span', { texto: f.name }), suporta ? remover : null]));
      });
      if (aviso) lista.appendChild(el('li', { classe: 'text-danger-emphasis', texto: aviso }));
    }
    function juntar(novos) {
      var aviso = '';
      Array.prototype.forEach.call(novos, function (f) {
        if (!/^(image|video)\//.test(f.type) && f.type) { aviso = '“' + f.name + '” não é foto nem vídeo.'; return; }
        if (arquivos.length >= maximo) { aviso = 'No máximo ' + maximo + ' arquivos por envio.'; return; }
        arquivos.push(f);
      });
      sincronizar();
      desenhar(aviso);
    }
    input.addEventListener('change', function () {
      if (!suporta) { arquivos = Array.prototype.slice.call(input.files); desenhar(); return; }
      var escolhidos = Array.prototype.slice.call(input.files);
      juntar(escolhidos.filter(function (f) { return arquivos.indexOf(f) < 0; }));
    });
    if (suporta) {
      ['dragenter', 'dragover'].forEach(function (t) {
        bloco.addEventListener(t, function (ev) { ev.preventDefault(); bloco.classList.add('arrastando'); });
      });
      ['dragleave', 'drop'].forEach(function (t) {
        bloco.addEventListener(t, function () { bloco.classList.remove('arrastando'); });
      });
      bloco.addEventListener('drop', function (ev) { ev.preventDefault(); juntar(ev.dataTransfer.files); });
    }
    this.colar = function (itens) {
      var fotos = [];
      Array.prototype.forEach.call(itens, function (it) {
        if (it.kind === 'file' && /^image\//.test(it.type)) {
          var f = it.getAsFile();
          if (f) {
            var agora = new Date();
            var nome = 'print-' + agora.toTimeString().slice(0, 8).replace(/:/g, '') + '.' + (f.type.split('/')[1] || 'png');
            try { f = new File([f], nome, { type: f.type }); } catch (e) { /* navegador antigo: fica o nome original */ }
            fotos.push(f);
          }
        }
      });
      if (fotos.length) juntar(fotos);
      return fotos.length > 0;
    };
    this.form = bloco.closest('form');
  }

  var blocosAnexo = Array.prototype.map.call(document.querySelectorAll('[data-anexar]'), function (b) { return new Anexos(b); });
  if (blocosAnexo.length) {
    document.addEventListener('paste', function (ev) {
      if (!ev.clipboardData || !ev.clipboardData.items) return;
      var ativo = document.activeElement;
      var alvo = blocosAnexo.filter(function (a) { return a.form && a.form.contains(ativo); })[0] || blocosAnexo[0];
      if (alvo.colar(ev.clipboardData.items) && ativo && ativo.tagName !== 'TEXTAREA') ev.preventDefault();
    });
  }

  // ---------------------------------------------------------------- Abrir chamado em 3 passos
  var form = document.querySelector('form[data-assistente]');
  if (form) {
    var passos = Array.prototype.slice.call(form.querySelectorAll('[data-passo]'));
    var indicador = document.querySelectorAll('[data-indicador] li');
    var tipos = {};
    try { tipos = JSON.parse(form.querySelector('[data-tipos]').textContent); } catch (e) { tipos = {}; }
    var desc = form.querySelector('[data-descricao]');
    var caixaSug = form.querySelector('[data-sugestoes]');
    var outroRadio = form.querySelector('[data-outro-radio]');
    var outroCampo = form.querySelector('[data-outro-campo]');
    var atual = 1;
    form.classList.add('pt-js');

    function categoria() { var r = form.querySelector('input[name="categoria"]:checked'); return r ? r.value : ''; }
    function equipamento() {
      var r = form.querySelector('input[name="equipamento"]:checked');
      if (!r) return '';
      if (r.value === '_outro') { var i = outroCampo.querySelector('input'); return i ? i.value.trim().toUpperCase() : ''; }
      return r.value;
    }
    function filtrarEquip() {
      var lista = tipos[categoria()];
      form.querySelectorAll('.pt-equip[data-tipo]').forEach(function (lbl) {
        var mostra = lbl.hasAttribute('data-sempre') || !categoria() || lista === null || lista === undefined ||
          lista.indexOf(lbl.getAttribute('data-tipo')) >= 0;
        lbl.hidden = !mostra;
        if (!mostra) { var r = lbl.querySelector('input'); if (r.checked) r.checked = false; }
      });
      if (!form.querySelector('input[name="equipamento"]:checked')) {
        var nenhum = form.querySelector('input[name="equipamento"][value=""]');
        if (nenhum) nenhum.checked = true;
      }
      atualizarOutro();
    }
    function atualizarOutro() { if (outroCampo) outroCampo.hidden = !(outroRadio && outroRadio.checked); }
    function ir(n, foco) {
      atual = n;
      passos.forEach(function (p) { p.hidden = parseInt(p.getAttribute('data-passo'), 10) !== n; });
      indicador.forEach(function (li, i) {
        li.classList.toggle('feito', i + 1 < n);
        li.classList.toggle('atual', i + 1 === n);
      });
      if (n === 2) filtrarEquip();
      if (n === 3) {
        var r = form.querySelector('input[name="categoria"]:checked');
        if (r && desc && !desc.value) desc.placeholder = r.getAttribute('data-dica') || desc.placeholder;
        buscarSugestoes();
      }
      if (foco !== false) {
        var tit = passos[n - 1].querySelector('h2');
        if (tit) { tit.setAttribute('tabindex', '-1'); tit.focus({ preventScroll: true }); }
        window.scrollTo({ top: 0, behavior: 'smooth' });
      }
    }
    form.addEventListener('click', function (ev) {
      var b = ev.target.closest('[data-ir]');
      if (!b) return;
      var destino = parseInt(b.getAttribute('data-ir'), 10);
      if (destino > 1 && !categoria()) {
        var primeira = form.querySelector('input[name="categoria"]');
        ir(1);
        if (primeira) primeira.focus();
        return;
      }
      ir(destino);
    });
    form.querySelectorAll('input[name="categoria"]').forEach(function (r) {
      r.addEventListener('change', function () { setTimeout(function () { ir(2); }, 160); });
    });
    form.querySelectorAll('input[name="equipamento"]').forEach(function (r) {
      r.addEventListener('change', function () {
        atualizarOutro();
        if (outroRadio && outroRadio.checked) { var i = outroCampo.querySelector('input'); if (i) i.focus(); }
      });
    });
    if (outroCampo) {
      var cod = outroCampo.querySelector('input');
      cod.addEventListener('focus', function () { if (outroRadio) { outroRadio.checked = true; atualizarOutro(); } });
      cod.addEventListener('keydown', function (ev) { if (ev.key === 'Enter') { ev.preventDefault(); ir(3); } });
    }
    // Campo obrigatório num passo escondido: mostra o passo antes de o navegador reclamar.
    form.addEventListener('invalid', function (ev) {
      var passo = ev.target.closest('[data-passo]');
      if (passo && passo.hidden) ir(parseInt(passo.getAttribute('data-passo'), 10), false);
    }, true);

    // sugestões: artigos e chamados parecidos
    var tempo = null, controle = null, ultimaBusca = '';
    function buscarSugestoes() {
      if (!caixaSug) return;
      var q = desc ? desc.value.trim() : '';
      var params = 'q=' + encodeURIComponent(q.slice(0, 300)) + '&categoria=' + encodeURIComponent(categoria()) +
        '&equip=' + encodeURIComponent(equipamento());
      if (params === ultimaBusca) return;
      ultimaBusca = params;
      if (controle && controle.abort) controle.abort();
      controle = typeof AbortController === 'function' ? new AbortController() : null;
      fetch(form.getAttribute('data-sugestoes-url') + '?' + params, { credentials: 'same-origin', signal: controle ? controle.signal : undefined })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) { if (d) desenharSugestoes(d); })
        .catch(function () { /* sem rede: segue sem sugestão */ });
    }
    function desenharSugestoes(d) {
      caixaSug.textContent = '';
      if (d.parecidos && d.parecidos.length) {
        var ul = el('ul');
        d.parecidos.forEach(function (c) {
          var acao = null;
          if (c.acao) {
            acao = el('button', { type: 'button', classe: 'pt-btn' }, [icone('plus-lg'), ' Também estou com esse problema']);
            acao.addEventListener('click', function () {
              var f = el('form', { method: 'post', action: c.acao });
              f.appendChild(el('input', { type: 'hidden', name: '_csrf', value: form.querySelector('input[name="_csrf"]').value }));
              document.body.appendChild(f);
              acao.disabled = true;
              f.submit();
            });
          } else if (d.etiqueta) {
            acao = el('a', { classe: 'pt-btn', href: d.etiqueta }, [icone('plus-lg'), ' Também estou com esse problema']);
          }
          ul.appendChild(el('li', {}, [el('span', {}, [el('b', { texto: '#' + c.id + ' · ' + c.titulo }), el('br'),
            document.createTextNode(c.situacao + ' · ' + c.pessoas + (c.pessoas === 1 ? ' pessoa' : ' pessoas'))]), acao]));
        });
        caixaSug.appendChild(el('div', { classe: 'pt-sugestao parecidos' }, [
          el('h3', {}, [icone('exclamation-circle-fill'), d.parecidos.length === 1 ? 'Já existe um chamado parecido aberto' : 'Já existem chamados parecidos abertos']),
          ul, el('small', { texto: 'Dando +1 o TI recebe um chamado só e sabe quantas pessoas foram afetadas.' })]));
      }
      if (d.artigos && d.artigos.length) {
        var ul2 = el('ul');
        d.artigos.forEach(function (a) {
          ul2.appendChild(el('li', {}, [el('span', {}, [el('a', { href: a.url, target: '_blank', rel: 'noopener', texto: a.titulo }),
            a.resumo ? el('br') : null, a.resumo ? document.createTextNode(a.resumo) : null])]));
        });
        caixaSug.appendChild(el('div', { classe: 'pt-sugestao artigos' }, [el('h3', {}, [icone('lightbulb-fill'), 'Talvez isto resolva']), ul2]));
      }
    }
    if (desc) desc.addEventListener('input', function () { clearTimeout(tempo); tempo = setTimeout(buscarSugestoes, 450); });

    // por onde começar: com erro, no passo 3; vindo da etiqueta (categoria e equipamento marcados), no passo 3
    var eqMarcado = form.querySelector('input[name="equipamento"]:checked');
    var inicio = form.hasAttribute('data-com-erro') || (categoria() && eqMarcado && eqMarcado.value) ? 3 : 1;
    ir(inicio, false);
  }

  // ---------------------------------------------------------------- rascunho que não se perde
  document.querySelectorAll('form[data-rascunho]').forEach(function (f) {
    var t = f.querySelector('textarea[name="texto"]');
    if (!t) return;
    var chave = 'helpdesk-rascunho-' + f.getAttribute('data-rascunho');
    if (!t.value) t.value = ler(chave);
    t.addEventListener('input', function () { gravar(chave, t.value); });
    f.addEventListener('submit', function () { gravar(chave, ''); });
  });

  // ---------------------------------------------------------------- página do chamado: novidade sem recarregar
  var pagina = document.querySelector('[data-chamado]');
  if (pagina && window.fetch) {
    var url = pagina.getAttribute('data-estado-url');
    var inicial = pagina.getAttribute('data-estado-inicial');
    var faixa = pagina.querySelector('[data-novidade]');
    var ocupado = function () {
      var ativo = document.activeElement;
      var digitando = Array.prototype.some.call(pagina.querySelectorAll('textarea'), function (t) { return t.value.trim(); });
      return digitando || (ativo && /^(INPUT|TEXTAREA|SELECT)$/.test(ativo.tagName)) || pagina.querySelector('details[open]');
    };
    var verificar = function () {
      if (document.hidden) return;
      fetch(url, { credentials: 'same-origin' }).then(function (r) { return r.ok ? r.text() : null; }).then(function (txt) {
        if (!txt) return;
        if (JSON.stringify(JSON.parse(txt)) === JSON.stringify(JSON.parse(inicial))) return;
        if (ocupado()) { faixa.hidden = false; } else { window.location.reload(); }
      }).catch(function () { /* sinal fraco: tenta de novo no próximo ciclo */ });
    };
    setInterval(verificar, 20000);
    document.addEventListener('visibilitychange', function () { if (!document.hidden) verificar(); });
    var btn = pagina.querySelector('[data-recarregar]');
    if (btn) btn.addEventListener('click', function () { window.location.reload(); });
  }

  // ---------------------------------------------------------------- código de acesso: envia ao completar 6 números
  var formCodigo = document.querySelector('form[data-codigo]');
  if (formCodigo) {
    var campo = formCodigo.querySelector('input[name="codigo"]');
    campo.addEventListener('input', function () {
      var so = campo.value.replace(/\D/g, '').slice(0, 6);
      if (campo.value !== so) campo.value = so;
      if (so.length === 6 && !formCodigo.hasAttribute('data-enviando')) {
        formCodigo.setAttribute('data-enviando', '1');
        if (formCodigo.requestSubmit) formCodigo.requestSubmit(); else formCodigo.submit();
      }
    });
  }
})();
