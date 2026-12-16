/* TV90 — complemento do modo TV ("sala").
 * Carregado pelo servidor/server.js no fim do index.html. O index.html já pareia
 * com o celular sozinho (window.tv90Pair); este script:
 *  1. mostra o QR code na tela de "ligar a TV" e no canto quando a TV liga;
 *  2. manda para o celular um estado mais completo (modo, volume, mudo, canais).
 */
(function () {
  'use strict';
  if (!document.body || !document.body.classList.contains('sala-mode')) return;

  var css = document.createElement('style');
  css.textContent = [
    '#salaIntro.tvx-qr{gap:3.5vh}',
    '#salaIntro.tvx-qr .sala-intro-logo .fs-logo-text{font-size:clamp(56px,10vw,190px)}',
    '#salaIntro.tvx-qr .sala-intro-logo .fs-logo-bars{height:clamp(12px,2.2vw,40px)}',
    '#salaIntro.tvx-qr .sala-intro-wait{font-size:clamp(18px,2.2vw,44px)}',
    '#tvxIntroPair{padding:2vh 2.2vw;border-radius:16px;',
    'background:rgba(6,22,36,.92);border:2px solid #4fd2ff;box-shadow:0 0 12px rgba(79,210,255,.7),0 0 30px rgba(79,210,255,.3);',
    'color:#e6f5ff;font-family:"VT323",monospace;opacity:0;animation:salaWaitIn 500ms ease 1.2s forwards}',
    '#tvxIntroPair .sala-pair-card-title{font-size:3.2vh;text-align:center}',
    '#tvxIntroPair .sala-pair{gap:2.4vw}',
    '#tvxIntroPair .sala-pair-qr{width:28vh;height:28vh}',
    '#tvxIntroPair .sala-pair-txt{font-size:3.4vh}',
    '#tvxIntroPair .sala-pair-code{font-size:8vh}',
    '#tvxIntroPair .tvx-ok{font-size:3.6vh;color:#7dff7d;text-align:center;line-height:1.3}',
    '#tvxIntroPair .tvx-ok b{color:#ffe94d;font-weight:normal}'
  ].join('');
  document.head.appendChild(css);

  function P() { return window.tv90Pair; }
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); }

  function caixa(titulo) {
    var p = P();
    if (!p || !p.code || !p.qr) return '';
    return '<div class="sala-pair-card-title">' + titulo + '</div>' +
      '<div class="sala-pair"><img class="sala-pair-qr" src="' + p.qr + '" alt="QR code">' +
      '<div class="sala-pair-txt">Aponte a câmera do celular<br>ou acesse <b>' + esc(p.host) + '</b><br>e digite o código:' +
      '<div class="sala-pair-code">' + esc(p.code) + '</div></div></div>';
  }

  // ---- 1a. QR na tela de "ligar a TV"
  var introBox = null, introSig = '';
  function introTick() {
    var intro = document.getElementById('salaIntro');
    var p = P();
    var mostrando = intro && intro.classList.contains('show') && !intro.classList.contains('out');
    if (!mostrando || !p || !p.code) {
      if (introBox) { introBox.remove(); introBox = null; introSig = ''; }
      if (intro) intro.classList.remove('tvx-qr');
      return;
    }
    var sig = p.code + '|' + (p.n > 0 ? 1 : 0) + '|' + p.qr.length;
    if (introBox && introBox.parentNode === intro && sig === introSig) return;
    if (!introBox) { introBox = document.createElement('div'); introBox.id = 'tvxIntroPair'; }
    introBox.innerHTML = p.n > 0
      ? '<div class="tvx-ok">CELULAR CONECTADO · aperte <b>⏻</b> no celular para ligar a TV</div>'
      : caixa('CONTROLE NO CELULAR');
    introSig = sig;
    if (introBox.parentNode !== intro) intro.appendChild(introBox);
    intro.classList.add('tvx-qr');
  }

  // ---- 1b. cartão no canto logo depois que a TV liga (se nenhum celular estiver conectado)
  var estavaLigada = false, cartaoT = null;
  function cartao() {
    var el = document.getElementById('salaPairCard');
    var p = P();
    if (!el || !p || !p.code || p.n > 0) return;
    el.innerHTML = caixa('CONTROLE NO CELULAR');
    el.classList.add('show');
    p.card = true; // o index.html esconde sozinho ao abrir o menu / desligar
    try { if (window.tv90PairShown) window.tv90PairShown(); } catch (e) {}
    clearTimeout(cartaoT);
    cartaoT = setTimeout(function () { el.classList.remove('show'); p.card = false; }, 20000);
  }
  function cartaoTick() {
    var intro = document.getElementById('salaIntro');
    var ligada = typeof powered !== 'undefined' && powered && !(intro && intro.classList.contains('show'));
    if (ligada && !estavaLigada) setTimeout(cartao, 4000);
    estavaLigada = ligada;
    var p = P(), el = document.getElementById('salaPairCard');
    if (el && p && p.card && p.n > 0) { el.classList.remove('show'); p.card = false; }
  }

  // ---- 2. estado estendido para o controle
  function extra(o) {
    o = o || {};
    try {
      o.modo = currentMode;
      o.modoNome = modeDisplayName(currentMode);
      o.vol = volume;
      o.volMax = VOLUME_MAX;
      o.mudo = !!isMuted;
      o.cc = typeof ccOn !== 'undefined' && ccOn ? 1 : 0;
      o.pool = typeof isPoolMode === 'function' && isPoolMode() ? 1 : 0;
      if (typeof CHANNELS !== 'undefined') {
        o.chs = CHANNELS.filter(function (c) { return c && !c.hidden && !c.egg; })
          .map(function (c) { return [c.number, String(c.name || '')]; });
      }
      var tit = document.getElementById('osdVideoTitle');
      if (tit && tit.textContent.trim()) o.titulo = tit.textContent.replace(/\s+/g, ' ').trim().slice(0, 140);
    } catch (e) {}
    return o;
  }
  var embrulhado = false, ultimo = '';
  function estadoTick() {
    var c = window.tv90Cast;
    if (c && !embrulhado) {
      var orig = c.state;
      c.state = function () { return extra(orig.apply(this, arguments)); };
      embrulhado = true;
    }
    var p = P();
    if (!embrulhado || !p || !p.ws || p.ws.readyState !== 1) return;
    var st;
    try { st = JSON.stringify(c.state()); } catch (e) { return; }
    // o título muda sozinho; não precisa mandar a lista de canais toda vez que só ele muda
    if (st === ultimo || st === p.lastPushed) return;
    ultimo = st;
    try { p.ws.send('{"st":' + st + '}'); p.lastPushed = st; } catch (e) {}
  }

  setInterval(function () { introTick(); cartaoTick(); }, 400);
  setInterval(estadoTick, 500);
})();
