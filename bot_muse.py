#!/usr/bin/env python3
"""
Bot Muse — Etapa 1 (MVP)
Rádio/stream MP3 contínuo + fila + comandos + AutoDJ + painel web.
O dono opera pela própria conta/painel. Nenhuma conta IMVU automatizada.

Uso:  .venv/bin/python bot_muse.py [--port 8765]
Stream:  http://<host>:<port>/stream.mp3   (colar no Web Radio da room)
Painel:  http://<host>:<port>/
"""
import argparse
import json
import os
import queue
import random
import re
import secrets
import subprocess
import sys
import threading
import time
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

BASE = Path(__file__).resolve().parent
CACHE = BASE / "cache"
CACHE.mkdir(exist_ok=True)
CONFIG_FILE = BASE / "config.json"
FAVORITES_FILE = BASE / "favorites.json"
YTDLP = BASE / ".venv" / "bin" / "yt-dlp"

MAX_DURATION = 15 * 60          # duração máxima por música (s)
MAX_QUEUE = 100                 # fila máxima
MAX_GUEST_PENDING = 3           # pedidos pendentes por convidado
BITRATE = "128k"
BYTES_PER_SEC = 128_000 // 8    # 16 KB/s

GENRES = {
    "funk": "funk MC clipe oficial",
    "pagode": "pagode ao vivo música oficial",
    "sertanejo": "sertanejo universitário clipe oficial",
    "trap": "trap brasileiro clipe oficial",
    "pop": "pop brasileiro clipe oficial",
    "rock": "rock nacional música oficial",
    "gospel": "gospel louvor clipe oficial",
    "forro": "forró piseiro clipe oficial",
    "eletronica": "eletrônica dance música oficial",
    "mpb": "mpb música oficial",
    "reggae": "reggae brasileiro música oficial",
    "samba": "samba música oficial",
}


def load_config():
    cfg = {}
    if CONFIG_FILE.exists():
        cfg = json.loads(CONFIG_FILE.read_text())
    cfg.setdefault("port", 8765)
    cfg.setdefault("owner_token", secrets.token_urlsafe(12))
    cfg.setdefault("mod_token", secrets.token_urlsafe(12))
    cfg.setdefault("autodj", True)
    cfg.setdefault("genre", "funk")
    cfg.setdefault("volume", 1.0)
    # Deploy (Render etc.): porta e tokens vêm de variáveis de ambiente,
    # porque o disco do servidor gratuito é apagado a cada reinício.
    if os.environ.get("PORT"):
        cfg["port"] = int(os.environ["PORT"])
    if os.environ.get("OWNER_TOKEN"):
        cfg["owner_token"] = os.environ["OWNER_TOKEN"]
    if os.environ.get("MOD_TOKEN"):
        cfg["mod_token"] = os.environ["MOD_TOKEN"]
    try:
        CONFIG_FILE.write_text(json.dumps(cfg, indent=2))
    except OSError:
        pass
    return cfg


CONFIG = load_config()


def ytdlp_cmd(*args):
    cmd = [str(YTDLP) if YTDLP.exists() else "yt-dlp",
           "--socket-timeout", "20", "--no-warnings"]
    proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    if proxy:
        cmd += ["--proxy", proxy]
    return cmd + list(args)


def resolve_track(query, requested_by):
    """Busca e baixa o áudio. Retorna dict da faixa ou levanta ValueError."""
    is_url = query.startswith("http://") or query.startswith("https://")
    search = query if is_url else f"ytsearch5:{query}"
    out = subprocess.run(
        ytdlp_cmd("--no-playlist", "--flat-playlist", "--dump-json", search),
        capture_output=True, text=True, timeout=90)
    candidates = []
    for line in out.stdout.splitlines():
        try:
            candidates.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    pick = None
    for c in candidates:
        dur = c.get("duration") or 0
        if 0 < dur <= MAX_DURATION:
            pick = c
            break
    if pick is None and candidates:
        pick = candidates[0]
    if pick is None:
        raise ValueError(f"Nenhuma música encontrada para: {query}")
    vid = pick["id"]
    title = pick.get("title") or query
    duration = pick.get("duration") or 0
    if duration > MAX_DURATION:
        raise ValueError(f"Música longa demais ({duration//60} min, máx. {MAX_DURATION//60} min): {title}")
    cached = next(CACHE.glob(f"{vid}.*"), None)
    if cached is None:
        dl = subprocess.run(
            ytdlp_cmd("--no-playlist", "-f", "bestaudio[ext=m4a]/bestaudio",
                      "--max-filesize", "30M",
                      "-o", str(CACHE / f"{vid}.%(ext)s"),
                      f"https://www.youtube.com/watch?v={vid}"),
            capture_output=True, text=True, timeout=300)
        cached = next(CACHE.glob(f"{vid}.*"), None)
        if cached is None:
            raise ValueError(f"Falha ao baixar: {title} ({dl.stderr.strip()[-200:]})")
    return {"id": vid, "title": title, "duration": duration,
            "file": str(cached), "requested_by": requested_by,
            "added_at": time.time()}


class Player:
    """Toca a fila via ffmpeg -re e distribui os bytes MP3 aos ouvintes."""

    def __init__(self):
        self.lock = threading.Lock()
        self.queue = []              # faixas aguardando
        self.current = None          # faixa tocando
        self.started_at = None
        self.listeners = set()       # queues de bytes por ouvinte
        self.autodj = CONFIG.get("autodj", True)
        self.genre = CONFIG.get("genre", "funk")
        self.volume = float(CONFIG.get("volume", 1.0))
        self.history = []            # ids recentes (anti-repetição)
        self._ffmpeg = None
        self._skip = threading.Event()
        self._restart_at = None      # posição p/ reiniciar (volume)
        self._silence = self._make_silence()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    # ---------- utilidades ----------
    def _make_silence(self):
        out = subprocess.run(
            ["ffmpeg", "-v", "quiet", "-f", "lavfi",
             "-i", "anullsrc=r=44100:cl=stereo", "-t", "1",
             "-f", "mp3", "-b:a", BITRATE, "pipe:1"],
            capture_output=True)
        return out.stdout

    def _broadcast(self, data):
        dead = []
        for q in list(self.listeners):
            try:
                q.put_nowait(data)
            except queue.Full:
                dead.append(q)
        for q in dead:
            self.listeners.discard(q)

    def add_listener(self):
        q = queue.Queue(maxsize=64)
        self.listeners.add(q)
        return q

    def remove_listener(self, q):
        self.listeners.discard(q)

    # ---------- controle ----------
    def enqueue(self, track, front=False):
        with self.lock:
            if len(self.queue) >= MAX_QUEUE:
                raise ValueError("Fila cheia.")
            if front:
                self.queue.insert(0, track)
            else:
                self.queue.append(track)
            return len(self.queue)

    def play_now(self, track):
        self.enqueue(track, front=True)
        self.skip()

    def skip(self):
        self._skip.set()
        if self._ffmpeg and self._ffmpeg.poll() is None:
            self._ffmpeg.kill()

    def stop(self):
        with self.lock:
            self.queue.clear()
        self.skip()

    def set_volume(self, vol):
        self.volume = vol
        if self.current and self.started_at:
            self._restart_at = max(0, time.time() - self.started_at)
            if self._ffmpeg and self._ffmpeg.poll() is None:
                self._ffmpeg.kill()

    def status(self):
        with self.lock:
            elapsed = int(time.time() - self.started_at) if self.started_at else 0
            return {
                "now_playing": ({"title": self.current["title"],
                                 "duration": self.current["duration"],
                                 "requested_by": self.current["requested_by"],
                                 "elapsed": elapsed} if self.current else None),
                "queue": [{"title": t["title"], "duration": t["duration"],
                           "requested_by": t["requested_by"]} for t in self.queue],
                "autodj": self.autodj, "genre": self.genre,
                "volume": self.volume, "listeners": len(self.listeners),
            }

    # ---------- loop principal ----------
    def _next_track(self):
        with self.lock:
            if self.queue:
                return self.queue.pop(0)
        if self.autodj:
            try:
                return self._autodj_track()
            except Exception as e:
                print(f"[autodj] {e}", file=sys.stderr)
        return None

    def _autodj_track(self):
        term = GENRES.get(self.genre, self.genre)
        out = subprocess.run(
            ytdlp_cmd("--no-playlist", "--flat-playlist", "--dump-json",
                      f"ytsearch10:{term}"),
            capture_output=True, text=True, timeout=90)
        cands = []
        for line in out.stdout.splitlines():
            try:
                c = json.loads(line)
            except json.JSONDecodeError:
                continue
            dur = c.get("duration") or 0
            title = (c.get("title") or "").lower()
            if (60 <= dur <= MAX_DURATION and c["id"] not in self.history[-20:]
                    and not any(w in title for w in ("mix", "set ", "podcast", "1 hora", "ao vivo 24"))):
                cands.append(c)
        if not cands:
            raise ValueError("AutoDJ não achou música.")
        pick = random.choice(cands)
        return resolve_track(f"https://www.youtube.com/watch?v={pick['id']}",
                             "AutoDJ Muse")

    def _run(self):
        while True:
            track = self._next_track()
            if track is None:
                # silêncio contínuo p/ o stream nunca cair
                with self.lock:
                    self.current, self.started_at = None, None
                self._broadcast(self._silence)
                time.sleep(1.0)
                continue
            self._play(track)

    def _play(self, track):
        self._skip.clear()
        offset = 0
        while True:  # repete só em reinício por volume
            with self.lock:
                self.current = track
                self.started_at = time.time() - offset
            cmd = ["ffmpeg", "-v", "quiet", "-re"]
            if offset:
                cmd += ["-ss", str(int(offset))]
            cmd += ["-i", track["file"], "-vn",
                    "-filter:a", f"volume={self.volume}",
                    "-f", "mp3", "-b:a", BITRATE, "-ar", "44100", "-ac", "2",
                    "pipe:1"]
            self._ffmpeg = subprocess.Popen(cmd, stdout=subprocess.PIPE)
            try:
                while True:
                    chunk = self._ffmpeg.stdout.read(8192)
                    if not chunk:
                        break
                    self._broadcast(chunk)
            finally:
                if self._ffmpeg.poll() is None:
                    self._ffmpeg.kill()
                self._ffmpeg.wait()
            if self._restart_at is not None and not self._skip.is_set():
                offset, self._restart_at = self._restart_at, None
                continue
            break
        self.history.append(track["id"])
        with self.lock:
            self.current, self.started_at = None, None


PLAYER = Player()


def load_favorites():
    if FAVORITES_FILE.exists():
        return json.loads(FAVORITES_FILE.read_text())
    return []


def save_favorites(favs):
    FAVORITES_FILE.write_text(json.dumps(favs, indent=2, ensure_ascii=False))


HELP_TEXT = (
    "Comandos do Bot Muse: !play <música> (dono/mod) · !add <música> · "
    "!skip · !queue · !np · !stop (dono) · !radio <gênero> · "
    "!autodj on/off · !like · !vol <0-100> (dono) · !help"
)

ROLE_LEVEL = {"guest": 0, "mod": 1, "owner": 2}


def role_for_token(token):
    if token and token == CONFIG["owner_token"]:
        return "owner"
    if token and token == CONFIG["mod_token"]:
        return "mod"
    return "guest"


def normalize(s):
    return "".join(c for c in unicodedata.normalize("NFD", s.lower())
                   if unicodedata.category(c) != "Mn")


def handle_command(text, user, role):
    """Executa um comando !... e retorna a mensagem de resposta."""
    text = text.strip()
    if not text.startswith("!"):
        text = "!" + text
    parts = text.split(None, 1)
    cmd = normalize(parts[0][1:])
    arg = parts[1].strip() if len(parts) > 1 else ""
    lvl = ROLE_LEVEL[role]

    def need(level, what):
        if lvl < level:
            raise PermissionError(f"Sem permissão: {what} é só para "
                                  f"{'dono' if level == 2 else 'dono/moderadores'}.")

    if cmd in ("help", "ajuda", "comandos"):
        return HELP_TEXT
    if cmd in ("np", "tocando", "nowplaying"):
        st = PLAYER.status()
        if st["now_playing"]:
            n = st["now_playing"]
            return (f"🎵 Tocando agora: {n['title']} "
                    f"({n['elapsed']//60}:{n['elapsed']%60:02d}/"
                    f"{n['duration']//60}:{n['duration']%60:02d}) "
                    f"— pedido por {n['requested_by']}")
        return "Nada tocando agora." + (" AutoDJ ligado." if st["autodj"] else "")
    if cmd in ("queue", "fila", "cola"):
        st = PLAYER.status()
        if not st["queue"]:
            return "Fila vazia." + (f" AutoDJ ({st['genre']}) assume quando acabar."
                                    if st["autodj"] else "")
        lines = [f"{i+1}. {t['title']} ({t['requested_by']})"
                 for i, t in enumerate(st["queue"][:10])]
        return "Fila:\n" + "\n".join(lines)
    if cmd in ("add", "pedir", "request"):
        if not arg:
            return "Uso: !add nome da música"
        pending = sum(1 for t in PLAYER.queue if t["requested_by"] == user)
        if role == "guest" and pending >= MAX_GUEST_PENDING:
            return f"Limite de {MAX_GUEST_PENDING} pedidos pendentes por convidado."
        track = resolve_track(arg, user)
        pos = PLAYER.enqueue(track)
        return f"✅ Na fila (posição {pos}): {track['title']}"
    if cmd in ("play", "tocar", "p"):
        if not arg:
            return "Uso: !play nome da música"
        if lvl < 1:  # convidado: vira pedido na fila
            return handle_command(f"!add {arg}", user, role)
        track = resolve_track(arg, user)
        PLAYER.play_now(track)
        return f"▶️ Tocando agora: {track['title']}"
    if cmd in ("skip", "next", "pular", "s"):
        need(1, "!skip")
        cur = PLAYER.current
        PLAYER.skip()
        return f"⏭️ Pulada: {cur['title']}" if cur else "Nada tocando para pular."
    if cmd in ("stop", "parar"):
        need(2, "!stop")
        PLAYER.stop()
        return "⏹️ Parado e fila limpa." + (" AutoDJ continua ligado."
                                           if PLAYER.autodj else "")
    if cmd in ("radio",):
        need(1, "!radio")
        genre = normalize(arg)
        if genre not in GENRES:
            return "Gêneros: " + ", ".join(sorted(GENRES))
        PLAYER.genre = genre
        PLAYER.autodj = True
        return f"📻 AutoDJ no gênero: {genre}"
    if cmd in ("autodj", "adj"):
        need(1, "!autodj")
        if arg.lower() in ("on", "ligar", "sim"):
            PLAYER.autodj = True
            return f"🤖 AutoDJ ligado ({PLAYER.genre})."
        if arg.lower() in ("off", "desligar", "nao", "não"):
            PLAYER.autodj = False
            return "🤖 AutoDJ desligado."
        return f"AutoDJ está {'ligado' if PLAYER.autodj else 'desligado'} ({PLAYER.genre}). Uso: !autodj on/off"
    if cmd in ("like", "curtir", "fav"):
        cur = PLAYER.current
        if not cur:
            return "Nada tocando para curtir."
        favs = load_favorites()
        if any(f["id"] == cur["id"] for f in favs):
            return f"Já está nas favoritas: {cur['title']}"
        favs.append({"id": cur["id"], "title": cur["title"],
                     "duration": cur["duration"], "liked_by": user})
        save_favorites(favs)
        return f"❤️ Favoritada: {cur['title']}"
    if cmd in ("vol", "volume"):
        need(2, "!vol")
        if not arg:
            return f"Volume atual: {int(PLAYER.volume*100)}%"
        try:
            v = max(0, min(150, int(arg)))
        except ValueError:
            return "Uso: !vol 0-150"
        PLAYER.set_volume(v / 100)
        return f"🔊 Volume: {v}%"
    return f"Comando desconhecido: !{cmd}. Digite !help"


PANEL_HTML = """<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Bot Muse — Painel</title>
<style>
 body{margin:0;font-family:system-ui,sans-serif;background:#0f0f1a;color:#eee}
 header{display:flex;align-items:center;gap:14px;padding:18px 22px;
  background:linear-gradient(90deg,#1b1b33,#2a1650)}
 .avatar{width:54px;height:54px;border-radius:50%;display:flex;align-items:center;
  justify-content:center;font-size:28px;font-weight:800;color:#fff;
  background:linear-gradient(135deg,#7c3aed,#db2777)}
 h1{margin:0;font-size:24px} .sub{color:#b9b9d6;font-size:13px}
 main{max-width:760px;margin:0 auto;padding:18px}
 .card{background:#1a1a2e;border:1px solid #2c2c4a;border-radius:14px;
  padding:16px;margin-bottom:14px}
 .np{font-size:18px;font-weight:700}
 input,button,select{font-size:15px;border-radius:10px;border:1px solid #3a3a5e;
  background:#12122a;color:#eee;padding:10px 12px}
 button{background:linear-gradient(135deg,#7c3aed,#db2777);border:none;
  font-weight:700;cursor:pointer}
 button.ghost{background:#23233f}
 .row{display:flex;gap:8px;flex-wrap:wrap} .row input[type=text]{flex:1;min-width:180px}
 #log{white-space:pre-wrap;font-size:14px;color:#cfcfe8;min-height:44px}
 li{margin:4px 0} .muted{color:#9a9ac0;font-size:13px}
 code{background:#12122a;padding:2px 6px;border-radius:6px;word-break:break-all}
</style></head><body>
<header><div class="avatar">M</div>
 <div><h1>Bot Muse</h1><div class="sub">Rádio da sua room no IMVU — você no comando</div></div>
</header>
<main>
 <div class="card">
  <div class="muted">TOCANDO AGORA</div>
  <div class="np" id="np">—</div>
  <div class="muted" id="meta"></div>
  <div class="row" style="margin-top:10px">
   <button class="ghost" onclick="cmd('!skip')">⏭ Pular</button>
   <button class="ghost" onclick="cmd('!like')">❤ Favoritar</button>
   <button class="ghost" onclick="cmd('!stop')">⏹ Parar</button>
   <button class="ghost" onclick="cmd('!autodj '+(autodj?'off':'on'))">🤖 AutoDJ</button>
  </div>
 </div>
 <div class="card">
  <div class="row">
   <input type="text" id="song" placeholder="Nome da música ou link do YouTube">
   <button onclick="play()">▶ Tocar agora</button>
   <button class="ghost" onclick="add()">+ Fila</button>
  </div>
  <div class="row" style="margin-top:8px">
   <input type="text" id="command" placeholder="Comando: !play funk, !radio pagode, !queue...">
   <button class="ghost" onclick="sendCmd()">Enviar comando</button>
  </div>
  <div id="log"></div>
 </div>
 <div class="card">
  <div class="muted">FILA</div><ol id="queue"></ol>
  <div class="muted">FAVORITAS</div><ul id="favs"></ul>
 </div>
 <div class="card">
  <div class="muted">LINK DO STREAM (colar no Web Radio da room)</div>
  <code id="streamlink"></code>
  <div class="muted" style="margin-top:8px">Seu token de dono/moderador (fica salvo neste navegador):</div>
  <div class="row"><input type="text" id="token" placeholder="token">
   <input type="text" id="user" placeholder="seu nome" style="max-width:160px">
   <button class="ghost" onclick="saveId()">Salvar</button></div>
  <div class="muted" id="role"></div>
 </div>
</main>
<script>
let autodj=true;
const $=id=>document.getElementById(id);
$('streamlink').textContent=location.origin+'/stream.mp3';
$('token').value=localStorage.getItem('muse_token')||'';
$('user').value=localStorage.getItem('muse_user')||'dono';
function saveId(){localStorage.setItem('muse_token',$('token').value);
 localStorage.setItem('muse_user',$('user').value);refresh();}
async function cmd(c){
 $('log').textContent='⏳ '+c;
 const r=await fetch('/api/command',{method:'POST',
  headers:{'Content-Type':'application/json','X-Muse-Token':$('token').value},
  body:JSON.stringify({command:c,user:$('user').value||'convidado'})});
 const j=await r.json(); $('log').textContent=j.reply||j.error; refresh();}
function play(){if($('song').value)cmd('!play '+$('song').value)}
function add(){if($('song').value)cmd('!add '+$('song').value)}
function sendCmd(){if($('command').value)cmd($('command').value)}
async function refresh(){
 const s=await (await fetch('/api/status')).json();
 autodj=s.autodj;
 $('np').textContent=s.now_playing?s.now_playing.title:'Nada tocando';
 $('meta').textContent=(s.now_playing?'pedido por '+s.now_playing.requested_by+' · ':'')
  +'AutoDJ '+(s.autodj?'ligado ('+s.genre+')':'desligado')
  +' · volume '+Math.round(s.volume*100)+'% · ouvintes '+s.listeners;
 $('queue').innerHTML=s.queue.map(t=>'<li>'+t.title+' <span class=muted>('+t.requested_by+')</span></li>').join('')||'<li class=muted>vazia</li>';
 const f=await (await fetch('/api/favorites')).json();
 $('favs').innerHTML=f.map(t=>'<li>'+t.title+'</li>').join('')||'<li class=muted>nenhuma</li>';
}
refresh(); setInterval(refresh,4000);
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print(f"[{self.command}] {self.path}", file=sys.stderr)

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def _cors(self):
        # Painel HTML aberto como arquivo/no celular aponta para este servidor.
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers",
                         "Content-Type, X-Muse-Token")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/painel.html"):
            panel_file = BASE / "painel.html"
            body = (panel_file.read_bytes() if panel_file.exists()
                    else PANEL_HTML.encode())
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self._cors()
            self.end_headers()
            self.wfile.write(body)
        elif path == "/api/status":
            self._json(PLAYER.status())
        elif path == "/api/health":
            self._json({"ok": True, "bot": "Muse"})
        elif path == "/api/favorites":
            self._json(load_favorites())
        elif path == "/stream.mp3":
            self._stream()
        else:
            self._json({"error": "não encontrado"}, 404)

    def _stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "audio/mpeg")
        self.send_header("Cache-Control", "no-cache, no-store")
        self.send_header("icy-name", "Bot Muse")
        self._cors()
        self.end_headers()
        q = PLAYER.add_listener()
        try:
            while True:
                try:
                    data = q.get(timeout=15)
                except queue.Empty:
                    continue
                self.wfile.write(data)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            PLAYER.remove_listener(q)

    def do_POST(self):
        path = urlparse(self.path).path
        if path != "/api/command":
            return self._json({"error": "não encontrado"}, 404)
        length = int(self.headers.get("Content-Length") or 0)
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return self._json({"error": "JSON inválido"}, 400)
        role = role_for_token(self.headers.get("X-Muse-Token", ""))
        user = str(data.get("user") or "convidado")[:40]
        try:
            reply = handle_command(str(data.get("command") or ""), user, role)
            self._json({"reply": reply, "role": role})
        except PermissionError as e:
            self._json({"reply": f"⛔ {e}", "role": role})
        except Exception as e:
            self._json({"reply": f"⚠️ {e}", "role": role})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=CONFIG.get("port", 8765))
    ap.add_argument("--host", default="0.0.0.0")
    args = ap.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Bot Muse no ar: painel http://localhost:{args.port}/  "
          f"stream http://localhost:{args.port}/stream.mp3")
    print(f"Token do dono: {CONFIG['owner_token']}")
    print(f"Token de moderador: {CONFIG['mod_token']}")
    server.serve_forever()


if __name__ == "__main__":
    main()
