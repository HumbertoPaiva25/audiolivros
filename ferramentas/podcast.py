#!/usr/bin/env python3
"""
podcast.py — transforma um audiolivro .m4b (com capítulos) num podcast particular.

Divide o livro em episódios de ~30 min (sem cortar capítulos), gera MP3, capa e o feed RSS.
O feed segue o formato "serial" do Apple Podcasts: os episódios aparecem do primeiro ao último.

Uso:
    python3 podcast.py "Dom Casmurro.m4b" --id dom-casmurro \
        --base-audio https://github.com/USUARIO/audiolivros/releases/download/dom-casmurro \
        --base-site https://usuario.github.io/audiolivros --saida publicar/
"""
import argparse, json, os, subprocess, textwrap
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape

def ffprobe(path):
    out = subprocess.check_output(["ffprobe", "-v", "error", "-print_format", "json", "-show_chapters", "-show_format", path])
    return json.loads(out)

def capa(titulo, autor, destino):
    from PIL import Image, ImageDraw, ImageFont
    W = 1600; img = Image.new("RGB", (W, W), "#14171c"); d = ImageDraw.Draw(img)
    for y in range(W):                                     # luz âmbar de painel, vinda de cima
        a = max(0, 1 - y / (W * 0.75)); d.line([(0, y), (W, y)], fill=(int(20 + 40 * a), int(23 + 28 * a), int(28 + 4 * a)))
    serif = "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf"; sans = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    f1 = ImageFont.truetype(serif, 150 if len(titulo) < 16 else 110); f2 = ImageFont.truetype(sans, 70); f3 = ImageFont.truetype(sans, 52)
    linhas = textwrap.wrap(titulo, 14 if len(titulo) < 16 else 20); y = 520
    for l in linhas:
        w = d.textlength(l, font=f1); d.text(((W - w) / 2, y), l, font=f1, fill="#ffb547"); y += f1.size + 30
    w = d.textlength(autor, font=f2); d.text(((W - w) / 2, y + 40), autor, font=f2, fill="#f5e6c8")
    t = "audiolivro"; w = d.textlength(t, font=f3); d.text(((W - w) / 2, W - 200), t, font=f3, fill="#9aa1ad")
    d.rounded_rectangle([W / 2 - 160, 300, W / 2 + 160, 316], 8, fill="#ffb547")
    img.save(destino, quality=90)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("m4b"); ap.add_argument("--id", required=True)
    ap.add_argument("--base-audio", required=True); ap.add_argument("--base-site", required=True)
    ap.add_argument("--saida", default="publicar"); ap.add_argument("--minutos", type=float, default=30)
    a = ap.parse_args()
    info = ffprobe(a.m4b); tags = {k.lower(): v for k, v in info["format"].get("tags", {}).items()}
    titulo = tags.get("title", a.id); autor = tags.get("artist", "")
    caps = [(float(c["start_time"]), float(c["end_time"]), c.get("tags", {}).get("title", "")) for c in info["chapters"]]
    eps, atual = [], []
    for c in caps:
        atual.append(c)
        if atual[-1][1] - atual[0][0] >= a.minutos * 60: eps.append(atual); atual = []
    if atual:
        if eps and atual[-1][1] - atual[0][0] < a.minutos * 20: eps[-1] += atual
        else: eps.append(atual)
    pasta_audio = os.path.join(a.saida, "audio", a.id); os.makedirs(pasta_audio, exist_ok=True)
    os.makedirs(os.path.join(a.saida, a.id), exist_ok=True)
    capa(titulo, autor, os.path.join(a.saida, a.id, "capa.jpg"))
    itens = []; base = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    for n, ep in enumerate(eps, 1):
        ini, fim = ep[0][0], ep[-1][1]; nome = f"{a.id}-{n:02d}.mp3"; dest = os.path.join(pasta_audio, nome)
        meta = os.path.join(pasta_audio, f"meta{n}.txt")
        with open(meta, "w", encoding="utf-8") as M:            # capítulos dentro do episódio (ID3 CHAP)
            M.write(f";FFMETADATA1\ntitle={titulo} — Parte {n}\nartist={autor}\nalbum={titulo}\n")
            for s, e, t in ep:
                M.write(f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={int((s-ini)*1000)}\nEND={int((e-ini)*1000)}\ntitle={t}\n")
        if not os.path.exists(dest):
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{ini:.3f}", "-to", f"{fim:.3f}", "-i", a.m4b, "-i", meta,
                            "-map", "0:a", "-map_metadata", "1", "-ac", "1", "-ar", "24000", "-c:a", "libmp3lame", "-b:a", "56k",
                            "-id3v2_version", "3", dest], check=True)
        os.remove(meta)
        primeiro = ep[0][2].split(".")[0]; ultimo = ep[-1][2].split(".")[0]
        faixa = primeiro if primeiro == ultimo else f"{primeiro} a {ultimo.replace('Capítulo ', '')}"
        sub = "; ".join(t for _, _, t in ep)
        dur = int(fim - ini)
        itens.append(f"""    <item>
      <title>{escape(f"Parte {n} · {faixa}")}</title>
      <description>{escape(sub)}</description>
      <itunes:episode>{n}</itunes:episode>
      <itunes:episodeType>full</itunes:episodeType>
      <guid isPermaLink="false">{escape(a.id)}-{n}</guid>
      <pubDate>{(base + timedelta(minutes=n)).strftime('%a, %d %b %Y %H:%M:%S +0000')}</pubDate>
      <enclosure url="{escape(a.base_audio.rstrip('/') + '/' + nome)}" length="{os.path.getsize(dest)}" type="audio/mpeg"/>
      <itunes:duration>{dur}</itunes:duration>
    </item>""")
        print(f"Parte {n}: {faixa} ({dur // 60} min)")
    site = a.base_site.rstrip("/")
    feed = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" xmlns:atom="http://www.w3.org/2005/Atom">
  <channel>
    <title>{escape(titulo)}</title>
    <link>{escape(site)}/</link>
    <atom:link href="{escape(site)}/{escape(a.id)}/feed.xml" rel="self" type="application/rss+xml"/>
    <language>pt-br</language>
    <description>{escape(f"{titulo}, de {autor}. Audiolivro narrado por voz sintética, a partir de uma obra em domínio público.")}</description>
    <itunes:author>{escape(autor)}</itunes:author>
    <itunes:type>serial</itunes:type>
    <itunes:block>Yes</itunes:block>
    <itunes:explicit>false</itunes:explicit>
    <itunes:image href="{escape(site)}/{escape(a.id)}/capa.jpg"/>
    <itunes:category text="Arts"><itunes:category text="Books"/></itunes:category>
{chr(10).join(itens)}
  </channel>
</rss>
"""
    open(os.path.join(a.saida, a.id, "feed.xml"), "w", encoding="utf-8").write(feed)
    print(f"Feed: {site}/{a.id}/feed.xml")

if __name__ == "__main__":
    main()
