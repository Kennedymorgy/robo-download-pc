import os
import re
import sys
import json
import time
import random
from urllib.parse import urlparse, urljoin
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
ARQUIVO_JOGOS = os.path.join(PASTA_BASE, "jogos.txt")

DOMINIOS_IGNORADOS = (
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
    "cdn-cgi",
    "challenges.cloudflare.com",
    "javascript:",
)

HOOK_COPIA_JS = """() => {
    window.__CAPTURED_LINKS__ = window.__CAPTURED_LINKS__ || [];
    window.__HOOK_LOGS__ = window.__HOOK_LOGS__ || [];
    const logHook = (tag, val) => {
        try {
            const s = String(val || '');
            window.__HOOK_LOGS__.push(tag + ':' + s.slice(0, 300));
            const matches = s.match(/https?:\\/\\/[^\\s"'<>\\\\]+/g) || [];
            for (const m of matches) {
                const clean = m.replace(/&amp;/g, '&').trim();
                if (clean.startsWith('http') && !window.__CAPTURED_LINKS__.includes(clean)) {
                    window.__CAPTURED_LINKS__.push(clean);
                }
            }
            const trimmed = s.trim();
            if (trimmed.startsWith('http') && !window.__CAPTURED_LINKS__.includes(trimmed)) {
                window.__CAPTURED_LINKS__.push(trimmed);
            }
        } catch (_) {}
    };

    try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
            const origWriteText = navigator.clipboard.writeText.bind(navigator.clipboard);
            navigator.clipboard.writeText = async (text) => {
                logHook('writeText', text);
                try { return await origWriteText(text); } catch (e) { return undefined; }
            };
        }
    } catch (_) {}

    try {
        const origExecCommand = document.execCommand ? document.execCommand.bind(document) : null;
        if (origExecCommand) {
            document.execCommand = (cmd, showUI, value) => {
                if (String(cmd).toLowerCase() === 'copy') {
                    logHook('execCopyVal', value);
                    const sel = window.getSelection ? String(window.getSelection()) : '';
                    if (sel) logHook('execCopySel', sel);
                    const active = document.activeElement;
                    if (active && ('value' in active) && active.value) logHook('execCopyActiveVal', active.value);
                    if (active && active.getAttribute) {
                        for (const a of ['data-url', 'data-href', 'data-link', 'data-copy', 'data-clipboard-text', 'href', 'value']) {
                            const av = active.getAttribute(a);
                            if (av) logHook('execCopyAttr:' + a, av);
                        }
                    }
                }
                return origExecCommand(cmd, showUI, value);
            };
        }
    } catch (_) {}

    document.addEventListener('copy', (e) => {
        try {
            const sel = window.getSelection ? String(window.getSelection()) : '';
            if (sel) logHook('copyEventSel', sel);
            if (e.clipboardData && e.clipboardData.getData) {
                const dt = e.clipboardData.getData('text/plain');
                if (dt) logHook('copyEventData', dt);
            }
        } catch (_) {}
    }, true);
}"""


def dbg(msg):
    if DEBUG_MODE:
        print(f"   [DEBUG] {msg}", flush=True)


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
    partes = [p for p in path.split("/") if p and p.lower() not in ("game", "games")]
    slug = partes[-1] if partes else "jogo-ankergames"
    slug = re.sub(r"\.(html|php)$", "", slug, flags=re.IGNORECASE).lower()
    slug = re.sub(r"[^a-z0-9-]+", "-", slug).strip("-")
    return slug or "jogo-ankergames"


def limpar_nome_jogo(titulo_raw, id_jogo):
    t = (titulo_raw or "").strip()
    t = re.sub(r"\s*[\|\-–—]\s*AnkerGames.*$", "", t, flags=re.IGNORECASE).strip()
    t = re.sub(r"\s*Free\s*Download.*$", "", t, flags=re.IGNORECASE).strip()
    t = re.sub(r"\s+", " ", t).strip()
    if t and t.lower() not in ("ankergames", "just a moment...", "um momento..."):
        return t
    return id_jogo.replace("-", " ").title()


def extrair_versao(texto):
    m = re.search(r"\b[Vv]\s*\d+(?:\.\d+){0,4}\b", texto or "")
    if m:
        return re.sub(r"\s+", "", m.group(0))
    return ""


def extrair_tamanho(texto):
    m = re.search(r"\b([0-9]+(?:[.,][0-9]+)?\s*(?:GB|MB|TB))\b", texto or "", flags=re.IGNORECASE)
    if m:
        return re.sub(r"\s+", " ", m.group(1)).replace(",", ".").strip()
    return ""


def url_invalida_ou_anuncio(url):
    if not url or not url.startswith(("http://", "https://", "magnet:")):
        return True
    u = url.lower().strip()
    if any(bad in u for bad in DOMINIOS_IGNORADOS):
        return True
    if u.endswith((".css", ".js", ".woff", ".woff2", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".ico")):
        return True
    if any(k in u for k in ("utm_source=", "click_id=", "popup", "adblock")):
        return True
    return False


def e_link_direto_final(url):
    """Aceita apenas links diretos reais (dlproxy / mirrors / hosts externos de arquivo), nunca /download/ intermediário."""
    u = (url or "").strip()
    if url_invalida_ou_anuncio(u):
        return False
    low = u.lower()
    if "ankergames.net" in low:
        return False
    if any(k in low for k in ("dlproxy", "tunnel", "datanodes", ".zip", ".rar", ".7z", ".iso", "token=")):
        return True
    return False


def fechar_abas_anuncio(context, paginas_seguras, perfil="desktop"):
    fechou = False
    for p in list(context.pages):
        if p not in paginas_seguras:
            u = (p.url or "").strip().lower()
            if not u or "ankergames.net" not in u:
                try:
                    p.close()
                    fechou = True
                    dbg(f"[{perfil}] Fechou aba externa: {u[:90]}")
                except Exception:
                    pass
    return fechou


def criar_contexto_ankergames(browser, perfil="desktop", url_referencia="https://ankergames.net/"):
    base_headers = {
        "Accept-Language": "pt-PT,pt;q=0.9,en-US;q=0.8,en;q=0.7",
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
            locale="pt-PT",
            timezone_id="Africa/Maputo",
            extra_http_headers=base_headers,
            accept_downloads=True,
            permissions=["clipboard-read", "clipboard-write"],
        )
    else:
        ctx = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (X11; Linux x86_64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/130.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1366, "height": 768},
            locale="pt-PT",
            timezone_id="Africa/Maputo",
            extra_http_headers=base_headers,
            accept_downloads=True,
            permissions=["clipboard-read", "clipboard-write"],
        )
    try:
        ctx.add_init_script(HOOK_COPIA_JS)
    except Exception:
        pass
    return ctx


def instalar_hooks_pagina(page):
    try:
        page.add_init_script(HOOK_COPIA_JS)
    except Exception:
        pass
    try:
        page.evaluate(HOOK_COPIA_JS)
    except Exception:
        pass


def aguardar_cloudflare(page, context, paginas_seguras, perfil, max_segundos=55):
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


def simular_leitura_humana(page, perfil):
    try:
        page.mouse.move(
            random.randint(180, 650) if perfil == "desktop" else random.randint(80, 280),
            random.randint(180, 500),
            steps=12,
        )
        page.mouse.wheel(0, random.randint(180, 420))
        page.wait_for_timeout(random.randint(500, 950))
    except Exception:
        pass


def acionar_elemento(locator, page, context, paginas_seguras, perfil="desktop", rotulo="elemento"):
    if locator.count() == 0:
        dbg(f"[{perfil}] Elemento '{rotulo}' não encontrado.")
        return False

    alvo = locator.first
    try:
        alvo.scroll_into_view_if_needed(timeout=5000)
        page.wait_for_timeout(random.randint(250, 500))
    except Exception:
        pass

    box = alvo.bounding_box()
    if not box:
        try:
            alvo.evaluate("el => el.click()")
            page.wait_for_timeout(800)
            fechar_abas_anuncio(context, paginas_seguras, perfil)
            return True
        except Exception as e:
            dbg(f"[{perfil}] Falha ao acionar '{rotulo}': {e}")
            return False

    cx = box["x"] + box["width"] / 2.0 + random.uniform(-2.0, 2.0)
    cy = box["y"] + box["height"] / 2.0 + random.uniform(-2.0, 2.0)
    dbg(f"[{perfil}] Interagindo em ({cx:.1f}, {cy:.1f}) em '{rotulo}'...")

    if perfil == "mobile":
        try:
            page.touchscreen.tap(cx, cy)
        except Exception:
            page.mouse.click(cx, cy)
    else:
        page.mouse.move(cx, cy, steps=12)
        page.wait_for_timeout(random.randint(150, 280))
        page.mouse.click(cx, cy)

    page.wait_for_timeout(900)

    if fechar_abas_anuncio(context, paginas_seguras, perfil):
        dbg(f"[{perfil}] Anúncio fechado após ação em '{rotulo}'; repetindo...")
        page.bring_to_front()
        page.wait_for_timeout(450)
        box2 = alvo.bounding_box() or box
        cx2 = box2["x"] + box2["width"] / 2.0
        cy2 = box2["y"] + box2["height"] / 2.0
        if perfil == "mobile":
            try:
                page.touchscreen.tap(cx2, cy2)
            except Exception:
                page.mouse.click(cx2, cy2)
        else:
            page.mouse.move(cx2, cy2, steps=12)
            page.wait_for_timeout(150)
            page.mouse.click(cx2, cy2)
        page.wait_for_timeout(900)
        fechar_abas_anuncio(context, paginas_seguras, perfil)

    return True


def modal_download_visivel(page):
    try:
        if page.get_by_role("dialog").filter(has_text="Direct").count() > 0:
            return True
    except Exception:
        pass
    try:
        if page.get_by_text("Link para baixar", exact=False).count() > 0:
            return True
    except Exception:
        pass
    return False


def aguardar_rede_ou_navegacao(page, context, paginas_seguras, urls_download_rota, urls_capturadas, perfil, timeout_s=20):
    prazo = time.time() + timeout_s
    while time.time() < prazo:
        fechar_abas_anuncio(context, paginas_seguras, perfil)
        if "/download/" in (page.url or "") or urls_download_rota or urls_capturadas:
            return True
        page.wait_for_timeout(500)
    return False


def inspecionar_controles_prontos(page):
    try:
        info = page.evaluate(
            """() => {
                const items = [];
                const els = document.querySelectorAll('a, button, input, textarea, [role="button"]');
                for (let i = 0; i < els.length; i++) {
                    const el = els[i];
                    const txt = (el.innerText || el.textContent || '').trim().replace(/\\s+/g, ' ');
                    const href = el.getAttribute ? (el.getAttribute('href') || '') : '';
                    const val = ('value' in el && el.value) ? String(el.value) : '';
                    if (txt || href || val) {
                        items.push(el.tagName.toLowerCase() + ':' + txt.slice(0, 40) + '[href=' + href.slice(0, 60) + ',val=' + val.slice(0, 60) + ']');
                    }
                }
                return items.slice(0, 25);
            }"""
        )
        return info or []
    except Exception:
        return []


def buscar_links_na_pagina(page):
    encontrados = []
    pistas_debug = []
    try:
        candidatos = page.evaluate(
            """() => {
                const out = [];
                if (Array.isArray(window.__CAPTURED_LINKS__)) {
                    for (const item of window.__CAPTURED_LINKS__) out.push(String(item));
                }
                if (Array.isArray(window.__HOOK_LOGS__)) {
                    for (const item of window.__HOOK_LOGS__) out.push(String(item));
                }
                const all = document.querySelectorAll('a, button, input, textarea, div, span, script');
                for (let i = 0; i < all.length; i++) {
                    const el = all[i];
                    if (el.attributes) {
                        for (let j = 0; j < el.attributes.length; j++) {
                            const attr = el.attributes[j];
                            if (attr && attr.value && (attr.value.includes('http') || attr.value.includes('tunnel') || attr.value.includes('dlproxy'))) {
                                out.push(String(attr.value).trim());
                            }
                        }
                    }
                    if ('value' in el && el.value) out.push(String(el.value).trim());
                    const txt = (el.innerText || el.textContent || '').trim();
                    if (txt && (txt.includes('http') || txt.includes('tunnel') || txt.includes('dlproxy'))) {
                        out.push(txt.slice(0, 1200));
                    }
                }
                const html = document.documentElement ? document.documentElement.outerHTML : '';
                if (html) out.push(html);
                return out;
            }"""
        )
        for c in candidatos or []:
            for sub in re.findall(r"https?://[^\s\"'<>\\]+", str(c)):
                c_limpo = sub.replace("&amp;", "&").strip()
                if not url_invalida_ou_anuncio(c_limpo) and "ankergames.net" not in c_limpo.lower():
                    if c_limpo not in pistas_debug:
                        pistas_debug.append(c_limpo[:140])
                if e_link_direto_final(c_limpo) and c_limpo not in encontrados:
                    encontrados.append(c_limpo)
    except Exception as e:
        dbg(f"Erro ao extrair links do DOM: {e}")
    return encontrados, pistas_debug


def ler_clipboard(page):
    for _ in range(3):
        try:
            txt = (
                page.evaluate(
                    "async () => { try { return await navigator.clipboard.readText(); } catch(e) { return ''; } }"
                )
                or ""
            ).strip()
            if e_link_direto_final(txt):
                return txt
        except Exception:
            pass
        page.wait_for_timeout(200)
    return ""


def download_esta_pronto(page):
    try:
        corpo = (page.inner_text("body") or "").lower()
        return ("100% ready" in corpo) or ("download ready" in corpo)
    except Exception:
        return False


def aguardar_e_coletar_links_download(page, context, paginas_seguras, urls_capturadas, pos_clique_copiar, perfil, max_segundos=65):
    instalar_hooks_pagina(page)
    prazo = time.time() + max_segundos
    clicou_copiar = False
    logou_controles = False
    ultimas_pistas = []
    while time.time() < prazo:
        fechar_abas_anuncio(context, paginas_seguras, perfil)
        u_dom_list, pistas = buscar_links_na_pagina(page)
        if pistas:
            ultimas_pistas = pistas
        for u_dom in u_dom_list:
            if u_dom not in urls_capturadas:
                dbg(f"[{perfil}] Link direto encontrado no DOM/Hook: {u_dom}")
                urls_capturadas.append(u_dom)
        if any(e_link_direto_final(u) for u in urls_capturadas):
            return True

        clip = ler_clipboard(page)
        if clip and clip not in urls_capturadas:
            dbg(f"[{perfil}] Link direto encontrado no clipboard: {clip}")
            urls_capturadas.insert(0, clip)
            return True

        if download_esta_pronto(page):
            if not logou_controles:
                logou_controles = True
                dbg(f"[{perfil}] Controles em 100% Ready: {inspecionar_controles_prontos(page)}")

            if not clicou_copiar:
                try:
                    btn_copiar = page.locator("button, a, [role='button']").filter(
                        has_text=re.compile(r"copiar link|copy link", re.I)
                    )
                    if btn_copiar.count() > 0:
                        clicou_copiar = True
                        pos_clique_copiar[0] = True
                        acionar_elemento(btn_copiar, page, context, paginas_seguras, perfil, "Copiar link")
                        page.wait_for_timeout(2000)
                        u_pos_list, pistas_pos = buscar_links_na_pagina(page)
                        if pistas_pos:
                            ultimas_pistas = pistas_pos
                        for u_pos in u_pos_list:
                            if u_pos not in urls_capturadas:
                                dbg(f"[{perfil}] Link direto após Copiar link: {u_pos}")
                                urls_capturadas.insert(0, u_pos)
                                return True
                        clip2 = ler_clipboard(page)
                        if clip2 and clip2 not in urls_capturadas:
                            dbg(f"[{perfil}] Link direto obtido via clipboard pós-cópia: {clip2}")
                            urls_capturadas.insert(0, clip2)
                            return True
                except Exception:
                    pass

        page.wait_for_timeout(1000)

    try:
        resumo = re.sub(r"\s+", " ", (page.inner_text("body") or "")).strip()[:240]
        dbg(f"[{perfil}] Resumo da tela final: {resumo}")
        if ultimas_pistas:
            dbg(f"[{perfil}] Pistas externas no DOM: {ultimas_pistas[:5]}")
    except Exception:
        pass

    return any(e_link_direto_final(u) for u in urls_capturadas)


def extrair_com_perfil(url_alvo, perfil="desktop", headless=False, proxy_cfg=None):
    id_jogo = gerar_id_jogo(url_alvo)
    dados = {
        "id": id_jogo,
        "url_origem": url_alvo,
        "nome": id_jogo.replace("-", " ").title(),
        "versao": "",
        "extra": "",
        "tamanho": "",
        "foto": "",
        "links": {},
    }

    urls_capturadas = []
    urls_download_rota = []
    pos_clique_modal = [False]
    pos_clique_copiar = [False]
    bloqueio_cf = [False]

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
            dbg(f"[{perfil}] Proxy ativo: {proxy_cfg.get('server')} (auth={bool(proxy_cfg.get('username'))})")

        dbg(f"[{perfil}] Iniciando navegador (headless={headless})...")
        browser = p.chromium.launch(**launch_kwargs)
        context = criar_contexto_ankergames(browser, perfil=perfil, url_referencia=url_alvo)
        page = context.new_page()
        if stealth_sync:
            stealth_sync(page)
        instalar_hooks_pagina(page)

        paginas_seguras = {page}

        def _on_download(dl):
            u = (dl.url or "").strip()
            dbg(f"[{perfil}] Evento de download detectado: {u}")
            if e_link_direto_final(u) and u not in urls_capturadas:
                urls_capturadas.append(u)
            try:
                dl.cancel()
            except Exception:
                pass

        def _on_request(req):
            try:
                u = (req.url or "").strip()
                if pos_clique_copiar[0] and not url_invalida_ou_anuncio(u):
                    dbg(f"[{perfil}] REQ pós-copiar: {req.method} {u[:180]}")
                elif pos_clique_modal[0] and "ankergames.net" in u and not url_invalida_ou_anuncio(u):
                    dbg(f"[{perfil}] REQ pós-modal: {req.method} {u[:140]}")
                if "/download/" in u and "ankergames.net" in u and u not in urls_download_rota:
                    dbg(f"[{perfil}] Rota /download/ detectada: {u}")
                    urls_download_rota.append(u)
                if e_link_direto_final(u) and u not in urls_capturadas:
                    dbg(f"[{perfil}] Requisição de link direto detectada: {u}")
                    urls_capturadas.append(u)
            except Exception:
                pass

        def _on_response(resp):
            try:
                u = (resp.url or "").strip()
                loc = (resp.headers.get("location") or "").strip()
                cd = (resp.headers.get("content-disposition") or "").lower()
                ct = (resp.headers.get("content-type") or "").lower()

                if pos_clique_copiar[0] and not url_invalida_ou_anuncio(u):
                    dbg(f"[{perfil}] RESP pós-copiar: {resp.status} {u[:180]} loc={loc[:100]}")
                elif pos_clique_modal[0] and "ankergames.net" in u and not url_invalida_ou_anuncio(u):
                    dbg(f"[{perfil}] RESP pós-modal: {resp.status} {u[:140]} loc={loc[:100]}")

                if "/download/" in loc and loc not in urls_download_rota:
                    urls_download_rota.append(urljoin(url_alvo, loc))

                if ("/download/" in (page.url or "") or "ankergames.net" in u or pos_clique_copiar[0]) and resp.status in (
                    200,
                    201,
                    302,
                    403,
                    407,
                    419,
                    422,
                    429,
                ):
                    try:
                        corpo_resp = resp.text() or ""
                        if "just a moment" in corpo_resp.lower() and resp.status == 403:
                            bloqueio_cf[0] = True
                            dbg(f"[{perfil}] Desafio Cloudflare (403 Just a moment...) em {u}")
                        if pos_clique_copiar[0] and "ankergames.net" in u and resp.status == 200 and corpo_resp:
                            dbg(f"[{perfil}] BODY pós-copiar ({u[:90]}): {corpo_resp[:220]}")
                        for m in re.findall(
                            r"https?://[^\"'\\\s<>]+/download/[^\"'\\\s<>]+|/download/[A-Za-z0-9_\-./=]+",
                            corpo_resp,
                        ):
                            full_dl = urljoin(url_alvo, m.replace("\\/", "/"))
                            if full_dl not in urls_download_rota:
                                urls_download_rota.append(full_dl)
                        for m in re.findall(r"https?://[^\"'\\\s<>]+", corpo_resp):
                            limpo_dl = m.replace("\\/", "/").strip()
                            if e_link_direto_final(limpo_dl) and limpo_dl not in urls_capturadas:
                                dbg(f"[{perfil}] URL externa encontrada na resposta: {limpo_dl[:160]}")
                                urls_capturadas.append(limpo_dl)
                    except Exception:
                        pass

                for cand in (u, loc):
                    if cand and e_link_direto_final(cand) and cand not in urls_capturadas:
                        if "attachment" in cd or "dlproxy" in cand.lower() or "tunnel" in cand.lower() or "octet-stream" in ct or any(
                            ext in cand.lower() for ext in (".zip", ".rar", ".7z", ".iso", "token=")
                        ):
                            dbg(f"[{perfil}] Resposta/Redirect direto detectado: {cand[:160]}")
                            urls_capturadas.append(cand)
            except Exception:
                pass

        page.on("download", _on_download)
        page.on("request", _on_request)
        page.on("response", _on_response)

        try:
            dbg(f"[{perfil}] Abrindo página do jogo: {url_alvo}")
            page.goto(url_alvo, wait_until="domcontentloaded", timeout=60000)
            instalar_hooks_pagina(page)
            aguardar_cloudflare(page, context, paginas_seguras, perfil, max_segundos=55)
            fechar_abas_anuncio(context, paginas_seguras, perfil)
            simular_leitura_humana(page, perfil)

            titulo = ""
            h1 = page.locator("h1").first
            if h1.count() > 0:
                titulo = (h1.inner_text() or "").strip()
            dados["nome"] = limpar_nome_jogo(titulo or page.title(), id_jogo)

            corpo = page.inner_text("body") or ""
            dados["versao"] = extrair_versao(titulo + "\n" + corpo)
            dados["tamanho"] = extrair_tamanho(corpo)

            og = page.locator('meta[property="og:image"]').first
            if og.count() > 0:
                foto = (og.get_attribute("content") or "").strip()
                if foto:
                    dados["foto"] = urljoin(url_alvo, foto)

            dbg(f"[{perfil}] Metadados -> nome='{dados['nome']}', versao='{dados['versao']}', tamanho='{dados['tamanho']}'")

            btn_dl_jogo = page.locator("button:has-text('Download'), a:has-text('Download')")
            acionar_elemento(btn_dl_jogo, page, context, paginas_seguras, perfil, "Download na página")

            if not modal_download_visivel(page):
                page.wait_for_timeout(700)
                fechar_abas_anuncio(context, paginas_seguras, perfil)
                acionar_elemento(btn_dl_jogo, page, context, paginas_seguras, perfil, "Download na página (2ª tentativa)")

            dialog = page.get_by_role("dialog")
            btn_direct = dialog.locator("a, button").filter(has_text=re.compile(r"^Download", re.I))
            if btn_direct.count() == 0:
                btn_direct = page.locator("a[href='#'][type='submit'], a:has-text('Download')").last

            pos_clique_modal[0] = True
            acionar_elemento(btn_direct, page, context, paginas_seguras, perfil, "Download Direct no modal")

            aguardar_rede_ou_navegacao(
                page, context, paginas_seguras, urls_download_rota, urls_capturadas, perfil, timeout_s=20
            )

            if "/download/" not in (page.url or "") and urls_download_rota:
                alvo_dl = urls_download_rota[0]
                dbg(f"[{perfil}] Navegando diretamente para rota de download: {alvo_dl}")
                try:
                    page.goto(alvo_dl, wait_until="domcontentloaded", timeout=30000)
                    fechar_abas_anuncio(context, paginas_seguras, perfil)
                except Exception as e:
                    dbg(f"[{perfil}] Aviso ao navegar para {alvo_dl}: {e}")

            instalar_hooks_pagina(page)
            dbg(f"[{perfil}] URL atual após modal: {page.url}")

            aguardar_cloudflare(page, context, paginas_seguras, perfil, max_segundos=55)
            aguardar_e_coletar_links_download(
                page, context, paginas_seguras, urls_capturadas, pos_clique_copiar, perfil, max_segundos=65
            )
            fechar_abas_anuncio(context, paginas_seguras, perfil)

            links_reais = [u for u in urls_capturadas if e_link_direto_final(u)]
            if links_reais:
                dados["links"]["direct"] = links_reais[0]
                for idx, u_alt in enumerate(links_reais[1:], start=2):
                    dados["links"][f"mirror_{idx}"] = u_alt
                dbg(f"[{perfil}] Links diretos capturados: {dados['links']}")
            elif bloqueio_cf[0]:
                dbg(f"[{perfil}] Bloqueado pela verificação Cloudflare (403) neste ambiente/IP.")
            else:
                dbg(f"[{perfil}] Nenhum link direto (dlproxy/arquivo) capturado nesta execução; nada gravado para evitar tela intermediária.")

        except Exception as e:
            print(f"❌ [{perfil}] Erro ao extrair '{url_alvo}': {e}", flush=True)
        finally:
            browser.close()

    return dados


def extrair_dados_ankergames(url_alvo, headless=False, perfis=("desktop", "mobile")):
    ultimo_resultado = None
    proxies_tentar = PROXIES_DISPONIVEIS if PROXIES_DISPONIVEIS else [None]
    for proxy_cfg in proxies_tentar:
        for perfil in perfis:
            res = extrair_com_perfil(url_alvo, perfil=perfil, headless=headless, proxy_cfg=proxy_cfg)
            ultimo_resultado = res
            if res.get("links"):
                return res
    return ultimo_resultado


def salvar_firebase(dados, modo="novo"):
    id_jogo = dados["id"]
    links_novos = {
        k: v for k, v in (dados.get("links") or {}).items() if e_link_direto_final(v)
    }
    if not links_novos:
        print(f"⚠️ Nenhum link direto capturado para '{id_jogo}'. Nada gravado no Firebase.", flush=True)
        return False

    ref = obter_ref_firebase(id_jogo)
    atual = ref.get() or {}
    if not isinstance(atual, dict):
        atual = {}

    links_antigos = {
        k: v
        for k, v in (atual.get("links") or {}).items()
        if isinstance(atual.get("links"), dict) and e_link_direto_final(v)
    }

    if modo == "atualizar":
        if not atual:
            print(f"⏩ '{id_jogo}' não está cadastrado ainda (modo atualizar ignora novos).", flush=True)
            return True

        links_finais = dict(links_antigos)
        mudou_link = False
        for k, v_novo in links_novos.items():
            v_antigo = links_finais.get(k)
            if v_novo and v_novo != v_antigo:
                links_finais[k] = v_novo
                mudou_link = True

        versao_nova = dados.get("versao") or atual.get("versao") or ""
        versao_antiga = atual.get("versao") or ""
        mudou_versao = bool(versao_nova and versao_nova != versao_antiga)

        if not mudou_link and not mudou_versao and not FORCE_UPDATE:
            print(f"⏩ '{id_jogo}' sem atualização de link ou versão. Nada alterado.", flush=True)
            return True

        payload = dict(atual)
        payload["links"] = links_finais
        if versao_nova:
            payload["versao"] = versao_nova
        if dados.get("tamanho"):
            payload["tamanho"] = dados["tamanho"]
        if dados.get("foto"):
            payload["foto"] = dados["foto"]
        payload["url_origem"] = dados.get("url_origem") or atual.get("url_origem") or ""
        payload["fonte"] = "ankergames"

        ref.set(payload)
        print(
            f"♻️ '{id_jogo}' RENOVADO no Firebase | Versão: {payload.get('versao') or '-'} | Links: {len(links_finais)}",
            flush=True,
        )
        return True

    payload = {
        "id": id_jogo,
        "nome": dados.get("nome") or atual.get("nome") or id_jogo,
        "versao": dados.get("versao") or atual.get("versao") or "",
        "extra": dados.get("extra") or atual.get("extra") or "",
        "tamanho": dados.get("tamanho") or atual.get("tamanho") or "",
        "foto": dados.get("foto") or atual.get("foto") or "",
        "links": links_novos,
        "url_origem": dados["url_origem"],
        "fonte": "ankergames",
    }

    if not FORCE_UPDATE and atual == payload:
        print(f"⏩ '{id_jogo}' já está igual no Firebase.", flush=True)
        return True

    ref.set(payload)
    print(
        f"✅ Firebase PC atualizado -> ID: {id_jogo} | Versão: {payload['versao'] or '-'} | "
        f"Tamanho: {payload['tamanho'] or '-'} | Links: {len(payload['links'])}",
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
                if isinstance(item, dict) and item.get("fonte") == "ankergames":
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
    if "--headed" in flags or "--local" in flags:
        headless_exec = False
    elif "--headless" in flags:
        headless_exec = True

    if pos and pos[0].startswith("http"):
        u = pos[0].strip()
        res = extrair_dados_ankergames(u, headless=headless_exec, perfis=perfis_exec)
        if salvar_firebase(res, modo=modo_exec):
            registrar_na_lista(u)
    elif modo_exec == "atualizar":
        urls = carregar_urls_para_atualizar()
        if not urls:
            print("⚠️ Nenhuma URL encontrada para atualizar.", flush=True)
        for u in urls:
            res = extrair_dados_ankergames(u, headless=headless_exec, perfis=perfis_exec)
            salvar_firebase(res, modo="atualizar")
    elif os.path.exists(ARQUIVO_JOGOS):
        with open(ARQUIVO_JOGOS, "r", encoding="utf-8") as f:
            urls = [l.strip() for l in f if l.strip() and not l.strip().startswith("#")]
        if not urls:
            print(f"⚠️ Nenhum link em '{ARQUIVO_JOGOS}'.", flush=True)
        for u in urls:
            res = extrair_dados_ankergames(u, headless=headless_exec, perfis=perfis_exec)
            salvar_firebase(res, modo="novo")
    else:
        print(
            "Uso: python ankergames/extrair_ankergames.py <url_do_jogo> [--novo|--atualizar] [--desktop|--mobile|--ambos] [--headed] [--force]",
            flush=True,
        )
