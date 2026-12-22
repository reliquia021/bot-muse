# Bot Muse — Etapa 1 (MVP)

Rádio/stream MP3 contínuo + fila + comandos + AutoDJ por gênero + painel web,
com identidade "Muse". Você opera pela sua conta/painel; nenhuma conta IMVU
automatizada entra na room.

## Como ligar

```bash
cd ~/workspace/bot-muse-imvu
./start.sh
```

Ao subir, o terminal mostra o **token do dono** e o **token de moderador**
(também ficam em `config.json`). Cole o token do dono no painel para ter
controle total; moderadores usam o token de moderador; convidados, sem token,
só pedem música.

- Painel: `http://localhost:8765/`
- Stream: `http://localhost:8765/stream.mp3`

## Como usar na room do IMVU

1. Ligue o bot (`./start.sh`) e abra o painel.
2. Copie o **link do stream** mostrado no painel.
3. Na sua room, abra as configurações da sala → **Web Radio / Radio Streaming**
   e cole o link. Ligue o rádio da room.
4. Controle tudo pelo painel (celular ou PC): tocar agora, fila, pular,
   AutoDJ e gênero. Quem estiver na room ouve junto.

> ⚠️ Para o IMVU alcançar o stream, o link precisa ser **público na internet**.
> Rodando só nesta máquina, o endereço é local e o IMVU não alcança. As opções
> para publicar (túnel gratuito, Tailscale Funnel ou servidor externo) estão
> no relatório de entrega — nenhuma foi ativada sem seu comando.

## Comandos

| Comando | Quem pode | O que faz |
|---|---|---|
| `!play <música/link>` | dono/mod (convidado vira pedido) | toca agora |
| `!add <música>` / `!pedir` | todos (máx. 3 pendentes/convidado) | entra na fila |
| `!skip` / `!next` | dono/mod | pula a atual |
| `!queue` | todos | mostra a fila |
| `!np` | todos | o que está tocando |
| `!stop` | dono | para e limpa a fila |
| `!radio <gênero>` | dono/mod | AutoDJ no gênero (funk, pagode, sertanejo, trap, pop, rock, gospel, forro, eletronica, mpb, reggae, samba) |
| `!autodj on/off` | dono/mod | liga/desliga o AutoDJ |
| `!like` / `!curtir` | todos | salva a atual nas favoritas |
| `!vol <0-150>` | dono | volume do stream |
| `!help` | todos | lista de comandos |

Busca por nome/artista ou link do YouTube. Música máxima: 15 min.
Fila máxima: 100. Favoritas ficam em `favorites.json`; áudios baixados em
`cache/` (reaproveitados, não baixa de novo).

## Painel HTML + servidor gratuito (22/12/2026)

- `painel.html` — painel em arquivo único (HTML/CSS/JS inline). Abra no
  celular/PC, cole a URL do servidor + seu token (fica salvo no navegador).
  Também é servido pelo próprio bot em `/` e `/painel.html`.
- `DEPLOY-GRATUITO.md` — comparação das opções gratuitas e passo a passo
  do Render free (recomendado p/ testar). Leia antes de publicar.
- `Dockerfile`, `render.yaml`, `requirements.txt` — deploy pronto.
  No servidor, defina `OWNER_TOKEN`/`MOD_TOKEN` (variáveis de ambiente).

## Arquivos

- `bot_muse.py` — servidor completo (stream, fila, comandos, painel)
- `painel.html` — painel HTML puro (arquivo único)
- `DEPLOY-GRATUITO.md` — guia de servidor gratuito + limites
- `Dockerfile` / `render.yaml` / `requirements.txt` — deploy
- `start.sh` — inicia o bot
- `config.json` — porta, tokens, gênero/volume iniciais
- `favorites.json` — favoritas da room
- `cache/` — áudios baixados
- `.venv/` — Python local com yt-dlp
- `especificacao-bot-muse.md` — especificação aprovada
