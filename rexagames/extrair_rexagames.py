import os
import re
import sys
import json
import time
import random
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
    "rexagames.com",
    "zeilink.net",
    "filekeeper.net",
    "filekeeper",
    "filek",
    "w3.org",
    "dgoldsaidthewal.org",
    "realintelligence360.com",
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

MAPA_DOMINIOS_SERVIDOR = {
    "filesyard": ("filesyard.com", "filesyard"),
    "vikingfile": ("vikingfile.com", "vikingfile", "viking"),
    "fileditch": ("fileditch.com", "fileditch"),
    "datanodes": ("datanodes.to", "datanodes.com", "datanode", "datanodes"),
    "datanode": ("datanodes.to", "datanodes.com", "datanode", "datanodes"),
    "gofile": ("gofile.io", "gofile"),
    "akira": ("akirabox.com", "akirabox", "akira"),
    "pixeldrain": ("pixeldrain.com", "pixeldrain"),
    "buzzheavier": ("buzzheavier.com", "buzzheavier"),
}

HOOK_JANELA_JS = """() => {
    window.__REXA_CAPTURED__ = window.__REXA_CAPTURED__ || [];
    window.__REXA_COPIED__ = window.__REXA_COPIED__ || [];
    const pushVal = (arr, v) => {
        if (!v) return;
        const s = String(v).trim();
        if (s.startsWith('http') && !arr.includes(s)) {
            arr.push(s);
        }
    };

    const origOpen = window.open ? window.open.bind(window) : null;
    if (origOpen) {
        window.open = function(url, target, features) {
            if (url) pushVal(window.__REXA_CAPTURED__, url);
            return origOpen(url, target, features);
        };
    }

    try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
            const origWrite = navigator.clipboard.writeText.bind(navigator.clipboard);
            navigator.clipboard.writeText = function(txt) {
                pushVal(window.__REXA_COPIED__, txt);
                pushVal(window.__REXA_CAPTURED__, txt);
                return origWrite(txt);
            };
        }
    } catch (_) {}

    try {
        const origExec = document.execCommand ? document.execCommand.bind(document) : null;
        if (origExec) {
            document.execCommand = function(cmd, showUI, val) {
                if (String(cmd).toLowerCase() === 'copy') {
                    const sel = window.getSelection ? String(window.getSelection()) : '';
                    const active = document.activeElement && (document.activeElement.value || document.activeElement.textContent);
                    pushVal(window.__REXA_COPIED__, sel || active || '');
                }
                return origExec(cmd, showUI, val);
            };
        }
    } catch (_) {}

    try {
        const origAssign = window.location.assign ? window.location.assign.bind(window.location) : null;
        if (origAssign) {
            window.location.assign = function(u) {
                pushVal(window.__REXA_CAPTURED__, u);
                return origAssign(u);
            };
        }
        const origReplace = window.location.replace ? window.location.replace.bind(window.location) : null;
        if (origReplace) {
            window.location.replace = function(u) {
                pushVal(window.__REXA_CAPTURED__, u);
                return origReplace(u);
            };
        }
    } catch (_) {}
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
    slug = partes[-1] if partes else "jogo-rexagames"
    slug = re.sub(r"\.(html|php)$", "", slug, flags=re.IGNORECASE).lower()
    slug = re.sub(r"[^a-z0-9-]+", "-", slug).strip("-")
    return slug or "jogo-rexagames"


def _sanitizar_extra(extra_val):
    e = re.sub(r"\s+", " ", (extra_val or "")).strip(" +-/|")
    if not e:
        return ""
    low = e.lower()
    if low in ("build your", "csf + rune", "rune", "csf") or low.startswith("build your"):
        return ""
    return e


def _extrair_trecho_extra_titulo(titulo_limpo):
    t = re.sub(r"\s+", " ", (titulo_limpo or "")).strip()
    if not t:
        return ""

    grupos = re.findall(r"\(([^\)]{2,120})\)|\[([^\]]{2,120})\]", t)
    for g1, g2 in grupos:
        conteudo = re.sub(r"\s+", " ", (g1 or g2 or "")).strip()
        if not conteudo:
            continue
        sem_ver = re.sub(r"\b[Vv]?\d+(?:\.\d+){0,4}\s*\+?\s*", "", conteudo).strip(" +-/|")
        limpo = _sanitizar_extra(sem_ver)
        if limpo and not re.fullmatch(r"[Vv]?\d+(?:\.\d+){0,4}", limpo):
            return limpo

    return ""


def extrair_nome_e_extra_do_titulo(titulos_candidatos, id_jogo):
    extra = ""
    nome = ""

    for tit in titulos_candidatos:
        t = re.sub(r"\s+", " ", (tit or "")).strip()
        if not t:
            continue

        limpo_site = re.sub(r"\s*[\|\-–—]\s*Rexa\s*Games.*$", "", t, flags=re.IGNORECASE).strip()
        limpo_dl = re.sub(r"\s*Free\s*Download.*$", "", limpo_site, flags=re.IGNORECASE).strip()

        if not extra:
            extra = _extrair_trecho_extra_titulo(limpo_dl)

        if not nome:
            sem_grupos = re.sub(r"\([^\)]*\)|\[[^\]]*\]", "", limpo_dl)
            sem_grupos = re.sub(r"\s+", " ", sem_grupos).strip(" -|–—")
            if sem_grupos and sem_grupos.lower() not in (
                "rexagames",
                "rexa games",
                "just a moment...",
                "um momento...",
            ):
                nome = sem_grupos

        if nome and extra:
            break

    if not nome:
        nome = id_jogo.replace("-", " ").title()

    return nome, _sanitizar_extra(extra)


def extrair_versao_real(texto):
    m_ver = re.search(
        r"\bVERSION\s+([Vv]?\d+\.\d+(?:\.\d+){0,3})\b",
        texto or "",
        flags=re.IGNORECASE,
    )
    if m_ver:
        v = m_ver.group(1).strip()
        return v if v.lower().startswith("v") else f"v{v}"

    m_v_ponto = re.search(r"\b[Vv]\s*\d+\.\d+(?:\.\d+){0,3}\b", texto or "")
    if m_v_ponto:
        return re.sub(r"\s+", "", m_v_ponto.group(0))

    m_any_ver = re.search(r"\bVERSION\s+([A-Za-z0-9._-]+)\b", texto or "", flags=re.IGNORECASE)
    if m_any_ver:
        v = m_any_ver.group(1).strip()
        if v.isdigit():
            return f"v{v}"
        return v if v.lower().startswith("v") else f"v{v}"

    return ""


def extrair_peso_real(texto):
    m = re.search(r"\bSIZE\s+([0-9]+(?:[.,][0-9]+)?\s*(?:GB|MB|TB))\b", texto or "", flags=re.IGNORECASE)
    if m:
        return re.sub(r"\s+", " ", m.group(1)).replace(",", ".").strip()
    m2 = re.search(r"\b([0-9]+(?:[.,][0-9]+)?\s*(?:GB|MB|TB))\b", texto or "", flags=re.IGNORECASE)
    if m2:
        return re.sub(r"\s+", " ", m2.group(1)).replace(",", ".").strip()
    return ""


def normalizar_chave_servidor(nome_srv):
    base = re.sub(r"\s+\d+$", "", (nome_srv or "").strip())
    limpo = re.sub(r"[^a-zA-Z0-9]+", "_", base.lower()).strip("_")
    return limpo or "servidor"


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
            "analytics",
            "pixel",
            "beacon",
            "syndication",
            "w3.org/2000/svg",
        )
    ):
        return True
    return False


def url_pertence_ao_servidor(url, chave_servidor):
    u = (url or "").strip().rstrip('"\'\\),;>')
    if url_invalida_ou_anuncio(u):
        return False
    low = u.lower()
    chave_limpa = chave_servidor.replace("onlinefix_", "")
    if chave_limpa in ("filekeeper", "filek"):
        return False
    aliases = MAPA_DOMINIOS_SERVIDOR.get(chave_limpa)
    if aliases:
        return any(a in low for a in aliases)
    return chave_limpa in low


def formatar_partes_servidor(urls):
    unicas = []
    for u in urls:
        limpo = (u or "").strip()
        if limpo and not url_invalida_ou_anuncio(limpo) and limpo not in unicas:
            unicas.append(limpo)
    if not unicas:
        return None
    if len(unicas) == 1:
        return unicas[0]
    return {f"parte_{idx + 1}": link for idx, link in enumerate(unicas)}


def fechar_abas_anuncio(context, paginas_seguras, perfil="desktop"):
    fechadas = []
    for p in list(context.pages):
        if p not in paginas_seguras:
            u = (p.url or "").strip()
            low = u.lower()
            if not low or ("rexagames.com" not in low and "zeilink.net" not in low and low != "about:blank"):
                if u.startswith("http") and not url_invalida_ou_anuncio(u):
                    fechadas.append(u)
                try:
                    p.close()
                    dbg(f"[{perfil}] Fechou aba externa: {u[:100]}")
                except Exception:
                    pass
    return fechadas


def criar_contexto_rexagames(browser, perfil="desktop", url_referencia="https://rexagames.com/"):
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
            locale="en-US",
            timezone_id="Africa/Maputo",
            extra_http_headers=base_headers,
            accept_downloads=True,
            permissions=["clipboard-read", "clipboard-write"],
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


def aguardar_cloudflare(page, context, paginas_seguras, perfil, max_segundos=50):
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


def _encontrar_pagina_zeilink(context, paginas_seguras, page_atual):
    for p in list(context.pages):
        try:
            u = (p.url or "").lower()
            if "zeilink.net" in u:
                paginas_seguras.add(p)
                return p
        except Exception:
            continue
    if "zeilink.net" in (page_atual.url or "").lower():
        return page_atual
    return None


def clicar_com_ate_2_anuncios(alvo, page, context, paginas_seguras, perfil="desktop"):
    for _ in range(1, 5):
        achado = _encontrar_pagina_zeilink(context, paginas_seguras, page)
        if achado:
            return achado

        try:
            alvo.scroll_into_view_if_needed(timeout=5000)
            box = alvo.bounding_box()
            if box:
                cx = box["x"] + box["width"] / 2.0 + random.uniform(-2.0, 2.0)
                cy = box["y"] + box["height"] / 2.0 + random.uniform(-2.0, 2.0)
                if perfil == "mobile":
                    try:
                        page.touchscreen.tap(cx, cy)
                    except Exception:
                        page.mouse.click(cx, cy)
                else:
                    page.mouse.move(cx, cy, steps=8)
                    page.wait_for_timeout(random.randint(100, 180))
                    page.mouse.click(cx, cy)
            else:
                alvo.evaluate("el => el.click()")
        except Exception:
            try:
                alvo.evaluate("el => el.click()")
            except Exception:
                pass

        page.wait_for_timeout(1100)
        fechar_abas_anuncio(context, paginas_seguras, perfil)
        try:
            page.bring_to_front()
        except Exception:
            pass

        achado_depois = _encontrar_pagina_zeilink(context, paginas_seguras, page)
        if achado_depois:
            return achado_depois

    return _encontrar_pagina_zeilink(context, paginas_seguras, page) or page


def confirmar_aviso_zeilink_se_houver(zpage, perfil="desktop"):
    try:
        chk = zpage.locator("input[type='checkbox']").first
        if chk.count() > 0 and chk.is_visible() and not chk.is_checked():
            chk.click(timeout=3000)
            zpage.wait_for_timeout(600)
            dbg(f"[{perfil}] Marcou checkbox de verificação no ZeiLink.")
    except Exception:
        pass


def _localizar_opcao_modal_download(page, tipo="direct"):
    if tipo == "onlinefix":
        candidatos = [
            page.locator("div, li, tr, section, article").filter(
                has_text=re.compile(r"onlinefix\s*download", re.I)
            ).locator("button, a").filter(has_text=re.compile(r"download|descarregar", re.I)).first,
            page.get_by_text("OnlineFix Download", exact=False).first,
        ]
    else:
        candidatos = [
            page.locator("div, li, tr, section, article").filter(
                has_text=re.compile(r"direct\s*\(\s*zeilink\s*\)|direct\s*download", re.I)
            ).locator("button, a").filter(has_text=re.compile(r"download|descarregar", re.I)).first,
            page.get_by_text("Direct (ZeiLink)", exact=False).first,
            page.get_by_text("Direct Download", exact=False).first,
        ]

    for loc in candidatos:
        try:
            if loc.count() > 0 and loc.is_visible():
                return loc
        except Exception:
            continue
    return None


def _ativar_aba_servidor_zeilink(zpage, srv_nome, context, paginas_seguras, perfil):
    for tentativa in range(4):
        try:
            tabs = zpage.locator("button, [role='tab'], a, div, span")
            for idx in range(min(tabs.count(), 120)):
                el = tabs.nth(idx)
                try:
                    if not el.is_visible():
                        continue
                    txt = re.sub(r"\s+", " ", (el.inner_text(timeout=500) or "")).strip()
                    txt_base = re.sub(r"\s+\d+$", "", txt).strip()
                    if txt_base.lower() == srv_nome.lower() and len(txt) <= 30:
                        el.scroll_into_view_if_needed(timeout=3000)
                        box = el.bounding_box()
                        if box:
                            zpage.mouse.click(box["x"] + box["width"] / 2.0, box["y"] + box["height"] / 2.0)
                        try:
                            el.evaluate(
                                """node => {
                                    const target = node.closest('button, [role="tab"], a') || node;
                                    target.dispatchEvent(new MouseEvent('mousedown', {bubbles: true}));
                                    target.dispatchEvent(new MouseEvent('mouseup', {bubbles: true}));
                                    target.click();
                                }"""
                            )
                        except Exception:
                            pass
                        zpage.wait_for_timeout(950)
                        fechar_abas_anuncio(context, paginas_seguras, perfil)
                        confirmar_aviso_zeilink_se_houver(zpage, perfil)
                        return True
                except Exception:
                    continue
        except Exception:
            pass
        zpage.wait_for_timeout(450 * (tentativa + 1))
    return False


def _coletar_urls_do_dom_zeilink(zpage, chave_srv):
    encontradas = []
    try:
        html = zpage.content() or ""
        for m_url in re.findall(r"https?://[^\s\"'<>\\]+", html):
            limpo = m_url.replace("&amp;", "&").rstrip('"\'\\),;>').strip()
            if url_pertence_ao_servidor(limpo, chave_srv) and limpo not in encontradas:
                encontradas.append(limpo)
    except Exception:
        pass

    try:
        attrs_all = zpage.evaluate(
            """() => {
                const out = [];
                for (const el of document.querySelectorAll('*')) {
                    for (const a of el.attributes || []) {
                        if (a.value && a.value.includes('http')) out.push(a.value);
                    }
                }
                return out;
            }"""
        ) or []
        for av in attrs_all:
            for sub in re.findall(r"https?://[^\s\"'<>\\]+", str(av)):
                limpo = sub.replace("&amp;", "&").rstrip('"\'\\),;>').strip()
                if url_pertence_ao_servidor(limpo, chave_srv) and limpo not in encontradas:
                    encontradas.append(limpo)
    except Exception:
        pass

    return encontradas


def extrair_links_finais_no_zeilink(zpage, context, paginas_seguras, perfil="desktop", prefixo=""):
    confirmar_aviso_zeilink_se_houver(zpage, perfil)
    zpage.wait_for_timeout(1200)

    resultados = {}

    abas_loc = zpage.locator("button, [role='tab'], a, div")
    nomes_servidores = []
    for i in range(min(abas_loc.count(), 120)):
        el = abas_loc.nth(i)
        try:
            if not el.is_visible():
                continue
            txt = re.sub(r"\s+", " ", (el.inner_text(timeout=600) or "")).strip()
            txt_base = re.sub(r"\s+\d+$", "", txt).strip()
            if txt_base and len(txt_base) <= 25 and len(txt) <= 30 and txt_base.lower() not in (
                "pt",
                "en",
                "copiar todos os links",
                "copy all links",
                "descarregar",
                "download",
                "compreendo, vou verificar antes de descarregar",
            ):
                chave_cand = normalizar_chave_servidor(txt_base)
                if chave_cand in MAPA_DOMINIOS_SERVIDOR and txt_base not in nomes_servidores:
                    nomes_servidores.append(txt_base)
        except Exception:
            continue

    if not nomes_servidores:
        nomes_servidores = ["servidor_principal"]

    for srv_nome in nomes_servidores:
        chave_base = normalizar_chave_servidor(srv_nome)
        chave_srv = f"{prefixo}_{chave_base}" if prefixo else chave_base
        urls_srv = []

        if srv_nome != "servidor_principal":
            _ativar_aba_servidor_zeilink(zpage, srv_nome, context, paginas_seguras, perfil)

        for u_dom in _coletar_urls_do_dom_zeilink(zpage, chave_srv):
            if u_dom not in urls_srv:
                urls_srv.append(u_dom)

        btns_dl = zpage.locator("button, a").filter(
            has_text=re.compile(r"descarregar|download|copy|copiar", re.I)
        )
        btns_icon_copy = zpage.locator(
            "button[title*='copy' i], button[title*='copiar' i], button[aria-label*='copy' i], button[aria-label*='copiar' i]"
        )

        alvos_clique = []
        for idx in range(min(btns_dl.count(), 28)):
            b = btns_dl.nth(idx)
            try:
                if b.is_visible():
                    txt_b = (b.inner_text(timeout=600) or "").strip().lower()
                    if "todos" not in txt_b and "all" not in txt_b:
                        alvos_clique.append(b)
            except Exception:
                continue

        for idx in range(min(btns_icon_copy.count(), 28)):
            b = btns_icon_copy.nth(idx)
            try:
                if b.is_visible():
                    alvos_clique.append(b)
            except Exception:
                continue

        for btn in alvos_clique:
            try:
                href_b = (btn.get_attribute("href") or "").strip()
                if (
                    href_b.startswith("http")
                    and url_pertence_ao_servidor(href_b, chave_srv)
                    and href_b not in urls_srv
                ):
                    urls_srv.append(href_b)

                urls_capt_clique = []

                def _on_req(req):
                    u = (req.url or "").strip()
                    if url_pertence_ao_servidor(u, chave_srv) and u not in urls_capt_clique:
                        urls_capt_clique.append(u)

                def _on_resp(resp):
                    u = (resp.url or "").strip()
                    loc = (resp.headers.get("location") or "").strip()
                    for cand in (u, loc):
                        if cand and url_pertence_ao_servidor(cand, chave_srv) and cand not in urls_capt_clique:
                            urls_capt_clique.append(cand)

                def _on_dl(dl):
                    u = (dl.url or "").strip()
                    if url_pertence_ao_servidor(u, chave_srv) and u not in urls_capt_clique:
                        urls_capt_clique.append(u)
                    try:
                        dl.cancel()
                    except Exception:
                        pass

                zpage.on("request", _on_req)
                zpage.on("response", _on_resp)
                zpage.on("download", _on_dl)

                try:
                    clicar_com_ate_2_anuncios(btn, zpage, context, paginas_seguras, perfil)
                    zpage.wait_for_timeout(450)
                    try:
                        copiados_js = zpage.evaluate("() => window.__REXA_COPIED__ || []") or []
                        for c_u in copiados_js:
                            if url_pertence_ao_servidor(c_u, chave_srv) and c_u not in urls_capt_clique:
                                urls_capt_clique.append(c_u)
                    except Exception:
                        pass
                    for p_ext in list(context.pages):
                        if p_ext not in paginas_seguras:
                            u_ex = (p_ext.url or "").strip()
                            if url_pertence_ao_servidor(u_ex, chave_srv) and u_ex not in urls_srv:
                                urls_srv.append(u_ex)
                            try:
                                p_ext.close()
                            except Exception:
                                pass
                    for uc in urls_capt_clique:
                        if uc not in urls_srv:
                            urls_srv.append(uc)
                finally:
                    try:
                        zpage.remove_listener("request", _on_req)
                        zpage.remove_listener("response", _on_resp)
                        zpage.remove_listener("download", _on_dl)
                    except Exception:
                        pass
            except Exception:
                continue

        for u_dom_pos in _coletar_urls_do_dom_zeilink(zpage, chave_srv):
            if u_dom_pos not in urls_srv:
                urls_srv.append(u_dom_pos)

        formatado = formatar_partes_servidor(urls_srv)
        if formatado:
            resultados[chave_srv] = formatado
            qtd_fmt = len(formatado) if isinstance(formatado, dict) else 1
            dbg(f"[{perfil}] Servidor '{srv_nome}' ({chave_srv}) -> {qtd_fmt} link(s)/parte(s) válido(s).")

    return resultados


def _coletar_titulos_pagina(page):
    candidatos = []
    for s in [
        page.title() or "",
        page.locator("h1").first.inner_text() if page.locator("h1").count() > 0 else "",
        page.locator('meta[property="og:title"]').first.get_attribute("content")
        if page.locator('meta[property="og:title"]').count() > 0
        else "",
    ]:
        if s and s.strip() and s.strip() not in candidatos:
            candidatos.append(s.strip())
    return candidatos


def extrair_com_perfil(url_alvo, perfil="desktop", headless=False, proxy_cfg=None):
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
        if proxy_cfg and not SEM_PROXY:
            launch_kwargs["proxy"] = proxy_cfg
            dbg(f"[{perfil}] Proxy ativo: {proxy_cfg.get('server')} (auth={bool(proxy_cfg.get('username'))})")
        else:
            dbg(f"[{perfil}] Rodando sem proxy.")

        dbg(f"[{perfil}] Iniciando navegador (headless={headless})...")
        browser = p.chromium.launch(**launch_kwargs)
        context = criar_contexto_rexagames(browser, perfil=perfil, url_referencia=url_alvo)
        page = context.new_page()
        if stealth_sync:
            stealth_sync(page)
        instalar_hooks_pagina(page)

        paginas_seguras = {page}

        try:
            dbg(f"[{perfil}] Abrindo página do jogo: {url_alvo}")
            page.goto(url_alvo, wait_until="domcontentloaded", timeout=60000)
            instalar_hooks_pagina(page)
            aguardar_cloudflare(page, context, paginas_seguras, perfil, max_segundos=50)
            fechar_abas_anuncio(context, paginas_seguras, perfil)

            titulos = _coletar_titulos_pagina(page)
            corpo = page.inner_text("body") or ""

            nome_limpo, extra_val = extrair_nome_e_extra_do_titulo(titulos, id_jogo)
            dados["nome"] = nome_limpo
            dados["extra"] = extra_val
            dados["versao"] = extrair_versao_real(corpo + "\n" + "\n".join(titulos))
            dados["tamanho"] = extrair_peso_real(corpo)

            btn_dl = page.get_by_role("button", name=re.compile(r"^download$", re.I)).first
            if btn_dl.count() == 0:
                btn_dl = page.locator("a, button").filter(has_text=re.compile(r"\bdownload\b", re.I)).first

            if btn_dl.count() > 0:
                dbg(f"[{perfil}] Clicando em Download na página do jogo...")
                clicar_com_ate_2_anuncios(btn_dl, page, context, paginas_seguras, perfil)
                page.wait_for_timeout(900)

            corpo_modal = page.inner_text("body") or ""
            if not dados["versao"]:
                dados["versao"] = extrair_versao_real(corpo_modal)
            if not dados["extra"]:
                _, extra_mod = extrair_nome_e_extra_do_titulo(_coletar_titulos_pagina(page), id_jogo)
                dados["extra"] = extra_mod

            dbg(
                f"[{perfil}] Metadados -> nome='{dados['nome']}', versao='{dados['versao']}', "
                f"tamanho='{dados['tamanho']}', extra='{dados['extra']}'"
            )

            opcoes_modal = [
                ("", _localizar_opcao_modal_download(page, "direct")),
                ("onlinefix", _localizar_opcao_modal_download(page, "onlinefix")),
            ]

            for prefixo, alvo_mod in opcoes_modal:
                try:
                    if alvo_mod is not None and alvo_mod.count() > 0 and alvo_mod.is_visible():
                        rotulo = prefixo or "direct"
                        dbg(f"[{perfil}] Clicando em '{rotulo}' no modal...")
                        zpage = clicar_com_ate_2_anuncios(alvo_mod, page, context, paginas_seguras, perfil)
                        if zpage != page:
                            instalar_hooks_pagina(zpage)
                            aguardar_cloudflare(zpage, context, paginas_seguras, perfil, max_segundos=40)
                        links_zeilink = extrair_links_finais_no_zeilink(
                            zpage, context, paginas_seguras, perfil, prefixo=prefixo
                        )
                        for k_srv, v_srv in links_zeilink.items():
                            dados["links"][k_srv] = v_srv
                        if zpage != page:
                            try:
                                zpage.close()
                                paginas_seguras.discard(zpage)
                            except Exception:
                                pass
                            page.bring_to_front()
                except Exception as e:
                    dbg(f"[{perfil}] Aviso ao processar '{prefixo or 'direct'}': {e}")

        except Exception as e:
            print(f"❌ [{perfil}] Erro ao extrair '{url_alvo}': {e}", flush=True)
        finally:
            browser.close()

    return dados


def extrair_dados_rexagames(url_alvo, headless=False, perfis=("desktop", "mobile")):
    ultimo_resultado = None
    proxies_tentar = [] if SEM_PROXY else (PROXIES_DISPONIVEIS if PROXIES_DISPONIVEIS else [None])
    if not proxies_tentar:
        for perfil in perfis:
            res = extrair_com_perfil(url_alvo, perfil=perfil, headless=headless, proxy_cfg=None)
            ultimo_resultado = res
            if res.get("links"):
                return res
        return ultimo_resultado

    for proxy_cfg in proxies_tentar:
        for perfil in perfis:
            res = extrair_com_perfil(url_alvo, perfil=perfil, headless=headless, proxy_cfg=proxy_cfg)
            ultimo_resultado = res
            if res.get("links"):
                return res
    return ultimo_resultado


def _sanitizar_links(links_dict):
    limpos = {}
    for k, v in (links_dict or {}).items():
        chave = normalizar_chave_servidor(k)
        if chave in ("filekeeper", "filek", "onlinefix_filekeeper", "onlinefix_filek"):
            continue
        if isinstance(v, dict):
            partes_ok = {}
            idx_parte = 1
            for _, sub_u in v.items():
                u_str = str(sub_u or "").strip()
                if url_pertence_ao_servidor(u_str, chave):
                    partes_ok[f"parte_{idx_parte}"] = u_str
                    idx_parte += 1
            if partes_ok:
                limpos[chave] = partes_ok if len(partes_ok) > 1 else partes_ok["parte_1"]
        elif isinstance(v, list):
            partes_ok = {}
            idx_parte = 1
            for sub_u in v:
                u_str = str(sub_u or "").strip()
                if url_pertence_ao_servidor(u_str, chave):
                    partes_ok[f"parte_{idx_parte}"] = u_str
                    idx_parte += 1
            if partes_ok:
                limpos[chave] = partes_ok if len(partes_ok) > 1 else partes_ok["parte_1"]
        elif isinstance(v, str):
            u_str = v.strip()
            if url_pertence_ao_servidor(u_str, chave):
                limpos[chave] = u_str
    return limpos


def salvar_firebase(dados, modo="novo"):
    id_jogo = dados["id"]
    links_novos = _sanitizar_links(dados.get("links") or {})

    if not links_novos:
        print(f"⚠️ Nenhum link final válido capturado para '{id_jogo}'. Nada gravado no Firebase.", flush=True)
        return False

    ref = obter_ref_firebase(id_jogo)
    atual = ref.get() or {}
    if not isinstance(atual, dict):
        atual = {}

    links_antigos = _sanitizar_links(atual.get("links") or {})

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

        extra_extraido = _sanitizar_extra(dados.get("extra") or "")
        extra_antigo = _sanitizar_extra(atual.get("extra") or "")
        extra_novo = extra_extraido if extra_extraido else extra_antigo
        mudou_extra = extra_novo != extra_antigo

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
        payload["extra"] = extra_novo
        payload["url_origem"] = dados.get("url_origem") or atual.get("url_origem") or ""
        payload["fonte"] = "rexagames"

        ref.set(payload)
        print(
            f"♻️ '{id_jogo}' RENOVADO no Firebase | Versão: {payload.get('versao') or '-'} | "
            f"Tamanho: {payload.get('tamanho') or '-'} | Extra: {payload.get('extra') or '-'} | Servidores: {len(links_finais)}",
            flush=True,
        )
        print("🔗 Links:", json.dumps(payload["links"], indent=2, ensure_ascii=False), flush=True)
        return True

    extra_limpo = _sanitizar_extra(dados.get("extra") or "")
    payload = {
        "id": id_jogo,
        "nome": dados.get("nome") or atual.get("nome") or id_jogo,
        "versao": dados.get("versao") or atual.get("versao") or "",
        "extra": extra_limpo,
        "tamanho": dados.get("tamanho") or atual.get("tamanho") or "",
        "links": links_novos,
        "url_origem": dados["url_origem"],
        "fonte": "rexagames",
    }

    if not FORCE_UPDATE and atual == payload:
        print(f"⏩ '{id_jogo}' já está igual no Firebase.", flush=True)
        return True

    ref.set(payload)
    print(
        f"✅ Firebase PC atualizado -> ID: {id_jogo} | Versão: {payload['versao'] or '-'} | "
        f"Tamanho: {payload['tamanho'] or '-'} | Extra: {payload['extra'] or '-'} | Servidores: {len(payload['links'])}",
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
                if isinstance(item, dict) and item.get("fonte") == "rexagames":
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
        res = extrair_dados_rexagames(u, headless=headless_exec, perfis=perfis_exec)
        if salvar_firebase(res, modo=modo_exec):
            registrar_na_lista(u)
    elif modo_exec == "atualizar":
        urls = carregar_urls_para_atualizar()
        if not urls:
            print("⚠️ Nenhuma URL encontrada para atualizar.", flush=True)
        for u in urls:
            res = extrair_dados_rexagames(u, headless=headless_exec, perfis=perfis_exec)
            salvar_firebase(res, modo="atualizar")
    elif os.path.exists(ARQUIVO_JOGOS):
        with open(ARQUIVO_JOGOS, "r", encoding="utf-8") as f:
            urls = [l.strip() for l in f if l.strip() and not l.strip().startswith("#")]
        if not urls:
            print(f"⚠️ Nenhum link em '{ARQUIVO_JOGOS}'.", flush=True)
        for u in urls:
            res = extrair_dados_rexagames(u, headless=headless_exec, perfis=perfis_exec)
            salvar_firebase(res, modo="novo")
    else:
        print(
            "Uso: python rexagames/extrair_rexagames.py <url_do_jogo> [--novo|--atualizar] [--desktop|--mobile|--ambos] [--headed] [--force]",
            flush=True,
        )
