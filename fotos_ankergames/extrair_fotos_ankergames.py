import os
import re
import sys
import json
import time
from urllib.parse import urljoin, urlparse, quote_plus
import firebase_admin
from firebase_admin import credentials, db
from playwright.sync_api import sync_playwright

try:
    from playwright_stealth import stealth_sync
except ImportError:
    stealth_sync = None

FIREBASE_DB_URL = (
    os.environ.get("FIREBASE_DB_URL")
    or "https://k404repacks-pc-default-rtdb.firebaseio.com"
).rstrip("/")
FIREBASE_CREDENTIALS_JSON = os.environ.get("FIREBASE_CREDENTIALS_JSON")
FORCE_UPDATE = os.environ.get("FORCE_UPDATE", "").strip().lower() in ("1", "true", "yes")
HEADLESS_MODE = os.environ.get("HEADLESS", "false").strip().lower() not in ("0", "false", "no")
DEBUG_MODE = os.environ.get("DEBUG", "1").strip().lower() not in ("0", "false", "no")

PASTA_BASE = os.path.dirname(os.path.abspath(__file__))
ARQUIVO_URLS_EXTRAS = os.path.join(PASTA_BASE, "urls_extras.txt")

ANKER_BASE_URL = "https://ankergames.net"
GAMEDRIVE_BASE_URL = "https://gamedrive.org"
GAMEPCFULL_BASE_URL = "https://gamepcfull.com"

MAX_SCRN_GAMEPCFULL = 4
MAX_SCRN_ANKER = 2

PALAVRAS_IGNORADAS_MATCH = {
    "free", "download", "full", "game", "pc", "edition", "limited", "deluxe", "ultimate",
    "repak", "repack", "elamigos", "rune", "goldberg", "fitgirl", "dodi", "the", "of", "and"
}

TERMOS_IMAGEM_LIXO = (
    "logo",
    "favicon",
    "avatar",
    "icon",
    "flag",
    "sprite",
    "banner-ad",
    "ads",
    "gravatar",
    "pixel.wp.com",
    "data:image",
    "i.cybar.to",
    "join.png",
    "join-our",
    "discord",
    "telegram",
    "support",
    "request",
)


def dbg(msg):
    if DEBUG_MODE:
        print(f"   [DEBUG] {msg}", flush=True)


def parsear_proxy_unico(valor_bruto):
    bruto = (valor_bruto or "").strip()
    if not bruto:
        return None
    if "://" in bruto:
        parsed = urlparse(bruto)
        if not parsed.hostname or not parsed.port:
            return None
        cfg = {"server": f"{parsed.scheme or 'http'}://{parsed.hostname}:{parsed.port}"}
        if parsed.username:
            cfg["username"] = parsed.username
        if parsed.password:
            cfg["password"] = parsed.password
        return cfg
    partes = bruto.split(":")
    if len(partes) == 4:
        host, port, user, password = partes
        return {
            "server": f"http://{host.strip()}:{port.strip()}",
            "username": user.strip(),
            "password": password.strip(),
        }
    if len(partes) == 2:
        host, port = partes
        return {"server": f"http://{host.strip()}:{port.strip()}"}
    return None


def listar_proxies():
    raw_env = (os.environ.get("PROXY_SERVER") or os.environ.get("PROXY_RAW") or "").strip()
    configs = []
    if raw_env:
        for linha in re.split(r"[\r\n,]+", raw_env):
            cfg = parsear_proxy_unico(linha.strip())
            if cfg and cfg not in configs:
                configs.append(cfg)
    return configs


PROXIES_DISPONIVEIS = listar_proxies()


def obter_ref_firebase(caminho=""):
    if not FIREBASE_CREDENTIALS_JSON:
        raise RuntimeError("FIREBASE_CREDENTIALS_JSON não configurado.")
    if not firebase_admin._apps:
        info = json.loads(FIREBASE_CREDENTIALS_JSON)
        cred = credentials.Certificate(info)
        firebase_admin.initialize_app(cred, {"databaseURL": FIREBASE_DB_URL})
    destino = f"jogos/{caminho.strip('/')}" if caminho else "jogos"
    return db.reference(destino)


def carregar_urls_extras():
    mapa = {}
    if not os.path.exists(ARQUIVO_URLS_EXTRAS):
        return mapa
    try:
        with open(ARQUIVO_URLS_EXTRAS, "r", encoding="utf-8") as f:
            for linha in f:
                s = linha.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                chave, resto = s.split("=", 1)
                id_k = chave.strip().lower()
                partes = [p.strip() for p in resto.split("|")]
                u_anker = ""
                u_gdrive = ""
                u_gpc = ""
                for p in partes:
                    low = p.lower()
                    if "ankergames.net" in low and not u_anker:
                        u_anker = p
                    elif "gamedrive.org" in low and not u_gdrive:
                        u_gdrive = p
                    elif "gamepcfull.com" in low and not u_gpc:
                        u_gpc = p
                if id_k and (u_anker or u_gdrive or u_gpc):
                    mapa[id_k] = {
                        "anker": u_anker,
                        "gamedrive": u_gdrive,
                        "gamepcfull": u_gpc,
                    }
    except Exception as e:
        dbg(f"Aviso ao ler urls_extras.txt: {e}")
    return mapa


def limpar_nome_busca(id_jogo, nome_jogo=""):
    fonte = (nome_jogo or "").strip()
    if fonte:
        fonte = re.split(r"[/\[\(]", fonte)[0].strip()
    else:
        fonte = (id_jogo or "").replace("-", " ").strip()

    fonte = re.sub(
        r"\b(?:free\s*download|download\s*free|full\s*game|pc\s*game|limited\s*edition|deluxe\s*edition|ultimate\s*edition|elamigos|rune|goldberg|fitgirl|dodi|repack)\b.*$",
        "",
        fonte,
        flags=re.IGNORECASE,
    ).strip()

    fonte = re.sub(r"\b\d+[a-z]{1,2}\b$", "", fonte, flags=re.IGNORECASE).strip()
    fonte = re.sub(r"\s+", " ", fonte).strip(" -|–—")
    return fonte or (id_jogo or "").replace("-", " ").strip()


def limpar_url_imagem(src, base):
    u = (src or "").strip()
    if not u or u.startswith("data:image"):
        return ""
    if u.startswith("//"):
        u = "https:" + u
    elif u.startswith("/"):
        u = urljoin(base, u)
    elif not u.startswith(("http://", "https://")):
        u = urljoin(base.rstrip("/") + "/", u)
    low = u.lower()
    if any(bad in low for bad in TERMOS_IMAGEM_LIXO):
        return ""
    if low.endswith((".svg", ".ico", ".gif")):
        return ""
    return u


def palavras_chave_jogo(id_jogo, nome_jogo):
    limpo = limpar_nome_busca(id_jogo, nome_jogo).lower()
    tokens = re.findall(r"[a-z0-9]{2,}", limpo)
    relevantes = []
    for t in tokens:
        if t in PALAVRAS_IGNORADAS_MATCH:
            continue
        if re.fullmatch(r"\d+[a-z]{1,2}", t):
            continue
        if t not in relevantes:
            relevantes.append(t)
    return relevantes


def pagina_corresponde_ao_jogo(titulo_aba, h1_txt, url_atual, id_jogo, nome_jogo):
    chaves = palavras_chave_jogo(id_jogo, nome_jogo)
    if not chaves:
        return False
    alvo_txt = f"{titulo_aba or ''} {h1_txt or ''} {url_atual or ''}".lower()
    alvo_limpo = re.sub(r"[^a-z0-9]+", " ", alvo_txt)

    numeros = [c for c in chaves if c.isdigit()]
    palavras = [c for c in chaves if not c.isdigit()]

    if numeros and not any(re.search(rf"\b{re.escape(n)}\b", alvo_limpo) for n in numeros):
        return False

    if palavras:
        matches = sum(1 for p in palavras if re.search(rf"\b{re.escape(p)}\b", alvo_limpo))
        necessario = 1 if len(palavras) == 1 else min(2, len(palavras))
        return matches >= necessario

    return True


def aguardar_bloqueio_se_houver(page, max_seg=30):
    prazo = time.time() + max_seg
    while time.time() < prazo:
        try:
            tit = (page.title() or "").lower()
            corpo = (page.inner_text("body") or "").lower()
            if not ("just a moment" in tit or "um momento" in tit or "verifying" in corpo):
                return True
        except Exception:
            pass
        page.wait_for_timeout(1000)
    return False


def rolar_pagina_inteira(page):
    try:
        altura_total = page.evaluate("() => document.body.scrollHeight") or 2000
        passos = max(8, min(28, altura_total // 450))
        for i in range(1, passos + 1):
            y = int((altura_total * i) / passos)
            page.evaluate(f"() => window.scrollTo(0, {y})")
            page.wait_for_timeout(250)
        page.evaluate("() => window.scrollTo(0, 0)")
        page.wait_for_timeout(800)
    except Exception:
        pass


def criar_contexto_padrao(browser):
    return browser.new_context(
        user_agent=(
            "Mozilla/5.0 (X11; Linux x86_64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/130.0.0.0 Safari/537.36"
        ),
        viewport={"width": 1366, "height": 768},
        locale="pt-PT",
        timezone_id="Africa/Maputo",
    )


def gerar_variacoes_slug(id_jogo, nome_jogo=""):
    nome_limpo = limpar_nome_busca(id_jogo, nome_jogo).lower()
    slug_limpo = re.sub(r"[^a-z0-9]+", "-", nome_limpo).strip("-")
    slug_id = re.sub(r"[^a-z0-9-]+", "-", (id_jogo or "").strip().lower()).strip("-")

    candidatos = []
    for s in (slug_limpo, slug_id):
        s_norm = re.sub(r"-{2,}", "-", (s or "").strip("-"))
        if s_norm and s_norm not in candidatos:
            candidatos.append(s_norm)
    return candidatos


def buscar_por_url_ou_ui(page, base_url, id_jogo, nome_jogo, rotas_busca, seletor_links, ignora_genre=False):
    termo = limpar_nome_busca(id_jogo, nome_jogo)
    if not termo:
        return ""

    for rota_tpl in rotas_busca:
        try:
            url_r = rota_tpl.format(q=quote_plus(termo))
            dbg(f"Pesquisando '{termo}' via URL: {url_r}")
            page.goto(url_r, wait_until="domcontentloaded", timeout=60000)
            aguardar_bloqueio_se_houver(page)
            page.wait_for_timeout(1200)

            links = page.locator(seletor_links)
            for i in range(min(links.count(), 12)):
                el = links.nth(i)
                href = el.get_attribute("href") or ""
                txt = el.inner_text() or ""
                if href and pagina_corresponde_ao_jogo(txt, txt, href, id_jogo, nome_jogo):
                    return urljoin(base_url, href)
        except Exception:
            pass

    try:
        dbg(f"Abrindo {base_url} para pesquisar apenas '{termo}'...")
        page.goto(base_url, wait_until="domcontentloaded", timeout=60000)
        aguardar_bloqueio_se_houver(page)
        page.wait_for_timeout(1000)

        botoes_topo = page.locator("header button, nav button")
        for idx_b in range(min(botoes_topo.count(), 6)):
            try:
                b = botoes_topo.nth(idx_b)
                if b.is_visible():
                    b.click(timeout=1500)
                    page.wait_for_timeout(400)
                    break
            except Exception:
                continue

        inputs = page.locator("input:visible")
        for idx in range(inputs.count()):
            inp = inputs.nth(idx)
            ph = (inp.get_attribute("placeholder") or "").lower()
            al = (inp.get_attribute("aria-label") or "").lower()
            if ignora_genre and ("genre" in ph or "genre" in al):
                continue
            try:
                inp.click(timeout=2000)
                inp.fill(termo)
                page.wait_for_timeout(1200)

                links = page.locator(f"{seletor_links}:visible")
                for i in range(min(links.count(), 12)):
                    el = links.nth(i)
                    href = el.get_attribute("href") or ""
                    txt = el.inner_text() or ""
                    if href and pagina_corresponde_ao_jogo(txt, txt, href, id_jogo, nome_jogo):
                        return urljoin(base_url, href)

                inp.press("Enter")
                page.wait_for_timeout(1800)

                links2 = page.locator(seletor_links)
                for i in range(min(links2.count(), 12)):
                    el = links2.nth(i)
                    href = el.get_attribute("href") or ""
                    txt = el.inner_text() or ""
                    if href and pagina_corresponde_ao_jogo(txt, txt, href, id_jogo, nome_jogo):
                        return urljoin(base_url, href)
                break
            except Exception:
                continue
    except Exception as e:
        dbg(f"Aviso na busca em {base_url}: {e}")

    return ""


def _coletar_imagens_dom(page, base_url, modo_fonte="capa"):
    rolar_pagina_inteira(page)

    brutos = page.evaluate(
        """() => {
            const badWords = ['join our groups', 'facing any issue', 'request something', 'discord', 'telegram'];
            const imgs = Array.from(document.querySelectorAll('img')).map(img => {
                const rect = img.getBoundingClientRect();
                const srcset = img.getAttribute('srcset') || img.getAttribute('data-srcset') || '';
                let bestSrcset = '';
                if (srcset) {
                    const parts = srcset.split(',').map(s => s.trim().split(' ')[0]).filter(Boolean);
                    if (parts.length) bestSrcset = parts[parts.length - 1];
                }
                const src = bestSrcset
                    || img.getAttribute('data-original')
                    || img.getAttribute('data-lazy-src')
                    || img.getAttribute('data-src')
                    || img.getAttribute('src')
                    || '';
                const alt = (img.getAttribute('alt') || '').toLowerCase();
                const parentEl = img.closest('section, div, article, figure');
                const parentTxt = (parentEl ? parentEl.innerText : '').toLowerCase();
                const inNavOrFooter = Boolean(img.closest('header, nav, footer, aside, .sidebar, .related-posts'));
                const isSupportBanner = badWords.some(w => alt.includes(w) || parentTxt.includes(w));
                const lowSrc = src.toLowerCase();
                const isWpScreenshot = lowSrc.includes('wp.com') || lowSrc.includes('/wp-content/uploads/') || lowSrc.includes('screenshot');
                return {
                    src,
                    w: img.naturalWidth || rect.width || 0,
                    h: img.naturalHeight || rect.height || 0,
                    inNavOrFooter,
                    isSupportBanner,
                    inGallery: isWpScreenshot || parentTxt.includes('capturas de tela') || parentTxt.includes('screenshots') || parentTxt.includes('galeria')
                };
            });

            const noscriptUrls = [];
            document.querySelectorAll('article noscript, main noscript, .entry-content noscript').forEach(ns => {
                const html = ns.innerHTML || '';
                const matches = html.match(/src=["']([^"']+)["']/gi) || [];
                matches.forEach(m => {
                    const u = m.replace(/^src=["']/i, '').replace(/["']$/, '');
                    if (u) noscriptUrls.push(u);
                });
            });

            const anchorImgs = Array.from(document.querySelectorAll('article a[href], main a[href], .entry-content a[href]'))
                .map(a => a.getAttribute('href') || '')
                .filter(h => /\\.(jpe?g|png|webp)(\\?.*)?$/i.test(h));

            const ogImg = document.querySelector('meta[property="og:image"]');
            const ogUrl = ogImg ? (ogImg.getAttribute('content') || '') : '';
            return { imgs, noscriptUrls, anchorImgs, ogUrl };
        }"""
    ) or {"imgs": [], "noscriptUrls": [], "anchorImgs": [], "ogUrl": ""}

    candidatas = []
    vistas = set()

    og_limpa = limpar_url_imagem(brutos.get("ogUrl") or "", base_url)
    if og_limpa and og_limpa not in vistas:
        vistas.add(og_limpa)
        candidatas.append({"url": og_limpa, "w": 900, "h": 500, "inGallery": False, "isOg": True})

    for item in brutos.get("imgs") or []:
        if item.get("inNavOrFooter") or item.get("isSupportBanner"):
            continue
        u = limpar_url_imagem(item.get("src") or "", base_url)
        if not u or u in vistas:
            continue
        w = int(item.get("w") or 0)
        h = int(item.get("h") or 0)
        if (0 < w < 80) and (0 < h < 60):
            continue
        vistas.add(u)
        candidatas.append(
            {
                "url": u,
                "w": w,
                "h": h,
                "inGallery": bool(item.get("inGallery")),
                "isOg": False,
            }
        )

    for extra_src in (brutos.get("noscriptUrls") or []) + (brutos.get("anchorImgs") or []):
        u = limpar_url_imagem(extra_src, base_url)
        if u and u not in vistas:
            vistas.add(u)
            candidatas.append({"url": u, "w": 800, "h": 450, "inGallery": True, "isOg": False})

    ordenadas = sorted(
        [c for c in candidatas if not c["isOg"]],
        key=lambda x: (1 if x["inGallery"] else 0, (x["w"] or 0) * (x["h"] or 0)),
        reverse=True,
    )

    screenshots = [c["url"] for c in ordenadas]

    foto = ""
    if modo_fonte == "capa_prioritaria":
        for c in candidatas:
            if c["isOg"]:
                foto = c["url"]
                break
        if not foto and ordenadas:
            foto = ordenadas[0]["url"]
    else:
        for c in ordenadas:
            if c["w"] >= 160 and c["h"] >= 90:
                foto = c["url"]
                break
        if not foto and candidatas:
            foto = candidatas[0]["url"]

    return foto, screenshots


def extrair_capa_ankergames(id_jogo, nome_jogo="", url_extra="", headless=False, proxy_cfg=None):
    urls_tentativa = []
    if url_extra:
        urls_tentativa.append(url_extra.strip())
    for slg in gerar_variacoes_slug(id_jogo, nome_jogo):
        u = f"{ANKER_BASE_URL}/game/{slg}/"
        if u not in urls_tentativa:
            urls_tentativa.append(u)

    with sync_playwright() as p:
        launch_kwargs = {
            "headless": headless,
            "args": [
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--window-size=1366,768",
            ],
        }
        if proxy_cfg:
            launch_kwargs["proxy"] = proxy_cfg

        browser = p.chromium.launch(**launch_kwargs)
        context = criar_contexto_padrao(browser)
        page = context.new_page()
        if stealth_sync:
            stealth_sync(page)

        try:
            for idx_u, url_t in enumerate(urls_tentativa):
                dbg(f"[Anker-Capa:{id_jogo}] Tentando {url_t}")
                page.goto(url_t, wait_until="domcontentloaded", timeout=60000)
                aguardar_bloqueio_se_houver(page)

                tit = page.title() or ""
                h1 = page.locator("h1").first.inner_text() if page.locator("h1").count() > 0 else ""
                corpo = (page.inner_text("body") or "").lower()
                if "404" in tit.lower() and ("not found" in corpo or "não encontrada" in corpo):
                    continue

                if idx_u > 0 and not pagina_corresponde_ao_jogo(tit, h1, page.url, id_jogo, nome_jogo):
                    continue

                foto, _ = _coletar_imagens_dom(page, ANKER_BASE_URL, modo_fonte="capa_prioritaria")
                if foto:
                    return foto

            url_match = buscar_por_url_ou_ui(
                page,
                ANKER_BASE_URL,
                id_jogo,
                nome_jogo,
                rotas_busca=[f"{ANKER_BASE_URL}/search?q={{q}}", f"{ANKER_BASE_URL}/games?search={{q}}"],
                seletor_links="a[href*='/game/']",
                ignora_genre=True,
            )
            if url_match:
                dbg(f"[Anker-Capa:{id_jogo}] Entrando no jogo: {url_match}")
                page.goto(url_match, wait_until="domcontentloaded", timeout=60000)
                aguardar_bloqueio_se_houver(page)
                foto, _ = _coletar_imagens_dom(page, ANKER_BASE_URL, modo_fonte="capa_prioritaria")
                if foto:
                    return foto

        except Exception as e:
            print(f"⚠️ [Anker-Capa:{id_jogo}] Erro: {e}", flush=True)
        finally:
            browser.close()

    return ""


def extrair_capa_gamedrive(id_jogo, nome_jogo="", url_extra="", headless=False, proxy_cfg=None):
    urls_tentativa = []
    if url_extra:
        urls_tentativa.append(url_extra.strip())
    for slg in gerar_variacoes_slug(id_jogo, nome_jogo):
        for prefixo in ("/game/", "/"):
            u = f"{GAMEDRIVE_BASE_URL}{prefixo}{slg}/"
            if u not in urls_tentativa:
                urls_tentativa.append(u)

    with sync_playwright() as p:
        launch_kwargs = {
            "headless": headless,
            "args": [
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--window-size=1366,768",
            ],
        }
        if proxy_cfg:
            launch_kwargs["proxy"] = proxy_cfg

        browser = p.chromium.launch(**launch_kwargs)
        context = criar_contexto_padrao(browser)
        page = context.new_page()
        if stealth_sync:
            stealth_sync(page)

        try:
            for idx_u, url_t in enumerate(urls_tentativa):
                dbg(f"[GameDrive-Capa:{id_jogo}] Tentando {url_t}")
                page.goto(url_t, wait_until="domcontentloaded", timeout=60000)
                aguardar_bloqueio_se_houver(page)

                tit = page.title() or ""
                h1 = page.locator("h1").first.inner_text() if page.locator("h1").count() > 0 else ""
                corpo = (page.inner_text("body") or "").lower()
                if "404" in tit.lower() and ("not found" in corpo or "não encontrada" in corpo):
                    continue

                if idx_u > 0 and not pagina_corresponde_ao_jogo(tit, h1, page.url, id_jogo, nome_jogo):
                    continue

                foto, _ = _coletar_imagens_dom(page, GAMEDRIVE_BASE_URL, modo_fonte="capa_prioritaria")
                if foto:
                    return foto

            url_match = buscar_por_url_ou_ui(
                page,
                GAMEDRIVE_BASE_URL,
                id_jogo,
                nome_jogo,
                rotas_busca=[f"{GAMEDRIVE_BASE_URL}/?s={{q}}", f"{GAMEDRIVE_BASE_URL}/search?q={{q}}"],
                seletor_links="a[href*='gamedrive.org/'], a[href*='/game/']",
                ignora_genre=False,
            )
            if url_match:
                dbg(f"[GameDrive-Capa:{id_jogo}] Entrando no jogo: {url_match}")
                page.goto(url_match, wait_until="domcontentloaded", timeout=60000)
                aguardar_bloqueio_se_houver(page)
                foto, _ = _coletar_imagens_dom(page, GAMEDRIVE_BASE_URL, modo_fonte="capa_prioritaria")
                if foto:
                    return foto

        except Exception as e:
            print(f"⚠️ [GameDrive-Capa:{id_jogo}] Erro: {e}", flush=True)
        finally:
            browser.close()

    return ""


def extrair_screens_gamepcfull(id_jogo, nome_jogo="", url_origem="", url_extra="", headless=False, proxy_cfg=None):
    urls_tentativa = []
    for u_cand in (url_extra, url_origem):
        if u_cand and "gamepcfull.com" in u_cand.lower() and u_cand.strip() not in urls_tentativa:
            urls_tentativa.append(u_cand.strip())

    for slg in gerar_variacoes_slug(id_jogo, nome_jogo):
        for suffix in ("", "-elamigos", "-rune", "-goldberg"):
            u = f"{GAMEPCFULL_BASE_URL}/{slg}{suffix}/"
            if u not in urls_tentativa:
                urls_tentativa.append(u)

    with sync_playwright() as p:
        launch_kwargs = {
            "headless": headless,
            "args": [
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--window-size=1366,768",
            ],
        }
        if proxy_cfg:
            launch_kwargs["proxy"] = proxy_cfg

        browser = p.chromium.launch(**launch_kwargs)
        context = criar_contexto_padrao(browser)
        page = context.new_page()
        if stealth_sync:
            stealth_sync(page)

        try:
            for idx_u, url_t in enumerate(urls_tentativa):
                dbg(f"[GamePCFull-Screens:{id_jogo}] Tentando {url_t}")
                page.goto(url_t, wait_until="domcontentloaded", timeout=60000)
                aguardar_bloqueio_se_houver(page)

                tit = page.title() or ""
                h1 = page.locator("h1").first.inner_text() if page.locator("h1").count() > 0 else ""
                corpo = (page.inner_text("body") or "").lower()
                if "page not found" in corpo or ("404" in tit.lower() and "not found" in corpo):
                    continue

                if idx_u > 0 and not pagina_corresponde_ao_jogo(tit, h1, page.url, id_jogo, nome_jogo):
                    continue

                _, screens = _coletar_imagens_dom(page, GAMEPCFULL_BASE_URL, modo_fonte="screens")
                if screens:
                    return screens

            url_match = buscar_por_url_ou_ui(
                page,
                GAMEPCFULL_BASE_URL,
                id_jogo,
                nome_jogo,
                rotas_busca=[f"{GAMEPCFULL_BASE_URL}/?s={{q}}"],
                seletor_links="article a[href*='gamepcfull.com/'], h2 a[href*='gamepcfull.com/'], .entry-title a",
                ignora_genre=False,
            )
            if url_match:
                dbg(f"[GamePCFull-Screens:{id_jogo}] Entrando no jogo: {url_match}")
                page.goto(url_match, wait_until="domcontentloaded", timeout=60000)
                aguardar_bloqueio_se_houver(page)
                _, screens = _coletar_imagens_dom(page, GAMEPCFULL_BASE_URL, modo_fonte="screens")
                if screens:
                    return screens

        except Exception as e:
            print(f"⚠️ [GamePCFull-Screens:{id_jogo}] Erro: {e}", flush=True)
        finally:
            browser.close()

    return []


def combinar_midia_jogos(id_jogo, nome_jogo="", url_origem="", extra_urls=None, headless=False):
    """
    - Capa (foto): prioridade máxima AnkerGames -> fallback GameDrive (só capa).
    - Screenshots (screenshots): GamePCFull (até 4 screenshots), sem usar GameDrive como screenshot.
    """
    proxies = PROXIES_DISPONIVEIS if PROXIES_DISPONIVEIS else [None]
    u_anker_extra = (extra_urls or {}).get("anker", "")
    u_gdrive_extra = (extra_urls or {}).get("gamedrive", "")
    u_gpc_extra = (extra_urls or {}).get("gamepcfull", "")

    foto_anker = ""
    for proxy_cfg in proxies:
        foto_anker = extrair_capa_ankergames(
            id_jogo, nome_jogo=nome_jogo, url_extra=u_anker_extra, headless=headless, proxy_cfg=proxy_cfg
        )
        if foto_anker:
            break

    foto_gdrive = ""
    if not foto_anker:
        for proxy_cfg in proxies:
            foto_gdrive = extrair_capa_gamedrive(
                id_jogo, nome_jogo=nome_jogo, url_extra=u_gdrive_extra, headless=headless, proxy_cfg=proxy_cfg
            )
            if foto_gdrive:
                break

    scrn_gpc = []
    for proxy_cfg in proxies:
        scrn_gpc = extrair_screens_gamepcfull(
            id_jogo,
            nome_jogo=nome_jogo,
            url_origem=url_origem,
            url_extra=u_gpc_extra,
            headless=headless,
            proxy_cfg=proxy_cfg,
        )
        if scrn_gpc:
            break

    foto_final = foto_anker or foto_gdrive
    fonte_foto = "ankergames" if foto_anker else ("gamedrive" if foto_gdrive else "")

    screenshots_final = []
    vistas = set()

    for u in scrn_gpc:
        if len(screenshots_final) >= MAX_SCRN_GAMEPCFULL:
            break
        if u and u not in vistas and u != foto_final:
            vistas.add(u)
            screenshots_final.append(u)

    return {
        "foto": foto_final,
        "screenshots": screenshots_final,
        "fonte_foto": fonte_foto,
        "qtd_gpc": len(screenshots_final),
    }


def atualizar_imagens_no_firebase(id_jogo, dados_jogo, resultado_img):
    foto_nova = (resultado_img.get("foto") or "").strip()
    screens_novas = [s.strip() for s in (resultado_img.get("screenshots") or []) if (s or "").strip()]

    if not foto_nova and not screens_novas:
        print(f"⚠️ [{id_jogo}] Nenhuma foto ou screenshot encontrada nos sites correspondentes.", flush=True)
        return False

    foto_atual = (dados_jogo.get("foto") or "").strip()
    screens_atuais = dados_jogo.get("screenshots") or []

    mudou = (foto_nova and foto_nova != foto_atual) or (screens_novas and screens_novas != screens_atuais)
    if not mudou and not FORCE_UPDATE:
        print(f"⏩ [{id_jogo}] Foto e screenshots já estão atualizados.", flush=True)
        if foto_nova:
            print(f"   🖼️ Capa ({resultado_img.get('fonte_foto') or '-'}): {foto_nova}", flush=True)
        for idx_s, s_url in enumerate(screens_novas, 1):
            print(f"   📸 Screenshot {idx_s}: {s_url}", flush=True)
        return True

    patch = {}
    if foto_nova:
        patch["foto"] = foto_nova
    if screens_novas:
        patch["screenshots"] = screens_novas

    obter_ref_firebase(id_jogo).update(patch)
    print(
        f"✅ [{id_jogo}] Atualizado por cima | Capa: {resultado_img.get('fonte_foto') or '-'} | "
        f"Screenshots (GamePCFull): {resultado_img.get('qtd_gpc', 0)} (Total: {len(screens_novas)})",
        flush=True,
    )
    if foto_nova:
        print(f"   🖼️ Capa ({resultado_img.get('fonte_foto') or '-'}): {foto_nova}", flush=True)
    for idx_s, s_url in enumerate(screens_novas, 1):
        print(f"   📸 Screenshot {idx_s}: {s_url}", flush=True)
    return True


def processar_jogos(filtro_id="", headless=False):
    todos = obter_ref_firebase().get() or {}
    if not isinstance(todos, dict) or not todos:
        print("⚠️ Nenhum jogo encontrado em 'jogos/' no Firebase.", flush=True)
        return

    extras_mapa = carregar_urls_extras()
    filtro_limpo = (filtro_id or "").strip().lower()
    alvos = []

    for chave, item in todos.items():
        if not isinstance(item, dict):
            continue
        id_item = (item.get("id") or chave or "").strip()
        if filtro_limpo and id_item.lower() != filtro_limpo:
            continue
        alvos.append((id_item, item))

    if not alvos:
        print(f"⚠️ Nenhum jogo encontrado para o ID '{filtro_id}'.", flush=True)
        return

    print(f"🎯 Processando mídia (1x/dia) para {len(alvos)} jogo(s)...", flush=True)
    for id_item, item in alvos:
        nome_item = item.get("nome") or ""
        url_origem = item.get("url_origem") or ""
        termo_limpo = limpar_nome_busca(id_item, nome_item)
        dbg(f"Nome limpo de busca para '{id_item}': '{termo_limpo}'")
        extra_u = extras_mapa.get(id_item.lower(), {})
        res = combinar_midia_jogos(
            id_item,
            nome_jogo=nome_item,
            url_origem=url_origem,
            extra_urls=extra_u,
            headless=headless,
        )
        atualizar_imagens_no_firebase(id_item, item, res)


if __name__ == "__main__":
    raw = sys.argv[1:]
    flags = {a for a in raw if a.startswith("--")}
    pos = [a for a in raw if not a.startswith("--")]

    id_alvo = (os.environ.get("ID_JOGO") or "").strip()
    if pos:
        id_alvo = pos[0].strip()

    if "--force" in flags:
        FORCE_UPDATE = True

    headless_exec = HEADLESS_MODE
    if "--headed" in flags or "--local" in flags:
        headless_exec = False
    elif "--headless" in flags:
        headless_exec = True

    processar_jogos(filtro_id=id_alvo, headless=headless_exec)
