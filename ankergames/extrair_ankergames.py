import os
import re
import sys
import json
import time
from urllib.parse import urlparse, urljoin
import firebase_admin
from firebase_admin import credentials, db
from playwright.sync_api import sync_playwright

FIREBASE_DB_URL = (
    os.environ.get("FIREBASE_DB_URL")
    or "https://k404repacks-pc-default-rtdb.firebaseio.com"
).rstrip("/")
FIREBASE_CREDENTIALS_JSON = os.environ.get("FIREBASE_CREDENTIALS_JSON")
PASTA_BASE = os.path.dirname(os.path.abspath(__file__))
PERFIL_USER_DATA = os.path.join(PASTA_BASE, ".chrome_perfil_ankergames")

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
    "challenges.cloudflare.com",
)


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
    return re.sub(r"\s+", "", m.group(0)) if m else ""


def extrair_tamanho(texto):
    m = re.search(r"\b([0-9]+(?:[.,][0-9]+)?\s*(?:GB|MB|TB))\b", texto or "", flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", m.group(1)).replace(",", ".").strip() if m else ""


def url_valida_download(url):
    if not url or not url.startswith(("http://", "https://", "magnet:")):
        return False
    u = url.lower().strip()
    if any(bad in u for bad in DOMINIOS_IGNORADOS):
        return False
    return any(k in u for k in ("dlproxy", "datanodes", ".zip", ".rar", ".7z", ".iso", "token=", "download"))


def obter_ref_firebase(id_jogo):
    if not FIREBASE_CREDENTIALS_JSON:
        raise RuntimeError("Defina a variável de ambiente FIREBASE_CREDENTIALS_JSON antes de salvar.")
    if not firebase_admin._apps:
        info = json.loads(FIREBASE_CREDENTIALS_JSON)
        cred = credentials.Certificate(info)
        firebase_admin.initialize_app(cred, {"databaseURL": FIREBASE_DB_URL})
    return db.reference(f"jogos/{id_jogo}")


def capturar_e_salvar(url_alvo, esperar_segundos=90):
    id_jogo = gerar_id_jogo(url_alvo)
    capturados = []
    dados = {
        "id": id_jogo,
        "nome": id_jogo.replace("-", " ").title(),
        "versao": "",
        "tamanho": "",
        "foto": "",
        "links": {},
        "url_origem": url_alvo,
        "fonte": "ankergames",
    }

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=PERFIL_USER_DATA,
            channel="chrome",
            headless=False,
            args=["--disable-blink-features=AutomationControlled"],
        )
        page = context.pages[0] if context.pages else context.new_page()

        def _on_response(resp):
            u = (resp.url or "").strip()
            loc = (resp.headers.get("location") or "").strip()
            for cand in (u, loc):
                if url_valida_download(cand) and "/game/" not in cand.lower() and cand not in capturados:
                    capturados.append(cand)
                    print(f"🎯 Link detectado na rede: {cand}", flush=True)
            try:
                if "ankergames.net" in u and resp.status in (200, 201, 302):
                    txt = resp.text() or ""
                    for m in re.findall(r"https?://[^\"'\\\s<>]+dlproxy[^\"'\\\s<>]+", txt):
                        limpo = m.replace("\\/", "/").strip()
                        if url_valida_download(limpo) and limpo not in capturados:
                            capturados.append(limpo)
                            print(f"🎯 Link dlproxy no corpo: {limpo}", flush=True)
            except Exception:
                pass

        def _on_download(dl):
            u = (dl.url or "").strip()
            if url_valida_download(u) and u not in capturados:
                capturados.append(u)
                print(f"🎯 Evento de download capturado: {u}", flush=True)
            try:
                dl.cancel()
            except Exception:
                pass

        page.on("response", _on_response)
        page.on("download", _on_download)

        print(f"🌐 Abrindo no Chrome: {url_alvo}", flush=True)
        page.goto(url_alvo, wait_until="domcontentloaded", timeout=60000)

        limite = time.time() + esperar_segundos
        while time.time() < limite:
            try:
                for pg in list(context.pages):
                    if pg != page and "ankergames.net" not in (pg.url or "").lower():
                        pg.close()
                titulo = (page.title() or "").lower()
                if "just a moment" not in titulo and "um momento" not in titulo:
                    h1 = page.locator("h1").first
                    if h1.count() > 0:
                        dados["nome"] = limpar_nome_jogo(h1.inner_text(), id_jogo)
                    corpo = page.inner_text("body") or ""
                    dados["versao"] = extrair_versao(dados["nome"] + "\n" + corpo)
                    dados["tamanho"] = extrair_tamanho(corpo)
                    og = page.locator('meta[property="og:image"]').first
                    if og.count() > 0 and og.get_attribute("content"):
                        dados["foto"] = urljoin(url_alvo, og.get_attribute("content").strip())

                    btn_dl = page.locator("button:has-text('Download'), a:has-text('Download')").first
                    if btn_dl.count() > 0 and page.get_by_role("dialog").count() == 0:
                        btn_dl.click()
                        page.wait_for_timeout(800)

                    dialog = page.get_by_role("dialog")
                    if dialog.count() > 0:
                        btn_direct = dialog.locator("a, button").filter(has_text=re.compile(r"^Download", re.I)).first
                        if btn_direct.count() > 0:
                            btn_direct.click()
                            page.wait_for_timeout(1200)
            except Exception:
                pass

            if capturados:
                break
            page.wait_for_timeout(1000)

        context.close()

    if not capturados:
        print("⚠️ Nenhum link capturado dentro do tempo limite.", flush=True)
        return

    dados["links"]["direct"] = capturados[0]
    for idx, link_extra in enumerate(capturados[1:], start=2):
        dados["links"][f"mirror_{idx}"] = link_extra

    ref = obter_ref_firebase(id_jogo)
    atual = ref.get() or {}
    if isinstance(atual, dict):
        atual.update(dados)
        ref.set(atual)
    else:
        ref.set(dados)

    print(f"✅ Salvo no Firebase em jogos/{id_jogo}:", flush=True)
    print(json.dumps(dados["links"], indent=2, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Uso: python ankergames/capturar_local.py <url_do_jogo>", flush=True)
        sys.exit(1)
    capturar_e_salvar(sys.argv[1].strip())import os
import re
import sys
import json
import time
from urllib.parse import urlparse, urljoin
import firebase_admin
from firebase_admin import credentials, db
from playwright.sync_api import sync_playwright

FIREBASE_DB_URL = (
    os.environ.get("FIREBASE_DB_URL")
    or "https://k404repacks-pc-default-rtdb.firebaseio.com"
).rstrip("/")
FIREBASE_CREDENTIALS_JSON = os.environ.get("FIREBASE_CREDENTIALS_JSON")
PASTA_BASE = os.path.dirname(os.path.abspath(__file__))
PERFIL_USER_DATA = os.path.join(PASTA_BASE, ".chrome_perfil_ankergames")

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
    "challenges.cloudflare.com",
)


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
    return re.sub(r"\s+", "", m.group(0)) if m else ""


def extrair_tamanho(texto):
    m = re.search(r"\b([0-9]+(?:[.,][0-9]+)?\s*(?:GB|MB|TB))\b", texto or "", flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", m.group(1)).replace(",", ".").strip() if m else ""


def url_valida_download(url):
    if not url or not url.startswith(("http://", "https://", "magnet:")):
        return False
    u = url.lower().strip()
    if any(bad in u for bad in DOMINIOS_IGNORADOS):
        return False
    return any(k in u for k in ("dlproxy", "datanodes", ".zip", ".rar", ".7z", ".iso", "token=", "download"))


def obter_ref_firebase(id_jogo):
    if not FIREBASE_CREDENTIALS_JSON:
        raise RuntimeError("Defina a variável de ambiente FIREBASE_CREDENTIALS_JSON antes de salvar.")
    if not firebase_admin._apps:
        info = json.loads(FIREBASE_CREDENTIALS_JSON)
        cred = credentials.Certificate(info)
        firebase_admin.initialize_app(cred, {"databaseURL": FIREBASE_DB_URL})
    return db.reference(f"jogos/{id_jogo}")


def capturar_e_salvar(url_alvo, esperar_segundos=90):
    id_jogo = gerar_id_jogo(url_alvo)
    capturados = []
    dados = {
        "id": id_jogo,
        "nome": id_jogo.replace("-", " ").title(),
        "versao": "",
        "tamanho": "",
        "foto": "",
        "links": {},
        "url_origem": url_alvo,
        "fonte": "ankergames",
    }

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=PERFIL_USER_DATA,
            channel="chrome",
            headless=False,
            args=["--disable-blink-features=AutomationControlled"],
        )
        page = context.pages[0] if context.pages else context.new_page()

        def _on_response(resp):
            u = (resp.url or "").strip()
            loc = (resp.headers.get("location") or "").strip()
            for cand in (u, loc):
                if url_valida_download(cand) and "/game/" not in cand.lower() and cand not in capturados:
                    capturados.append(cand)
                    print(f"🎯 Link detectado na rede: {cand}", flush=True)
            try:
                if "ankergames.net" in u and resp.status in (200, 201, 302):
                    txt = resp.text() or ""
                    for m in re.findall(r"https?://[^\"'\\\s<>]+dlproxy[^\"'\\\s<>]+", txt):
                        limpo = m.replace("\\/", "/").strip()
                        if url_valida_download(limpo) and limpo not in capturados:
                            capturados.append(limpo)
                            print(f"🎯 Link dlproxy no corpo: {limpo}", flush=True)
            except Exception:
                pass

        def _on_download(dl):
            u = (dl.url or "").strip()
            if url_valida_download(u) and u not in capturados:
                capturados.append(u)
                print(f"🎯 Evento de download capturado: {u}", flush=True)
            try:
                dl.cancel()
            except Exception:
                pass

        page.on("response", _on_response)
        page.on("download", _on_download)

        print(f"🌐 Abrindo no Chrome: {url_alvo}", flush=True)
        page.goto(url_alvo, wait_until="domcontentloaded", timeout=60000)

        limite = time.time() + esperar_segundos
        while time.time() < limite:
            try:
                for pg in list(context.pages):
                    if pg != page and "ankergames.net" not in (pg.url or "").lower():
                        pg.close()
                titulo = (page.title() or "").lower()
                if "just a moment" not in titulo and "um momento" not in titulo:
                    h1 = page.locator("h1").first
                    if h1.count() > 0:
                        dados["nome"] = limpar_nome_jogo(h1.inner_text(), id_jogo)
                    corpo = page.inner_text("body") or ""
                    dados["versao"] = extrair_versao(dados["nome"] + "\n" + corpo)
                    dados["tamanho"] = extrair_tamanho(corpo)
                    og = page.locator('meta[property="og:image"]').first
                    if og.count() > 0 and og.get_attribute("content"):
                        dados["foto"] = urljoin(url_alvo, og.get_attribute("content").strip())

                    btn_dl = page.locator("button:has-text('Download'), a:has-text('Download')").first
                    if btn_dl.count() > 0 and page.get_by_role("dialog").count() == 0:
                        btn_dl.click()
                        page.wait_for_timeout(800)

                    dialog = page.get_by_role("dialog")
                    if dialog.count() > 0:
                        btn_direct = dialog.locator("a, button").filter(has_text=re.compile(r"^Download", re.I)).first
                        if btn_direct.count() > 0:
                            btn_direct.click()
                            page.wait_for_timeout(1200)
            except Exception:
                pass

            if capturados:
                break
            page.wait_for_timeout(1000)

        context.close()

    if not capturados:
        print("⚠️ Nenhum link capturado dentro do tempo limite.", flush=True)
        return

    dados["links"]["direct"] = capturados[0]
    for idx, link_extra in enumerate(capturados[1:], start=2):
        dados["links"][f"mirror_{idx}"] = link_extra

    ref = obter_ref_firebase(id_jogo)
    atual = ref.get() or {}
    if isinstance(atual, dict):
        atual.update(dados)
        ref.set(atual)
    else:
        ref.set(dados)

    print(f"✅ Salvo no Firebase em jogos/{id_jogo}:", flush=True)
    print(json.dumps(dados["links"], indent=2, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Uso: python ankergames/capturar_local.py <url_do_jogo>", flush=True)
        sys.exit(1)
    capturar_e_salvar(sys.argv[1].strip())
