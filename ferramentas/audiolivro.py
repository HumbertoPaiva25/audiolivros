#!/usr/bin/env python3
"""
audiolivro.py — transforma um ePub ou TXT em audiobook narrado (.m4b com capítulos).

- Narrador com uma voz, falas de homens com voz masculina e de mulheres com voz feminina.
- Detecta diálogos no padrão brasileiro (travessão: "— Vamos? — perguntou ela.").
- Gera um .m4b que toca no BookPlayer ou no Apple Books (iPhone, CarPlay, Bluetooth),
  com capítulos, velocidade ajustável e retomada de onde parou.

Uso:
    pip install edge-tts           (e ter o ffmpeg instalado)
    python3 audiolivro.py livro.epub
    python3 audiolivro.py livro.epub --personagens "Capitu=F,Escobar=M" --velocidade +5%

Use só livros que você tem o direito de usar: domínio público (Gutenberg, Domínio Público,
Wikisource) ou ePubs sem DRM que você comprou, para uso pessoal.
"""
import argparse, asyncio, hashlib, html, json, os, re, shutil, subprocess, sys, tempfile, unicodedata, zipfile
from html.parser import HTMLParser
from posixpath import dirname, join, normpath

# ---------------------------------------------------------------- vozes
VOZES = {
    "narrador": "pt-BR-FranciscaNeural",
    "M": "pt-BR-AntonioNeural",
    "F": "pt-BR-ThalitaMultilingualNeural",
}

# ---------------------------------------------------------------- leitura do livro
class _Texto(HTMLParser):
    BLOCOS = {"p", "div", "li", "blockquote", "br", "tr", "section"}
    TIT = {"h1", "h2", "h3", "h4", "h5", "h6"}
    def __init__(self):
        super().__init__(); self.partes = []; self.pular = 0; self._h = None
    def handle_starttag(self, tag, a):
        if tag in ("script", "style", "nav"): self.pular += 1
        if tag in self.BLOCOS: self.partes.append("\n\n")
        if tag in self.TIT: self._h = []
    def handle_endtag(self, tag):
        if tag in ("script", "style", "nav"): self.pular = max(0, self.pular - 1)
        if tag in self.BLOCOS: self.partes.append("\n\n")
        if tag in self.TIT and self._h is not None:
            t = " ".join("".join(self._h).split())
            if t: self.partes.append(f"\n\n\x01{t}\x02\n\n")
            self._h = None
    def handle_data(self, d):
        if self.pular: return
        if self._h is not None: self._h.append(d)
        else: self.partes.append(d)

def html_para_texto(s):
    p = _Texto(); p.feed(s); return "".join(p.partes)

def _romano(r):
    v = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}; n = 0
    for a, b in zip(r, r[1:] + " "): n += -v[a] if b in v and v[b] > v[a] else v[a]
    return str(n)

def separar_capitulos(texto):
    """Corta o texto nos títulos marcados. Títulos colados (ex.: 'LXXXIX' + 'A recusa.') viram um só."""
    m = re.search(r"\*\*\* ?START OF[^\n]*", texto)
    if m: texto = texto[m.end():]
    m = re.search(r"\*\*\* ?END OF", texto)
    if m: texto = texto[:m.start()]
    pedacos = re.split(r"\x01(.*?)\x02", texto)
    caps = [["Início", pedacos[0]]]
    for i in range(1, len(pedacos), 2):
        t, corpo = pedacos[i].strip(), pedacos[i + 1]
        if len(caps) > 1 and not caps[-1][1].strip():     # título logo após outro título
            caps[-1] = [caps[-1][0].rstrip(".") + ". " + t, corpo]
        else:
            caps.append([t, corpo])
    out = []
    for nome, corpo in caps:
        nome = re.sub(r"^(?:CAP[IÍ]TULO\s+)?([IVXLCDM]+)\b\.?", lambda m: "Capítulo " + _romano(m.group(1)) + ".", nome.strip())
        if re.search(r"\b(?:[IÍ]NDICE|SUM[AÁ]RIO)\b", nome, re.I): continue
        if len(corpo.split()) >= 15: out.append((nome, corpo))
        elif out: out[-1] = (out[-1][0], out[-1][1] + "\n\n" + corpo)
    return out

def ler_epub(caminho):
    z = zipfile.ZipFile(caminho)
    cont = z.read("META-INF/container.xml").decode("utf-8", "ignore")
    opf_path = re.search(r'full-path="([^"]+)"', cont).group(1)
    opf = z.read(opf_path).decode("utf-8", "ignore")
    base = dirname(opf_path)
    tit = re.search(r"<dc:title[^>]*>(.*?)</dc:title>", opf, re.S)
    aut = re.search(r"<dc:creator[^>]*>(.*?)</dc:creator>", opf, re.S)
    man = {}
    for item in re.findall(r"<item\b[^>]*>", opf):
        i = re.search(r'\bid="([^"]+)"', item); h = re.search(r'\bhref="([^"]+)"', item)
        if i and h: man[i.group(1)] = h.group(1)
    tudo = []
    for idref in re.findall(r'<itemref\b[^>]*\bidref="([^"]+)"', opf):
        href = man.get(idref)
        if not href: continue
        nome = normpath(join(base, html.unescape(href.split("#")[0])))
        try: tudo.append(html_para_texto(z.read(nome).decode("utf-8", "ignore")))
        except KeyError: continue
    capitulos = separar_capitulos("\n\n".join(tudo))
    limpa = lambda m: html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else ""
    return limpa(tit) or os.path.basename(caminho), limpa(aut), capitulos

def ler_txt(caminho):
    t = open(caminho, encoding="utf-8", errors="ignore").read()
    # corta o cabeçalho e o rodapé de licença do Projeto Gutenberg, se houver
    m = re.search(r"\*\*\* ?START OF.*?\*\*\*(.*)\*\*\* ?END OF", t, re.S)
    if m: t = m.group(1)
    t = "\n" + t
    partes = re.split(r"\n\s*(CAP[IÍ]TULO\s+[^\n]+|[IVXLC]+\.?\s*\n)", t)
    caps = []
    if len(partes) > 2:
        if partes[0].strip(): caps.append(("Início", partes[0]))
        for i in range(1, len(partes) - 1, 2):
            nome = " ".join(partes[i].split()); caps.append((nome, partes[i + 1]))
    else:
        caps = [("Livro", t)]
    return os.path.splitext(os.path.basename(caminho))[0], "", caps

# ---------------------------------------------------------------- quem está falando
TRAV = r"[—–]|-{1,2}(?=\s)"
VERBOS = (r"diss|acc?rescent|acc?udi|volveu|volv|conclu|chamou|teimou|ponderou|gemeu|soluç|ajunt|"
          r"respond|pergunt|exclam|grit|murmur|sussurr|retruc|replic|acrescent|"
          r"continu|explic|insist|concord|falou|fal|tornou|torn|bradou|brad|atalh|suspir|"
          r"observ|declar|interromp|prossegu|emend|redargu|clam|ped|repet|confess|lembr")
FEM = {"ela", "ella", "a", "minha", "uma", "senhora", "moça", "mulher", "menina", "rainha", "mãe", "tia",
       "avó", "irmã", "filha", "dona", "d.", "viúva", "baronesa", "condessa", "esposa", "prima"}
MAS = {"ele", "elle", "o", "meu", "um", "senhor", "moço", "homem", "menino", "rei", "pai", "tio",
       "avô", "irmão", "filho", "padre", "doutor", "dr.", "barão", "conde", "marido", "primo", "seu"}

def _sem_acento(s):
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")

class Elenco:
    """Guarda o gênero de cada personagem conforme o livro vai revelando."""
    def __init__(self, fixos, eu="M"):
        self.eu = eu
        self.g = {_sem_acento(k).lower(): v for k, v in fixos.items()}
    def genero_da_fala(self, rubrica):
        """rubrica = o trecho de narração colado à fala, ex.: 'disse Capitu, rindo'."""
        r = rubrica.strip()
        m = re.search(rf"\b(?:{VERBOS})[\w-]*\s+(\S+)(?:\s+(\S+))?", r, re.I)
        if not m:
            m2 = re.search(r"\b(ela|ele|ella|elle)\b", r, re.I)
            return ("F" if m2.group(1).lower() in ("ela", "ella") else "M") if m2 else None
        w1 = m.group(1).strip(",.;:!?").lower(); w2 = (m.group(2) or "").strip(",.;:!?")
        if w1 == "eu": return self.eu
        if w1 in FEM or w1 in MAS:
            gen = "F" if w1 in FEM else "M"
            if w2 and w2[:1].isupper(): self.g.setdefault(_sem_acento(w2).lower(), gen)
            elif w2.lower() in FEM | MAS: gen = "F" if w2.lower() in FEM else "M"
            return gen
        if m.group(1)[:1].isupper():                       # um nome próprio
            chave = _sem_acento(w1)
            if chave in self.g: return self.g[chave]
            return "F" if chave.endswith("a") else "M"            # palpite; corrija com --personagens
        return None

RUBRICA = re.compile(rf"(?:(?<=[,;])|(?<=[!?…]))\s+((?:{VERBOS})[\w-]*\s+[^;.!?]*?(?:[;.](?=\s|$)|$))", re.I)

def partir_rubrica(fala):
    """'Continue, disse eu accordando.' -> ['Continue,', 'disse eu accordando.']"""
    m = RUBRICA.search(fala)
    if not m: return [fala]
    resto = fala[m.end():].strip()
    return [fala[:m.start()].strip(), m.group(1).strip()] + (partir_rubrica(resto) if resto else [])

def segmentar(texto, elenco):
    """Devolve [(papel, texto)] onde papel é 'narrador', 'M' ou 'F'."""
    out = []; ultimos = []                                 # gêneros das últimas falas da conversa
    for par in re.split(r"\n\s*\n", texto.replace("\r", "")):
        par = " ".join(par.split())
        if not par: continue
        if not re.match(rf"^({TRAV})\s*", par):
            out.append(("narrador", par))
            if len(par) > 300: ultimos = []                 # conversa acabou
            continue
        corpo = re.sub(rf"^({TRAV})\s*", "", par)
        pedacos = []                                       # fala, rubrica, fala, rubrica...
        for i, p in enumerate(re.split(rf"\s+(?:{TRAV})\s+", corpo)):
            if i % 2 == 1: pedacos.append(p); continue
            pedacos.extend(partir_rubrica(p)) if not pedacos or len(pedacos) % 2 == 0 else pedacos.extend([""] + partir_rubrica(p))
        falas = pedacos[0::2]; rubricas = pedacos[1::2]
        gen = None
        for rb in rubricas:
            gen = elenco.genero_da_fala(rb)
            if gen: break
        if gen is None:                                    # sem pista: alterna com quem falou antes
            gen = ultimos[-2] if len(ultimos) >= 2 else (("F" if ultimos[-1] == "M" else "M") if ultimos else "M")
        ultimos.append(gen); ultimos = ultimos[-4:]
        for i, p in enumerate(pedacos):
            p = p.strip()
            if p: out.append((gen if i % 2 == 0 else "narrador", p))
    # junta trechos seguidos da mesma voz (menos chamadas e entonação mais natural)
    juntos = []
    for papel, t in out:
        if juntos and juntos[-1][0] == papel and len(juntos[-1][1]) + len(t) < 1500:
            juntos[-1] = (papel, juntos[-1][1] + "\n" + t)
        else:
            juntos.append((papel, t))
    return juntos

# ---------------------------------------------------------------- síntese
def ff(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)

async def sintetizar(texto, voz, destino, taxa, teste):
    if teste:                                              # sem internet: um tom com a duração da fala
        dur = max(0.4, len(texto) / 15)
        await asyncio.to_thread(ff, "-f", "lavfi", "-i", f"sine=frequency={'220' if 'Antonio' in voz else '330'}:duration={dur:.2f}",
                                "-ac", "1", "-ar", "24000", "-b:a", "48k", destino)
        return
    import edge_tts
    for tentativa in range(4):
        try:
            await edge_tts.Communicate(texto, voz, rate=taxa, proxy=os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")).save(destino); return
        except Exception as e:
            if tentativa == 3: raise
            await asyncio.sleep(2 + tentativa * 3)

async def gerar(args):
    if not shutil.which("ffmpeg"): sys.exit("Instale o ffmpeg primeiro (brew install ffmpeg / winget install ffmpeg).")
    ext = args.livro.lower().rsplit(".", 1)[-1]
    titulo, autor, caps = ler_epub(args.livro) if ext == "epub" else ler_txt(args.livro)
    if args.capitulos:
        a, _, b = args.capitulos.partition("-"); caps = caps[int(a) - 1:int(b or a)]
    if not caps: sys.exit("Não achei texto nesse arquivo. Ele pode ter DRM.")
    fixos = dict(p.split("=") for p in args.personagens.split(",") if "=" in p) if args.personagens else {}
    elenco = Elenco({k.strip(): v.strip().upper()[:1] for k, v in fixos.items()}, args.eu)
    vozes = dict(VOZES)
    if args.narrador: vozes["narrador"] = args.narrador
    if args.voz_m: vozes["M"] = args.voz_m
    if args.voz_f: vozes["F"] = args.voz_f

    cache = os.path.join(args.pasta_cache, hashlib.md5(open(args.livro, "rb").read()).hexdigest()[:10])
    os.makedirs(cache, exist_ok=True)
    sil = os.path.join(cache, "pausa.mp3")
    if not os.path.exists(sil):
        ff("-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", "0.45", "-b:a", "48k", sil)

    sem = asyncio.Semaphore(args.paralelo)
    total = sum(1 + len(segmentar(t, Elenco(elenco.g, args.eu))) for _, t in caps); feitos = 0
    print(f"“{titulo}” — {len(caps)} capítulos, {total} trechos de voz.")
    arquivos_cap = []
    for n, (nome, texto) in enumerate(caps, 1):
        segs = [("narrador", nome)] + segmentar(texto, elenco)
        saidas = []
        async def um(i, papel, t):
            nonlocal feitos
            f = os.path.join(cache, f"c{n:03d}_{i:05d}.mp3")
            if not os.path.exists(f) or os.path.getsize(f) == 0:
                async with sem: await sintetizar(t, vozes[papel], f, args.velocidade, args.teste)
            feitos += 1
            print(f"\r  {feitos}/{total} trechos ({feitos*100//total}%)", end="", flush=True)
            return f
        saidas = await asyncio.gather(*(um(i, p, t) for i, (p, t) in enumerate(segs)))
        lista = os.path.join(cache, f"c{n:03d}.txt")
        with open(lista, "w") as L:
            for f in saidas: L.write(f"file '{f}'\nfile '{sil}'\n")
        cap_mp3 = os.path.join(cache, f"cap{n:03d}.mp3")
        ff("-f", "concat", "-safe", "0", "-i", lista, "-ac", "1", "-ar", "24000", "-c:a", "libmp3lame", "-b:a", "64k", cap_mp3)
        arquivos_cap.append((nome, cap_mp3))
    print()

    # junta tudo num .m4b com marcadores de capítulo
    durs = [float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                           "-of", "csv=p=0", f]).decode().strip()) for _, f in arquivos_cap]
    meta = os.path.join(cache, "capitulos.txt"); t0 = 0
    with open(meta, "w", encoding="utf-8") as M:
        esc = lambda s: re.sub(r"([=;#\\\n])", r"\\\1", s)
        M.write(f";FFMETADATA1\ntitle={esc(titulo)}\nartist={esc(autor)}\nalbum={esc(titulo)}\ngenre=Audiobook\n")
        for (nome, _), d in zip(arquivos_cap, durs):
            M.write(f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={int(t0*1000)}\nEND={int((t0+d)*1000)}\ntitle={esc(nome)}\n"); t0 += d
    todos = os.path.join(cache, "todos.txt")
    with open(todos, "w") as L:
        for _, f in arquivos_cap: L.write(f"file '{f}'\n")
    seguro = re.sub(r'[\\/:*?"<>|]', "", titulo).strip() or "audiolivro"
    saida = os.path.join(args.saida, f"{seguro}.m4b")
    ff("-f", "concat", "-safe", "0", "-i", todos, "-i", meta, "-map_metadata", "1", "-map", "0:a",
       "-c:a", "aac", "-b:a", "64k", "-movflags", "+faststart", saida)
    h = t0 / 3600
    print(f"Pronto: {saida}  ({int(h)} h {int((h % 1) * 60)} min)")

def main():
    ap = argparse.ArgumentParser(description="Transforma ePub/TXT em audiobook .m4b com vozes por personagem.")
    ap.add_argument("livro")
    ap.add_argument("--saida", default=".")
    ap.add_argument("--personagens", help='gênero fixo de personagens, ex.: "Capitu=F,Bentinho=M"')
    ap.add_argument("--velocidade", default="+0%", help="ex.: +10%%, -5%%")
    ap.add_argument("--narrador"); ap.add_argument("--voz-m", dest="voz_m"); ap.add_argument("--voz-f", dest="voz_f")
    ap.add_argument("--capitulos", help='só alguns capítulos, ex.: "1-3"')
    ap.add_argument("--eu", default="M", help="gênero de quem narra em primeira pessoa (M ou F)")
    ap.add_argument("--paralelo", type=int, default=4)
    ap.add_argument("--pasta-cache", default=os.path.join(tempfile.gettempdir(), "audiolivro-cache"))
    ap.add_argument("--teste", action="store_true", help="gera tons no lugar da voz, para testar sem internet")
    ap.add_argument("--mostrar-vozes", action="store_true", help="só mostra quem fala cada trecho, sem gerar áudio")
    a = ap.parse_args()
    if a.mostrar_vozes:
        ext = a.livro.lower().rsplit(".", 1)[-1]
        _, _, caps = ler_epub(a.livro) if ext == "epub" else ler_txt(a.livro)
        fx = dict(p.split("=") for p in a.personagens.split(",") if "=" in p) if a.personagens else {}
        el = Elenco({k.strip(): v.strip().upper()[:1] for k, v in fx.items()}, a.eu)
        for nome, t in caps[:6]:
            print(f"\n=== {nome}")
            for p, s in segmentar(t, el)[:40]: print(f"[{p:8}] {s[:110]}")
        return
    asyncio.run(gerar(a))

if __name__ == "__main__":
    main()
