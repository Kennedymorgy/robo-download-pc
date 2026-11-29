import os
import re
import sys
import json
import time
import base64
from urllib.parse import urlparse, urljoin, unquote
import firebase_admin
from firebase_admin import credentials, db
from playwright.sync_api import sync_playwright

try:
    import requests
except ImportError:
    requests = None

try:
    from playwright_stealth import stealth_sync
except ImportError:
    stealth_sync = None

FIREBASE_DB_URL = (
    os.environ.get("FIREBASE_DB_URL")
    or "https://k404repacks-pc-default-rtdb.firebaseio.com"
).rstrip("/")
FIREBASE_CREDENTIALS_JSON = os.environ.get("FIREBASE_CREDENTIALS_JSON")
CLOUDFLARE_WORKER_URL = (os.environ.get("CLOUDFLARE_WORKER_URL") or "").strip()
FORCE_UPDATE = os.environ.get("FORCE_UPDATE", "").strip().lower() in ("1", "true", "yes")
HEADLESS_MODE = os.environ.get("HEADLESS", "true").strip().lower() not in ("0", "false", "no")
DEBUG_MODE = os.environ.get("DEBUG", "1").strip().lower() not in ("0", "false", "no")
PASTA_BASE = os.path.dirname(os.path.abspath(__file__))
ARQUIVO_JOGOS = os.path.join(PASTA_BASE, "jogos.txt")

PC_TIMEZONE = os.environ.get("PC_TIMEZONE") or "Africa/Maputo"
PC_LOCALE = os.environ.get("PC_LOCALE") or "pt-MZ"
PC_LAT = float(os.environ.get("PC_LAT") or "-25.9692")
PC_LON = float(os.environ.get("PC_LON") or "32.5732")

DOMINIOS_IGNORADOS = (
    "rexagames.com",
    "zeilink.net",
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

DOMINIOS_NAO_FECHAR_COMO_ANUNCIO = (
    "cloudflare.com",
    "challenges.cloudflare.com",
    "turnstile",
    "zeilink.net",
    "rexagames.com",
)

HOSTS_ARQUIVO_CONHECIDOS = (
    "filesyard",
    "datanodes",
    "fileditch",
    "vikingfile",
    "datavaults",
    "fileq",
    "1fichier",
    "gofile",
    "pixeldrain",
    "buzzheavier",
    "megadb",
    "mediafire",
    "mega.nz",
    "qiwi",
    "akirabox",
    "ranoz",
    "bowfile",
    "modsfire",
    "uploadhaven",
)


def dbg(msg):
    if DEBUG_MODE:
        print(f"   [DEBUG] {msg}", flush=True)


def obter_ref_firebase(caminho=""):
    if not FIREBASE_CREDENTIALS_JSON:
        raise RuntimeError("FIREBASE_CREDENTIALS_JSON não configurado nos Secrets do GitHub.")

    if not firebase_admin._apps:
        info = json.loads(FIREBASE_CREDENTIALS_JSON)
        cred = credentials.Certificate(info)
        firebase_admin.initialize_app(cred, {"databaseURL": FIREBASE_DB_URL})

    destino = f"jogos/{caminho.strip('/')}" if caminho else "jogos"
    return db.reference(destino)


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
    t = re.sub(r"\s*\([^)]*\)\s*", " ", t).strip()
    t = re.sub(r"\s+", " ", t).strip()
    if t and t.lower() not in ("rexagames", "home", "just a moment...", "um momento...", "attention required!"):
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
    if titulo_completo:
        for parentese in re.findall(r"\(([^()]+)\)", titulo_completo):
            m_p = re.search(r"\bv?\d+(?:\.\d+){0,4}\b", parentese, flags=re.IGNORECASE)
            if m_p:
                v = m_p.group(0).strip()
                return v if v.lower().startswith("v") else "v" + v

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


def extrair_extra(titulo_completo, texto_corpo=""):
    """
    Extrai o extra exclusivamente dos parênteses do título, ignorando apenas a versão
    (ex: '(v1.3.0.0 + ALL DLCs + Online)' -> 'ALL DLCs + Online').
    """
    if not titulo_completo:
        return ""
    for parentese in re.findall(r"\(([^()]+)\)", titulo_completo):
        limpo_par = " ".join(parentese.split()).strip()
        if not limpo_par:
            continue
        if "+" in limpo_par:
            partes = [p.strip() for p in limpo_par.split("+") if p.strip()]
            partes_sem_ver = [
                p for p in partes
                if not re.fullmatch(r"v?\d+(?:\.\d+){0,4}", p, flags=re.IGNORECASE)
            ]
            if partes_sem_ver:
                return " + ".join(partes_sem_ver).strip()
        elif not re.fullmatch(r"v?\d+(?:\.\d+){0,4}", limpo_par, flags=re.IGNORECASE):
            return limpo_par
    return ""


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


def url_imagem_valida(url):
    if not url:
        return False
    u = url.lower().strip()
    if u.startswith("data:image/svg+xml"):
        return False
    if any(bad in u for bad in ("cloudflare", "doubleclick", "googlesyndication", "favicon", "avatar", "logo", "icon")):
        return False
    return True


def extrair_foto_pagina(page, url_alvo):
    candidatos = []
    try:
        og = page.locator('meta[property="og:image"], meta[name="twitter:image"]').first
        if og.count() > 0:
            c = (og.get_attribute("content") or "").strip()
            if c:
                candidatos.append(c)
    except Exception:
        pass

    try:
        imgs = page.evaluate(
            """() => {
                const list = [];
                document.querySelectorAll('img').forEach(img => {
                    const src = img.currentSrc || img.getAttribute('src') || img.getAttribute('data-src') || img.getAttribute('data-lazy-src') || '';
                    const rect = img.getBoundingClientRect();
                    const area = (rect.width || 0) * (rect.height || 0);
                    if (src) list.push({src: src.trim(), area});
                });
                list.sort((a, b) => b.area - a.area);
                return list.map(x => x.src);
            }"""
        ) or []
        candidatos.extend(imgs)
    except Exception:
        pass

    for cand in candidatos:
        full = urljoin(url_alvo, cand)
        if url_imagem_valida(full):
            return full
    return ""


def normalizar_chave_servidor(nome_srv, url=""):
    base = (nome_srv or "").strip()
    if not base and url:
        try:
            host = urlparse(url).netloc.lower().replace("www.", "")
            base = host.split(".")[0] if host else "mirror"
        except Exception:
            base = "mirror"
    chave = re.sub(r"[^a-z0-9]+", "_", base.lower()).strip("_")
    return chave or "mirror"


def mesclar_links(destino, novos):
    if not isinstance(novos, dict):
        return
    urls_existentes = set(destino.values())
    for k, v in novos.items():
        if not v or url_parece_anuncio_ou_invalida(v):
            continue
        if v in urls_existentes:
            continue
        chave = normalizar_chave_servidor(k, v)
        if chave not in destino:
            destino[chave] = v
        else:
            idx = 2
            while f"{chave}_{idx}" in destino:
                idx += 1
            destino[f"{chave}_{idx}"] = v
        urls_existentes.add(v)


def fechar_abas_anuncio(context, paginas_seguras):
    fechadas = 0
    for p in list(context.pages):
        if p not in paginas_seguras:
            u_full = (p.url or "").strip()
            u_low = u_full.lower()
            if any(k in u_low for k in DOMINIOS_NAO_FECHAR_COMO_ANUNCIO):
                continue
            try:
                p.close()
                fechadas += 1
                dbg(f"Fechou anúncio na hora: {u_full[:90]}")
            except Exception as e:
                dbg(f"Falha ao fechar aba extra: {e}")
    return fechadas


def pagina_em_desafio_cloudflare(page):
    try:
        titulo = (page.title() or "").lower()
        corpo = (page.inner_text("body") or "").lower()[:600]
        html_topo = (page.content() or "").lower()[:2500]
        return (
            "just a moment" in titulo
            or "um momento" in titulo
            or "checking your browser" in corpo
            or "verify you are human" in corpo
            or "performing security verification" in corpo
            or "challenge-platform" in html_topo
        )
    except Exception:
        return False


def aguardar_desafio_cloudflare(page, max_segundos=25, rotulo="página"):
    prazo = time.time() + max_segundos
    passo = 0
    while time.time() < prazo:
        if not pagina_em_desafio_cloudflare(page):
            if passo > 0:
                dbg(f"Desafio Cloudflare liberado em {rotulo} após {passo}s.")
            return False
        try:
            page.mouse.move(300 + (passo * 45) % 600, 220 + (passo * 35) % 300)
            if passo % 5 == 4:
                page.mouse.click(520, 320)
        except Exception:
            pass
        passo += 1
        if passo in (1, 5, 10, 15, 20):
            dbg(f"Ainda em desafio Cloudflare em {rotulo} ({passo}s/{max_segundos}s) | title='{page.title()}'")
        page.wait_for_timeout(1000)
    return pagina_em_desafio_cloudflare(page)


def limpar_clipboard(aba):
    try:
        aba.evaluate(
            "async () => { try { await navigator.clipboard.writeText(''); } catch(e) {} }"
        )
    except Exception:
        pass
    try:
        import tkinter as tk
        r = tk.Tk()
        r.withdraw()
        r.clipboard_clear()
        r.update()
        r.destroy()
    except Exception:
        pass


def tentar_ler_clipboard(aba):
    for _ in range(4):
        try:
            txt = (
                aba.evaluate(
                    "async () => { try { return await navigator.clipboard.readText(); } catch(e) { return ''; } }"
                )
                or ""
            ).strip()
            if txt and not url_parece_anuncio_ou_invalida(txt):
                dbg(f"Clipboard (navigator) leu URL válida: '{txt[:120]}'")
                return txt
        except Exception:
            pass

        try:
            import tkinter as tk
            r = tk.Tk()
            r.withdraw()
            txt_tk = (r.clipboard_get() or "").strip()
            r.destroy()
            if txt_tk and not url_parece_anuncio_ou_invalida(txt_tk):
                dbg(f"Clipboard (tkinter) leu URL válida: '{txt_tk[:120]}'")
                return txt_tk
        except Exception:
            pass

        aba.wait_for_timeout(300)

    dbg("Clipboard não retornou URL válida após tentativas.")
    return ""


def _preparar_banner_em_alvo(alvo, rotulo="page"):
    try:
        info = alvo.evaluate(
            """() => {
                let cbClicked = false;
                let closedBanner = false;
                const cb = document.querySelector('input[type="checkbox"]');
                if (cb && !cb.checked) { cb.click(); cbClicked = true; }
                const btns = Array.from(document.querySelectorAll('button, [role="button"]'));
                const fechar = btns.find(b => /fechar|close/i.test((b.innerText || b.textContent || '').trim()));
                if (fechar) { fechar.click(); closedBanner = true; }
                return {cbClicked, closedBanner};
            }"""
        )
        if info and (info.get("cbClicked") or info.get("closedBanner")):
            dbg(f"Banner ZeiLink [{rotulo}]: {info}")
    except Exception:
        pass


def preparar_banner_zeilink(aba):
    _preparar_banner_em_alvo(aba, "page")
    for idx, fr in enumerate(aba.frames):
        if fr != aba.main_frame:
            _preparar_banner_em_alvo(fr, f"frame_{idx}")
    aba.wait_for_timeout(500)


def _ler_href_direto_em_alvo(alvo):
    try:
        href = alvo.evaluate(
            """() => {
                const hosts = ['filesyard', 'datanodes', 'fileditch', 'vikingfile', 'datavaults', 'fileq', '1fichier', 'gofile', 'pixeldrain', 'buzzheavier', 'megadb', 'mediafire'];
                for (const a of document.querySelectorAll('a[href]')) {
                    const h = (a.getAttribute('href') || '').trim();
                    const low = h.toLowerCase();
                    if (h.startsWith('http') && hosts.some(x => low.includes(x))) {
                        return h;
                    }
                }
                const els = Array.from(document.querySelectorAll('a, button, [role="button"]')).reverse();
                for (const el of els) {
                    const t = (el.innerText || el.textContent || '').trim();
                    if (/^(descarregar|download)$/i.test(t)) {
                        const h = (el.getAttribute('href') || '').trim();
                        if (h.startsWith('http')) return h;
                        const aPai = el.closest('a[href]');
                        if (aPai && (aPai.getAttribute('href') || '').startsWith('http')) {
                            return aPai.getAttribute('href').trim();
                        }
                    }
                }
                return '';
            }"""
        ) or ""
        if href and not url_parece_anuncio_ou_invalida(href):
            return href
    except Exception:
        pass
    return ""


def _tentar_copiar_em_alvo(alvo, rotulo_alvo="page"):
    seletores = [
        "button[title*='copy' i]",
        "button[aria-label*='copy' i]",
        "button[title*='copiar' i]",
        "button[aria-label*='copiar' i]",
        "[role='button'][title*='copy' i]",
        "[role='button'][aria-label*='copy' i]",
        "[role='button'][title*='copiar' i]",
        "[role='button'][aria-label*='copiar' i]",
        "button:has-text('Copy')",
        "button:has-text('Copiar')",
    ]
    for sel in seletores:
        loc = alvo.locator(sel).first
        if loc.count() > 0:
            loc.scroll_into_view_if_needed(timeout=3000)
            loc.click(timeout=4000)
            dbg(f"[{rotulo_alvo}] Clicou em copiar via seletor: {sel}")
            return True

    try:
        coordenada = alvo.evaluate(
            """() => {
                const all = Array.from(document.querySelectorAll('a, button, [role="button"], div, span'));
                const dl = all.reverse().find(el => {
                    const t = (el.innerText || el.textContent || '').trim();
                    const r = el.getBoundingClientRect();
                    return r.width > 0 && r.height > 0 && /^(descarregar|download)$/i.test(t);
                });
                if (!dl) return null;
                const dlRect = dl.getBoundingClientRect();

                const candidatos = Array.from(document.querySelectorAll('button, [role="button"], svg, i, span, div')).filter(el => {
                    const rect = el.getBoundingClientRect();
                    if (rect.width < 12 || rect.height < 12 || rect.width > 90 || rect.height > 70) return false;
                    const mesmaLinha = Math.abs((rect.top + rect.height / 2) - (dlRect.top + dlRect.height / 2)) < 45;
                    const aEsquerda = rect.right <= dlRect.left + 10 && (dlRect.left - rect.right) < 150;
                    const tag = (el.tagName || '').toLowerCase();
                    const role = (el.getAttribute && el.getAttribute('role')) || '';
                    const ehClicavel = tag === 'button' || role === 'button' || tag === 'svg' || !!el.closest('button, [role="button"]');
                    return mesmaLinha && aEsquerda && ehClicavel;
                });

                candidatos.sort((a, b) => b.getBoundingClientRect().right - a.getBoundingClientRect().right);
                const alvoBtn = candidatos[0];
                if (!alvoBtn) {
                    return {
                        fallbackX: dlRect.left - 34,
                        fallbackY: dlRect.top + dlRect.height / 2,
                        info: 'sem candidato à esquerda, usando offset do Descarregar'
                    };
                }
                const btnEl = alvoBtn.closest('button, [role="button"]') || alvoBtn;
                const r = btnEl.getBoundingClientRect();
                return {
                    x: r.left + r.width / 2,
                    y: r.top + r.height / 2,
                    tag: btnEl.tagName,
                    cls: btnEl.className || '',
                    title: btnEl.getAttribute('title') || '',
                    aria: btnEl.getAttribute('aria-label') || ''
                };
            }"""
        )
        if coordenada:
            x = coordenada.get("x") or coordenada.get("fallbackX")
            y = coordenada.get("y") or coordenada.get("fallbackY")
            if x and y and x > 10:
                alvo.mouse.click(x, y)
                dbg(f"[{rotulo_alvo}] Clicou em copiar em ({x:.1f}, {y:.1f}) | {coordenada}")
                return True
    except Exception as e:
        dbg(f"[{rotulo_alvo}] Erro na busca JS do botão copiar: {e}")

    return False


def localizar_e_clicar_copiar(aba):
    if _tentar_copiar_em_alvo(aba, "page"):
        return True

    for idx, fr in enumerate(aba.frames):
        if fr == aba.main_frame:
            continue
        if _tentar_copiar_em_alvo(fr, f"frame_{idx}"):
            return True

    dbg("Nenhum botão/ícone de copiar encontrado fora ou dentro da página do ZeiLink.")
    return False


def _varrer_texto_por_links(corpo):
    achados = {}
    if not corpo:
        return achados

    decodificado = corpo.replace("\\/", "/").replace("\\u002F", "/")
    decodificado = unquote(decodificado)

    for b64 in re.findall(r"[A-Za-z0-9+/=]{24,}", corpo):
        try:
            raw = base64.b64decode(b64 + "===").decode("utf-8", errors="ignore")
            if "http" in raw:
                decodificado += "\n" + raw
        except Exception:
            pass

    for u in re.findall(r"https?://[^\s\"'<>\\)\]]+", decodificado):
        limpa = u.rstrip("\\\"',;").strip()
        if url_parece_anuncio_ou_invalida(limpa):
            continue
        low = limpa.lower()
        if any(h in low for h in HOSTS_ARQUIVO_CONHECIDOS):
            chave = normalizar_chave_servidor("", limpa)
            if chave not in achados:
                achados[chave] = limpa

    return achados


def plano_b_extrair_zeilink_http(zeilink_url):
    """Plano B: requisição HTTP direta, redirecionamentos e decodificação de payloads."""
    dbg(f"[Plano B - HTTP/Decode] Tentando em: {zeilink_url}")
    if not requests:
        dbg("[Plano B - HTTP/Decode] Módulo 'requests' indisponível.")
        return {}, {"tamanho": "", "versao": ""}

    links_achados = {}
    meta = {"tamanho": "", "versao": ""}
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": f"{PC_LOCALE},pt;q=0.9,en-US;q=0.8,en;q=0.7",
        "Referer": "https://rexagames.com/",
    }

    try:
        sess = requests.Session()
        resp = sess.get(zeilink_url, headers=headers, timeout=20, allow_redirects=True)
        dbg(f"[Plano B - HTTP/Decode] Status={resp.status_code} | URL final={resp.url} | Bytes={len(resp.text)}")

        if resp.url and resp.url != zeilink_url and not url_parece_anuncio_ou_invalida(resp.url):
            mesclar_links(links_achados, {normalizar_chave_servidor("", resp.url): resp.url})

        corpo = resp.text or ""
        meta["tamanho"] = extrair_tamanho(corpo)
        meta["versao"] = extrair_versao("", corpo)

        mesclar_links(links_achados, _varrer_texto_por_links(corpo))
        dbg(f"[Plano B - HTTP/Decode] Links encontrados: {len(links_achados)}")

    except Exception as e:
        dbg(f"[Plano B - HTTP/Decode] Falhou: {e}")

    return links_achados, meta


def plano_d_extrair_zeilink_worker(zeilink_url):
    """Plano D: delega resolução externa ao Cloudflare Worker se CLOUDFLARE_WORKER_URL estiver ativo."""
    if not CLOUDFLARE_WORKER_URL or not requests:
        return {}, {"tamanho": "", "versao": ""}

    dbg(f"[Plano D - Worker Relay] Consultando Worker para: {zeilink_url}")
    links_achados = {}
    meta = {"tamanho": "", "versao": ""}
    try:
        resp = requests.post(
            CLOUDFLARE_WORKER_URL,
            json={"url": zeilink_url},
            headers={"Content-Type": "application/json"},
            timeout=25,
        )
        if resp.status_code == 200:
            dados = resp.json() if "application/json" in (resp.headers.get("Content-Type") or "") else {}
            if isinstance(dados, dict):
                if isinstance(dados.get("links"), dict):
                    mesclar_links(links_achados, dados["links"])
                meta["tamanho"] = (dados.get("tamanho") or "").strip()
                meta["versao"] = (dados.get("versao") or "").strip()
            mesclar_links(links_achados, _varrer_texto_por_links(resp.text or ""))
        dbg(f"[Plano D - Worker Relay] Links encontrados: {len(links_achados)}")
    except Exception as e:
        dbg(f"[Plano D - Worker Relay] Falhou: {e}")

    return links_achados, meta


def criar_navegador(p, headless=True):
    dbg(
        f"Iniciando Chromium PC (headless={headless}, stealth={'sim' if stealth_sync else 'não'}, "
        f"locale={PC_LOCALE}, tz={PC_TIMEZONE})"
    )
    browser = p.chromium.launch(
        headless=headless,
        args=[
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--window-size=1366,768",
        ],
    )
    context = browser.new_context(
        user_agent=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        viewport={"width": 1366, "height": 768},
        locale=PC_LOCALE,
        timezone_id=PC_TIMEZONE,
        geolocation={"latitude": PC_LAT, "longitude": PC_LON},
        permissions=["clipboard-read", "clipboard-write", "geolocation"],
    )
    page = context.new_page()
    if stealth_sync:
        stealth_sync(page)
    else:
        page.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )
    return browser, context, page


def _coletar_servidores_em_alvo(alvo):
    try:
        return alvo.evaluate(
            """() => {
                const out = [];
                const els = Array.from(document.querySelectorAll('button, [role="tab"], a, div, span'));
                for (const el of els) {
                    const txt = (el.innerText || el.textContent || '').trim();
                    if (!txt || txt.length > 35) continue;
                    const m = txt.match(/^(filesyard|datanodes|fileditch|vikingfile|datavaults|fileq|1fichier|gofile|pixeldrain|buzzheavier|megadb)(?:\\s*\\d+)?$/i);
                    if (m) {
                        const limpo = m[1].trim();
                        if (!out.some(x => x.toLowerCase() === limpo.toLowerCase())) {
                            out.push(limpo);
                        }
                    }
                }
                return out;
            }"""
        ) or []
    except Exception:
        return []


def _coletar_texto_e_links_frames(aba):
    textos = []
    links_diretos = {}
    for idx, fr in enumerate([aba.main_frame] + [f for f in aba.frames if f != aba.main_frame]):
        rot = "page" if idx == 0 else f"frame_{idx}"
        try:
            t = fr.inner_text("body") or ""
            if t.strip():
                textos.append(f"[{rot}] {t.strip()}")
        except Exception:
            pass
        try:
            html_fr = fr.content() or ""
            ach = _varrer_texto_por_links(html_fr)
            if ach:
                mesclar_links(links_diretos, ach)
        except Exception:
            pass
    return "\n".join(textos), links_diretos


def extrair_links_e_dados_zeilink(context, zeilink_url, paginas_seguras, esperar_manual_seg=0):
    """Executa Plano A (Browser), Plano C (Interceptação de Rede) e encadeia Planos B e D."""
    links_extraidos = {}
    links_rede_plano_c = {}
    meta_zeilink = {"tamanho": "", "versao": "", "bloqueado_bot": False}
    aba = None

    def _on_response(resp):
        try:
            u = (resp.url or "").strip()
            if not u or any(bad in u.lower() for bad in ("googlesyndication", "doubleclick", "google-analytics")):
                return
            if not url_parece_anuncio_ou_invalida(u):
                mesclar_links(links_rede_plano_c, {normalizar_chave_servidor("", u): u})
            ct = (resp.headers.get("content-type") or "").lower()
            if any(x in ct for x in ("json", "javascript", "text", "html")):
                corpo_r = resp.text()
                if corpo_r and len(corpo_r) < 250000:
                    mesclar_links(links_rede_plano_c, _varrer_texto_por_links(corpo_r))
        except Exception:
            pass

    try:
        aba = context.new_page()
        aba.set_default_timeout(30000)
        aba.on("response", _on_response)

        dbg(f"[Plano A - Browser] Abrindo ZeiLink: {zeilink_url}")
        aba.goto(zeilink_url, wait_until="domcontentloaded", timeout=60000)
        fechar_abas_anuncio(context, paginas_seguras | {aba})

        bloqueado = aguardar_desafio_cloudflare(aba, max_segundos=25, rotulo="ZeiLink")
        fechar_abas_anuncio(context, paginas_seguras | {aba})

        if bloqueado and esperar_manual_seg > 0:
            print(f"⏳ Aguardando {esperar_manual_seg}s caso queira resolver o desafio na janela...", flush=True)
            prazo_man = time.time() + esperar_manual_seg
            while time.time() < prazo_man:
                fechar_abas_anuncio(context, paginas_seguras | {aba})
                if not pagina_em_desafio_cloudflare(aba):
                    bloqueado = False
                    break
                aba.wait_for_timeout(1000)

        if bloqueado:
            meta_zeilink["bloqueado_bot"] = True
            print("🛡️ ZeiLink bloqueou no desafio da Cloudflare.", flush=True)
            mesclar_links(links_extraidos, links_rede_plano_c)
            links_b, meta_b = plano_b_extrair_zeilink_http(zeilink_url)
            mesclar_links(links_extraidos, links_b)
            links_d, meta_d = plano_d_extrair_zeilink_worker(zeilink_url)
            mesclar_links(links_extraidos, links_d)
            meta_zeilink["tamanho"] = meta_b.get("tamanho") or meta_d.get("tamanho") or ""
            meta_zeilink["versao"] = meta_b.get("versao") or meta_d.get("versao") or ""
            return links_extraidos, meta_zeilink

        aba.wait_for_timeout(3500)
        fechar_abas_anuncio(context, paginas_seguras | {aba})
        preparar_banner_zeilink(aba)
        fechar_abas_anuncio(context, paginas_seguras | {aba})
        aba.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        aba.wait_for_timeout(1200)
        fechar_abas_anuncio(context, paginas_seguras | {aba})

        texto_z, links_frames = _coletar_texto_e_links_frames(aba)
        mesclar_links(links_extraidos, links_frames)
        if links_frames:
            dbg(f"Links achados direto no HTML/frames do ZeiLink: {links_frames}")

        resumo_body = repr(" ".join((texto_z or "").split())[:220])
        dbg(f"Frames no ZeiLink: {len(aba.frames)} | Resumo body: {resumo_body}")

        meta_zeilink["tamanho"] = extrair_tamanho(texto_z)
        meta_zeilink["versao"] = extrair_versao("", texto_z)
        dbg(f"Meta ZeiLink -> tamanho='{meta_zeilink['tamanho']}', versao='{meta_zeilink['versao']}'")

        nomes_servidores = _coletar_servidores_em_alvo(aba)
        for fr in aba.frames:
            if fr != aba.main_frame:
                for s in _coletar_servidores_em_alvo(fr):
                    if s.lower() not in {x.lower() for x in nomes_servidores}:
                        nomes_servidores.append(s)

        dbg(f"Servidores detectados no ZeiLink: {nomes_servidores}")
        if not nomes_servidores:
            nomes_servidores = [""]

        urls_ja_coletadas = set(links_extraidos.values())

        for srv in nomes_servidores:
            dbg(f"--- Processando opção de servidor: '{srv or 'PADRÃO'}' ---")
            if srv:
                try:
                    btn_srv = aba.locator(
                        f"button:has-text('{srv}'), [role='tab']:has-text('{srv}'), a:has-text('{srv}'), div:has-text('{srv}')"
                    ).first
                    if btn_srv.count() > 0:
                        btn_srv.scroll_into_view_if_needed(timeout=3500)
                        btn_srv.click(timeout=4500)
                        aba.wait_for_timeout(400)
                        fechar_abas_anuncio(context, paginas_seguras | {aba})
                        aba.wait_for_timeout(700)
                        fechar_abas_anuncio(context, paginas_seguras | {aba})
                        dbg(f"Selecionou servidor '{srv}'")
                except Exception as e:
                    dbg(f"Erro ao clicar no servidor '{srv}': {e}")

            url_servidor = ""

            href_dir = _ler_href_direto_em_alvo(aba)
            if not href_dir:
                for fr in aba.frames:
                    if fr != aba.main_frame:
                        href_dir = _ler_href_direto_em_alvo(fr)
                        if href_dir:
                            break
            if href_dir and href_dir not in urls_ja_coletadas:
                url_servidor = href_dir
                dbg(f"Capturou href direto: {url_servidor}")

            if not url_servidor:
                for tentativa in range(1, 7):
                    if aba.url != zeilink_url:
                        dbg(f"URL mudou para '{aba.url}', voltando para '{zeilink_url}' (tentativa {tentativa})")
                        try:
                            aba.goto(zeilink_url, wait_until="domcontentloaded", timeout=45000)
                            aba.wait_for_timeout(1200)
                            fechar_abas_anuncio(context, paginas_seguras | {aba})
                            preparar_banner_zeilink(aba)
                            if srv:
                                btn_srv = aba.locator(
                                    f"button:has-text('{srv}'), [role='tab']:has-text('{srv}'), a:has-text('{srv}'), div:has-text('{srv}')"
                                ).first
                                if btn_srv.count() > 0:
                                    btn_srv.click(timeout=4500)
                                    aba.wait_for_timeout(400)
                                    fechar_abas_anuncio(context, paginas_seguras | {aba})
                                    aba.wait_for_timeout(600)
                        except Exception as e:
                            dbg(f"Falha ao voltar pro ZeiLink: {e}")
                            break

                    fechar_abas_anuncio(context, paginas_seguras | {aba})
                    limpar_clipboard(aba)

                    try:
                        clicou = localizar_e_clicar_copiar(aba)
                        if not clicou:
                            break
                        aba.wait_for_timeout(350)
                        fechar_abas_anuncio(context, paginas_seguras | {aba})
                        aba.wait_for_timeout(450)
                        fechar_abas_anuncio(context, paginas_seguras | {aba})

                        if aba.url and aba.url != zeilink_url and not url_parece_anuncio_ou_invalida(aba.url):
                            url_servidor = aba.url
                            dbg(f"Capturou URL por redirecionamento da aba: {url_servidor}")
                            try:
                                aba.goto(zeilink_url, wait_until="domcontentloaded", timeout=45000)
                                aba.wait_for_timeout(1100)
                                fechar_abas_anuncio(context, paginas_seguras | {aba})
                            except Exception:
                                pass
                            break

                        clip_url = tentar_ler_clipboard(aba)
                        if clip_url and clip_url not in urls_ja_coletadas:
                            url_servidor = clip_url
                            dbg(f"Capturou URL do clipboard na tentativa {tentativa}: {url_servidor}")
                            break
                        elif clip_url and clip_url in urls_ja_coletadas:
                            dbg(f"URL repetida já coletada ({clip_url}), tentando novamente ({tentativa}/6)...")
                    except Exception as e:
                        dbg(f"Erro na tentativa {tentativa} de copiar '{srv}': {e}")
                        aba.wait_for_timeout(400)
                        fechar_abas_anuncio(context, paginas_seguras | {aba})

            if url_servidor and not url_parece_anuncio_ou_invalida(url_servidor):
                urls_ja_coletadas.add(url_servidor)
                chave_base = normalizar_chave_servidor(srv, url_servidor)
                mesclar_links(links_extraidos, {chave_base: url_servidor})
                dbg(f"Salvo em links_extraidos['{chave_base}'] = {url_servidor}")
            else:
                dbg(f"Não conseguiu link válido para servidor '{srv or 'PADRÃO'}'.")

        if links_rede_plano_c:
            dbg(f"[Plano C - Network] Mesclando {len(links_rede_plano_c)} link(s) capturado(s) na rede.")
            mesclar_links(links_extraidos, links_rede_plano_c)

        if not links_extraidos:
            links_b, _ = plano_b_extrair_zeilink_http(zeilink_url)
            mesclar_links(links_extraidos, links_b)

        if not links_extraidos:
            links_d, _ = plano_d_extrair_zeilink_worker(zeilink_url)
            mesclar_links(links_extraidos, links_d)

    except Exception as e:
        print(f"⚠️ Erro ao ler ZeiLink '{zeilink_url}': {e}", flush=True)
    finally:
        if aba is not None:
            try:
                aba.close()
            except Exception:
                pass

    return links_extraidos, meta_zeilink


def extrair_dados_rexagames(url_alvo, headless=True):
    print(f"🔎 Extraindo RexaGames: {url_alvo}", flush=True)
    id_jogo = gerar_id_jogo(url_alvo)

    resultado = {
        "id": id_jogo,
        "url_origem": url_alvo,
        "zeilink": "",
        "nome": "",
        "versao": "",
        "extra": "",
        "tamanho": "",
        "foto": "",
        "links": {},
    }

    with sync_playwright() as p:
        browser, context, page = criar_navegador(p, headless=headless)
        paginas_seguras = {page}

        try:
            dbg(f"Navegando para RexaGames: {url_alvo}")
            page.goto(url_alvo, wait_until="domcontentloaded", timeout=90000)
            fechar_abas_anuncio(context, paginas_seguras)
            aguardar_desafio_cloudflare(page, max_segundos=25, rotulo="RexaGames")
            page.wait_for_timeout(3500)
            fechar_abas_anuncio(context, paginas_seguras)
            dbg(f"RexaGames carregou | URL atual: '{page.url}' | Title: '{page.title()}'")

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

            nome_limpo = limpar_nome_jogo(titulo_completo, id_jogo)
            if nome_limpo.lower() != id_jogo.replace("-", " ").lower() or titulo_completo:
                resultado["nome"] = nome_limpo

            resultado["versao"] = extrair_versao(titulo_completo, texto_corpo)
            resultado["tamanho"] = extrair_tamanho(texto_corpo)
            resultado["extra"] = extrair_extra(titulo_completo, texto_corpo)
            resultado["foto"] = extrair_foto_pagina(page, url_alvo)
            dbg(
                f"Metadados RexaGames -> nome='{resultado['nome']}', versao='{resultado['versao']}', "
                f"tamanho='{resultado['tamanho']}', extra='{resultado['extra']}', foto='{resultado['foto']}'"
            )

            btn_dl_jogo = page.locator(
                "button:has-text('Download'), a:has-text('Download'), [role='button']:has-text('Download')"
            ).first
            dbg(f"Botões/links 'Download' encontrados na página: {btn_dl_jogo.count()}")
            if btn_dl_jogo.count() > 0:
                btn_dl_jogo.scroll_into_view_if_needed(timeout=4500)
                btn_dl_jogo.click(timeout=6000)
                page.wait_for_timeout(1200)
                fechar_abas_anuncio(context, paginas_seguras)
                page.wait_for_timeout(2000)
                fechar_abas_anuncio(context, paginas_seguras)

            zeilink_url = ""
            for p_aberta in list(context.pages):
                u_aberta = (p_aberta.url or "").strip()
                if "zeilink.net" in u_aberta.lower():
                    zeilink_url = u_aberta
                    dbg(f"ZeiLink encontrado em aba aberta: {zeilink_url}")
                    break

            if not zeilink_url:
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
                antes_paginas = list(context.pages)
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
                    dbg("Clicando no segundo botão/modal de Download...")
                    try:
                        modal_dl.click(timeout=6000)
                    except Exception as e:
                        dbg(f"Erro ao clicar no modal de Download: {e}")

                    prazo = time.time() + 15.0
                    while time.time() < prazo:
                        page.wait_for_timeout(600)
                        for p_nova in list(context.pages):
                            u_nova = (p_nova.url or "").strip()
                            if "zeilink.net" in u_nova.lower():
                                zeilink_url = u_nova
                                break
                            if p_nova not in antes_paginas and u_nova and "zeilink.net" not in u_nova.lower():
                                if any(k in u_nova.lower() for k in DOMINIOS_NAO_FECHAR_COMO_ANUNCIO):
                                    continue
                                dbg(f"Fechando anúncio aberto durante modal: {u_nova[:80]}")
                                try:
                                    p_nova.close()
                                except Exception:
                                    pass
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
                print(f"🔗 ZeiLink encontrado: {zeilink_url}", flush=True)
                espera = 30 if not headless else 0
                links_z, meta_z = extrair_links_e_dados_zeilink(
                    context, zeilink_url, paginas_seguras, esperar_manual_seg=espera
                )
                resultado["links"] = links_z
                if not resultado["tamanho"] and meta_z.get("tamanho"):
                    resultado["tamanho"] = meta_z["tamanho"]
                if not resultado["versao"] and meta_z.get("versao"):
                    resultado["versao"] = meta_z["versao"]
            else:
                print("⚠️ ZeiLink não apareceu após os cliques no modal.", flush=True)

        except Exception as e:
            print(f"❌ Erro ao extrair '{url_alvo}': {e}", flush=True)

        browser.close()

    return resultado


def salvar_jogo_firebase(dados_novos):
    """Plano E: grava metadados e links novos, mantendo links válidos anteriores se não houver novos."""
    id_jogo = dados_novos["id"]
    tem_metadados = any(
        bool(dados_novos.get(campo))
        for campo in ("nome", "versao", "extra", "tamanho", "foto", "zeilink")
    )
    if not dados_novos.get("links") and not tem_metadados:
        print(f"⚠️ Nenhum dado ou link válido encontrado para '{id_jogo}'. Nada enviado ao Firebase.", flush=True)
        return False

    try:
        ref = obter_ref_firebase(id_jogo)
        atual = ref.get() or {}
        if not isinstance(atual, dict):
            atual = {}

        nome_final = dados_novos.get("nome") or atual.get("nome") or id_jogo.replace("-", " ").title()
        versao_final = dados_novos.get("versao") or atual.get("versao") or ""
        extra_final = dados_novos.get("extra") or ""
        tamanho_final = dados_novos.get("tamanho") or atual.get("tamanho") or ""
        foto_final = dados_novos.get("foto") or atual.get("foto") or ""
        zeilink_final = dados_novos.get("zeilink") or atual.get("zeilink") or ""

        links_finais = dict(dados_novos.get("links") or {})
        if not links_finais and isinstance(atual.get("links"), dict) and atual.get("links"):
            links_filtrados = {
                k: v for k, v in atual.get("links").items()
                if not url_parece_anuncio_ou_invalida(v or "")
            }
            if links_filtrados:
                links_finais = links_filtrados
                dbg("[Plano E - Firebase Keep] Mantendo links diretos anteriores enquanto ZeiLink está bloqueado.")

        mudou_links = (atual.get("links") or {}) != links_finais
        mudou_versao = (atual.get("versao") or "") != versao_final
        mudou_extra = (atual.get("extra") or "") != extra_final
        mudou_nome = (atual.get("nome") or "") != nome_final
        mudou_tamanho = (atual.get("tamanho") or "") != tamanho_final
        mudou_foto = (atual.get("foto") or "") != foto_final
        mudou_zeilink = (atual.get("zeilink") or "") != zeilink_final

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
                f"({versao_final or 'sem versão'}). Ignorado.",
                flush=True,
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
            "nome": nome_final,
            "versao": versao_final,
            "extra": extra_final,
            "tamanho": tamanho_final,
            "foto": foto_final,
            "zeilink": zeilink_final,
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
            f"Foto: {'sim' if payload['foto'] else 'não'} | "
            f"ZeiLink: {payload['zeilink'] or '-'} | "
            f"Links: {len(payload['links'])}",
            flush=True,
        )
        if payload["links"]:
            print("🔗 Links gravados:", json.dumps(payload["links"], indent=2, ensure_ascii=False), flush=True)
        return True
    except Exception as e:
        print(f"❌ Erro ao salvar no Firebase: {e}", flush=True)
        return False


def resolver_pendentes_zeilink_local(headless=False):
    todos = obter_ref_firebase().get() or {}
    if not isinstance(todos, dict):
        print("⚠️ Nenhum jogo encontrado no Firebase.", flush=True)
        return

    pendentes = []
    for id_jogo, item in todos.items():
        if not isinstance(item, dict):
            continue
        z_url = (item.get("zeilink") or "").strip()
        links_atuais = item.get("links") or {}
        if z_url and not links_atuais:
            pendentes.append((id_jogo, z_url))

    if not pendentes:
        print("✅ Nenhum jogo com ZeiLink pendente de links no Firebase.", flush=True)
        return

    print(f"🖥️ [Resgate] {len(pendentes)} jogo(s) pendente(s) de links no ZeiLink.", flush=True)
    with sync_playwright() as p:
        browser, context, page = criar_navegador(p, headless=headless)
        paginas_seguras = {page}

        for id_jogo, z_url in pendentes:
            print(f"\n🔗 Resolvendo ZeiLink local para '{id_jogo}': {z_url}", flush=True)
            links_z, _ = extrair_links_e_dados_zeilink(
                context, z_url, paginas_seguras, esperar_manual_seg=35 if not headless else 0
            )
            if links_z:
                obter_ref_firebase(id_jogo).child("links").set(links_z)
                print(f"✅ Links salvos para '{id_jogo}':", json.dumps(links_z, indent=2, ensure_ascii=False), flush=True)
            else:
                print(f"⚠️ Ainda sem links para '{id_jogo}'.", flush=True)

        browser.close()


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
        print(f"📝 Adicionado ao {ARQUIVO_JOGOS}: {url_alvo}", flush=True)


def processar_url(url_alvo, headless=True):
    url_limpa = (url_alvo or "").strip()
    if not url_limpa.startswith(("http://", "https://")):
        print(f"⚠️ URL inválida ignorada: {url_alvo}", flush=True)
        return

    print("\n==================================================", flush=True)
    dados = extrair_dados_rexagames(url_limpa, headless=headless)
    ok = salvar_jogo_firebase(dados)
    if ok:
        registrar_na_lista(url_limpa)


if __name__ == "__main__":
    raw_args = sys.argv[1:]
    flags = {a for a in raw_args if a.startswith("--")}
    args = [a for a in raw_args if not a.startswith("--")]

    if "--force" in flags:
        FORCE_UPDATE = True
    elif "--no-force" in flags:
        FORCE_UPDATE = False

    headless_exec = HEADLESS_MODE
    if "--local" in flags or "--headed" in flags:
        headless_exec = False

    if "--pendentes" in flags:
        resolver_pendentes_zeilink_local(headless=headless_exec)
    elif args and args[0].strip().startswith("http"):
        processar_url(args[0].strip(), headless=headless_exec)
    elif os.path.exists(ARQUIVO_JOGOS):
        with open(ARQUIVO_JOGOS, "r", encoding="utf-8") as f:
            urls = [linha.strip() for linha in f if linha.strip() and not linha.strip().startswith("#")]

        print(f"🤖 Modo automático iniciado. {len(urls)} jogo(s) no {ARQUIVO_JOGOS}.", flush=True)
        for u in urls:
            processar_url(u, headless=headless_exec)
    else:
        print(f"⚠️ Nenhum '{ARQUIVO_JOGOS}' encontrado e nenhuma URL manual passada.", flush=True)
