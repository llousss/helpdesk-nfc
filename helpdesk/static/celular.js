/* Páginas públicas (etiqueta e formulário comum): lembra nome/e-mail no navegador, "Outro" pede
   descrição, prévia da foto, lista de anexos e botão "Enviando…" contra toque duplo. Sem dependências. */
(function () {
  'use strict';
  var K_NOME = 'helpdesk-nome', K_EMAIL = 'helpdesk-email';
  function ler(k) { try { return window.localStorage.getItem(k) || ''; } catch (e) { return ''; } }
  function gravar(k, v) { try { if (v) window.localStorage.setItem(k, v); } catch (e) { /* sem storage: só não lembra */ } }

  var nome = ler(K_NOME), email = ler(K_EMAIL);

  document.querySelectorAll('form[data-identidade]').forEach(function (f) {
    var iNome = f.querySelector('input[name="nome"]');
    var iEmail = f.querySelector('input[name="email"]');
    if (!iNome) return;
    if (!iNome.value && nome) iNome.value = nome;
    if (iEmail && !iEmail.value && email) iEmail.value = email;

    var bloco = f.querySelector('[data-bloco-identidade]');
    if (bloco) {
      var salva = bloco.querySelector('.cel-id-salva');
      var campos = bloco.querySelector('.cel-id-campos');
      var mostrarCampos = function () { salva.hidden = true; campos.hidden = false; };
      // Mostra "Você: Fulano" no lugar dos campos quando já sabe o necessário (e-mail só se for obrigatório).
      var completo = iNome.value && (!iEmail || !iEmail.required || iEmail.value);
      if (completo && !bloco.hasAttribute('data-com-erro')) {
        salva.querySelector('[data-id-nome]').textContent = iNome.value;
        var em = salva.querySelector('[data-id-email]');
        if (em && iEmail && iEmail.value) em.textContent = iEmail.value;
        salva.hidden = false;
        campos.hidden = true;
      }
      salva.querySelector('[data-id-trocar]').addEventListener('click', function () {
        mostrarCampos();
        iNome.focus();
        iNome.select();
      });
      // Campo inválido escondido não recebe foco: mostra antes de o navegador reclamar.
      f.addEventListener('invalid', function (ev) { if (bloco.contains(ev.target)) mostrarCampos(); }, true);
    }

    f.addEventListener('submit', function (ev) {
      gravar(K_NOME, iNome.value.trim());
      if (iEmail) gravar(K_EMAIL, iEmail.value.trim());
      // Desabilita depois do envio já montado (setTimeout), para o name/value do botão ir junto.
      var b = ev.submitter || f.querySelector('button[type="submit"]');
      if (b) setTimeout(function () {
        f.querySelectorAll('button[type="submit"], button:not([type])').forEach(function (x) {
          x.setAttribute('data-texto', x.innerHTML);
          x.disabled = true;
        });
        b.textContent = 'Enviando…';
      }, 0);
    });
  });

  // "Outro" torna a descrição obrigatória.
  var desc = document.querySelector('.cel-form textarea[name="descricao"]');
  var dica = document.querySelector('[data-desc-dica]');
  function atualizarOutro(foco) {
    var marcado = document.querySelector('input[name="problema"]:checked');
    var outro = !!marcado && marcado.value === 'Outro';
    if (!desc) return;
    desc.required = outro;
    if (dica) dica.textContent = outro ? '(conte qual é o problema)' : '(opcional)';
    if (outro && foco) desc.focus();
  }
  document.querySelectorAll('input[name="problema"]').forEach(function (r) {
    r.addEventListener('change', function () { atualizarOutro(true); });
  });
  atualizarOutro(false);

  // Foto: mostra o nome e a prévia.
  var foto = document.querySelector('input[name="foto"]');
  var fotoNome = document.querySelector('[data-foto-nome]');
  var previa = document.querySelector('[data-foto-previa]');
  if (foto && fotoNome && previa) {
    foto.addEventListener('change', function () {
      var arq = foto.files && foto.files[0];
      var rotulo = foto.closest('.cel-foto');
      if (previa.src) { URL.revokeObjectURL(previa.src); previa.removeAttribute('src'); }
      if (!arq) {
        fotoNome.innerHTML = 'Adicionar foto <i>(opcional)</i>';
        previa.hidden = true;
        rotulo.classList.remove('com-foto');
        return;
      }
      fotoNome.textContent = 'Foto: ' + arq.name;
      rotulo.classList.add('com-foto');
      if (/^image\/(jpeg|png|gif|webp)$/.test(arq.type)) {
        previa.src = URL.createObjectURL(arq);
        previa.hidden = false;
      } else {
        previa.hidden = true;
      }
    });
  }

  // Formulário comum: lista os arquivos escolhidos.
  document.querySelectorAll('input[data-lista-arquivos]').forEach(function (input) {
    var destino = document.getElementById(input.getAttribute('data-lista-arquivos'));
    input.addEventListener('change', function () {
      destino.textContent = '';
      if (!input.files.length) return;
      var ul = document.createElement('ul');
      ul.className = 'list-group';
      Array.prototype.forEach.call(input.files, function (arq) {
        var li = document.createElement('li');
        li.className = 'list-group-item d-flex align-items-center small py-1';
        var ic = document.createElement('i');
        ic.className = 'bi me-2 ' + (arq.type.indexOf('video') === 0 ? 'bi-camera-reels' : 'bi-image');
        li.appendChild(ic);
        li.appendChild(document.createTextNode(arq.name));
        ul.appendChild(li);
      });
      destino.appendChild(ul);
    });
  });

  // Voltar com o botão do navegador (bfcache) não deixa botão travado em "Enviando…".
  window.addEventListener('pageshow', function (ev) {
    if (!ev.persisted) return;
    document.querySelectorAll('button[type="submit"]:disabled').forEach(function (b) {
      b.disabled = false;
      if (b.hasAttribute('data-texto')) b.innerHTML = b.getAttribute('data-texto');
    });
  });
})();
