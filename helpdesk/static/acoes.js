/* Ações remotas (fase 06): contador da mensagem, formulário de rede e situação ao vivo da ação (SSE). */
(function () {
  'use strict';

  // Contador de caracteres da mensagem na tela.
  document.querySelectorAll('[data-contador]').forEach(function (campo) {
    var alvo = document.getElementById(campo.getAttribute('data-contador'));
    var max = parseInt(campo.getAttribute('maxlength'), 10) || 0;
    function atualizar() { if (alvo) alvo.textContent = campo.value.length + ' / ' + max; }
    campo.addEventListener('input', atualizar);
    atualizar();
  });

  // Rede: modo fixo mostra os campos; escolher o adaptador preenche com a configuração atual (só campos vazios
  // ou ainda iguais ao adaptador anterior: nunca apaga o que a pessoa digitou).
  var form = document.getElementById('form-acao');
  if (form) {
    var fixo = document.getElementById('campos-fixo');
    var campos = { ip: 'f-ip', mascara: 'f-mask', gateway: 'f-gw', dns1: 'f-dns1', dns2: 'f-dns2' };
    var anterior = {};
    function modo() {
      var m = form.querySelector('input[name=modo]:checked');
      if (fixo && m) {
        var dhcp = m.value === 'dhcp';
        fixo.hidden = dhcp;
        fixo.querySelectorAll('input').forEach(function (i) { i.required = !dhcp && i.name !== 'dns2'; });
      }
    }
    function adaptador(primeira) {
      var r = form.querySelector('input[name=mac]:checked');
      if (!r) return;
      Object.keys(campos).forEach(function (k) {
        var el = document.getElementById(campos[k]);
        if (!el) return;
        var novo = r.getAttribute('data-' + k) || '';
        if (!el.value || (!primeira && el.value === (anterior[k] || ''))) el.value = novo;
        anterior[k] = novo;
      });
    }
    form.querySelectorAll('input[name=modo]').forEach(function (i) { i.addEventListener('change', modo); });
    form.querySelectorAll('input[name=mac]').forEach(function (i) { i.addEventListener('change', function () { adaptador(false); }); });
    modo();
    if (fixo) adaptador(true);
  }

  // Página da ação: situação ao vivo enquanto ela estiver em andamento.
  var caixa = document.getElementById('acao-estado');
  var url = caixa && caixa.getAttribute('data-eventos');
  if (url && window.EventSource) {
    var selo = document.getElementById('acao-selo');
    var texto = document.getElementById('acao-resultado');
    var vivo = document.getElementById('acao-vivo');
    var fonte = new EventSource(url);
    fonte.addEventListener('acao', function (ev) {
      var d;
      try { d = JSON.parse(ev.data); } catch (e) { return; }
      if (selo) { selo.textContent = d.texto; selo.className = 'selo fs-6 ' + d.classe; }
      if (texto && d.resultado) texto.textContent = d.resultado;
      if (!d.aberta) {
        fonte.close();
        if (vivo) vivo.hidden = true;
        // terminou: recarrega para mostrar a saída, o pacote e a linha do tempo completos
        window.setTimeout(function () { window.location.reload(); }, 1200);
      }
    });
  }
})();
