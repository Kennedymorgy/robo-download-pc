import os
import re
import sys
import json
import time
import random
import shutil
from urllib.parse import urlparse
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

# Teste sem proxy: desativa/oculta o uso de proxy por padrao durante o teste
USAR_PROXY_TESTE = False
SEM_PROXY = (not USAR_PROXY_TESTE) or (
    os.environ.get("SEM_PROXY", "1").strip().lower() in ("1", "true", "yes")
)

PASTA_BASE = os.path.dirname(os.path.abspath(__file__))
ARQUIVO_JOGOS = os.path.join(PASTA_BASE, "jogos.txt")

DOMINIOS_IGNORADOS = (
    "steamgg.net",
    "tolstoycomments.com",
    "doubleclick.net",
    "googlesyndication",
    "google-analytics",
    "googletagmanager",
    "facebook.com",
    "instagram.com",
    "twitter.com",
    "x.com",
    "youtube.com",
    "discord.gg",
    "discord.com",
    "store.steampowered.com",
    "steamdb.info",
    "cdn-cgi",
    "challenges.cloudflare.com",
    "chrome-error://",
    "about:blank",
    "javascript:",
    "mailto:",
    "tel:",
)

HOSTS_CONHECIDOS = (
    "gofile",
    "datanode",
    "datanodes",
    "vking",
    "viking",
    "vikingfile",
    "akira",
    "akirabox",
    "filek",
    "filekeeper",
    "pixeldrain",
    "buzzheavier",
    "1fichier",
    "mega.nz",
    "mediafire",
    "qiwi",
    "ranoz",
    "modsfire",
    "uploadhaven",
    "bowfile",
    "hexupload",
    "torrent",
    "magnet",
)

MAPA_ALIASES_HOST = {
    "gofile": ("gofile.io", "gofile"),
    "datanode": ("datanodes.to", "datanode", "datanodes"),
    "datanodes": ("datanodes.to", "datanode", "datanodes"),
    "viking": ("vikingfile.com", "viking", "vking"),
    "vikingfile": ("vikingfile.com", "viking", "vking"),
    "vking": ("vikingfile.com", "viking", "vking"),
    "akira": ("akirabox.com", "akirabox", "akira"),
    "akirabox": ("akirabox.com", "akirabox", "akira"),
    "filek": ("filekeeper.net", "filek", "filekeeper"),
    "filekeeper": ("filekeeper.net", "filek", "filekeeper"),
    "pixeldrain": ("pixeldrain.com", "pixeldrain"),
    "buzzheavier": ("buzzheavier.com", "buzzheavier"),
    "1fichier": ("1fichier.com", "1fichier"),
    "mediafire": ("mediafire.com", "mediafire"),
    "modsfire": ("modsfire.com", "modsfire"),
    "uploadhaven": ("uploadhaven.com", "uploadhaven"),
    "mega": ("mega.nz", "mega.io", "mega"),
    "qiwi": ("qiwi.gg", "qiwi"),
    "ranoz": ("ranoz.gg", "ranoz"),
    "bowfile": ("bowfile.com", "bowfile"),
    "hexupload": ("hexupload.net", "hexupload"),
    "torrent": ("torrent", ".torrent", "magnet:"),
}

HOOK_JANELA_JS = """() => {
    window.__STEAMGG_CAPTURED__ = window.__STEAMGG_CAPTURED__ || [];
    const pushVal = (v) => {
        if (!v) return;
        const s = String(v).trim();
        if ((s.startsWith('http') || s.startsWith('magnet:')) && !window.__STEAMGG_CAPTURED__.includes(s)) {
            window.__STEAMGG_CAPTURED__.push(s);
        }
    };

    const origOpen = window.open ? window.open.bind(window) : null;
    if (origOpen) {
        window.open = function(url, target, features) {
            if (url) pushVal(url);
            return origOpen(url, target, features);
        };
    }

    try {
        const origAssign = window.location.assign ? window.location.assign.bind(window.location) : null;
        if (origAssign) {
            window.location.assign = function(u) {
                pushVal(u);
                return origAssign(u);
            };
        }
        const origReplace = window.location.replace ? window.location.replace.bind(window.location) : null;
        if (origReplace) {
            window.location.replace = function(u) {
                pushVal(u);
                return origReplace(u);
            };
        }
    } catch (_) {}
}"""


def dbg(msg):
    if DEBUG_MODE:
        print(f"   [DEBUG] {msg}", flush=True)


def tem_display_ou_xvfb():
    if os.name == "nt":
        return True
    if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        return True
    return shutil.which("xvfb-run") is not None


def resolver_headless(headless_solicitado, forcar_headed=False):
    if forcar_headed:
        return False
    if not headless_solicitado and not tem_display_ou_xvfb():
        dbg("Sem DISPLAY/Xvfb detectado no ambiente; usando headless=True para evitar falha do Chromium.")
        return True
    return bool(headless_solicitado)


def parsear_proxy_unico(valor_bruto):
    bruto = (valor_bruto or "").strip()
    if not bruto:
        return None

    if "://" in bruto:
        parsed = urlparse(bruto)
        host = parsed.hostname
        port = parsed.port
        scheme = parsed.scheme or "http"
        if not host or not port:
            return None
        cfg = {"server": f"{scheme}://{host}:{port}"}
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
    if SEM_PROXY:
        dbg("Modo teste sem proxy ativo (proxy oculto/desabilitado).")
        return []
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


def gerar_id_jogo(url_origem):
    path = urlparse(url_origem).path.strip("/")
    partes = [p for p in path.split("/") if p]
    slug = partes[-1] if partes else "jogo-steamgg"
    slug = re.sub(r"\.(html|php)$", "", slug, flags=re.IGNORECASE).lower()
    slug = re.sub(r"[^a-z0-9-]+", "-", slug).strip("-")
    return slug or "jogo-steamgg"


def limpar_nome_jogo(titulo_raw, id_jogo):
    t = (titulo_raw or "").strip()
    t = re.sub(r"\s*[\|\-–—]\s*SteamGG.*$", "", t, flags=re.IGNORECASE).strip()
    t = re.sub(r"\s*Free\s*Download.*$", "", t, flags=re.IGNORECASE).strip()
    t = re.sub(r"\s+", " ", t).strip()
    if t and t.lower() not in ("steamgg", "just a moment...", "um momento..."):
        return t
    return id_jogo.replace("-", " ").title()


def extrair_versao(texto):
    m = re.search(r"\b[Vv]\s*\d+(?:\.\d+){0,4}\b", texto or "")
    if m:
        return re.sub(r"\s+", "", m.group(0))
    return ""


def extrair_peso_real(texto):
    """Prioriza Storage/Disk Space/Size para pegar o peso real do jogo, evitando VRAM/RAM/requisitos."""
    patterns = [
        r"(?:storage|disk\s*space|available\s*space|install\s*size|download\s*size|repack\s*size|size)\s*[:\-–—]?\s*([0-9]+(?:[.,][0-9]+)?\s*(?:GB|MB|TB))",
        r"\b([0-9]+(?:[.,][0-9]+)?\s*(?:GB|MB|TB))\s*(?:available\s*space|storage|disk\s*space)?",
    ]
    for pat in patterns:
        m = re.search(pat, texto or "", flags=re.IGNORECASE)
        if m:
            val = re.sub(r"\s+", " ", m.group(1)).replace(",", ".").strip()
            return val
    return ""


def extrair_extra(texto):
    """Extrai informação extra relevante (ex.: Courtesy / Build / Repack)."""
    for linha in (texto or "").splitlines():
        l = re.sub(r"\s+", " ", linha).strip()
        if not l:
            continue
        if re.search(r"\b(?:courtesy\s*of|repack\s*by|cracked\s*by|build)\b", l, flags=re.IGNORECASE):
            return l[:140]
    return ""


def normalizar_chave_opcao(nome_opcao):
    limpo = re.sub(r"[^a-zA-Z0-9]+", "_", (nome_opcao or "").strip().lower()).strip("_")
    return limpo or "opcao"


def url_invalida_ou_anuncio(url):
    if not url or not url.startswith(("http://", "https://", "magnet:")):
        return True
    u = url.lower().strip()
    if any(bad in u for bad in DOMINIOS_IGNORADOS):
        return True
    if u.endswith(
        (
            ".css",
            ".js",
            ".woff",
            ".woff2",
            ".svg",
            ".png",
            ".jpg",
            ".jpeg",
            ".webp",
            ".ico",
            ".json",
            ".xml",
        )
    ):
        return True
    if any(
        k in u
        for k in (
            "utm_source=",
            "click_id=",
            "popup",
            "adblock",
            "popads",
            "propeller",
            "monetag",
            "juicyads",
            "exoclick",
            "hilltopads",
            "countcomment",
            "analytics",
            "pixel",
            "beacon",
            "syndication",
        )
    ):
        return True
    return False


def e_link_opcao_valido(url, nome_opcao=""):
    u = (url or "").strip().rstrip('"\'\\),;>')
    if url_invalida_ou_anuncio(u):
        return False
    low = u.lower()
    chave = normalizar_chave_opcao(nome_opcao)

    aliases = MAPA_ALIASES_HOST.get(chave)
    if aliases:
        return any(a in low for a in aliases)

    if chave and chave in low:
        return True

    if any(h in low for h in HOSTS_CONHECIDOS):
        return True

    return u.startswith(("http://", "https://", "magnet:"))


def fechar_abas_anuncio(context, paginas_seguras, perfil="desktop"):
    fechadas = []
    for p in list(context.pages):
        if p not in paginas_seguras:
            u = (p.url or "").strip()
            low = u.lower()
            if not low or ("steamgg.net" not in low and low != "about:blank"):
                if u.startswith(("http", "magnet:")) and not url_invalida_ou_anuncio(u):
                    fechadas.append(u)
                try:
                    p.close()
                    dbg(f"[{perfil}] Fechou aba externa: {u[:100]}")
                except Exception:
                    pass
    return fechadas


def criar_contexto_steamgg(browser, perfil="desktop", url_referencia="https://steamgg.net/"):
    base_headers = {
        "Accept-Language": "en-US,en;q=0.9,pt-PT;q=0.8,pt;q=0.7",
        "Referer": url_referencia,
    }
    if perfil == "mobile":
        ctx = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Linux; Android 14; SM-A256E) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/130.0.0.0 Mobile Safari/537.36"
            ),
            viewport={"width": 390, "height": 844},
            device_scale_factor=2.625,
            is_mobile=True,
            has_touch=True,
            locale="en-US",
            timezone_id="Africa/Maputo",
            extra_http_headers=base_headers,
            accept_downloads=True,
        )
    else:
        ctx = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (X11; Linux x86_64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/130.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1366, "height": 768},
            locale="en-US",
            timezone_id="Africa/Maputo",
            extra_http_headers=base_headers,
            accept_downloads=True,
        )
    try:
        ctx.add_init_script(HOOK_JANELA_JS)
    except Exception:
        pass
    return ctx


def instalar_hooks_pagina(page):
    try:
        page.add_init_script(HOOK_JANELA_JS)
    except Exception:
        pass
    try:
        page.evaluate(HOOK_JANELA_JS)
    except Exception:
        pass


def aguardar_cloudflare(page, context, paginas_seguras, perfil, max_segundos=45):
    prazo = time.time() + max_segundos
    while time.time() < prazo:
        fechar_abas_anuncio(context, paginas_seguras, perfil)
        try:
            titulo = (page.title() or "").lower()
            corpo = (page.inner_text("body") or "").lower()
            bloqueado = (
                "just a moment" in titulo
                or "um momento" in titulo
                or "verificando..." in corpo
                or "conclua a verificação rápida" in corpo
            )
            if not bloqueado:
                return True
        except Exception:
            pass
        page.wait_for_timeout(1000)
    return False


def rolar_ate_download_here(page, perfil):
    try:
        alvo_sec = page.get_by_text("DOWNLOAD HERE", exact=False)
        if alvo_sec.count() > 0:
            alvo_sec.first.scroll_into_view_if_needed(timeout=6000)
            page.wait_for_timeout(600)
            return
    except Exception:
        pass

    try:
        page.mouse.move(
            random.randint(200, 600) if perfil == "desktop" else random.randint(80, 260),
            random.randint(200, 500),
            steps=10,
        )
        page.mouse.wheel(0, random.randint(500, 950))
        page.wait_for_timeout(700)
    except Exception:
        pass


def buscar_links_no_html_para_opcao(page, nome_opcao, links_ja_usados=None):
    usados = links_ja_usados or set()
    try:
        html = page.content() or ""
    except Exception:
        html = ""
    if not html:
        return ""

    candidatos = re.findall(r"(?:https?://|magnet:\?xt=urn:btih:)[^\s\"'<>\\]+", html)
    for raw_url in candidatos:
        limpo = raw_url.replace("&amp;", "&").rstrip('"\'\\),;>').strip()
        if limpo not in usados and e_link_opcao_valido(limpo, nome_opcao):
            return limpo
    return ""


def descobrir_opcoes_download(page):
    opcoes = []
    nomes_vistos = set()

    loc = page.locator("a, button, [role='button']")
    total = loc.count()
    for i in range(total):
        el = loc.nth(i)
        try:
            if not el.is_visible():
                continue
            txt_raw = (el.inner_text(timeout=800) or el.text_content(timeout=800) or "").strip()
            txt_limpo = re.sub(r"\s+", " ", txt_raw).strip()
            href = (el.get_attribute("href") or "").strip()

            if not txt_limpo or len(txt_limpo) > 45:
                continue

            low_txt = txt_limpo.lower()
            low_href = href.lower()

            eh_host = any(h in low_txt or h in low_href for h in HOSTS_CONHECIDOS) or bool(
                re.search(r"\b(mirror|direct|server|part|download\s*\d+)\b", low_txt)
            )
            eh_ruido = low_txt in (
                "download",
                "free download",
                "all games",
                "home",
                "menu",
                "search",
                "steam store",
                "support",
                "dmca",
                "how to download",
                "installation guide",
            )
            if eh_host and not eh_ruido:
                chave = normalizar_chave_opcao(txt_limpo)
                if chave and chave not in nomes_vistos:
                    nomes_vistos.add(chave)
                    opcoes.append(
                        {
                            "nome": txt_limpo,
                            "chave": chave,
                            "locator": el,
                            "href_inicial": href,
                        }
                    )
        except Exception:
            continue

    return opcoes


def clicar_uma_vez(alvo, page, perfil="desktop"):
    alvo.scroll_into_view_if_needed(timeout=5000)
    box = alvo.bounding_box()
    if box:
        cx = box["x"] + box["width"] / 2.0 + random.uniform(-2.0, 2.0)
        cy = box["y"] + box["height"] / 2.0 + random.uniform(-2.0, 2.0)
        if perfil == "mobile":
            try:
                page.touchscreen.tap(cx, cy)
                return
            except Exception:
                pass
        page.mouse.move(cx, cy, steps=8)
        page.wait_for_timeout(random.randint(100, 200))
        page.mouse.click(cx, cy)
    else:
        alvo.evaluate("el => el.click()")


def capturar_opcao_com_tentativas(
    opcao, page, context, paginas_seguras, perfil="desktop", max_tentativas=14, links_ja_usados=None
):
    nome_op = opcao["nome"]
    chave_op = opcao["chave"]
    alvo = opcao["locator"]
    usados = links_ja_usados or set()

    href_ini = (opcao.get("href_inicial") or "").strip()
    if href_ini.startswith(("http", "magnet:")) and href_ini not in usados and e_link_opcao_valido(href_ini, nome_op):
        dbg(f"[{perfil}] Opção '{nome_op}' já possui href direto: {href_ini}")
        return href_ini

    link_html_ini = buscar_links_no_html_para_opcao(page, nome_op, usados)
    if link_html_ini and chave_op in MAPA_ALIASES_HOST:
        dbg(f"[{perfil}] Opção '{nome_op}' encontrada no HTML/DOM: {link_html_ini}")
        return link_html_ini

    for tentativa in range(1, max_tentativas + 1):
        instalar_hooks_pagina(page)
        url_antes = page.url or ""
        urls_vistas = []

        def _on_req(req):
            u = (req.url or "").strip()
            if u not in usados and e_link_opcao_valido(u, nome_op):
                urls_vistas.append(u)

        def _on_resp(resp):
            u = (resp.url or "").strip()
            loc = (resp.headers.get("location") or "").strip()
            for cand in (u, loc):
                if cand and cand not in usados and e_link_opcao_valido(cand, nome_op):
                    urls_vistas.append(cand)

        def _on_dl(dl):
            u = (dl.url or "").strip()
            if u not in usados and e_link_opcao_valido(u, nome_op):
                urls_vistas.append(u)
            try:
                dl.cancel()
            except Exception:
                pass

        page.on("request", _on_req)
        page.on("response", _on_resp)
        page.on("download", _on_dl)

        try:
            dbg(f"[{perfil}] Opção '{nome_op}' -> tentativa {tentativa}/{max_tentativas}...")
            clicar_uma_vez(alvo, page, perfil=perfil)
            page.wait_for_timeout(1100)

            abas_externas = fechar_abas_anuncio(context, paginas_seguras, perfil)
            for ext in abas_externas:
                if ext not in usados and e_link_opcao_valido(ext, nome_op):
                    urls_vistas.append(ext)

            for p_extra in list(context.pages):
                if p_extra not in paginas_seguras:
                    u_ex = (p_extra.url or "").strip()
                    if u_ex not in usados and e_link_opcao_valido(u_ex, nome_op):
                        urls_vistas.append(u_ex)
                    try:
                        p_extra.close()
                    except Exception:
                        pass

            try:
                capt_js = page.evaluate("() => window.__STEAMGG_CAPTURED__ || []") or []
                for c_u in capt_js:
                    if c_u not in usados and e_link_opcao_valido(c_u, nome_op):
                        urls_vistas.append(c_u)
            except Exception:
                pass

            try:
                attrs = alvo.evaluate(
                    """el => {
                        const res = [];
                        for (const a of el.attributes || []) res.push(a.value);
                        for (const child of el.querySelectorAll('*')) {
                            for (const a of child.attributes || []) res.push(a.value);
                        }
                        return res;
                    }"""
                ) or []
                for av in attrs:
                    for sub in re.findall(r"(?:https?://|magnet:\?xt=urn:btih:)[^\s\"'<>\\]+", str(av)):
                        if sub not in usados and e_link_opcao_valido(sub, nome_op):
                            urls_vistas.append(sub)
            except Exception:
                pass

            link_html_pos = buscar_links_no_html_para_opcao(page, nome_op, usados)
            if link_html_pos and link_html_pos not in urls_vistas:
                urls_vistas.append(link_html_pos)

            url_depois = (page.url or "").strip()
            if url_depois and url_depois != url_antes and url_depois not in usados and e_link_opcao_valido(url_depois, nome_op):
                dbg(f"[{perfil}] '{nome_op}' navegou para: {url_depois}")
                try:
                    page.goto(url_antes, wait_until="domcontentloaded", timeout=45000)
                    aguardar_cloudflare(page, context, paginas_seguras, perfil, max_segundos=30)
                    rolar_ate_download_here(page, perfil)
                except Exception:
                    pass
                return url_depois

            if urls_vistas:
                escolhido = urls_vistas[0]
                dbg(f"[{perfil}] '{nome_op}' ({chave_op}) capturado na tentativa {tentativa}: {escolhido}")
                return escolhido

            try:
                page.bring_to_front()
            except Exception:
                pass

        except Exception as e:
            dbg(f"[{perfil}] Aviso na tentativa {tentativa} de '{nome_op}': {e}")
        finally:
            try:
                page.remove_listener("request", _on_req)
                page.remove_listener("response", _on_resp)
                page.remove_listener("download", _on_dl)
            except Exception:
                pass

    dbg(f"[{perfil}] Nenhum link capturado para opção '{nome_op}' após {max_tentativas} tentativas.")
    return ""


def extrair_com_perfil(url_alvo, perfil="desktop", headless=False, proxy_cfg=None, forcar_headed=False):
    id_jogo = gerar_id_jogo(url_alvo)
    dados = {
        "id": id_jogo,
        "url_origem": url_alvo,
        "nome": id_jogo.replace("-", " ").title(),
        "versao": "",
        "extra": "",
        "tamanho": "",
        "links": {},
    }

    headless_efetivo = resolver_headless(headless, forcar_headed=forcar_headed)

    with sync_playwright() as p:
        launch_kwargs = {
            "headless": headless_efetivo,
            "args": [
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--window-size=1366,768",
            ],
        }
        if proxy_cfg and not SEM_PROXY:
            launch_kwargs["proxy"] = proxy_cfg
            dbg(f"[{perfil}] Proxy ativo: {proxy_cfg.get('server')} (auth={bool(proxy_cfg.get('username'))})")
        else:
            dbg(f"[{perfil}] Rodando sem proxy.")

        dbg(f"[{perfil}] Iniciando navegador (headless={headless_efetivo})...")
        browser = p.chromium.launch(**launch_kwargs)
        context = criar_contexto_steamgg(browser, perfil=perfil, url_referencia=url_alvo)
        page = context.new_page()
        if stealth_sync:
            stealth_sync(page)
        instalar_hooks_pagina(page)

        paginas_seguras = {page}

        try:
            dbg(f"[{perfil}] Abrindo página do jogo: {url_alvo}")
            page.goto(url_alvo, wait_until="domcontentloaded", timeout=60000)
            instalar_hooks_pagina(page)
            aguardar_cloudflare(page, context, paginas_seguras, perfil, max_segundos=45)
            fechar_abas_anuncio(context, paginas_seguras, perfil)

            titulo = ""
            h1 = page.locator("h1").first
            if h1.count() > 0:
                titulo = (h1.inner_text() or "").strip()
            dados["nome"] = limpar_nome_jogo(titulo or page.title(), id_jogo)

            corpo = page.inner_text("body") or ""
            dados["versao"] = extrair_versao(titulo + "\n" + corpo)
            dados["tamanho"] = extrair_peso_real(corpo)
            dados["extra"] = extrair_extra(corpo)

            dbg(
                f"[{perfil}] Metadados -> nome='{dados['nome']}', versao='{dados['versao']}', "
                f"tamanho='{dados['tamanho']}', extra='{dados['extra']}'"
            )

            rolar_ate_download_here(page, perfil)
            opcoes = descobrir_opcoes_download(page)
            dbg(f"[{perfil}] Opções encontradas: {[o['nome'] for o in opcoes]}")

            links_usados = set()
            for op in opcoes:
                chave = op["chave"]
                if chave in dados["links"]:
                    continue
                link_cap = capturar_opcao_com_tentativas(
                    op,
                    page,
                    context,
                    paginas_seguras,
                    perfil=perfil,
                    max_tentativas=14,
                    links_ja_usados=links_usados,
                )
                if link_cap and e_link_opcao_valido(link_cap, op["nome"]):
                    dados["links"][chave] = link_cap
                    links_usados.add(link_cap)

        except Exception as e:
            print(f"❌ [{perfil}] Erro ao extrair '{url_alvo}': {e}", flush=True)
        finally:
            browser.close()

    return dados


def extrair_dados_steamgg(url_alvo, headless=False, perfis=("desktop", "mobile"), forcar_headed=False):
    ultimo_resultado = None
    proxies_tentar = [] if SEM_PROXY else (PROXIES_DISPONIVEIS if PROXIES_DISPONIVEIS else [None])
    if not proxies_tentar:
        for perfil in perfis:
            res = extrair_com_perfil(
                url_alvo, perfil=perfil, headless=headless, proxy_cfg=None, forcar_headed=forcar_headed
            )
            ultimo_resultado = res
            if res.get("links"):
                return res
        return ultimo_resultado

    for proxy_cfg in proxies_tentar:
        for perfil in perfis:
            res = extrair_com_perfil(
                url_alvo, perfil=perfil, headless=headless, proxy_cfg=proxy_cfg, forcar_headed=forcar_headed
            )
            ultimo_resultado = res
            if res.get("links"):
                return res
    return ultimo_resultado


def salvar_firebase(dados, modo="novo"):
    id_jogo = dados["id"]
    links_novos = {}
    for k, v in (dados.get("links") or {}).items():
        chave = normalizar_chave_opcao(k)
        val = (v or "").strip()
        if val and e_link_opcao_valido(val, chave):
            links_novos[chave] = val

    if not links_novos:
        print(f"⚠️ Nenhum link válido de opção capturado para '{id_jogo}'. Nada gravado no Firebase.", flush=True)
        return False

    ref = obter_ref_firebase(id_jogo)
    atual = ref.get() or {}
    if not isinstance(atual, dict):
        atual = {}

    links_antigos = {}
    if isinstance(atual.get("links"), dict):
        for k, v in atual.get("links").items():
            chave = normalizar_chave_opcao(k)
            val = (v or "").strip()
            if val and e_link_opcao_valido(val, chave):
                links_antigos[chave] = val

    if modo == "atualizar":
        if not atual:
            print(f"⏩ '{id_jogo}' não está cadastrado ainda (modo atualizar ignora novos).", flush=True)
            return True

        links_finais = dict(links_antigos)
        mudou_link = False
        for k, v_novo in links_novos.items():
            if v_novo and v_novo != links_finais.get(k):
                links_finais[k] = v_novo
                mudou_link = True

        versao_nova = dados.get("versao") or atual.get("versao") or ""
        versao_antiga = atual.get("versao") or ""
        mudou_versao = bool(versao_nova and versao_nova != versao_antiga)

        tamanho_novo = dados.get("tamanho") or atual.get("tamanho") or ""
        tamanho_antigo = atual.get("tamanho") or ""
        mudou_tamanho = bool(tamanho_novo and tamanho_novo != tamanho_antigo)

        extra_novo = dados.get("extra") or atual.get("extra") or ""
        extra_antigo = atual.get("extra") or ""
        mudou_extra = bool(extra_novo and extra_novo != extra_antigo)

        if not mudou_link and not mudou_versao and not mudou_tamanho and not mudou_extra and not FORCE_UPDATE:
            print(f"⏩ '{id_jogo}' sem alteração de links, versão ou peso. Links mantidos.", flush=True)
            return True

        payload = dict(atual)
        payload.pop("foto", None)
        payload["links"] = links_finais
        if versao_nova:
            payload["versao"] = versao_nova
        if tamanho_novo:
            payload["tamanho"] = tamanho_novo
        if extra_novo:
            payload["extra"] = extra_novo
        payload["url_origem"] = dados.get("url_origem") or atual.get("url_origem") or ""
        payload["fonte"] = "steamgg"

        ref.set(payload)
        print(
            f"♻️ '{id_jogo}' RENOVADO no Firebase | Versão: {payload.get('versao') or '-'} | "
            f"Tamanho: {payload.get('tamanho') or '-'} | Opções: {len(links_finais)}",
            flush=True,
        )
        print("🔗 Links:", json.dumps(payload["links"], indent=2, ensure_ascii=False), flush=True)
        return True

    payload = {
        "id": id_jogo,
        "nome": dados.get("nome") or atual.get("nome") or id_jogo,
        "versao": dados.get("versao") or atual.get("versao") or "",
        "extra": dados.get("extra") or atual.get("extra") or "",
        "tamanho": dados.get("tamanho") or atual.get("tamanho") or "",
        "links": links_novos,
        "url_origem": dados["url_origem"],
        "fonte": "steamgg",
    }

    if not FORCE_UPDATE and atual == payload:
        print(f"⏩ '{id_jogo}' já está igual no Firebase.", flush=True)
        return True

    ref.set(payload)
    print(
        f"✅ Firebase PC atualizado -> ID: {id_jogo} | Versão: {payload['versao'] or '-'} | "
        f"Tamanho: {payload['tamanho'] or '-'} | Opções: {len(payload['links'])}",
        flush=True,
    )
    print("🔗 Links:", json.dumps(payload["links"], indent=2, ensure_ascii=False), flush=True)
    return True


def registrar_na_lista(url_alvo):
    pasta = os.path.dirname(ARQUIVO_JOGOS)
    if pasta:
        os.makedirs(pasta, exist_ok=True)
    existentes = set()
    if os.path.exists(ARQUIVO_JOGOS):
        with open(ARQUIVO_JOGOS, "r", encoding="utf-8") as f:
            existentes = {line.strip() for line in f if line.strip()}
    if url_alvo not in existentes:
        with open(ARQUIVO_JOGOS, "a", encoding="utf-8") as f:
            f.write(url_alvo + "\n")


def carregar_urls_para_atualizar():
    urls = []
    vistas = set()

    if os.path.exists(ARQUIVO_JOGOS):
        with open(ARQUIVO_JOGOS, "r", encoding="utf-8") as f:
            for l in f:
                u = l.strip()
                if u and not u.startswith("#") and u not in vistas:
                    urls.append(u)
                    vistas.add(u)

    try:
        todos = obter_ref_firebase().get() or {}
        if isinstance(todos, dict):
            for _, item in todos.items():
                if isinstance(item, dict) and item.get("fonte") == "steamgg":
                    u = (item.get("url_origem") or "").strip()
                    if u and u not in vistas:
                        urls.append(u)
                        vistas.add(u)
    except Exception as e:
        dbg(f"Aviso ao ler URLs do Firebase: {e}")

    return urls


if __name__ == "__main__":
    raw = sys.argv[1:]
    flags = {a for a in raw if a.startswith("--")}
    pos = [a for a in raw if not a.startswith("--")]

    modo_exec = "novo"
    perfis_exec = ("desktop", "mobile")

    for a in raw:
        if a.startswith("--modo="):
            modo_exec = a.split("=", 1)[1].strip().lower()
        elif a.startswith("--perfil="):
            p_val = a.split("=", 1)[1].strip().lower()
            if p_val == "desktop":
                perfis_exec = ("desktop",)
            elif p_val == "mobile":
                perfis_exec = ("mobile",)
            else:
                perfis_exec = ("desktop", "mobile")

    if "--atualizar" in flags:
        modo_exec = "atualizar"
    elif "--novo" in flags:
        modo_exec = "novo"

    if "--mobile" in flags:
        perfis_exec = ("mobile",)
    elif "--desktop" in flags:
        perfis_exec = ("desktop",)
    elif "--ambos" in flags:
        perfis_exec = ("desktop", "mobile")

    if "--force" in flags:
        FORCE_UPDATE = True

    headless_exec = HEADLESS_MODE
    forcar_headed_exec = False
    if "--local" in flags:
        headless_exec = False
        forcar_headed_exec = True
    elif "--headed" in flags:
        headless_exec = False
    elif "--headless" in flags:
        headless_exec = True

    if pos and pos[0].startswith("http"):
        u = pos[0].strip()
        res = extrair_dados_steamgg(
            u, headless=headless_exec, perfis=perfis_exec, forcar_headed=forcar_headed_exec
        )
        if salvar_firebase(res, modo=modo_exec):
            registrar_na_lista(u)
    elif modo_exec == "atualizar":
        urls = carregar_urls_para_atualizar()
        if not urls:
            print("⚠️ Nenhuma URL encontrada para atualizar.", flush=True)
        for u in urls:
            res = extrair_dados_steamgg(
                u, headless=headless_exec, perfis=perfis_exec, forcar_headed=forcar_headed_exec
            )
            salvar_firebase(res, modo="atualizar")
    elif os.path.exists(ARQUIVO_JOGOS):
        with open(ARQUIVO_JOGOS, "r", encoding="utf-8") as f:
            urls = [l.strip() for l in f if l.strip() and not l.strip().startswith("#")]
        if not urls:
            print(f"⚠️ Nenhum link em '{ARQUIVO_JOGOS}'.", flush=True)
        for u in urls:
            res = extrair_dados_steamgg(
                u, headless=headless_exec, perfis=perfis_exec, forcar_headed=forcar_headed_exec
            )
            salvar_firebase(res, modo="novo")
    else:
        print(
            "Uso: python steamgg/extrair_steamgg.py <url_do_jogo> [--novo|--atualizar] [--desktop|--mobile|--ambos] [--headed] [--force]",
            flush=True,
        )
