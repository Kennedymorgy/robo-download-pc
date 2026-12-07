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


def extrair_metadados_texto(titulo_base, texto_extra=""):
    bloco = f"{titulo_base or ''} {texto_extra or ''}".strip()
    low = _normalizar_texto(bloco)

    versao = ""
    m_ver = re.search(r"\b(v\d+(?:\.\d+)?)\b", low, re.IGNORECASE)
    if m_ver:
        versao = m_ver.group(1)

    tamanho = ""
    m_tam = re.search(r"\b(\d+(?:[.,]\d+)?\s*(?:gb|mb))\b", low, re.IGNORECASE)
    if m_tam:
        num = m_tam.group(1).lower().replace(",", ".")
        num = re.sub(r"\s*(gb|mb)$", r" \1", num).upper().strip()
        tamanho = num

    extra = ""
    if "with missions" in low:
        extra = "With Missions"
    elif "no mission" in low or "no missions" in low:
        extra = "No Mission"
    elif "superlite" in low:
        extra = "SuperLite"
    elif "lite" in low:
        extra = "Lite"

    nome_limpo = re.sub(r"\s+", " ", (titulo_base or "")).strip()
    nome_limpo = re.sub(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b", "", nome_limpo).strip(" -|/")
    if "superlite" in low:
        base_jogo = "GTA 5 SuperLite" if ("gta" in low or "gtav" in low or "gta v" in low) else nome_limpo
    elif "gta" in low or "gtav" in low or "gta v" in low:
        base_jogo = "GTA 5 Lite" if "lite" in low else "GTA 5"
    else:
        base_jogo = nome_limpo or "Winlator Game"

    return {
        "nome": base_jogo,
        "versao": versao,
        "tamanho": tamanho,
        "extra": extra,
    }


def _secao_bate_alvo(titulo_secao, alvo):
    t = _normalizar_texto(titulo_secao)
    if not t:
        return False

    match_any = [
        _normalizar_texto(x)
        for x in (alvo.get("match_any") or [])
        if x.strip() and not _normalizar_texto(x).startswith("download ")
    ]
    exclude_any = [_normalizar_texto(x) for x in (alvo.get("exclude_any") or []) if x.strip()]

    if any(ex in t for ex in exclude_any):
        return False
    if match_any:
        return any(m in t for m in match_any)
    return bool(re.search(r"\b(gb|mb|v\d+|lite|superlite)\b", t))


def extrair_secoes_pagina(page, url_base):
    """Agrupa links e sublinks internos por cabecalho/secao da pagina."""
    return page.evaluate(
        """(baseUrl) => {
            const root = document.querySelector('main, article, .content, .container, body') || document.body;
            const headings = Array.from(root.querySelectorAll('h1, h2, h3, h4, h5, h6'));
            const sections = [];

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

            if (!headings.length) {
                return [{
                    titulo: document.title || '',
                    texto: (root.innerText || '').trim(),
                    items: coletarItens(root)
                }];
            }

            for (let i = 0; i < headings.length; i++) {
                const h = headings[i];
                const nextH = headings[i + 1] || null;
                const titulo = (h.innerText || h.textContent || '').trim();
                const frag = document.createElement('div');
                const trechosTexto = [titulo];

                let cur = h.nextElementSibling;
                while (cur && cur !== nextH) {
                    if (nextH && (cur.contains(nextH) || nextH.contains(cur))) break;
                    trechosTexto.push((cur.innerText || cur.textContent || '').trim());
                    frag.appendChild(cur.cloneNode(true));
                    cur = cur.nextElementSibling;
                }

                sections.push({
                    titulo,
                    texto: trechosTexto.filter(Boolean).join('\\n'),
                    items: coletarItens(frag)
                });
            }

            return sections;
        }""",
        url_base,
    ) or []


def resolver_destino_link(context, page, paginas_seguras, url_candidata, url_origem_pagina, alvo=None):
    """Segue redirecionamentos/subpaginas do winlator.gitlab.io ou captura link final externo."""
    if not url_candidata:
        return []
    if not url_parece_anuncio_ou_invalida(url_candidata):
        return [url_candidata]

    parsed = urlparse(url_candidata)
    if "winlator.gitlab.io" not in parsed.netloc.lower():
        return []

    sub_page = None
    try:
        sub_page = context.new_page()
        sub_page.set_default_timeout(25000)
        sub_page.goto(url_candidata, wait_until="domcontentloaded", timeout=45000)
        sub_page.wait_for_timeout(1500)
        fechar_abas_anuncio(context, paginas_seguras | {sub_page})

        if not url_parece_anuncio_ou_invalida(sub_page.url) and "winlator.gitlab.io" not in urlparse(sub_page.url).netloc.lower():
            return [sub_page.url]

        secoes_sub = extrair_secoes_pagina(sub_page, sub_page.url or url_candidata)
        if alvo and (alvo.get("match_any") or alvo.get("exclude_any")):
            secoes_alvo = [s for s in secoes_sub if _secao_bate_alvo(s.get("titulo"), alvo)]
            if secoes_alvo:
                encontrados = []
                for sec in secoes_alvo:
                    for it in sec.get("items") or []:
                        u = (it.get("url") or "").strip()
                        lbl = (it.get("label") or "").strip()
                        if u and not url_parece_anuncio_ou_invalida(u):
                            low = (u + " " + lbl).lower()
                            if any(srv in low for srv in SERVIDORES_CONHECIDOS) or u.startswith("magnet:"):
                                encontrados.append((lbl, u))
                return encontrados

        links_sub = sub_page.evaluate(
            """(baseU) => {
                const out = [];
                for (const a of document.querySelectorAll('a[href]')) {
                    const h = (a.getAttribute('href') || '').trim();
                    const lbl = (a.innerText || a.textContent || '').trim();
                    if (!h) continue;
                    let abs = h;
                    try { abs = new URL(h, baseU).href; } catch(e) {}
                    out.push({ url: abs, label: lbl });
                }
                return out;
            }""",
            sub_page.url or url_candidata,
        ) or []

        encontrados = []
        for it in links_sub:
            u = (it.get("url") or "").strip()
            lbl = (it.get("label") or "").strip()
            if u and not url_parece_anuncio_ou_invalida(u):
                low = (u + " " + lbl).lower()
                if any(srv in low for srv in SERVIDORES_CONHECIDOS) or u.startswith("magnet:"):
                    encontrados.append((lbl, u))
        return encontrados
    except Exception:
        return []
    finally:
        if sub_page is not None:
            try:
                sub_page.close()
            except Exception:
                pass


def _montar_registro_build(id_base, url_origem, titulo_secao, texto_secao, foto, links_dict, alvo_cfg=None):
    auto = extrair_metadados_texto(titulo_secao, texto_secao)
    nome = ((alvo_cfg or {}).get("nome") or auto["nome"] or id_base.replace("-", " ").title()).strip()
    versao = ((alvo_cfg or {}).get("versao") or auto["versao"] or "").strip()
    tamanho = ((alvo_cfg or {}).get("tamanho") or auto["tamanho"] or "").strip()
    extra = ((alvo_cfg or {}).get("extra") or auto["extra"] or "").strip()

    id_final = slugify_id((alvo_cfg or {}).get("id") or f"{id_base}-{titulo_secao}" if titulo_secao else id_base)
    return {
        "id": id_final,
        "url_origem": url_origem,
        "nome": nome,
        "versao": versao,
        "extra": extra,
        "tamanho": tamanho,
        "foto": foto,
        "links": links_dict,
    }


def processar_pagina_winlator(context, page, paginas_seguras, alvo):
    url_alvo = (alvo.get("url") or "").strip()
    id_base = slugify_id(alvo.get("id") or alvo.get("nome") or urlparse(url_alvo).path.strip("/").split("/")[-1] or url_alvo)
    registros = []
    foto_pagina = ""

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

        secoes = extrair_secoes_pagina(page, page.url or url_alvo)
        tem_filtro_expl = bool(alvo.get("match_any") or alvo.get("exclude_any"))

        if tem_filtro_expl:
            secoes_alvo = [s for s in secoes if _secao_bate_alvo(s.get("titulo"), alvo)]
        else:
            secoes_alvo = [s for s in secoes if _secao_bate_alvo(s.get("titulo"), alvo)]

        for sec in secoes_alvo:
            titulo_sec = (sec.get("titulo") or "").strip()
            texto_sec = (sec.get("texto") or "").strip()
            links_sec = {}
            urls_sec = set()

            for item in sec.get("items") or []:
                u_item = (item.get("url") or "").strip()
                lbl_item = (item.get("label") or "").strip()
                if not u_item:
                    continue

                if not url_parece_anuncio_ou_invalida(u_item):
                    low = (u_item + " " + lbl_item).lower()
                    if any(srv in low for srv in SERVIDORES_CONHECIDOS) or u_item.startswith("magnet:"):
                        _registrar_link(links_sec, urls_sec, lbl_item, u_item)
                elif "winlator.gitlab.io" in urlparse(u_item).netloc.lower():
                    path_low = urlparse(u_item).path.lower()
                    if any(k in path_low for k in ("lite", "superlite", "download", "gb", "v7", "v6", "v5", "v13", "v12")):
                        res = resolver_destino_link(context, page, paginas_seguras, u_item, url_alvo, alvo=alvo)
                        for entry in res:
                            if isinstance(entry, tuple):
                                _registrar_link(links_sec, urls_sec, entry[0], entry[1])
                            else:
                                _registrar_link(links_sec, urls_sec, lbl_item, entry)

            if links_sec:
                registros.append(
                    _montar_registro_build(
                        id_base=id_base,
                        url_origem=page.url or url_alvo,
                        titulo_secao=titulo_sec,
                        texto_secao=texto_sec,
                        foto=foto_pagina,
                        links_dict=links_sec,
                        alvo_cfg=alvo if tem_filtro_expl else None,
                    )
                )

        if not registros:
            links_gerais = {}
            urls_gerais = set()
            for sec in secoes:
                for item in sec.get("items") or []:
                    u_item = (item.get("url") or "").strip()
                    lbl_item = (item.get("label") or "").strip()
                    if u_item and not url_parece_anuncio_ou_invalida(u_item):
                        low = (u_item + " " + lbl_item).lower()
                        if any(srv in low for srv in SERVIDORES_CONHECIDOS) or u_item.startswith("magnet:"):
                            _registrar_link(links_gerais, urls_gerais, lbl_item, u_item)
                    elif u_item and "winlator.gitlab.io" in urlparse(u_item).netloc.lower():
                        path_low = urlparse(u_item).path.lower()
                        if any(k in path_low for k in ("lite", "superlite", "download", "gb", "v7", "v6", "v5", "v13", "v12")):
                            res = resolver_destino_link(context, page, paginas_seguras, u_item, url_alvo, alvo=None)
                            for entry in res:
                                if isinstance(entry, tuple):
                                    _registrar_link(links_gerais, urls_gerais, entry[0], entry[1])
                                else:
                                    _registrar_link(links_gerais, urls_gerais, lbl_item, entry)

            titulo_pag = page.locator("h1").first.inner_text() if page.locator("h1").count() > 0 else (alvo.get("nome") or id_base)
            registros.append(
                _montar_registro_build(
                    id_base=id_base,
                    url_origem=page.url or url_alvo,
                    titulo_secao=titulo_pag,
                    texto_secao="",
                    foto=foto_pagina,
                    links_dict=links_gerais,
                    alvo_cfg=alvo,
                )
            )
    except Exception as e:
        print(f"❌ Erro ao processar alvo '{id_base}' ({url_alvo}): {e}")

    return registros


def executar_lote_winlator(alvos, headless=False, forcar_headed=False):
    resultados = []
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
            itens = processar_pagina_winlator(context, page, paginas_seguras, alvo)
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
