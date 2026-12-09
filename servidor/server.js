'use strict';
// TV90 — servidor do site + "ponte" TV <-> celular (controle remoto).
//
// O index.html do projeto já tem o lado da TV pronto (modo "sala"): ele pede um
// código em POST /ponte/create, abre um WebSocket em /ponte/ws?t=&k= e executa
// os comandos que chegam ({cmds:[[cmd,arg]]}), devolvendo o estado ({st:...}).
// Este servidor implementa essa ponte e serve o site (a pasta acima desta), incluindo
// a página do controle (/cast/controle.html), a página para digitar o código (/qr)
// e o redirecionamento /cast/ -> modo TV.
//
// Uso:  cd servidor && npm install && npm start   ->   http://<ip-do-computador>:8090
// Variáveis: PORT (8090), SITE_DIR (pasta do site), DATA_FILE (onde guardar as TVs pareadas).

const http = require('http');
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { WebSocketServer } = require('ws');

const PORT = +process.env.PORT || 8090;
const SITE_DIR = path.resolve(process.env.SITE_DIR || path.join(__dirname, '..'));
const DATA_FILE = process.env.DATA_FILE || path.join(__dirname, 'data', 'salas.json');
const ROOM_TTL = 7 * 24 * 3600 * 1000; // sala sem uso some depois de 7 dias

const MIME = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8', '.css': 'text/css; charset=utf-8',
  '.png': 'image/png', '.jpg': 'image/jpeg', '.svg': 'image/svg+xml', '.ico': 'image/x-icon',
  '.webp': 'image/webp', '.tsv': 'text/tab-separated-values; charset=utf-8', '.txt': 'text/plain; charset=utf-8',
  '.webmanifest': 'application/manifest+json'
};

const log = (...a) => console.log(new Date().toISOString(), ...a);

// ---------------------------------------------------------------- salas
// sala = { t, k, code, ip, criada, uso, st, tv: ws|null, cels: Set<ws> }
const salas = new Map();   // t -> sala
const codigos = new Map(); // code -> t

const rnd = (n) => crypto.randomBytes(n).toString('hex');

function novoCodigo() {
  for (let i = 0; i < 200; i++) {
    const c = String(crypto.randomInt(1000, 10000));
    if (!codigos.has(c)) return c;
  }
  return String(crypto.randomInt(100000, 1000000));
}

function apaga(s) {
  salas.delete(s.t);
  if (codigos.get(s.code) === s.t) codigos.delete(s.code);
  for (const c of s.cels) { try { c.close(4410, 'sala encerrada'); } catch (e) {} }
  if (s.tv) { try { s.tv.close(4410, 'sala encerrada'); } catch (e) {} }
}

let salvarT = null;
function salvar() {
  clearTimeout(salvarT);
  salvarT = setTimeout(() => {
    const out = [...salas.values()].map(s => ({ t: s.t, k: s.k, code: s.code, ip: s.ip, criada: s.criada, uso: s.uso }));
    try {
      fs.mkdirSync(path.dirname(DATA_FILE), { recursive: true });
      fs.writeFileSync(DATA_FILE + '.tmp', JSON.stringify(out));
      fs.renameSync(DATA_FILE + '.tmp', DATA_FILE);
    } catch (e) { log('erro ao salvar salas:', e.message); }
  }, 500);
}

function carregar() {
  try {
    const arr = JSON.parse(fs.readFileSync(DATA_FILE, 'utf8'));
    const agora = Date.now();
    for (const o of arr) {
      if (!o.t || !o.k || !o.code || agora - (o.uso || 0) > ROOM_TTL || codigos.has(o.code)) continue;
      salas.set(o.t, { ...o, st: null, tv: null, cels: new Set() });
      codigos.set(o.code, o.t);
    }
    log(`salas carregadas: ${salas.size}`);
  } catch (e) { /* primeira execução */ }
}

function criaSala(ip) {
  // Uma TV que recarrega a página pede uma sala nova. Se o mesmo aparelho (IP)
  // já tem uma sala sem TV conectada, devolve a mesma: o código não muda e os
  // celulares pareados continuam funcionando.
  let reaproveita = null;
  for (const s of salas.values()) {
    if (s.ip === ip && !s.tv && (!reaproveita || s.uso > reaproveita.uso)) reaproveita = s;
  }
  if (reaproveita) {
    reaproveita.uso = Date.now();
    salvar();
    return reaproveita;
  }
  const s = { t: rnd(12), k: rnd(12), code: novoCodigo(), ip, criada: Date.now(), uso: Date.now(), st: null, tv: null, cels: new Set() };
  salas.set(s.t, s);
  codigos.set(s.code, s.t);
  salvar();
  return s;
}

setInterval(() => {
  const agora = Date.now();
  for (const s of salas.values()) {
    if (!s.tv && s.cels.size === 0 && agora - s.uso > ROOM_TTL) apaga(s);
  }
  salvar();
}, 3600 * 1000).unref();

const envia = (ws, obj) => {
  if (ws && ws.readyState === 1) { try { ws.send(typeof obj === 'string' ? obj : JSON.stringify(obj)); } catch (e) {} }
};
const paraCels = (s, obj) => { const j = JSON.stringify(obj); for (const c of s.cels) envia(c, j); };
const contaParaTv = (s, extra) => envia(s.tv, Object.assign({ n: s.cels.size }, extra || {}));

// ---------------------------------------------------------------- HTTP
function ipDe(req) {
  return String(req.socket.remoteAddress || '').replace(/^::ffff:/, '');
}

function json(res, code, obj) {
  const b = JSON.stringify(obj);
  res.writeHead(code, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store', 'Content-Length': Buffer.byteLength(b) });
  res.end(b);
}

function lerCorpo(req, max = 64 * 1024) {
  return new Promise((resolve) => {
    let b = '';
    req.on('data', (d) => { b += d; if (b.length > max) { req.destroy(); resolve(null); } });
    req.on('end', () => resolve(b));
    req.on('error', () => resolve(null));
  });
}

function arquivo(res, req, file, extraHeaders) {
  fs.stat(file, (err, st) => {
    if (err || !st.isFile()) return naoAchou(res);
    const tipo = MIME[path.extname(file).toLowerCase()] || 'application/octet-stream';
    const etag = `"${st.size.toString(16)}-${Math.floor(st.mtimeMs).toString(16)}"`;
    const h = Object.assign({ 'Content-Type': tipo, 'ETag': etag, 'Cache-Control': 'no-cache' }, extraHeaders || {});
    if (req.headers['if-none-match'] === etag) { res.writeHead(304, h); return res.end(); }
    h['Content-Length'] = st.size;
    res.writeHead(200, h);
    if (req.method === 'HEAD') return res.end();
    fs.createReadStream(file).pipe(res);
  });
}

function naoAchou(res) {
  res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
  res.end('404 - não encontrado');
}

// index.html do repositório + o script extra do modo TV (QR na tela, estado estendido)
let indexCache = { mtime: 0, buf: null };
function index(res, req) {
  const file = path.join(SITE_DIR, 'index.html');
  fs.stat(file, (err, st) => {
    if (err) return naoAchou(res);
    if (st.mtimeMs !== indexCache.mtime) {
      const html = fs.readFileSync(file, 'utf8');
      const tag = '<script src="/cast/tv-extra.js?v=' + Math.floor(Date.now() / 1000) + '"></script>\n';
      const i = html.lastIndexOf('</body>');
      indexCache = { mtime: st.mtimeMs, buf: Buffer.from(i >= 0 ? html.slice(0, i) + tag + html.slice(i) : html + tag) };
    }
    res.writeHead(200, { 'Content-Type': MIME['.html'], 'Cache-Control': 'no-cache', 'Content-Length': indexCache.buf.length });
    res.end(req.method === 'HEAD' ? undefined : indexCache.buf);
  });
}

function seguro(base, rel) {
  const p = path.resolve(base, '.' + path.sep + rel);
  if (p !== base && !p.startsWith(base + path.sep)) return null;
  if (rel.split('/').some(seg => seg.startsWith('.'))) return null; // .git, .env...
  return p;
}

async function rota(req, res) {
  const u = new URL(req.url, 'http://x');
  let p;
  try { p = decodeURIComponent(u.pathname); } catch (e) { return naoAchou(res); }

  // ---- API da ponte
  if (p.startsWith('/ponte/')) {
    if (p === '/ponte/code' && req.method === 'GET') {
      const t = codigos.get(String(u.searchParams.get('c') || '').replace(/\D/g, ''));
      return t ? json(res, 200, { t }) : json(res, 404, { erro: 'código não encontrado' });
    }
    if (p === '/ponte/sala' && req.method === 'GET') {
      const s = salas.get(String(u.searchParams.get('t') || ''));
      return s ? json(res, 200, { ok: 1, tv: !!s.tv, code: s.code }) : json(res, 404, { erro: 'sala não encontrada' });
    }
    if (req.method !== 'POST') return json(res, 405, { erro: 'método' });
    const corpo = await lerCorpo(req);
    let d = {};
    try { d = JSON.parse(corpo || '{}') || {}; } catch (e) {}
    if (p === '/ponte/create') {
      const s = criaSala(ipDe(req));
      log(`sala ${s.code} (${s.t.slice(0, 6)}…) para ${ipDe(req)}`);
      return json(res, 200, { t: s.t, k: s.k, code: s.code });
    }
    if (p === '/ponte/join') {
      const s = salas.get(String(d.t || ''));
      if (!s) return json(res, 404, { erro: 'sala não encontrada' });
      s.uso = Date.now();
      return json(res, 200, { ok: 1, code: s.code });
    }
    return json(res, 404, { erro: 'rota' });
  }

  // ---- modo TV: o index.html manda as TVs para /cast/index.html?modo=tv
  if (p === '/cast' || p === '/cast/' || p === '/cast/index.html') {
    res.writeHead(302, { Location: '/?sala&tv=1', 'Cache-Control': 'no-store' });
    return res.end();
  }
  // sem relay de long-poll: a ponte WebSocket faz tudo (o index.html trata o 404)
  if (p === '/cast/relay.php') return json(res, 404, { erro: 'use a ponte' });
  if (p === '/cast/versao.json') return json(res, 200, { v: 0 });
  if (p === '/stats.php') { res.writeHead(204); return res.end(); }
  if (p === '/qr' || p === '/qr/') return arquivo(res, req, path.join(SITE_DIR, 'qr', 'index.html'));
  if (p === '/controle' || p === '/controle/') { res.writeHead(302, { Location: '/qr' }); return res.end(); }

  if (p === '/' || p === '/index.html') return index(res, req);

  // o resto é arquivo estático do site (sem expor scripts, o servidor nem dotfiles)
  const f = seguro(SITE_DIR, p);
  if (!f || /\.(py|md)$/i.test(f) || /^\/(servidor|node_modules)(\/|$)/.test(p)) return naoAchou(res);
  return arquivo(res, req, f);
}

const server = http.createServer((req, res) => {
  rota(req, res).catch((e) => {
    log('erro:', e);
    try { json(res, 500, { erro: 'interno' }); } catch (x) {}
  });
});

// ---------------------------------------------------------------- WebSocket
// /ponte/ws?t=&k=  -> TV.     Recebe {n}, {cmds:[[cmd,arg]]}, 'pong'. Envia {st}, 'ping'.
// /ponte/cel?t=    -> celular. Recebe {tv:bool, st, code}. Envia {c:cmd, a:arg}.
const wss = new WebSocketServer({ noServer: true, maxPayload: 256 * 1024 });

server.on('upgrade', (req, sock, head) => {
  const u = new URL(req.url, 'http://x');
  const s = salas.get(String(u.searchParams.get('t') || ''));
  const recusa = (code, msg) => {
    sock.write(`HTTP/1.1 ${code} ${msg}\r\nConnection: close\r\nContent-Length: 0\r\n\r\n`);
    sock.destroy();
  };
  if (u.pathname === '/ponte/ws') {
    if (!s || u.searchParams.get('k') !== s.k) return recusa(404, 'Not Found');
    return wss.handleUpgrade(req, sock, head, (ws) => conectaTv(s, ws, req));
  }
  if (u.pathname === '/ponte/cel') {
    if (!s) return recusa(404, 'Not Found');
    return wss.handleUpgrade(req, sock, head, (ws) => conectaCel(s, ws, req));
  }
  recusa(404, 'Not Found');
});

function vivo(ws) {
  ws.vivo = true;
  ws.on('pong', () => { ws.vivo = true; });
}
setInterval(() => {
  for (const ws of wss.clients) {
    if (!ws.vivo) { ws.terminate(); continue; }
    ws.vivo = false;
    try { ws.ping(); } catch (e) {}
  }
}, 30000).unref();

function conectaTv(s, ws, req) {
  vivo(ws);
  if (s.tv && s.tv !== ws) { try { s.tv.close(4000, 'outra TV assumiu'); } catch (e) {} }
  s.tv = ws;
  s.uso = Date.now();
  log(`TV conectada na sala ${s.code} (${ipDe(req)}) · celulares: ${s.cels.size}`);
  contaParaTv(s, s.cels.size ? { cmds: [['hello']] } : null);
  paraCels(s, { tv: true });

  ws.on('message', (raw) => {
    const m = String(raw);
    if (m === 'ping') return envia(ws, 'pong');
    let j;
    try { j = JSON.parse(m); } catch (e) { return; }
    if (j && j.st && typeof j.st === 'object') {
      s.st = j.st;
      paraCels(s, { st: j.st });
    }
  });
  ws.on('close', () => {
    if (s.tv !== ws) return;
    s.tv = null;
    s.uso = Date.now();
    salvar();
    log(`TV saiu da sala ${s.code}`);
    paraCels(s, { tv: false });
  });
  ws.on('error', () => {});
}

const CMDS = new Set(['power', 'play', 'back', 'menu', 'ok', 'chup', 'chdown', 'next', 'prev', 'volup', 'voldown',
  'mute', 'digit', 'modes', 'info', 'clock', 'shortcut', 'numpad', 'how', 'shortcuts', 'achievements', 'credits', 'tvfs', 'fs']);

function conectaCel(s, ws, req) {
  vivo(ws);
  s.cels.add(ws);
  s.uso = Date.now();
  log(`celular conectado na sala ${s.code} (${ipDe(req)}) · total: ${s.cels.size}`);
  envia(ws, { tv: !!s.tv, code: s.code, st: s.st });
  contaParaTv(s, { cmds: [['hello']] });

  let janela = Date.now(), qtd = 0;
  ws.on('message', (raw) => {
    const m = String(raw);
    if (m === 'ping') return envia(ws, 'pong');
    let j;
    try { j = JSON.parse(m); } catch (e) { return; }
    if (!j || !CMDS.has(j.c)) return;
    // limite simples: 30 comandos por segundo por celular
    if (Date.now() - janela > 1000) { janela = Date.now(); qtd = 0; }
    if (++qtd > 30) return;
    const arg = j.a === undefined || j.a === null ? undefined : String(j.a).slice(0, 32);
    s.uso = Date.now();
    if (!s.tv) return envia(ws, { tv: false });
    envia(s.tv, { n: s.cels.size, cmds: [arg === undefined ? [j.c] : [j.c, arg]] });
  });
  ws.on('close', () => {
    s.cels.delete(ws);
    log(`celular saiu da sala ${s.code} · restam: ${s.cels.size}`);
    contaParaTv(s);
  });
  ws.on('error', () => {});
}

carregar();
server.listen(PORT, () => log(`TV90 no ar na porta ${PORT} · site: ${SITE_DIR}`));
for (const sig of ['SIGINT', 'SIGTERM']) {
  process.on(sig, () => {
    clearTimeout(salvarT);
    const out = [...salas.values()].map(s => ({ t: s.t, k: s.k, code: s.code, ip: s.ip, criada: s.criada, uso: s.uso }));
    try { fs.mkdirSync(path.dirname(DATA_FILE), { recursive: true }); fs.writeFileSync(DATA_FILE, JSON.stringify(out)); } catch (e) {}
    process.exit(0);
  });
}
