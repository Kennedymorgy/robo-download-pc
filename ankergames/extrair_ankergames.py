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


def ler_clipboard(page):
    for _ in range(4):
        try:
            txt = (
                page.evaluate(
                    "async () => { try { return await navigator.clipboard.readText(); } catch(e) { return ''; } }"
                )
                or ""
            ).strip()
            if txt and not url_invalida_ou_anuncio(txt):
                return txt
        except Exception:
            pass

        try:
            import tkinter as tk
            r = tk.Tk()
            r.withdraw()
            txt_tk = (r.clipboard_get() or "").strip()
            r.destroy()
            if txt_tk and not url_invalida_ou_anuncio(txt_tk):
                return txt_tk
        except Exception:
            pass
        page.wait_for_timeout(300)
    return ""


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

    url_download_interceptada = ""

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
            nonlocal url_download_interceptada
            u = (dl.url or "").strip()
            dbg(f"Evento de download detectado: {u}")
            if u and not url_invalida_ou_anuncio(u) and not url_download_interceptada:
                url_download_interceptada = u
            try:
                dl.cancel()
            except Exception:
                pass

        page.on("download", _on_download)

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

            btn_dl_jogo = page.locator("button:has-text('Download'), a:has-text('Download')").first
            if btn_dl_jogo.count() > 0:
                btn_dl_jogo.scroll_into_view_if_needed(timeout=4000)
                btn_dl_jogo.click(timeout=5000)
                page.wait_for_timeout(1200)
                fechar_abas_anuncio(context, paginas_seguras)

                modal = page.locator("text=Link para baixar").first
                if modal.count() == 0:
                    page.wait_for_timeout(800)
                    fechar_abas_anuncio(context, paginas_seguras)
                    if btn_dl_jogo.count() > 0:
                        btn_dl_jogo.click(timeout=5000)
                        page.wait_for_timeout(1200)
                        fechar_abas_anuncio(context, paginas_seguras)

            btn_direct = page.locator(
                "[role='dialog'] button:has-text('Download'), [role='dialog'] a:has-text('Download'), "
                ".modal button:has-text('Download'), .modal a:has-text('Download')"
            ).first
            if btn_direct.count() == 0:
                todos_dl = page.locator("button:has-text('Download'), a:has-text('Download')")
                if todos_dl.count() > 1:
                    btn_direct = todos_dl.nth(1)

            if btn_direct.count() > 0:
                dbg("Clicando em Download no modal (Direct)...")
                btn_direct.click(timeout=5000)
                page.wait_for_timeout(1500)
                fechar_abas_anuncio(context, paginas_seguras)

            prazo = time.time() + 20.0
            while time.time() < prazo:
                fechar_abas_anuncio(context, paginas_seguras)
                if "/download/" in (page.url or ""):
                    break
                page.wait_for_timeout(500)

            dbg(f"URL atual após modal: {page.url}")
            page.wait_for_timeout(2000)
            fechar_abas_anuncio(context, paginas_seguras)

            btn_copiar = page.locator("button:has-text('Copiar link'), [role='button']:has-text('Copiar link')").first
            if btn_copiar.count() > 0:
                dbg("Clicando em 'Copiar link'...")
                btn_copiar.scroll_into_view_if_needed(timeout=4000)
                btn_copiar.click(timeout=5000)
                page.wait_for_timeout(800)
                fechar_abas_anuncio(context, paginas_seguras)

            link_clip = ler_clipboard(page)
            link_final = link_clip or url_download_interceptada
            if link_final and not url_invalida_ou_anuncio(link_final):
                dados["links"]["direct"] = link_final
                dbg(f"Link capturado com sucesso: {link_final}")
            else:
                dbg("Nenhum link direto capturado nesta execução.")

        except Exception as e:
            print(f"❌ Erro ao extrair '{url_alvo}': {e}", flush=True)
        finally:
            browser.close()

    return dados


def salvar_firebase(dados):
    id_jogo = dados["id"]
    if not dados.get("links") and not dados.get("versao") and not dados.get("tamanho"):
        print(f"⚠️ Nada útil extraído para '{id_jogo}'.", flush=True)
        return False

    ref = obter_ref_firebase(id_jogo)
    atual = ref.get() or {}
    if not isinstance(atual, dict):
        atual = {}

    links_finais = dict(dados.get("links") or {})
    if not links_finais and isinstance(atual.get("links"), dict):
        links_finais = atual.get("links")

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
        print(f"⏩ '{id_jogo}' sem alterações no Firebase.", flush=True)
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


if __name__ == "__main__":
    raw = sys.argv[1:]
    flags = {a for a in raw if a.startswith("--")}
    pos = [a for a in raw if not a.startswith("--")]

    if "--force" in flags:
        FORCE_UPDATE = True

    headless_exec = HEADLESS_MODE
    if "--headed" in flags or "--local" in flags:
        headless_exec = False

    if pos and pos[0].startswith("http"):
        u = pos[0].strip()
        res = extrair_dados_ankergames(u, headless=headless_exec)
        if salvar_firebase(res):
            registrar_na_lista(u)
    elif os.path.exists(ARQUIVO_JOGOS):
        with open(ARQUIVO_JOGOS, "r", encoding="utf-8") as f:
            urls = [l.strip() for l in f if l.strip() and not l.strip().startswith("#")]
        if not urls:
            print(f"⚠️ Nenhum link em '{ARQUIVO_JOGOS}'.", flush=True)
        for u in urls:
            res = extrair_dados_ankergames(u, headless=headless_exec)
            salvar_firebase(res)
    else:
        print("Uso: python ankergames/extrair_ankergames.py <url_do_jogo> [--headed] [--force]", flush=True)
