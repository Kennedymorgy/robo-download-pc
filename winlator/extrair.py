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
ARQUIVO_ALVOS = os.path.join(PASTA_BASE, "alvos_winlator.json")
ARQUIVO_JOGOS = os.path.join(PASTA_BASE, "jogos.txt")

DOMINIOS_IGNORADOS = (
    "winlator.gitlab.io",
    "ardance.org",
    "bzzhr.to",
    "bzzhr",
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
    "gofile",
    "buzzheavier",
    "fileditch",
    "datanodes",
    "datanode",
    "vikingfile",
    "viking",
    "filesyard",
    "datavaults",
    "1fichier",
    "pixeldrain",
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


def slugify_id(texto):
    s = re.sub(r"[^a-z0-9]+", "-", (texto or "").lower()).strip("-")
    return s or "winlator-item"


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
    if url:
        try:
            host = urlparse(url).netloc.lower().replace("www.", "")
            if host and "gitlab.io" not in host:
                base = host.split(".")[0]
        except Exception:
            pass
    chave = re.sub(r"[^a-z0-9]+", "_", (base or "mirror").lower()).strip("_")
    if chave in ("filek", "filekeeper", "bzzhr", "ardance"):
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


def _normalizar_texto(txt):
    return re.sub(r"\s+", " ", (txt or "").lower()).strip()


def extrair_metadados_build(titulo_build, texto_bloco=""):
    titulo_limpo = re.sub(r"\s+", " ", (titulo_build or "")).strip()
    titulo_limpo = re.sub(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b", "", titulo_limpo).strip(" -|/")
    bloco_low = _normalizar_texto(f"{titulo_limpo} {texto_bloco or ''}")

    versao = ""
    m_ver = re.search(r"\b(v\d+(?:\.\d+)?)\b", _normalizar_texto(titulo_limpo), re.IGNORECASE)
    if not m_ver and texto_bloco:
        m_ver = re.search(r"\b(v\d+(?:\.\d+)?)\b", bloco_low, re.IGNORECASE)
    if m_ver:
        versao = m_ver.group(1)

    tamanho = ""
    m_tam = re.search(r"\b(\d+(?:[.,]\d+)?\s*(?:/\s*\d+(?:[.,]\d+)?)?\s*(?:gb|mb))\b", _normalizar_texto(titulo_limpo), re.IGNORECASE)
    if m_tam:
        tam_raw = re.sub(r"\s+", " ", m_tam.group(1)).upper().strip()
        tamanho = tam_raw

    extra = ""
    if "with missions" in bloco_low:
        extra = "With Missions"
    elif "no mission" in bloco_low or "no missions" in bloco_low:
        extra = "No Mission"
    elif "superlite" in bloco_low:
        extra = "SuperLite"
    elif "lite" in bloco_low:
        extra = "Lite"

    if "superlite" in bloco_low:
        nome = "GTA 5 SuperLite"
    elif "gta" in bloco_low or "gtav" in bloco_low or "gta v" in bloco_low:
        nome = "GTA 5 Lite" if "lite" in bloco_low else "GTA 5"
    else:
        nome = titulo_limpo or "Winlator Build"

    return {
        "nome": nome,
        "versao": versao,
        "tamanho": tamanho,
        "extra": extra,
        "titulo_limpo": titulo_limpo,
    }


def _eh_titulo_de_build(titulo):
    t = _normalizar_texto(titulo)
    if not t:
        return False
    if any(skip in t for skip in ("extraction info", "game details", "download gta v lite link", "download gta v superlite link")):
        return False
    if t.startswith("single archive"):
        return False
    return bool(re.search(r"\b(v\d+|\d+\s*gb|\d+\s*mb|superlite|lite|with missions|no mission)\b", t))


def _secao_bate_alvo(titulo_secao, alvo):
    t = _normalizar_texto(titulo_secao)
    if not t:
        return False
    match_any = [_normalizar_texto(x) for x in (alvo.get("match_any") or []) if x.strip()]
    exclude_any = [_normalizar_texto(x) for x in (alvo.get("exclude_any") or []) if x.strip()]

    if any(ex in t for ex in exclude_any):
        return False
    if match_any:
        return any(m in t for m in match_any)
    return _eh_titulo_de_build(t)


def extrair_blocos_pagina(page, url_base):
    """Extrai cada secao/build (h1..h6) com seus links diretos e subpaginas internas."""
    return page.evaluate(
        """(baseUrl) => {
            const root = document.querySelector('main, article, .content, .container, body') || document.body;
            const headings = Array.from(root.querySelectorAll('h1, h2, h3, h4, h5, h6'));
            const blocks = [];

            const coletarItens = (container) => {
                const items = [];
                if (!container) return items;
                for (const a of container.querySelectorAll('a[href]')) {
                    const hrefRaw = (a.getAttribute('href') || '').trim();
                    const label = (a.innerText || a.textContent || '').trim();
                    if (!hrefRaw || hrefRaw.startsWith('#') || hrefRaw.startsWith('javascript:')) continue;
                    let absUrl = hrefRaw;
                    try { absUrl = new URL(hrefRaw, baseUrl).href; } catch(e) {}
                    items.push({ label, url: absUrl });
                }
                return items;
            };

            for (let i = 0; i < headings.length; i++) {
                const h = headings[i];
                const nextH = headings[i + 1] || null;
                const titulo = (h.innerText || h.textContent || '').trim();
                const frag = document.createElement('div');
                const trechos = [];

                let cur = h.nextElementSibling;
                while (cur && cur !== nextH) {
                    if (nextH && (cur.contains(nextH) || nextH.contains(cur))) break;
                    const txt = (cur.innerText || cur.textContent || '').trim();
                    if (txt) trechos.push(txt);
                    frag.appendChild(cur.cloneNode(true));
                    cur = cur.nextElementSibling;
                }

                blocks.push({
                    titulo,
                    texto: trechos.join(' | '),
                    items: coletarItens(frag)
                });
            }

            return blocks;
        }""",
        url_base,
    ) or []


def _gerar_id_unico_build(id_base, titulo_build, versao, tamanho, extra, ids_usados):
    partes = []
    t_low = _normalizar_texto(titulo_build)
    if "superlite" in t_low:
        partes.append("gta-5-superlite")
    elif "gta" in t_low or "gtav" in t_low or "gta v" in t_low:
        partes.append("gta-5-lite" if "lite" in t_low else "gta-5")
    else:
        partes.append(slugify_id(id_base))

    if versao:
        partes.append(slugify_id(versao))
    if tamanho:
        partes.append(slugify_id(tamanho))
    if extra and slugify_id(extra) not in "-".join(partes):
        partes.append(slugify_id(extra))

    candidato = "-".join(p for p in partes if p) or slugify_id(id_base)
    if candidato not in ids_usados:
        ids_usados.add(candidato)
        return candidato

    slug_titulo = slugify_id(titulo_build)
    if slug_titulo and slug_titulo not in ids_usados:
        ids_usados.add(slug_titulo)
        return slug_titulo

    idx = 2
    while f"{candidato}-{idx}" in ids_usados:
        idx += 1
    final_id = f"{candidato}-{idx}"
    ids_usados.add(final_id)
    return final_id


def coletar_subpagina_builds(context, paginas_seguras, url_subpagina, id_base, foto_pagina, ids_usados, alvo=None):
    """Abre subpagina interna (ex.: gta-5-lite-23-gb ou gta-v-superlite) e separa CADA build em seu proprio ID."""
    if not url_subpagina:
        return []

    sub_page = None
    registros_sub = []
    try:
        sub_page = context.new_page()
        sub_page.set_default_timeout(25000)
        sub_page.goto(url_subpagina, wait_until="domcontentloaded", timeout=45000)
        sub_page.wait_for_timeout(1600)
        fechar_abas_anuncio(context, paginas_seguras | {sub_page})

        blocos = extrair_blocos_pagina(sub_page, sub_page.url or url_subpagina)
        for bl in blocos:
            titulo = (bl.get("titulo") or "").strip()
            if not _eh_titulo_de_build(titulo):
                continue
            if alvo and (alvo.get("match_any") or alvo.get("exclude_any")):
                if not _secao_bate_alvo(titulo, alvo):
                    continue

            links_bloco = {}
            urls_bloco = set()
            for it in bl.get("items") or []:
                u = (it.get("url") or "").strip()
                lbl = (it.get("label") or "").strip()
                if u and not url_parece_anuncio_ou_invalida(u):
                    low = (u + " " + lbl).lower()
                    if any(srv in low for srv in SERVIDORES_CONHECIDOS) or u.startswith("magnet:"):
                        _registrar_link(links_bloco, urls_bloco, lbl, u)

            if not links_bloco:
                continue

            meta = extrair_metadados_build(titulo, bl.get("texto") or "")
            id_build = _gerar_id_unico_build(
                id_base=id_base,
                titulo_build=titulo,
                versao=(alvo or {}).get("versao") or meta["versao"],
                tamanho=(alvo or {}).get("tamanho") or meta["tamanho"],
                extra=(alvo or {}).get("extra") or meta["extra"],
                ids_usados=ids_usados,
            )

            registros_sub.append({
                "id": id_build,
                "url_origem": sub_page.url or url_subpagina,
                "nome": ((alvo or {}).get("nome") or meta["nome"]).strip(),
                "versao": ((alvo or {}).get("versao") or meta["versao"]).strip(),
                "extra": ((alvo or {}).get("extra") or meta["extra"]).strip(),
                "tamanho": ((alvo or {}).get("tamanho") or meta["tamanho"]).strip(),
                "foto": foto_pagina,
                "links": links_bloco,
            })

        return registros_sub
    except Exception as e:
        print(f"⚠️ Erro ao ler subpágina '{url_subpagina}': {e}")
        return []
    finally:
        if sub_page is not None:
            try:
                sub_page.close()
            except Exception:
                pass


def processar_pagina_winlator(context, page, paginas_seguras, alvo, ids_usados):
    url_alvo = (alvo.get("url") or "").strip()
    id_base = slugify_id(
        alvo.get("id")
        or alvo.get("nome")
        or urlparse(url_alvo).path.strip("/").split("/")[-1]
        or url_alvo
    )
    registros = []
    foto_pagina = ""
    subpaginas_visitadas = set()

    try:
        if (page.url or "").rstrip("/") != url_alvo.rstrip("/"):
            page.goto(url_alvo, wait_until="domcontentloaded", timeout=90000)
            page.wait_for_timeout(1800)
            fechar_abas_anuncio(context, paginas_seguras)

        og = page.locator('meta[property="og:image"]').first
        if og.count() > 0:
            foto = (og.get_attribute("content") or "").strip()
            if foto and not url_parece_anuncio_ou_invalida(foto):
                foto_pagina = urljoin(url_alvo, foto)

        blocos = extrair_blocos_pagina(page, page.url or url_alvo)
        tem_filtro_expl = bool(alvo.get("match_any") or alvo.get("exclude_any"))

        # Se a URL passada ja for uma subpagina (ex.: /game/g/gta-v-superlite/), processa cada build separada
        path_alvo = urlparse(page.url or url_alvo).path.lower()
        if any(k in path_alvo for k in ("gta-v-superlite", "gta-5-lite-23-gb", "superlite-2gb")):
            sub_regs = coletar_subpagina_builds(
                context=context,
                paginas_seguras=paginas_seguras,
                url_subpagina=page.url or url_alvo,
                id_base=id_base,
                foto_pagina=foto_pagina,
                ids_usados=ids_usados,
                alvo=alvo if tem_filtro_expl else None,
            )
            return sub_regs

        # Agrupa blocos "Single Archive ..." sob o titulo de build anterior quando aplicavel
        ultimo_titulo_build = ""
        ultimo_texto_build = ""

        for bl in blocos:
            titulo = (bl.get("titulo") or "").strip()
            texto = (bl.get("texto") or "").strip()
            t_low = _normalizar_texto(titulo)

            if _eh_titulo_de_build(titulo):
                ultimo_titulo_build = titulo
                ultimo_texto_build = texto
            elif t_low.startswith("single archive") and ultimo_titulo_build:
                titulo = f"{ultimo_titulo_build} - {titulo}"
                texto = f"{ultimo_texto_build} | {texto}"

            if not _eh_titulo_de_build(titulo):
                continue

            if tem_filtro_expl and not _secao_bate_alvo(titulo, alvo):
                continue

            links_bloco = {}
            urls_bloco = set()

            for item in bl.get("items") or []:
                u_item = (item.get("url") or "").strip()
                lbl_item = (item.get("label") or "").strip()
                if not u_item:
                    continue

                if not url_parece_anuncio_ou_invalida(u_item):
                    low = (u_item + " " + lbl_item).lower()
                    if any(srv in low for srv in SERVIDORES_CONHECIDOS) or u_item.startswith("magnet:"):
                        _registrar_link(links_bloco, urls_bloco, lbl_item, u_item)
                elif "winlator.gitlab.io" in urlparse(u_item).netloc.lower():
                    path_low = urlparse(u_item).path.lower()
                    if any(k in path_low for k in ("lite", "superlite", "download", "gb", "v7", "v6", "v5", "v13", "v12")):
                        u_norm = u_item.rstrip("/")
                        if u_norm not in subpaginas_visitadas:
                            subpaginas_visitadas.add(u_norm)
                            sub_regs = coletar_subpagina_builds(
                                context=context,
                                paginas_seguras=paginas_seguras,
                                url_subpagina=u_item,
                                id_base=id_base,
                                foto_pagina=foto_pagina,
                                ids_usados=ids_usados,
                                alvo=None,
                            )
                            registros.extend(sub_regs)

            if links_bloco:
                meta = extrair_metadados_build(titulo, texto)
                id_build = _gerar_id_unico_build(
                    id_base=id_base,
                    titulo_build=titulo,
                    versao=alvo.get("versao") or meta["versao"],
                    tamanho=alvo.get("tamanho") or meta["tamanho"],
                    extra=alvo.get("extra") or meta["extra"],
                    ids_usados=ids_usados,
                )
                registros.append({
                    "id": id_build,
                    "url_origem": page.url or url_alvo,
                    "nome": (alvo.get("nome") or meta["nome"]).strip(),
                    "versao": (alvo.get("versao") or meta["versao"]).strip(),
                    "extra": (alvo.get("extra") or meta["extra"]).strip(),
                    "tamanho": (alvo.get("tamanho") or meta["tamanho"]).strip(),
                    "foto": foto_pagina,
                    "links": links_bloco,
                })

    except Exception as e:
        print(f"❌ Erro ao processar alvo '{id_base}' ({url_alvo}): {e}")

    return registros


def executar_lote_winlator(alvos, headless=False, forcar_headed=False):
    resultados = []
    ids_usados = set()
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

        for alvo in alvos:
            print(f"\n🎯 Processando alvo Winlator: {alvo.get('id')} ({alvo.get('url')})")
            itens = processar_pagina_winlator(context, page, paginas_seguras, alvo, ids_usados)
            resultados.extend(itens)

        browser.close()

    return resultados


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
            "fonte": "winlator",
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


def _normalizar_url_alvo(u):
    s = (u or "").strip().rstrip("/").lower()
    s = re.sub(r"^https?://", "", s)
    s = s.replace("winlator.gitlab.io/game/g/", "winlator.gitlab.io/game/")
    return s


def carregar_alvos(url_manual=""):
    url_limpa = (url_manual or "").strip()
    alvos_base = []
    if os.path.exists(ARQUIVO_ALVOS):
        with open(ARQUIVO_ALVOS, "r", encoding="utf-8") as f:
            carregado = json.load(f)
            if isinstance(carregado, list):
                alvos_base = carregado

    if url_limpa.startswith(("http://", "https://")):
        alvo_norm = _normalizar_url_alvo(url_limpa)
        filtrados = [
            a for a in alvos_base
            if _normalizar_url_alvo(a.get("url") or "") == alvo_norm
        ]
        if filtrados:
            return filtrados
        slug = slugify_id(urlparse(url_limpa).path.strip("/").split("/")[-1] or "winlator-item")
        return [{
            "id": slug,
            "url": url_limpa,
            "nome": slug.replace("-", " ").title(),
            "match_any": [],
            "exclude_any": [],
        }]

    if alvos_base:
        return alvos_base

    if os.path.exists(ARQUIVO_JOGOS):
        with open(ARQUIVO_JOGOS, "r", encoding="utf-8") as f:
            urls = [l.strip() for l in f if l.strip() and not l.strip().startswith("#")]
        return [
            {
                "id": slugify_id(urlparse(u).path.strip("/").split("/")[-1] or f"winlator-{i+1}"),
                "url": u,
                "nome": (urlparse(u).path.strip("/").split("/")[-1] or f"winlator-{i+1}").replace("-", " ").title(),
                "match_any": [],
                "exclude_any": [],
            }
            for i, u in enumerate(urls)
        ]

    return []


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

    url_arg = args[0].strip() if (args and args[0].strip().startswith("http")) else ""
    alvos_exec = carregar_alvos(url_arg)

    if not alvos_exec:
        print(f"⚠️ Nenhum alvo encontrado em '{ARQUIVO_ALVOS}', '{ARQUIVO_JOGOS}' ou URL manual.")
        sys.exit(0)

    print(f"🤖 Modo Winlator iniciado. {len(alvos_exec)} versão(ões) alvo(s).")
    resultados = executar_lote_winlator(alvos_exec, headless=headless_exec, forcar_headed=forcar_headed_exec)
    for res in resultados:
        salvar_jogo_firebase(res)
