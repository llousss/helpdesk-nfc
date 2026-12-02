/* Tema claro/escuro do Bootstrap 5.3 seguindo o sistema. Carregado no <head> para não piscar. */
(function () {
  'use strict';
  var raiz = document.documentElement;
  if (raiz.hasAttribute('data-tema-fixo')) return;
  var mq = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
  function aplicar() { raiz.setAttribute('data-bs-theme', mq && mq.matches ? 'dark' : 'light'); }
  aplicar();
  if (mq && mq.addEventListener) mq.addEventListener('change', aplicar);
})();
