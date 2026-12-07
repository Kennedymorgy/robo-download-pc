import os
import re
import sys
import json
import time
import shutil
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
    "rexagames.com",
    "zeilink.net",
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
    partes = [p for p in path.split("/") if p and p.lower() != "games"]
    slug = partes[-1] if partes else "jogo-rexagames"
    slug = re.sub(r"\.(html|php)$", "", slug, flags=re.IGNORECASE).lower()
    slug = re.sub(r"[^a-z0-9-]+", "-", slug).strip("-")
    return slug or "jogo-rexagames"


def limpar_nome_jogo(titulo_raw, id_jogo):
    t = (titulo_raw or "").strip()
    t = re.sub(r"\s*[\|\-–—]\s*RexaGames.*$", "", t, flags=re.IGNORECASE).strip()
    t = re.sub(r"\s*Free\s*Download.*$", "", t, flags=re.IGNORECASE).strip()
    t = re.sub(r"\s+", " ", t).strip()
    if t and t.lower() not in ("rexagames", "home", "just a moment...", "attention required!"):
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
    return chave or "mirror"


def fechar_abas_anuncio(context, paginas_seguras):
    for p in list(context.pages):
        if p not in paginas_seguras:
            try:
                p.close()
            except Exception:
                pass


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


def localizar_e_clicar_copiar(aba):
    seletores = [
        "button[title*='copy' i]",
        "button[aria-label*='copy' i]",
        "button[title*='copiar' i]",
        "button[aria-label*='copiar' i]",
        "button:has-text('Copy')",
        "button:has-text('Copiar')",
    ]
    for sel in seletores:
        loc = aba.locator(sel).first
        if loc.count() > 0:
            loc.scroll_into_view_if_needed(timeout=2500)
            loc.click(timeout=3500)
            return True

    dl_ref = aba.locator(
        "a:has-text('Descarregar'), button:has-text('Descarregar'), a:has-text('Download'), button:has-text('Download')"
    ).last
    if dl_ref.count() > 0:
        btn_vizinho = dl_ref.locator("xpath=preceding-sibling::button[1]").first
        if btn_vizinho.count() > 0:
            btn_vizinho.scroll_into_view_if_needed(timeout=2500)
            btn_vizinho.click(timeout=3500)
            return True

        btn_pai = dl_ref.locator("xpath=../button[1]").first
        if btn_pai.count() > 0:
            btn_pai.scroll_into_view_if_needed(timeout=2500)
            btn_pai.click(timeout=3500)
            return True

    return False


def extrair_links_e_dados_zeilink(context, zeilink_url, paginas_seguras):
    links_extraidos = {}
    meta_zeilink = {"tamanho": "", "versao": "", "bloqueado_bot": False}
    aba = None

    try:
        aba = context.new_page()
        aba.set_default_timeout(25000)

        aba.goto(zeilink_url, wait_until="domcontentloaded", timeout=45000)
        bloqueado = aguardar_desafio_cloudflare(aba, max_segundos=16)
        if bloqueado:
            meta_zeilink["bloqueado_bot"] = True
            print("🛡️ ZeiLink bloqueou o IP do runner no desafio da Cloudflare.")
            return links_extraidos, meta_zeilink

        aba.wait_for_timeout(2000)
        fechar_abas_anuncio(context, paginas_seguras | {aba})

        texto_z = ""
        try:
            texto_z = aba.inner_text("body") or ""
        except Exception:
            texto_z = ""

        meta_zeilink["tamanho"] = extrair_tamanho(texto_z)
        meta_zeilink["versao"] = extrair_versao("", texto_z)

        try:
            aba.evaluate(
                """() => {
                    const cb = document.querySelector('input[type="checkbox"]');
                    if (cb && !cb.checked) cb.click();
                }"""
            )
            aba.wait_for_timeout(500)
        except Exception:
            pass

        padrao_srvs = "|".join(re.escape(s) for s in SERVIDORES_CONHECIDOS)
        nomes_servidores = aba.evaluate(
            f"""() => {{
                const out = [];
                const els = Array.from(document.querySelectorAll('button, [role="tab"], a, div, span'));
                const rx = new RegExp('^({padrao_srvs})(?:\\\\s*\\\\d+)?$', 'i');
                for (const el of els) {{
                    const txt = (el.innerText || el.textContent || '').trim();
                    if (!txt || txt.length > 35) continue;
                    const m = txt.match(rx);
                    if (m) {{
                        const limpo = m[1].trim();
                        if (!out.some(x => x.toLowerCase() === limpo.toLowerCase())) {{
                            out.push(limpo);
                        }}
                    }}
                }}
                return out;
            }}"""
        ) or []

        if not nomes_servidores:
            nomes_servidores = [""]

        urls_ja_coletadas = set()

        for srv in nomes_servidores:
            if srv:
                try:
                    btn_srv = aba.locator(
                        f"button:has-text('{srv}'), [role='tab']:has-text('{srv}'), a:has-text('{srv}'), div:has-text('{srv}')"
                    ).first
                    if btn_srv.count() > 0:
                        btn_srv.scroll_into_view_if_needed(timeout=3000)
                        btn_srv.click(timeout=4000)
                        aba.wait_for_timeout(1000)
                        fechar_abas_anuncio(context, paginas_seguras | {aba})
                except Exception:
                    pass

            url_servidor = ""

            for _ in range(3):
                if aba.url != zeilink_url:
                    try:
                        aba.goto(zeilink_url, wait_until="domcontentloaded", timeout=35000)
                        aba.wait_for_timeout(1500)
                        if srv:
                            btn_srv = aba.locator(
                                f"button:has-text('{srv}'), [role='tab']:has-text('{srv}'), a:has-text('{srv}'), div:has-text('{srv}')"
                            ).first
                            if btn_srv.count() > 0:
                                btn_srv.click(timeout=4000)
                                aba.wait_for_timeout(900)
                    except Exception:
                        break

                fechar_abas_anuncio(context, paginas_seguras | {aba})
                limpar_clipboard(aba)

                try:
                    clicou = localizar_e_clicar_copiar(aba)
                    if not clicou:
                        break
                    aba.wait_for_timeout(500)
                    fechar_abas_anuncio(context, paginas_seguras | {aba})

                    if aba.url and aba.url != zeilink_url and not url_parece_anuncio_ou_invalida(aba.url):
                        url_servidor = aba.url
                        try:
                            aba.goto(zeilink_url, wait_until="domcontentloaded", timeout=35000)
                            aba.wait_for_timeout(1200)
                        except Exception:
                            pass
                        break

                    clip_url = tentar_ler_clipboard(aba)
                    if clip_url and clip_url not in urls_ja_coletadas:
                        url_servidor = clip_url
                        break
                except Exception:
                    aba.wait_for_timeout(500)
                    fechar_abas_anuncio(context, paginas_seguras | {aba})

            if url_servidor and not url_parece_anuncio_ou_invalida(url_servidor):
                urls_ja_coletadas.add(url_servidor)
                chave_base = normalizar_chave_servidor(srv, url_servidor)
                if not chave_base:
                    continue
                if chave_base not in links_extraidos:
                    links_extraidos[chave_base] = url_servidor
                else:
                    idx = 2
                    while f"{chave_base}_{idx}" in links_extraidos:
                        idx += 1
                    links_extraidos[f"{chave_base}_{idx}"] = url_servidor

    except Exception as e:
        print(f"⚠️ Erro ao ler ZeiLink '{zeilink_url}': {e}")
    finally:
        if aba is not None:
            try:
                aba.close()
            except Exception:
                pass

    return links_extraidos, meta_zeilink


def extrair_dados_rexagames(url_alvo, headless=False, forcar_headed=False):
    print(f"🔎 Extraindo RexaGames: {url_alvo}")
    id_jogo = gerar_id_jogo(url_alvo)

    resultado = {
        "id": id_jogo,
        "url_origem": url_alvo,
        "zeilink": "",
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
            page.wait_for_timeout(3000)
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
                        document.querySelectorAll('tr, dl, .flex, .grid, li').forEach(el => {
                            const txt = (el.innerText || '').trim();
                            if (txt && txt.length < 220 && /size|version|source|build/i.test(txt)) {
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

            btn_dl_jogo = page.locator(
                "button:has-text('Download'), a:has-text('Download'), [role='button']:has-text('Download')"
            ).first
            if btn_dl_jogo.count() > 0:
                btn_dl_jogo.scroll_into_view_if_needed(timeout=4000)
                btn_dl_jogo.click(timeout=5000)
                page.wait_for_timeout(2500)
                fechar_abas_anuncio(context, paginas_seguras)

            zeilink_url = ""
            antes_paginas = list(context.pages)

            zeilink_url = page.evaluate(
                """() => {
                    for (const a of document.querySelectorAll('a[href]')) {
                        const h = (a.getAttribute('href') || '').trim();
                        if (h.includes('zeilink.net')) return h;
                    }
                    return '';
                }"""
            ) or ""

            if not zeilink_url:
                modal_dl = page.locator(
                    "[role='dialog'] button:has-text('Download'), [role='dialog'] a:has-text('Download'), .modal button:has-text('Download'), .modal a:has-text('Download')"
                ).first
                if modal_dl.count() == 0:
                    todos_dl = page.locator(
                        "button:has-text('Download'), a:has-text('Download'), [role='button']:has-text('Download')"
                    )
                    if todos_dl.count() > 1:
                        modal_dl = todos_dl.nth(1)

                if modal_dl.count() > 0:
                    try:
                        modal_dl.click(timeout=5000)
                    except Exception:
                        pass

                    prazo = time.time() + 10.0
                    while time.time() < prazo:
                        page.wait_for_timeout(700)
                        for p_nova in list(context.pages):
                            if p_nova not in antes_paginas:
                                u_nova = (p_nova.url or "").strip()
                                if "zeilink.net" in u_nova.lower():
                                    zeilink_url = u_nova
                                    break
                        if zeilink_url:
                            break

                        zeilink_url = page.evaluate(
                            """() => {
                                for (const a of document.querySelectorAll('a[href]')) {
                                    const h = (a.getAttribute('href') || '').trim();
                                    if (h.includes('zeilink.net')) return h;
                                }
                                return '';
                            }"""
                        ) or ""
                        if zeilink_url:
                            break

            fechar_abas_anuncio(context, paginas_seguras)

            if zeilink_url:
                resultado["zeilink"] = zeilink_url
                print(f"🔗 ZeiLink encontrado: {zeilink_url}")
                links_z, meta_z = extrair_links_e_dados_zeilink(context, zeilink_url, paginas_seguras)
                resultado["links"] = links_z
                if not resultado["tamanho"] and meta_z.get("tamanho"):
                    resultado["tamanho"] = meta_z["tamanho"]
                if not resultado["versao"] and meta_z.get("versao"):
                    resultado["versao"] = meta_z["versao"]
            else:
                print("⚠️ ZeiLink não apareceu após os cliques no modal.")

        except Exception as e:
            print(f"❌ Erro ao extrair '{url_alvo}': {e}")

        browser.close()

    return resultado


def salvar_jogo_firebase(dados_novos):
    id_jogo = dados_novos["id"]
    tem_metadados = any(
        bool(dados_novos.get(campo))
        for campo in ("nome", "versao", "extra", "tamanho", "foto", "zeilink")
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
        mudou_zeilink = (atual.get("zeilink") or "") != (dados_novos.get("zeilink") or "")

        if not FORCE_UPDATE and not any((
            mudou_links,
            mudou_versao,
            mudou_extra,
            mudou_nome,
            mudou_tamanho,
            mudou_foto,
            mudou_zeilink,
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
        if mudou_zeilink:
            motivos.append("zeilink")

        payload = {
            "id": id_jogo,
            "nome": dados_novos["nome"],
            "versao": dados_novos["versao"],
            "extra": dados_novos["extra"],
            "tamanho": dados_novos["tamanho"],
            "foto": dados_novos["foto"],
            "zeilink": dados_novos["zeilink"],
            "links": links_finais,
            "url_origem": dados_novos["url_origem"],
            "fonte": "rexagames",
        }

        ref.set(payload)
        print(
            f"✅ Firebase PC atualizado [{', '.join(motivos) or 'forçado'}] -> ID: {id_jogo} | "
            f"Versão: {payload['versao'] or '-'} | "
            f"Extra: {payload['extra'] or '-'} | "
            f"Tamanho: {payload['tamanho'] or '-'} | "
            f"ZeiLink: {payload['zeilink'] or '-'} | "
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
    dados = extrair_dados_rexagames(url_limpa, headless=headless, forcar_headed=forcar_headed)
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
