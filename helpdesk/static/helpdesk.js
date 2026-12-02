/* Área do TI. Sem dependências externas. */
(function () {
  'use strict';

  // Confirmação antes de ações sensíveis (excluir, desativar).
  document.addEventListener('submit', function (ev) {
    var msg = ev.target.getAttribute('data-confirmar');
    if (msg && !window.confirm(msg)) ev.preventDefault();
  });

  // Linhas de tabela clicáveis (o link do nome continua sendo o caminho acessível).
  document.addEventListener('click', function (ev) {
    var tr = ev.target.closest('[data-href]');
    if (!tr || ev.target.closest('a, button, input, label, select, textarea, summary, details, .chk')) return;
    if (window.getSelection && String(window.getSelection())) return; // estava selecionando texto
    window.location.href = tr.getAttribute('data-href');
  });

  // "Concluir": abre um de cada vez e fecha ao clicar fora.
  document.addEventListener('toggle', function (ev) {
    var d = ev.target;
    if (!d.matches || !d.matches('details.concluir, details.acao-pop') || !d.open) return;
    document.querySelectorAll('details.concluir[open], details.acao-pop[open]').forEach(function (o) { if (o !== d) o.open = false; });
    var t = d.querySelector('textarea, input:not([type=hidden])');
    if (t) t.focus();
  }, true);
  document.addEventListener('click', function (ev) {
    document.querySelectorAll('details.concluir[open], details.acao-pop[open]').forEach(function (d) {
      if (!d.contains(ev.target)) d.open = false;
    });
  });
  document.addEventListener('keydown', function (ev) {
    if (ev.key !== 'Escape') return;
    document.querySelectorAll('details.concluir[open], details.acao-pop[open]').forEach(function (d) {
      d.open = false;
      var s = d.querySelector('summary');
      if (s) s.focus();
    });
  });

  // Tela do chamado: deixa claro para onde vai a mensagem (nota interna nunca sai do TI).
  var formResp = document.querySelector('form[data-resposta-ti]');
  if (formResp) {
    var botao = formResp.querySelector('[data-botao-resposta]');
    var rotulo = botao.querySelector('[data-rotulo]');
    var texto = formResp.querySelector('textarea[name="texto"]');
    var status = formResp.querySelector('select[name="status_depois"]');
    var pedir = status ? status.querySelector('option[value="Aguardando Colaborador"]') : null;
    var atualizar = function () {
      var nota = !!formResp.querySelector('input[name="interna"][value="1"]:checked');
      rotulo.textContent = nota ? 'Salvar nota interna' : 'Enviar ao colaborador';
      botao.className = 'btn ms-auto ' + (nota ? 'btn-warning' : 'btn-primary');
      texto.placeholder = nota ? 'Nota interna: só o TI vê. Nunca aparece para o colaborador.'
        : 'Resposta para quem abriu: aparece no portal e vai por e-mail.';
      if (pedir) { pedir.disabled = nota; if (nota && status.value === pedir.value) status.value = ''; }
    };
    formResp.querySelectorAll('input[name="interna"]').forEach(function (r) { r.addEventListener('change', atualizar); });
    atualizar();
  }

  // Imprimir.
  document.querySelectorAll('[data-imprimir]').forEach(function (b) {
    b.addEventListener('click', function () { window.print(); });
  });

  // Filtros que se aplicam ao trocar a opção.
  document.querySelectorAll('select[data-auto-enviar]').forEach(function (s) {
    s.addEventListener('change', function () { if (s.form) s.form.submit(); });
  });

  // Copiar link da etiqueta.
  document.querySelectorAll('[data-copiar]').forEach(function (b) {
    b.addEventListener('click', function () {
      var texto = b.getAttribute('data-copiar');
      var ok = function () {
        var antes = b.innerHTML;
        b.textContent = 'Copiado!';
        setTimeout(function () { b.innerHTML = antes; }, 1500);
      };
      if (navigator.clipboard && window.isSecureContext) {
        navigator.clipboard.writeText(texto).then(ok, function () { window.prompt('Copie o link:', texto); });
      } else {
        window.prompt('Copie o link:', texto);
      }
    });
  });

  // Inventário: marcar todos / habilitar "imprimir etiquetas".
  var todos = document.querySelector('[data-marcar-todos]');
  var btnSel = document.querySelector('[data-imprimir-sel]');
  if (todos && btnSel) {
    var caixas = Array.prototype.slice.call(document.querySelectorAll('input[name="c"]'));
    var nSel = btnSel.querySelector('[data-n-sel]');
    var atualizar = function () {
      var n = caixas.filter(function (c) { return c.checked; }).length;
      btnSel.disabled = n === 0;
      if (nSel) nSel.textContent = n ? '(' + n + ')' : '';
      todos.checked = n === caixas.length && n > 0;
      todos.indeterminate = n > 0 && n < caixas.length;
    };
    todos.addEventListener('change', function () {
      caixas.forEach(function (c) { c.checked = todos.checked; });
      atualizar();
    });
    caixas.forEach(function (c) { c.addEventListener('change', atualizar); });
    atualizar();
  }

  // Lista de chamados: recarrega a cada N segundos, mas nunca no meio de uma digitação.
  var auto = document.querySelector('[data-auto-recarregar]');
  if (auto) {
    var segundos = parseInt(auto.getAttribute('data-auto-recarregar'), 10) || 120;
    setInterval(function () {
      if (document.hidden) return;
      if (document.querySelector('details.concluir[open], details.acao-pop[open]')) return;
      var ativo = document.activeElement;
      if (ativo && /^(INPUT|TEXTAREA|SELECT)$/.test(ativo.tagName)) return;
      window.location.reload();
    }, segundos * 1000);
  }
})();
