import os
import re
import sys
import json
import time
import shutil
import subprocess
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

# Teste sem proxy: desativa/oculta o uso de proxy por padrao durante o teste
USAR_PROXY_TESTE = False
SEM_PROXY = (not USAR_PROXY_TESTE) or (
    os.environ.get("SEM_PROXY", "1").strip().lower() in ("1", "true", "yes")
)

PASTA_BASE = os.path.dirname(os.path.abspath(__file__))
ARQUIVO_JOGOS = os.path.join(PASTA_BASE, "jogos.txt")

DOMINIOS_IGNORADOS = (
    "steamrip.com",
    "filekeeper.net",
    "filekeeper",
    "filek",
    "realintelligence360.com",
    "cloudflare.com",
    "challenges.cloudflare.com",
    "cloudflarecaptcha.com",
    "dnstest.dev",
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
    "javascript:",
)

SERVIDORES_CONHECIDOS = (
    "filesyard",
    "datanodes",
    "datanode",
    "fileditch",
    "vikingfile",
    "viking",
    "datavaults",
    "1fichier",
    "gofile",
    "pixeldrain",
    "buzzheavier",
    "bzzhr",
    "megadb",
    "akirabox",
    "akira",
    "mediafire",
    "modsfire",
    "uploadhaven",
    "qiwi",
    "ranoz",
    "bowfile",
    "hexupload",
)

MAPA_ALIASES_SERVIDOR = {
    "bzzhr": "buzzheavier",
    "datanode": "datanodes",
    "viking": "vikingfile",
    "akira": "akirabox",
}


def tem_display_ativo():
    if os.name == "nt":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def caminho_xvfb_run():
    if os.name == "nt":
        return None
    return shutil.which("xvfb-run")


def garantir_xvfb_se_necessario(headless_solicitado):
    """Se o modo for headed e nao houver DISPLAY, tenta relancar via xvfb-run."""
    if headless_solicitado or tem_display_ativo():
        return False
    if os.environ.get("XVFB_RELAUNCHED") == "1":
        return False
    xvfb_bin = caminho_xvfb_run()
    if xvfb_bin:
        env = os.environ.copy()
        env["XVFB_RELAUNCHED"] = "1"
        cmd = [xvfb_bin, "-a", sys.executable, os.path.abspath(__file__), *sys.argv[1:]]
        proc = subprocess.run(cmd, env=env)
        sys.exit(proc.returncode)
    return False


def resolver_headless(headless_solicitado, forcar_headed=False):
    if forcar_headed and tem_display_ativo():
        return False
    if not headless_solicitado and not tem_display_ativo():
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


def obter_ref_firebase(id_jogo):
    if not FIREBASE_CREDENTIALS_JSON:
        raise RuntimeError("FIREBASE_CREDENTIALS_JSON não configurado nos Secrets do GitHub.")

    if not firebase_admin._apps:
        info = json.loads(FIREBASE_CREDENTIALS_JSON)
        cred = credentials.Certificate(info)
        firebase_admin.initialize_app(cred, {"databaseURL": FIREBASE_DB_URL})

    return db.reference(f"jogos/{id_jogo}")


def gerar_id_jogo(url_origem):
    path = urlparse(url_origem).path.strip("/")
    partes = [p for p in path.split("/") if p and p.lower() not in ("games", "game")]
    slug = partes[-1] if partes else "jogo-steamrip"
    slug = re.sub(r"\.(html|php)$", "", slug, flags=re.IGNORECASE).lower()
    slug = re.sub(r"[^a-z0-9-]+", "-", slug).strip("-")
    return slug or "jogo-steamrip"


def limpar_nome_jogo(titulo_raw, id_jogo):
    t = (titulo_raw or "").strip()
    t = re.sub(r"\s*[\|\-–—]\s*SteamRIP.*$", "", t, flags=re.IGNORECASE).strip()
    t = re.sub(r"\s*Free\s*Download.*$", "", t, flags=re.IGNORECASE).strip()
    t = re.sub(r"\s+", " ", t).strip()
    if t and t.lower() not in ("steamrip", "home", "just a moment...", "attention required!"):
        return t
    return id_jogo.replace("-", " ").title()


def extrair_campo_rotulado(texto_corpo, rotulos):
    if not texto_corpo:
        return ""
    for rot in rotulos:
        m = re.search(
            rf"(?:^|\n)\s*{re.escape(rot)}\s*[:\-–—]?\s*\n?\s*([^\n\r]+)",
            texto_corpo,
            flags=re.IGNORECASE,
        )
        if m:
            val = re.sub(r"\s+", " ", m.group(1)).strip()
            if val and val.upper() not in ("SIZE", "VERSION", "SOURCE", "BUILD", "PLATFORM", "TOTAL"):
                return val

        m2 = re.search(
            rf"\b{re.escape(rot)}\b\s*[:\-–—]?\s*([^\n\r]+)",
            texto_corpo,
            flags=re.IGNORECASE,
        )
        if m2:
            val = re.sub(r"\s+", " ", m2.group(1)).strip()
            if val:
                return val
    return ""


def extrair_versao(titulo_completo, texto_corpo):
    val_rot = extrair_campo_rotulado(texto_corpo, ["VERSION", "Version"])
    if val_rot:
        m = re.search(r"v?\d+(?:\.\d+){0,4}", val_rot, flags=re.IGNORECASE)
        if m:
            v = m.group(0).strip()
            return v if v.lower().startswith("v") else "v" + v
        return val_rot

    for fonte in (titulo_completo or "", texto_corpo or ""):
        m = re.search(r"\bv\d+(?:\.\d+){0,4}\b", fonte, flags=re.IGNORECASE)
        if m:
            return m.group(0)
    return ""


def extrair_tamanho(texto_corpo):
    val_rot = extrair_campo_rotulado(texto_corpo, ["SIZE", "Game Size", "Tamanho", "TOTAL SIZE", "Total"])
    if val_rot:
        m = re.search(r"([0-9]+(?:[.,][0-9]+)?\s*(?:GB|MB|TB))", val_rot, flags=re.IGNORECASE)
        if m:
            return re.sub(r"\s+", " ", m.group(1)).replace(",", ".").strip()

    if texto_corpo:
        m_geral = re.search(
            r"(?:total|size|tamanho)[^0-9]{0,20}([0-9]+(?:[.,][0-9]+)?\s*(?:GB|MB|TB))",
            texto_corpo,
            flags=re.IGNORECASE,
        )
        if m_geral:
            return re.sub(r"\s+", " ", m_geral.group(1)).replace(",", ".").strip()
    return ""


def extrair_extra(texto_corpo):
    extras = []
    source_val = extrair_campo_rotulado(texto_corpo, ["SOURCE", "Source"])
    if source_val and len(source_val) <= 45:
        extras.append(source_val)

    for pat in (
        r"\+\s*Multiplayer(?:\s*Fix)?",
        r"\+\s*Online(?:\s*Fix)?",
        r"\+\s*All\s*(?:DLCs?|add-ons?)",
        r"All\s*DLCs?",
        r"Deluxe\s*Edition",
        r"Complete\s*Edition",
        r"Gold\s*Edition",
        r"Ultimate\s*Edition",
    ):
        for achado in re.findall(pat, texto_corpo or "", flags=re.IGNORECASE):
            limpo = re.sub(r"\s+", " ", achado).strip()
            if limpo.lower() not in [x.lower() for x in extras]:
                extras.append(limpo)

    return " ".join(extras).strip()


def url_parece_anuncio_ou_invalida(url):
    if not url or not url.startswith(("http://", "https://", "magnet:")):
        return True
    u = url.lower().strip()
    if (
        "utm_source=" in u
        or "utm_campaign=" in u
        or "click_id=" in u
        or "/click?key=" in u
    ):
        return True
    if any(bad in u for bad in DOMINIOS_IGNORADOS):
        return True
    if any(p in u for p in ("/error", "referrer", "vpn", "adblock", "popup")):
        return True
    return False


def normalizar_chave_servidor(nome_srv, url=""):
    base = (nome_srv or "").strip()
    if not base and url:
        try:
            host = urlparse(url).netloc.lower().replace("www.", "")
            base = host.split(".")[0] if host else "mirror"
        except Exception:
            base = "mirror"
    chave = re.sub(r"[^a-z0-9]+", "_", base.lower()).strip("_")
    if chave in ("filek", "filekeeper"):
        return ""
    chave = MAPA_ALIASES_SERVIDOR.get(chave, chave)
    return chave or "mirror"


def fechar_abas_anuncio(context, paginas_seguras):
    capturadas = []
    for p in list(context.pages):
        if p not in paginas_seguras:
            u = (p.url or "").strip()
            if u and not url_parece_anuncio_ou_invalida(u):
                capturadas.append(u)
            try:
                p.close()
            except Exception:
                pass
    return capturadas


def pagina_em_desafio_cloudflare(page):
    try:
        titulo = (page.title() or "").lower()
        corpo = (page.inner_text("body") or "").lower()[:600]
        html_topo = (page.content() or "").lower()[:2500]
        return (
            "just a moment" in titulo
            or "checking your browser" in corpo
            or "verify you are human" in corpo
            or "performing security verification" in corpo
            or "challenge-platform" in html_topo
        )
    except Exception:
        return False


def aguardar_desafio_cloudflare(page, max_segundos=16):
    prazo = time.time() + max_segundos
    passo = 0
    while time.time() < prazo:
        if not pagina_em_desafio_cloudflare(page):
            return False
        try:
            page.mouse.move(300 + (passo * 45) % 600, 220 + (passo * 35) % 300)
            if passo % 4 == 3:
                page.mouse.click(520, 320)
        except Exception:
            pass
        passo += 1
        page.wait_for_timeout(1000)
    return pagina_em_desafio_cloudflare(page)


def limpar_clipboard(aba):
    try:
        aba.evaluate(
            "async () => { try { await navigator.clipboard.writeText(''); } catch(e) {} }"
        )
    except Exception:
        pass


def tentar_ler_clipboard(aba):
    try:
        txt = (
            aba.evaluate(
                "async () => { try { return await navigator.clipboard.readText(); } catch(e) { return ''; } }"
            )
            or ""
        ).strip()
        if txt and not url_parece_anuncio_ou_invalida(txt):
            return txt
    except Exception:
        pass
    return ""


def _registrar_link(links_extraidos, urls_ja_coletadas, nome_srv, url):
    u = (url or "").strip()
    if not u or u in urls_ja_coletadas or url_parece_anuncio_ou_invalida(u):
        return
    chave = normalizar_chave_servidor(nome_srv, u)
    if not chave:
        return
    urls_ja_coletadas.add(u)
    if chave not in links_extraidos:
        links_extraidos[chave] = u
    else:
        idx = 2
        while f"{chave}_{idx}" in links_extraidos:
            idx += 1
        links_extraidos[f"{chave}_{idx}"] = u


def extrair_links_e_mirrors_pagina(context, page, paginas_seguras, url_base=""):
    links_extraidos = {}
    urls_ja_coletadas = set()

    try:
        candidatos_dom = page.evaluate(
            """() => {
                const out = [];
                const pushUrl = (u, label) => {
                    if (!u) return;
                    const s = String(u).trim();
                    if (s.startsWith('http') || s.startsWith('magnet:') || s.startsWith('/')) {
                        out.push({ url: s, label: (label || '').trim() });
                    }
                };
                for (const a of document.querySelectorAll('a[href]')) {
                    const txt = (a.innerText || a.textContent || a.getAttribute('title') || a.getAttribute('aria-label') || '').trim();
                    pushUrl(a.getAttribute('href'), txt);
                }
                for (const b of document.querySelectorAll('button, [role="button"], a, div')) {
                    const txt = (b.innerText || b.textContent || b.getAttribute('title') || b.getAttribute('aria-label') || '').trim();
                    for (const attr of ['data-href', 'data-url', 'data-link']) {
                        if (b.hasAttribute(attr)) pushUrl(b.getAttribute(attr), txt);
                    }
                }
                return out;
            }"""
        ) or []
    except Exception:
        candidatos_dom = []

    for item in candidatos_dom:
        raw_u = (item.get("url") or "").strip()
        u = urljoin(url_base, raw_u) if raw_u.startswith("/") and url_base else raw_u
        lbl = (item.get("label") or "").strip()
        if not u or url_parece_anuncio_ou_invalida(u):
            continue
        low_u = u.lower()
        low_l = lbl.lower()
        if any(srv in low_u or srv in low_l for srv in SERVIDORES_CONHECIDOS) or u.startswith("magnet:"):
            _registrar_link(links_extraidos, urls_ja_coletadas, lbl, u)

    # Localiza blocos com nome de servidor + botao DOWNLOAD HERE proximo
    padrao_srvs = "|".join(re.escape(s) for s in SERVIDORES_CONHECIDOS)
    blocos_dl = page.evaluate(
        f"""() => {{
            const rx = new RegExp('\\\\b({padrao_srvs})\\\\b', 'i');
            const btns = Array.from(document.querySelectorAll('a, button, [role="button"]')).filter(el => {{
                const r = el.getBoundingClientRect();
                const t = (el.innerText || el.textContent || '').trim();
                return r.width > 0 && r.height > 0 && /download\\s*here|^download$/i.test(t);
            }});

            return btns.map((btn, idx) => {{
                const bRect = btn.getBoundingClientRect();
                let srvNome = '';
                let cur = btn.parentElement;
                for (let depth = 0; depth < 5 && cur; depth++) {{
                    const prevs = [];
                    let sib = cur.previousElementSibling;
                    for (let s = 0; s < 3 && sib; s++) {{
                        prevs.push((sib.innerText || sib.textContent || '').trim());
                        sib = sib.previousElementSibling;
                    }}
                    const candText = [...prevs, (cur.innerText || cur.textContent || '').trim()].join(' ');
                    const m = candText.match(rx);
                    if (m) {{
                        srvNome = m[1];
                        break;
                    }}
                    cur = cur.parentElement;
                }}

                if (!srvNome) {{
                    const headingCands = Array.from(document.querySelectorAll('h1, h2, h3, h4, h5, h6, p, div, span, strong'));
                    let bestDist = Infinity;
                    for (const h of headingCands) {{
                        if (h.children.length > 2) continue;
                        const t = (h.innerText || h.textContent || '').trim();
                        if (!t || t.length > 35) continue;
                        const m = t.match(rx);
                        if (!m) continue;
                        const hRect = h.getBoundingClientRect();
                        if (hRect.bottom <= bRect.top + 10) {{
                            const dist = Math.abs(bRect.top - hRect.bottom) + Math.abs(bRect.left - hRect.left) * 0.5;
                            if (dist < bestDist && dist < 450) {{
                                bestDist = dist;
                                srvNome = m[1];
                            }}
                        }}
                    }}
                }}

                const href = btn.tagName === 'A' ? (btn.getAttribute('href') || '').trim() : '';
                const dataUrl = (btn.getAttribute('data-href') || btn.getAttribute('data-url') || btn.getAttribute('data-link') || '').trim();
                return {{
                    index: idx,
                    servidor: srvNome || ('mirror_' + (idx + 1)),
                    href: href || dataUrl
                }};
            }});
        }}"""
    ) or []

    for bloco in blocos_dl[:20]:
        srv_nome = (bloco.get("servidor") or "").strip()
        href_raw = (bloco.get("href") or "").strip()
        href_full = urljoin(url_base, href_raw) if href_raw.startswith("/") and url_base else href_raw

        if href_full and not url_parece_anuncio_ou_invalida(href_full):
            _registrar_link(links_extraidos, urls_ja_coletadas, srv_nome, href_full)
            continue

        try:
            url_antes = page.url or ""
            limpar_clipboard(page)
            btns_loc = page.locator("a, button, [role='button']").filter(
                has_text=re.compile(r"^(?:download\s*here|download)$", re.IGNORECASE)
            )
            idx = bloco.get("index", 0)
            if idx < btns_loc.count():
                alvo = btns_loc.nth(idx)
                alvo.scroll_into_view_if_needed(timeout=3000)
                alvo.click(timeout=4000)
                page.wait_for_timeout(1200)

                abas_urls = fechar_abas_anuncio(context, paginas_seguras)
                for u_aba in abas_urls:
                    _registrar_link(links_extraidos, urls_ja_coletadas, srv_nome, u_aba)

                url_depois = (page.url or "").strip()
                if url_depois and url_depois != url_antes and not url_parece_anuncio_ou_invalida(url_depois):
                    _registrar_link(links_extraidos, urls_ja_coletadas, srv_nome, url_depois)
                    try:
                        page.goto(url_antes, wait_until="domcontentloaded", timeout=35000)
                        page.wait_for_timeout(1200)
                    except Exception:
                        pass

                clip_url = tentar_ler_clipboard(page)
                if clip_url:
                    _registrar_link(links_extraidos, urls_ja_coletadas, srv_nome, clip_url)
        except Exception:
            fechar_abas_anuncio(context, paginas_seguras)

    return links_extraidos


def extrair_dados_steamrip(url_alvo, headless=False, forcar_headed=False):
    print(f"🔎 Extraindo SteamRIP: {url_alvo}")
    id_jogo = gerar_id_jogo(url_alvo)

    resultado = {
        "id": id_jogo,
        "url_origem": url_alvo,
        "nome": id_jogo.replace("-", " ").title(),
        "versao": "",
        "extra": "",
        "tamanho": "",
        "foto": "",
        "links": {},
    }

    headless_efetivo = resolver_headless(headless, forcar_headed=forcar_headed)
    proxies_tentar = [] if SEM_PROXY else (PROXIES_DISPONIVEIS if PROXIES_DISPONIVEIS else [None])
    proxy_cfg = proxies_tentar[0] if proxies_tentar else None

    with sync_playwright() as p:
        launch_kwargs = {
            "headless": headless_efetivo,
            "args": [
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--window-size=1366,768",
            ],
        }
        if proxy_cfg and not SEM_PROXY:
            launch_kwargs["proxy"] = proxy_cfg

        browser = p.chromium.launch(**launch_kwargs)

        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1366, "height": 768},
            locale="en-US",
            permissions=["clipboard-read", "clipboard-write"],
        )

        page = context.new_page()
        if stealth_sync:
            stealth_sync(page)
        else:
            page.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
            )

        paginas_seguras = {page}

        try:
            page.goto(url_alvo, wait_until="domcontentloaded", timeout=90000)
            aguardar_desafio_cloudflare(page, max_segundos=14)
            page.wait_for_timeout(2500)
            fechar_abas_anuncio(context, paginas_seguras)

            titulo_completo = ""
            try:
                h1 = page.locator("h1").first
                if h1.count() > 0:
                    titulo_completo = (h1.inner_text() or "").strip()
            except Exception:
                pass

            if not titulo_completo:
                titulo_completo = (page.title() or "").strip()

            texto_corpo = ""
            try:
                texto_corpo = page.evaluate(
                    """() => {
                        const linhas = [];
                        document.querySelectorAll('tr, dl, .flex, .grid, li, p').forEach(el => {
                            const txt = (el.innerText || '').trim();
                            if (txt && txt.length < 220 && /size|version|source|build|released/i.test(txt)) {
                                linhas.push(txt.replace(/\\s*\\n+\\s*/g, ' : '));
                            }
                        });
                        const root = document.querySelector('main, article, .container, body');
                        const baseTxt = root ? (root.innerText || '') : '';
                        return linhas.join('\\n') + '\\n' + baseTxt;
                    }"""
                ) or ""
            except Exception:
                texto_corpo = ""

            resultado["nome"] = limpar_nome_jogo(titulo_completo, id_jogo)
            resultado["versao"] = extrair_versao(titulo_completo, texto_corpo)
            resultado["tamanho"] = extrair_tamanho(texto_corpo)
            resultado["extra"] = extrair_extra(texto_corpo)

            foto_url = ""
            try:
                og_img = page.locator('meta[property="og:image"]').first
                if og_img.count() > 0:
                    foto_url = (og_img.get_attribute("content") or "").strip()
            except Exception:
                pass

            if not foto_url:
                try:
                    imgs = page.eval_on_selector_all(
                        "main img, article img, img",
                        """els => els.map(e => e.getAttribute('src') || e.getAttribute('data-src') || '')""",
                    )
                    for src in imgs:
                        s = (src or "").strip()
                        if (
                            s.startswith("http")
                            and not url_parece_anuncio_ou_invalida(s)
                            and "logo" not in s.lower()
                            and "icon" not in s.lower()
                        ):
                            foto_url = s
                            break
                except Exception:
                    pass

            if foto_url and not url_parece_anuncio_ou_invalida(foto_url):
                resultado["foto"] = urljoin(url_alvo, foto_url)

            resultado["links"] = extrair_links_e_mirrors_pagina(
                context, page, paginas_seguras, url_base=page.url or url_alvo
            )

        except Exception as e:
            print(f"❌ Erro ao extrair '{url_alvo}': {e}")

        browser.close()

    return resultado


def salvar_jogo_firebase(dados_novos):
    id_jogo = dados_novos["id"]
    tem_metadados = any(
        bool(dados_novos.get(campo))
        for campo in ("nome", "versao", "extra", "tamanho", "foto")
    )
    if not dados_novos.get("links") and not tem_metadados:
        print(f"⚠️ Nenhum dado ou link válido encontrado para '{id_jogo}'. Nada enviado ao Firebase.")
        return False

    try:
        ref = obter_ref_firebase(id_jogo)
        atual = ref.get() or {}
        if not isinstance(atual, dict):
            atual = {}

        links_finais = {}
        for k, v in (dados_novos.get("links") or {}).items():
            chave = normalizar_chave_servidor(k, v or "")
            if chave and not url_parece_anuncio_ou_invalida(v or ""):
                links_finais[chave] = v

        if not links_finais and isinstance(atual.get("links"), dict) and atual.get("links"):
            for k, v in atual.get("links").items():
                chave = normalizar_chave_servidor(k, v or "")
                if chave and not url_parece_anuncio_ou_invalida(v or ""):
                    links_finais[chave] = v

        mudou_links = (atual.get("links") or {}) != links_finais
        mudou_versao = (atual.get("versao") or "") != (dados_novos.get("versao") or "")
        mudou_extra = (atual.get("extra") or "") != (dados_novos.get("extra") or "")
        mudou_nome = (atual.get("nome") or "") != (dados_novos.get("nome") or "")
        mudou_tamanho = (atual.get("tamanho") or "") != (dados_novos.get("tamanho") or "")
        mudou_foto = (atual.get("foto") or "") != (dados_novos.get("foto") or "")

        if not FORCE_UPDATE and not any((
            mudou_links,
            mudou_versao,
            mudou_extra,
            mudou_nome,
            mudou_tamanho,
            mudou_foto,
        )):
            print(
                f"⏩ '{id_jogo}' sem alterações em links, versão ou extra "
                f"({dados_novos.get('versao') or 'sem versão'}). Ignorado."
            )
            return True

        motivos = []
        if mudou_links:
            motivos.append("links")
        if mudou_versao:
            motivos.append("versão")
        if mudou_extra:
            motivos.append("extra")
        if mudou_nome:
            motivos.append("nome")
        if mudou_tamanho:
            motivos.append("tamanho")
        if mudou_foto:
            motivos.append("foto")

        payload = {
            "id": id_jogo,
            "nome": dados_novos["nome"],
            "versao": dados_novos["versao"],
            "extra": dados_novos["extra"],
            "tamanho": dados_novos["tamanho"],
            "foto": dados_novos["foto"],
            "links": links_finais,
            "url_origem": dados_novos["url_origem"],
            "fonte": "steamrip",
        }

        ref.set(payload)
        print(
            f"✅ Firebase PC atualizado [{', '.join(motivos) or 'forçado'}] -> ID: {id_jogo} | "
            f"Versão: {payload['versao'] or '-'} | "
            f"Extra: {payload['extra'] or '-'} | "
            f"Tamanho: {payload['tamanho'] or '-'} | "
            f"Links: {len(payload['links'])}"
        )
        if payload["links"]:
            print("🔗 Links gravados:", json.dumps(payload["links"], indent=2, ensure_ascii=False))
        return True
    except Exception as e:
        print(f"❌ Erro ao salvar no Firebase: {e}")
        return False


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
        print(f"📝 Adicionado ao {ARQUIVO_JOGOS}: {url_alvo}")


def processar_url(url_alvo, headless=False, forcar_headed=False):
    url_limpa = (url_alvo or "").strip()
    if not url_limpa.startswith(("http://", "https://")):
        print(f"⚠️ URL inválida ignorada: {url_alvo}")
        return

    print("\n==================================================")
    dados = extrair_dados_steamrip(url_limpa, headless=headless, forcar_headed=forcar_headed)
    ok = salvar_jogo_firebase(dados)
    if ok:
        registrar_na_lista(url_limpa)


if __name__ == "__main__":
    raw = sys.argv[1:]
    flags = {a for a in raw if a.startswith("--")}
    args = [a for a in raw if not a.startswith("--")]

    if "--force" in flags:
        FORCE_UPDATE = True
    elif "--no-force" in flags:
        FORCE_UPDATE = False

    headless_exec = HEADLESS_MODE
    forcar_headed_exec = False
    if "--local" in flags:
        headless_exec = False
        forcar_headed_exec = True
    elif "--headed" in flags:
        headless_exec = False
    elif "--headless" in flags:
        headless_exec = True

    garantir_xvfb_se_necessario(headless_exec)

    if args and args[0].strip().startswith("http"):
        processar_url(args[0].strip(), headless=headless_exec, forcar_headed=forcar_headed_exec)
    elif os.path.exists(ARQUIVO_JOGOS):
        with open(ARQUIVO_JOGOS, "r", encoding="utf-8") as f:
            urls = [linha.strip() for linha in f if linha.strip() and not linha.strip().startswith("#")]

        print(f"🤖 Modo automático iniciado. {len(urls)} jogo(s) no {ARQUIVO_JOGOS}.")
        for u in urls:
            processar_url(u, headless=headless_exec, forcar_headed=forcar_headed_exec)
    else:
        print(f"⚠️ Nenhum '{ARQUIVO_JOGOS}' encontrado e nenhuma URL manual passada.")
