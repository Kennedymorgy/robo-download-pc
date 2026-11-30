import os
import re
import sys
import json
import time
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
HEADLESS_MODE = os.environ.get("HEADLESS", "true").strip().lower() not in ("0", "false", "no")
DEBUG_MODE = os.environ.get("DEBUG", "1").strip().lower() not in ("0", "false", "no")
PASTA_BASE = os.path.dirname(os.path.abspath(__file__))
ARQUIVO_JOGOS = os.path.join(PASTA_BASE, "jogos.txt")

DOMINIOS_IGNORADOS = (
    "ankergames.net",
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


def dbg(msg):
    if DEBUG_MODE:
        print(f"   [DEBUG] {msg}", flush=True)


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
    if any(k in u for k in ("utm_source=", "click_id=", "popup", "adblock")):
        return True
    return False


def fechar_abas_anuncio(context, paginas_seguras):
    for p in list(context.pages):
        if p not in paginas_seguras:
            u = (p.url or "").strip().lower()
            if not u or "ankergames.net" not in u:
                try:
                    p.close()
                    dbg(f"Fechou aba externa: {u[:90]}")
                except Exception:
                    pass


def acionar_botao_pagina_jogo(page, context, paginas_seguras):
    disparou = False
    try:
        disparou = bool(
            page.evaluate(
                """() => {
                    const candidatos = Array.from(document.querySelectorAll('button, a, [role="button"]'));
                    const alvo = candidatos.find(el => {
                        const clickAttr = (el.getAttribute('@click') || el.getAttribute('x-on:click') || '');
                        const txt = (el.innerText || el.textContent || '').trim().toLowerCase();
                        return clickAttr.includes('open-download-modal') || txt === 'download' || txt.startsWith('download ');
                    });
                    if (!alvo) return false;
                    alvo.scrollIntoView({ behavior: 'instant', block: 'center' });
                    alvo.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window }));
                    return true;
                }"""
            )
        )
    except Exception as e:
        dbg(f"Erro ao acionar botão Download da página via JS: {e}")

    page.wait_for_timeout(1200)
    fechar_abas_anuncio(context, paginas_seguras)
    return disparou


def acionar_direct_no_modal(page, context, paginas_seguras):
    try:
        ok = bool(
            page.evaluate(
                """() => {
                    const els = Array.from(document.querySelectorAll('a, button, [role="button"]'));
                    const alvo = els.find(el => {
                        const clickAttr = (
                            el.getAttribute('@click.prevent') ||
                            el.getAttribute('@click') ||
                            el.getAttribute('x-on:click') ||
                            el.getAttribute('x-on:click.prevent') ||
                            ''
                        );
                        const txt = (el.innerText || el.textContent || '').trim().toLowerCase();
                        return clickAttr.includes('generateDownloadUrl') || clickAttr.includes('download');
                    });
                    if (!alvo) return false;
                    alvo.scrollIntoView({ behavior: 'instant', block: 'center' });
                    alvo.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window }));
                    return true;
                }"""
            )
        )
        if ok:
            dbg("Acionou generateDownloadUrl / Direct no modal via MouseEvent.")
            return True
    except Exception as e:
        dbg(f"Erro ao acionar Direct no modal: {e}")
    return False


def capturar_link_da_tela_download(page, context, paginas_seguras):
    urls = []

    try:
        clicou_copiar = bool(
            page.evaluate(
                """() => {
                    const els = Array.from(document.querySelectorAll('button, a, [role="button"]'));
                    const btn = els.find(el => {
                        const t = (el.innerText || el.textContent || '').trim().toLowerCase();
                        return t.includes('copiar link') || t.includes('copy link');
                    });
                    if (!btn) return false;
                    btn.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window }));
                    return true;
                }"""
            )
        )
        if clicou_copiar:
            dbg("Clicou em 'Copiar link' na tela de download.")
            page.wait_for_timeout(600)
            fechar_abas_anuncio(context, paginas_seguras)
    except Exception:
        pass

    for _ in range(3):
        try:
            txt = (
                page.evaluate(
                    "async () => { try { return await navigator.clipboard.readText(); } catch(e) { return ''; } }"
                )
                or ""
            ).strip()
            if txt and not url_invalida_ou_anuncio(txt) and txt not in urls:
                urls.append(txt)
                break
        except Exception:
            pass
        page.wait_for_timeout(250)

    try:
        candidatos = page.evaluate(
            """() => {
                const out = [];
                document.querySelectorAll('a[href], input[value], [data-url], [data-href], [data-link]').forEach(el => {
                    for (const attr of ['href', 'value', 'data-url', 'data-href', 'data-link']) {
                        const v = el.getAttribute(attr);
                        if (v && v.startsWith('http')) out.push(v.trim());
                    }
                    const txt = (el.innerText || el.textContent || '').trim();
                    if (txt.startsWith('http')) out.push(txt);
                });
                const html = document.documentElement.innerHTML || '';
                const matches = html.match(/https?:\\/\\/[^"'\\s<>\\\\]+/g) || [];
                for (const m of matches) out.push(m);
                return out;
            }"""
        )
        for c in candidatos or []:
            c_limpo = c.replace("&amp;", "&").strip()
            if not url_invalida_ou_anuncio(c_limpo):
                if any(
                    k in c_limpo.lower()
                    for k in ("dlproxy", "datanodes", "/download/", ".zip", ".rar", ".7z", ".iso", "token=", "expires=")
                ):
                    if c_limpo not in urls:
                        urls.append(c_limpo)
    except Exception as e:
        dbg(f"Erro ao extrair links do DOM: {e}")

    return urls


def extrair_dados_ankergames(url_alvo, headless=True):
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

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=headless,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        )
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1366, "height": 768},
            accept_downloads=True,
            permissions=["clipboard-read", "clipboard-write"],
        )
        page = context.new_page()
        if stealth_sync:
            stealth_sync(page)

        paginas_seguras = {page}

        def _on_download(dl):
            u = (dl.url or "").strip()
            dbg(f"Evento de download detectado: {u}")
            if u and not url_invalida_ou_anuncio(u) and u not in urls_capturadas:
                urls_capturadas.append(u)
            try:
                dl.cancel()
            except Exception:
                pass

        def _on_request(req):
            try:
                u = (req.url or "").strip()
                if "/download/" in u and u not in urls_download_rota:
                    dbg(f"Rota /download/ detectada: {u}")
                    urls_download_rota.append(u)
                if not url_invalida_ou_anuncio(u):
                    if any(k in u.lower() for k in ("dlproxy", "datanodes", ".zip", ".rar", ".7z", ".iso")):
                        if u not in urls_capturadas:
                            dbg(f"Requisição de arquivo detectada: {u}")
                            urls_capturadas.append(u)
            except Exception:
                pass

        def _on_response(resp):
            try:
                u = (resp.url or "").strip()
                loc = (resp.headers.get("location") or "").strip()
                cd = (resp.headers.get("content-disposition") or "").lower()
                ct = (resp.headers.get("content-type") or "").lower()

                if "/download/" in loc and loc not in urls_download_rota:
                    urls_download_rota.append(urljoin(url_alvo, loc))

                if "ankergames.net" in u and ("livewire" in u or resp.status in (200, 201, 302)):
                    try:
                        corpo_resp = resp.text() or ""
                        for m in re.findall(r"https?://[^\"'\\\s<>]+/download/[^\"'\\\s<>]+|/download/[A-Za-z0-9_\-./=]+", corpo_resp):
                            full_dl = urljoin(url_alvo, m.replace("\\/", "/"))
                            if full_dl not in urls_download_rota:
                                dbg(f"URL /download/ encontrada na resposta: {full_dl}")
                                urls_download_rota.append(full_dl)
                    except Exception:
                        pass

                for cand in (u, loc):
                    if cand and not url_invalida_ou_anuncio(cand):
                        if (
                            "attachment" in cd
                            or "dlproxy" in cand.lower()
                            or "datanodes" in cand.lower()
                            or any(ext in cand.lower() for ext in (".zip", ".rar", ".7z", ".iso"))
                            or "octet-stream" in ct
                        ):
                            if cand not in urls_capturadas:
                                dbg(f"Resposta/Redirect de arquivo detectado: {cand}")
                                urls_capturadas.append(cand)
            except Exception:
                pass

        page.on("download", _on_download)
        page.on("request", _on_request)
        page.on("response", _on_response)

        try:
            dbg(f"Abrindo página do jogo: {url_alvo}")
            page.goto(url_alvo, wait_until="domcontentloaded", timeout=60000)
            fechar_abas_anuncio(context, paginas_seguras)
            page.wait_for_timeout(2000)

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

            dbg(f"Metadados -> nome='{dados['nome']}', versao='{dados['versao']}', tamanho='{dados['tamanho']}'")

            acionar_botao_pagina_jogo(page, context, paginas_seguras)
            page.wait_for_timeout(1200)
            fechar_abas_anuncio(context, paginas_seguras)

            if not acionar_direct_no_modal(page, context, paginas_seguras):
                page.wait_for_timeout(800)
                fechar_abas_anuncio(context, paginas_seguras)
                acionar_botao_pagina_jogo(page, context, paginas_seguras)
                page.wait_for_timeout(1200)
                fechar_abas_anuncio(context, paginas_seguras)
                acionar_direct_no_modal(page, context, paginas_seguras)

            prazo = time.time() + 18.0
            while time.time() < prazo:
                fechar_abas_anuncio(context, paginas_seguras)
                if "/download/" in (page.url or "") or urls_download_rota or urls_capturadas:
                    break
                page.wait_for_timeout(500)

            # Se interceptou rota /download/... mas o navegador ainda não mudou de página, navega até ela
            if "/download/" not in (page.url or "") and urls_download_rota:
                alvo_dl = urls_download_rota[0]
                dbg(f"Navegando diretamente para rota de download: {alvo_dl}")
                try:
                    page.goto(alvo_dl, wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(2000)
                    fechar_abas_anuncio(context, paginas_seguras)
                except Exception as e:
                    dbg(f"Aviso ao navegar para {alvo_dl}: {e}")

            dbg(f"URL atual após modal: {page.url}")
            page.wait_for_timeout(2000)
            fechar_abas_anuncio(context, paginas_seguras)

            for extra_u in capturar_link_da_tela_download(page, context, paginas_seguras):
                if extra_u not in urls_capturadas:
                    urls_capturadas.append(extra_u)

            if urls_capturadas:
                dados["links"]["direct"] = urls_capturadas[0]
                for idx, u_alt in enumerate(urls_capturadas[1:], start=2):
                    dados["links"][f"mirror_{idx}"] = u_alt
                dbg(f"Links capturados: {dados['links']}")
            else:
                dbg("Nenhum link direto capturado nesta execução.")

        except Exception as e:
            print(f"❌ Erro ao extrair '{url_alvo}': {e}", flush=True)
        finally:
            browser.close()

    return dados


def salvar_firebase(dados, modo="novo"):
    id_jogo = dados["id"]
    if not dados.get("links") and not dados.get("versao") and not dados.get("tamanho"):
        print(f"⚠️ Nada útil extraído para '{id_jogo}'.", flush=True)
        return False

    ref = obter_ref_firebase(id_jogo)
    atual = ref.get() or {}
    if not isinstance(atual, dict):
        atual = {}

    links_novos = dict(dados.get("links") or {})
    links_antigos = atual.get("links") if isinstance(atual.get("links"), dict) else {}

    if modo == "atualizar":
        if not atual:
            print(f"⏩ '{id_jogo}' não está cadastrado ainda (modo atualizar ignora novos).", flush=True)
            return True

        links_finais = dict(links_antigos)
        mudou_link = False
        if links_novos:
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

    links_finais = links_novos if links_novos else links_antigos
    payload = {
        "id": id_jogo,
        "nome": dados.get("nome") or atual.get("nome") or id_jogo,
        "versao": dados.get("versao") or atual.get("versao") or "",
        "extra": dados.get("extra") or atual.get("extra") or "",
        "tamanho": dados.get("tamanho") or atual.get("tamanho") or "",
        "foto": dados.get("foto") or atual.get("foto") or "",
        "links": links_finais,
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
    if payload["links"]:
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
    for a in raw:
        if a.startswith("--modo="):
            modo_exec = a.split("=", 1)[1].strip().lower()

    if "--atualizar" in flags:
        modo_exec = "atualizar"
    elif "--novo" in flags:
        modo_exec = "novo"

    if "--force" in flags:
        FORCE_UPDATE = True

    headless_exec = HEADLESS_MODE
    if "--headed" in flags or "--local" in flags:
        headless_exec = False

    if pos and pos[0].startswith("http"):
        u = pos[0].strip()
        res = extrair_dados_ankergames(u, headless=headless_exec)
        if salvar_firebase(res, modo=modo_exec):
            registrar_na_lista(u)
    elif modo_exec == "atualizar":
        urls = carregar_urls_para_atualizar()
        if not urls:
            print("⚠️ Nenhuma URL encontrada para atualizar.", flush=True)
        for u in urls:
            res = extrair_dados_ankergames(u, headless=headless_exec)
            salvar_firebase(res, modo="atualizar")
    elif os.path.exists(ARQUIVO_JOGOS):
        with open(ARQUIVO_JOGOS, "r", encoding="utf-8") as f:
            urls = [l.strip() for l in f if l.strip() and not l.strip().startswith("#")]
        if not urls:
            print(f"⚠️ Nenhum link em '{ARQUIVO_JOGOS}'.", flush=True)
        for u in urls:
            res = extrair_dados_ankergames(u, headless=headless_exec)
            salvar_firebase(res, modo="novo")
    else:
        print(
            "Uso: python ankergames/extrair_ankergames.py <url_do_jogo> [--novo|--atualizar] [--headed] [--force]",
            flush=True,
        )
