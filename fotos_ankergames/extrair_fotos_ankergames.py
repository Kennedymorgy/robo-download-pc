import os
import re
import sys
import json
import time
from urllib.parse import urljoin, urlparse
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

ANKER_BASE_URL = "https://ankergames.net"
GAMEPCFULL_BASE_URL = "https://gamepcfull.com"

MAX_SCRN_GAMEPCFULL = 4
MAX_SCRN_ANKER = 2

PALAVRAS_IGNORADAS_MATCH = {
    "free", "download", "full", "game", "pc", "edition", "limited",
    "repak", "repack", "elamigos", "rune", "goldberg", "v1", "v2", "the", "of", "and"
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
    if low.endswith((".svg", ".ico")):
        return ""
    return u


def palavras_chave_jogo(id_jogo, nome_jogo):
    base = f"{id_jogo or ''} {nome_jogo or ''}".lower()
    tokens = re.findall(r"[a-z0-9]{2,}", base)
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
    """Evita aceitar página de outro jogo quando o fallback cai em destaque/busca genérica."""
    chaves = palavras_chave_jogo(id_jogo, nome_jogo)
    if not chaves:
        return False
    alvo_txt = f"{titulo_aba or ''} {h1_txt or ''} {url_atual or ''}".lower()
    alvo_limpo = re.sub(r"[^a-z0-9]+", " ", alvo_txt)

    # Se tiver número relevante (ex: "17", "27", "6"), exige que ele apareça quando houver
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
        passos = max(6, min(25, altura_total // 500))
        for i in range(1, passos + 1):
            y = int((altura_total * i) / passos)
            page.evaluate(f"() => window.scrollTo(0, {y})")
            page.wait_for_timeout(220)
        page.wait_for_timeout(600)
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


def extrair_ankergames_imagens(id_jogo, nome_jogo="", headless=False, proxy_cfg=None):
    slug_id = re.sub(r"[^a-z0-9-]+", "-", (id_jogo or "").strip().lower()).strip("-")
    urls_tentativa = [f"{ANKER_BASE_URL}/game/{slug_id}/"]

    if nome_jogo:
        slug_nome = re.sub(r"[^a-z0-9]+", "-", nome_jogo.strip().lower()).strip("-")
        if slug_nome and slug_nome != slug_id:
            urls_tentativa.append(f"{ANKER_BASE_URL}/game/{slug_nome}/")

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
            for url_t in urls_tentativa:
                dbg(f"[Anker:{id_jogo}] Tentando {url_t}")
                page.goto(url_t, wait_until="domcontentloaded", timeout=60000)
                aguardar_bloqueio_se_houver(page)

                tit = page.title() or ""
                h1 = page.locator("h1").first.inner_text() if page.locator("h1").count() > 0 else ""
                corpo = (page.inner_text("body") or "").lower()
                if "404" in tit.lower() and ("not found" in corpo or "não encontrada" in corpo):
                    continue

                if not pagina_corresponde_ao_jogo(tit, h1, page.url, id_jogo, nome_jogo):
                    dbg(f"[Anker:{id_jogo}] Página '{tit}' não corresponde ao jogo, ignorando.")
                    continue

                foto, screens = _coletar_imagens_dom(page, ANKER_BASE_URL, modo_fonte="anker")
                if foto or screens:
                    return foto, screens

            termo = (nome_jogo or slug_id.replace("-", " ")).strip()
            if termo:
                query_termo = re.sub(r"\s+", "+", termo)
                url_busca = f"{ANKER_BASE_URL}/?s={query_termo}"
                dbg(f"[Anker:{id_jogo}] Buscando por '{termo}'...")
                page.goto(url_busca, wait_until="domcontentloaded", timeout=60000)
                aguardar_bloqueio_se_houver(page)

                candidatos = page.locator("a[href*='/game/']")
                total_c = min(candidatos.count(), 8)
                for idx in range(total_c):
                    el = candidatos.nth(idx)
                    href_jogo = el.get_attribute("href") or ""
                    txt_el = el.inner_text() or ""
                    if "/game/" in href_jogo and pagina_corresponde_ao_jogo(txt_el, txt_el, href_jogo, id_jogo, nome_jogo):
                        url_final = urljoin(ANKER_BASE_URL, href_jogo)
                        dbg(f"[Anker:{id_jogo}] Abrindo match {url_final}")
                        page.goto(url_final, wait_until="domcontentloaded", timeout=60000)
                        aguardar_bloqueio_se_houver(page)
                        tit2 = page.title() or ""
                        h1_2 = page.locator("h1").first.inner_text() if page.locator("h1").count() > 0 else ""
                        if pagina_corresponde_ao_jogo(tit2, h1_2, page.url, id_jogo, nome_jogo):
                            foto, screens = _coletar_imagens_dom(page, ANKER_BASE_URL, modo_fonte="anker")
                            if foto or screens:
                                return foto, screens

        except Exception as e:
            print(f"⚠️ [Anker:{id_jogo}] Erro: {e}", flush=True)
        finally:
            browser.close()

    return "", []


def extrair_gamepcfull_imagens(id_jogo, nome_jogo="", url_origem="", headless=False, proxy_cfg=None):
    slug_id = re.sub(r"[^a-z0-9-]+", "-", (id_jogo or "").strip().lower()).strip("-")
    urls_tentativa = []
    if url_origem and "gamepcfull.com" in url_origem.lower():
        urls_tentativa.append(url_origem.strip())
    urls_tentativa.append(f"{GAMEPCFULL_BASE_URL}/{slug_id}/")
    if not slug_id.endswith("-elamigos"):
        urls_tentativa.append(f"{GAMEPCFULL_BASE_URL}/{slug_id}-elamigos/")
    if nome_jogo:
        slug_nome = re.sub(r"[^a-z0-9]+", "-", nome_jogo.strip().lower()).strip("-")
        if slug_nome:
            u_n = f"{GAMEPCFULL_BASE_URL}/{slug_nome}/"
            if u_n not in urls_tentativa:
                urls_tentativa.append(u_n)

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
            for url_t in urls_tentativa:
                dbg(f"[GamePCFull:{id_jogo}] Tentando {url_t}")
                page.goto(url_t, wait_until="domcontentloaded", timeout=60000)
                aguardar_bloqueio_se_houver(page)

                tit = page.title() or ""
                h1 = page.locator("h1").first.inner_text() if page.locator("h1").count() > 0 else ""
                corpo = (page.inner_text("body") or "").lower()
                if "page not found" in corpo or ("404" in tit.lower() and "not found" in corpo):
                    continue

                if not pagina_corresponde_ao_jogo(tit, h1, page.url, id_jogo, nome_jogo):
                    dbg(f"[GamePCFull:{id_jogo}] Página '{tit}' não corresponde ao jogo, ignorando.")
                    continue

                foto, screens = _coletar_imagens_dom(page, GAMEPCFULL_BASE_URL, modo_fonte="gamepcfull")
                if foto or screens:
                    return foto, screens

            termo = (nome_jogo or slug_id.replace("-", " ")).strip()
            if termo:
                query_termo = re.sub(r"\s+", "+", termo)
                url_busca = f"{GAMEPCFULL_BASE_URL}/?s={query_termo}"
                dbg(f"[GamePCFull:{id_jogo}] Buscando por '{termo}'...")
                page.goto(url_busca, wait_until="domcontentloaded", timeout=60000)
                aguardar_bloqueio_se_houver(page)

                links_post = page.locator("article a[href*='gamepcfull.com/'], h2 a[href*='gamepcfull.com/']")
                total_p = min(links_post.count(), 8)
                for idx in range(total_p):
                    el = links_post.nth(idx)
                    href_post = el.get_attribute("href") or ""
                    txt_el = el.inner_text() or ""
                    if href_post and "gamepcfull.com" in href_post.lower() and pagina_corresponde_ao_jogo(
                        txt_el, txt_el, href_post, id_jogo, nome_jogo
                    ):
                        dbg(f"[GamePCFull:{id_jogo}] Abrindo match {href_post}")
                        page.goto(href_post, wait_until="domcontentloaded", timeout=60000)
                        aguardar_bloqueio_se_houver(page)
                        tit2 = page.title() or ""
                        h1_2 = page.locator("h1").first.inner_text() if page.locator("h1").count() > 0 else ""
                        if pagina_corresponde_ao_jogo(tit2, h1_2, page.url, id_jogo, nome_jogo):
                            foto, screens = _coletar_imagens_dom(page, GAMEPCFULL_BASE_URL, modo_fonte="gamepcfull")
                            if foto or screens:
                                return foto, screens

        except Exception as e:
            print(f"⚠️ [GamePCFull:{id_jogo}] Erro: {e}", flush=True)
        finally:
            browser.close()

    return "", []


def _coletar_imagens_dom(page, base_url, modo_fonte="anker"):
    rolar_pagina_inteira(page)

    brutos = page.evaluate(
        """() => {
            const imgs = Array.from(document.querySelectorAll('img')).map(img => {
                const rect = img.getBoundingClientRect();
                const srcset = img.getAttribute('srcset') || img.getAttribute('data-srcset') || '';
                let bestSrcset = '';
                if (srcset) {
                    const parts = srcset.split(',').map(s => s.trim().split(' ')[0]).filter(Boolean);
                    if (parts.length) bestSrcset = parts[parts.length - 1];
                }
                const src = bestSrcset || img.getAttribute('data-lazy-src') || img.getAttribute('data-src') || img.getAttribute('src') || '';
                const alt = (img.getAttribute('alt') || '').toLowerCase();
                const cls = (img.className || '').toString().toLowerCase();
                const parentEl = img.closest('section, div, article, figure');
                const parentTxt = (parentEl ? parentEl.innerText : '').toLowerCase();
                const inNavOrFooter = Boolean(img.closest('header, nav, footer, aside, .sidebar, .related-posts'));
                return {
                    src,
                    alt,
                    cls,
                    w: img.naturalWidth || rect.width || 0,
                    h: img.naturalHeight || rect.height || 0,
                    inNavOrFooter,
                    inGallery: parentTxt.includes('capturas de tela') || parentTxt.includes('screenshots') || parentTxt.includes('galeria')
                };
            });

            const ogImg = document.querySelector('meta[property="og:image"]');
            const ogUrl = ogImg ? (ogImg.getAttribute('content') || '') : '';
            return { imgs, ogUrl };
        }"""
    ) or {"imgs": [], "ogUrl": ""}

    candidatas = []
    vistas = set()

    og_limpa = limpar_url_imagem(brutos.get("ogUrl") or "", base_url)
    if og_limpa and og_limpa not in vistas:
        vistas.add(og_limpa)
        candidatas.append({"url": og_limpa, "w": 900, "h": 500, "inGallery": False, "isOg": True})

    for item in brutos.get("imgs") or []:
        if item.get("inNavOrFooter"):
            continue
        u = limpar_url_imagem(item.get("src") or "", base_url)
        if not u or u in vistas:
            continue
        w = int(item.get("w") or 0)
        h = int(item.get("h") or 0)
        if (w and w < 120) and (h and h < 90):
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

    ordenadas = sorted(
        [c for c in candidatas if not c["isOg"]],
        key=lambda x: (1 if x["inGallery"] else 0, (x["w"] or 0) * (x["h"] or 0)),
        reverse=True,
    )

    screenshots = [c["url"] for c in ordenadas if (c["w"] >= 200 and c["h"] >= 100) or c["inGallery"] or (c["w"] == 0 and c["h"] == 0)]
    if not screenshots:
        screenshots = [c["url"] for c in ordenadas]

    foto = ""
    if modo_fonte == "anker":
        for c in candidatas:
            if c["isOg"]:
                foto = c["url"]
                break
        if not foto and ordenadas:
            foto = ordenadas[0]["url"]
    else:
        for c in ordenadas:
            if c["w"] >= 220 and c["h"] >= 120:
                foto = c["url"]
                break
        if not foto and candidatas:
            foto = candidatas[0]["url"]

    return foto, screenshots


def combinar_midia_jogos(id_jogo, nome_jogo="", url_origem="", headless=False):
    proxies = PROXIES_DISPONIVEIS if PROXIES_DISPONIVEIS else [None]

    foto_anker, scrn_anker = "", []
    for proxy_cfg in proxies:
        foto_anker, scrn_anker = extrair_ankergames_imagens(
            id_jogo, nome_jogo=nome_jogo, headless=headless, proxy_cfg=proxy_cfg
        )
        if foto_anker or scrn_anker:
            break

    foto_gpc, scrn_gpc = "", []
    for proxy_cfg in proxies:
        foto_gpc, scrn_gpc = extrair_gamepcfull_imagens(
            id_jogo, nome_jogo=nome_jogo, url_origem=url_origem, headless=headless, proxy_cfg=proxy_cfg
        )
        if foto_gpc or scrn_gpc:
            break

    foto_final = foto_anker or foto_gpc

    screenshots_final = []
    vistas = set()

    for u in scrn_gpc:
        if len(screenshots_final) >= MAX_SCRN_GAMEPCFULL:
            break
        if u and u not in vistas:
            vistas.add(u)
            screenshots_final.append(u)

    adicionadas_anker = 0
    for u in scrn_anker:
        if adicionadas_anker >= MAX_SCRN_ANKER:
            break
        if u and u not in vistas:
            vistas.add(u)
            screenshots_final.append(u)
            adicionadas_anker += 1

    if len(screenshots_final) < (MAX_SCRN_GAMEPCFULL + MAX_SCRN_ANKER):
        for u in (scrn_gpc + scrn_anker):
            if len(screenshots_final) >= (MAX_SCRN_GAMEPCFULL + MAX_SCRN_ANKER):
                break
            if u and u not in vistas:
                vistas.add(u)
                screenshots_final.append(u)

    return {
        "foto": foto_final,
        "screenshots": screenshots_final,
        "fonte_foto": "ankergames" if foto_anker else ("gamepcfull" if foto_gpc else ""),
        "qtd_gpc": len([u for u in scrn_gpc if u in screenshots_final]),
        "qtd_anker": len([u for u in scrn_anker if u in screenshots_final]),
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
        return True

    patch = {}
    if foto_nova:
        patch["foto"] = foto_nova
    if screens_novas:
        patch["screenshots"] = screens_novas

    obter_ref_firebase(id_jogo).update(patch)
    print(
        f"✅ [{id_jogo}] Atualizado por cima | Capa: {resultado_img.get('fonte_foto') or '-'} | "
        f"Screenshots: {len(screens_novas)} (GamePCFull: {resultado_img.get('qtd_gpc', 0)}, "
        f"Anker: {resultado_img.get('qtd_anker', 0)})",
        flush=True,
    )
    return True


def processar_jogos(filtro_id="", headless=False):
    todos = obter_ref_firebase().get() or {}
    if not isinstance(todos, dict) or not todos:
        print("⚠️ Nenhum jogo encontrado em 'jogos/' no Firebase.", flush=True)
        return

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
        res = combinar_midia_jogos(id_item, nome_jogo=nome_item, url_origem=url_origem, headless=headless)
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
