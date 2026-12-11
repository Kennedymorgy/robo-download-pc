import os
import re
import sys
import json
import time
import random
from urllib.parse import urlparse, parse_qs, unquote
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

USAR_PROXY_TESTE = False
SEM_PROXY = (not USAR_PROXY_TESTE) or (
    os.environ.get("SEM_PROXY", "1").strip().lower() in ("1", "true", "yes")
)

PASTA_BASE = os.path.dirname(os.path.abspath(__file__))
ARQUIVO_JOGOS = os.path.join(PASTA_BASE, "jogos.txt")

DOMINIOS_IGNORADOS = (
    "gamepcfull.com",
    "pixel.wp.com",
    "usrpubtrk.com",
    "rarlab.com",
    "7-zip.org",
    "ezbsystems.com",
    "daemon-tools.cc",
    "support.microsoft.com",
    "gravatar.com",
    "store.steampowered.com",
    "steamdb.info",
    "facebook.com",
    "twitter.com",
    "x.com",
    "whatsapp.com",
    "pinterest.com",
    "linkedin.com",
    "instagram.com",
    "youtube.com",
    "discord.gg",
    "discord.com",
    "w3.org",
    "doubleclick.net",
    "googlesyndication",
    "google-analytics",
    "googletagmanager",
    "cdn-cgi",
    "challenges.cloudflare.com",
    "chrome-error://",
    "about:blank",
    "javascript:",
    "mailto:",
    "tel:",
)

MAPA_SERVIDORES = {
    "1fichier": ("1fichier.com",),
    "rapidgator": ("rapidgator.net", "rg.to"),
    "terabox": ("terabox.com", "1024terabox.com", "teraboxapp.com"),
    "megaup": ("megaup.net",),
    "viking": ("vikingfile.com",),
    "vikingfile": ("vikingfile.com",),
    "gofile": ("gofile.io",),
    "pixeldrain": ("pixeldrain.com",),
    "rootz": ("rootz.so",),
    "sendcm": ("send.cm", "sendcm.com"),
    "ddownload": ("ddownload.com", "ddl.to"),
    "datanodes": ("datanodes.to",),
    "datanode": ("datanodes.to",),
    "buzzheavier": ("buzzheavier.com",),
    "akirabox": ("akirabox.com",),
    "filesyard": ("filesyard.com",),
    "fileditch": ("fileditch.com",),
    "onedrive": ("onedrive.live.com", "1drv.ms", "sharepoint.com"),
    "1cloudfile": ("1cloudfile.com",),
    "userscloud": ("userscloud.com",),
    "anonfiles": ("anonfiles.com",),
    "bayfiles": ("bayfiles.com",),
    "bowfile": ("bowfile.com",),
}

DOMINIOS_HOST_VALIDOS = tuple(
    {dom for tupla in MAPA_SERVIDORES.values() for dom in tupla}
    | {"filecrypt.cc", "filecrypt.co", "keeplinks.org", "keeplinks.co"}
)


def dbg(msg):
    if DEBUG_MODE:
        print(f"   [DEBUG] {msg}", flush=True)


def desembrulhar_url(url):
    bruta = (url or "").strip()
    if not bruta:
        return ""

    if "pixel.wp.com" in bruta.lower():
        try:
            parsed = urlparse(bruta)
            qs = parse_qs(parsed.query)
            if "u" in qs and qs["u"]:
                bruta = unquote(qs["u"][0]).strip()
            else:
                m = re.search(r"[?&]u=([^&]+)", bruta, flags=re.I)
                if m:
                    bruta = unquote(m.group(1)).strip()
        except Exception:
            pass

    bruta = re.split(r"(?:&|\?)r=(?:noopener|noreferrer|nofollow)", bruta, maxsplit=1, flags=re.I)[0].strip()
    return bruta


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
    slug = partes[-1] if partes else "jogo-gamepcfull"
    slug = re.sub(r"\.(html|php)$", "", slug, flags=re.IGNORECASE).lower()
    slug = re.sub(r"[^a-z0-9-]+", "-", slug).strip("-")
    return slug or "jogo-gamepcfull"


def normalizar_chave_srv(rotulo, sec_nome="", url_href="", modo_update=False):
    url_limpa = desembrulhar_url(url_href)
    host = (urlparse(url_limpa).hostname or "").lower() if url_limpa else ""

    if modo_update:
        if "filecrypt" in host or sec_nome == "filecrypt":
            return "filecrypt"
        if "keeplinks" in host or sec_nome == "keeplinks":
            return "keeplinks"
        for chave, doms in MAPA_SERVIDORES.items():
            if any(d in host for d in doms):
                return "viking" if chave == "vikingfile" else "datanodes" if chave == "datanode" else chave

    limpo = re.sub(r"[^a-zA-Z0-9]+", "_", (rotulo or "").strip().lower()).strip("_")
    limpo = re.sub(r"^link_", "", limpo)
    if limpo in ("vikingfile", "viking"):
        return "viking"
    if limpo in ("datanode", "datanodes"):
        return "datanodes"
    if limpo in ("filecrypt_cc", "filecrypt_co", "filecrypt"):
        return "filecrypt"
    if limpo in ("www_keeplinks_org", "keeplinks_org", "keeplinks_co", "keeplinks"):
        return "keeplinks"
    if modo_update and len(limpo) > 25:
        if "filecrypt" in (rotulo or "").lower():
            return "filecrypt"
        if "keeplinks" in (rotulo or "").lower():
            return "keeplinks"
        return sec_nome or "update_link"
    if not limpo and url_limpa:
        for chave, doms in MAPA_SERVIDORES.items():
            if any(d in host for d in doms):
                return chave
        if "filecrypt" in host:
            return "filecrypt"
        if "keeplinks" in host:
            return "keeplinks"
    if not limpo and sec_nome:
        return sec_nome
    return limpo


def e_cabecalho_nota_ou_aviso(texto):
    t = re.sub(r"\s+", " ", (texto or "").strip())
    if not t:
        return True
    if re.search(
        r"\b(notes?|you need to install|following releases|the game is updated|how to install|requirements|admin note)\b",
        t,
        flags=re.I,
    ):
        return True
    return False


def normalizar_versao_cabecalho(texto_cabecalho):
    if e_cabecalho_nota_ou_aviso(texto_cabecalho):
        return None
    limpo = re.sub(r"\s+", " ", (texto_cabecalho or "").strip())

    m = re.search(
        r"\b(?:update|patch|hotfix|version|v)?\s*(v?\d+\.\d+(?:\.\d+){0,3}(?:-[A-Za-z0-9]+)?)\b",
        limpo,
        flags=re.I,
    )
    if not m:
        return None

    raw_ver = m.group(1).strip()
    v_num = raw_ver if raw_ver.lower().startswith("v") else f"v{raw_ver}"

    m_grp = re.search(r"\b" + re.escape(raw_ver) + r"\s*[-_]\s*([A-Za-z0-9]+)\b", limpo)
    if m_grp and "-" not in v_num:
        v_num = f"{v_num}-{m_grp.group(1).strip()}"

    prefixo = "Update " if re.search(r"\bupdate\b", limpo, flags=re.I) else ""
    rotulo = f"{prefixo}{v_num}".strip()
    chave = re.sub(r"[^a-z0-9]+", "_", v_num.lower()).strip("_")
    return rotulo, v_num, chave


def url_invalida_ou_anuncio(url):
    limpa = desembrulhar_url(url)
    if not limpa or not limpa.startswith(("http://", "https://", "magnet:")):
        return True
    u = limpa.lower().strip()
    if any(bad in u for bad in DOMINIOS_IGNORADOS):
        return True
    if u.endswith((".css", ".js", ".woff", ".woff2", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".ico")):
        return True
    return False


def url_e_host_valido(url):
    limpa = desembrulhar_url(url)
    if url_invalida_ou_anuncio(limpa):
        return False
    u = limpa.lower().strip()
    return any(dom in u for dom in DOMINIOS_HOST_VALIDOS)


def extrair_metadados(titulo_h1, titulo_aba, corpo, id_jogo, versoes_extraidas=None):
    base_tit = (titulo_h1 or titulo_aba or "").strip()
    base_tit = re.sub(r"\s*[\|\-–—]\s*GamePCFull.*$", "", base_tit, flags=re.IGNORECASE).strip()

    extra = ""
    grupos = re.findall(r"\[([^\]]{1,80})\]|\(([^\)]{1,80})\)", base_tit)
    for g_col, g_par in grupos:
        val = (g_col or g_par or "").strip()
        if not val:
            continue
        if re.fullmatch(r"[Vv]?\d+(?:\.\d+){1,4}", val):
            continue
        if not extra:
            extra = f"[{val}]" if g_col else val

    versao = ""
    m_ver_tit = re.search(r"\b[Vv]?\d+\.\d+(?:\.\d+){0,3}(?:-[A-Za-z0-9]+)?\b", base_tit)
    if m_ver_tit:
        v = m_ver_tit.group(0).strip()
        versao = v if v.lower().startswith("v") else f"v{v}"
    if not versao:
        m_ver_txt = re.search(r"\bversion\s+([Vv]?\d+\.\d+(?:\.\d+){0,3}(?:-[A-Za-z0-9]+)?)\b", corpo or "", flags=re.I)
        if m_ver_txt:
            v = m_ver_txt.group(1).strip()
            versao = v if v.lower().startswith("v") else f"v{v}"

    if versoes_extraidas:
        for v_item in versoes_extraidas.values():
            if isinstance(v_item, dict) and v_item.get("versao"):
                versao = v_item["versao"]

    nome = re.sub(r"\[[^\]]*\]|\([^\)]*\)", "", base_tit)
    nome = re.sub(r"\s+", " ", nome).strip(" -|–—")
    if not nome:
        nome = id_jogo.replace("-", " ").title()

    tamanho = ""
    m_size_iso = re.search(
        r"FILE\s*SIZE\s*:\s*[^\n]*?([0-9]+(?:[.,][0-9]+)?\s*(?:GB|MB|TB))\s*\(\s*File\s*ISO\s*\)",
        corpo or "",
        flags=re.I,
    )
    m_size_comp = re.search(
        r"FILE\s*SIZE\s*:\s*([0-9]+(?:[.,][0-9]+)?\s*(?:GB|MB|TB))",
        corpo or "",
        flags=re.I,
    )
    if m_size_comp:
        tamanho = re.sub(r"\s+", " ", m_size_comp.group(1)).replace(",", ".").strip()
    elif m_size_iso:
        tamanho = re.sub(r"\s+", " ", m_size_iso.group(1)).replace(",", ".").strip()

    return nome, versao, extra, tamanho


def fechar_abas_extras(context, paginas_seguras, perfil="desktop"):
    for p in list(context.pages):
        if p not in paginas_seguras:
            low = (p.url or "").strip().lower()
            if not low or ("gamepcfull.com" not in low and low != "about:blank"):
                try:
                    p.close()
                    dbg(f"[{perfil}] Fechou aba externa: {low[:90]}")
                except Exception:
                    pass


def criar_contexto(browser, perfil="desktop", url_ref="https://gamepcfull.com/"):
    headers = {
        "Accept-Language": "en-US,en;q=0.9,pt-PT;q=0.8,pt;q=0.7",
        "Referer": url_ref,
    }
    if perfil == "mobile":
        return browser.new_context(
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
            extra_http_headers=headers,
        )
    return browser.new_context(
        user_agent=(
            "Mozilla/5.0 (X11; Linux x86_64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/130.0.0.0 Safari/537.36"
        ),
        viewport={"width": 1366, "height": 768},
        locale="en-US",
        timezone_id="Africa/Maputo",
        extra_http_headers=headers,
    )


def aguardar_bloqueio_se_houver(page, context, paginas_seguras, perfil, max_seg=35):
    prazo = time.time() + max_seg
    while time.time() < prazo:
        fechar_abas_extras(context, paginas_seguras, perfil)
        try:
            tit = (page.title() or "").lower()
            corpo = (page.inner_text("body") or "").lower()
            if not ("just a moment" in tit or "um momento" in tit or "verifying" in corpo):
                return True
        except Exception:
            pass
        page.wait_for_timeout(1000)
    return False


def clicar_e_capturar_url(locator_el, page, context, paginas_seguras, perfil="desktop", forcar_clique=False):
    href_direto = desembrulhar_url(locator_el.get_attribute("href") or "")
    if not forcar_clique and href_direto and url_e_host_valido(href_direto):
        return href_direto

    capturadas = []

    def _on_req(req):
        u = desembrulhar_url(req.url or "")
        if url_e_host_valido(u) and u not in capturadas:
            capturadas.append(u)

    def _on_resp(resp):
        u = desembrulhar_url(resp.url or "")
        loc = desembrulhar_url(resp.headers.get("location") or "")
        for cand in (u, loc):
            if cand and url_e_host_valido(cand) and cand not in capturadas:
                capturadas.append(cand)

    page.on("request", _on_req)
    page.on("response", _on_resp)

    try:
        for _ in range(2):
            try:
                locator_el.scroll_into_view_if_needed(timeout=4000)
                box = locator_el.bounding_box()
                if box:
                    cx = box["x"] + box["width"] / 2.0 + random.uniform(-1.5, 1.5)
                    cy = box["y"] + box["height"] / 2.0 + random.uniform(-1.5, 1.5)
                    page.mouse.click(cx, cy)
                else:
                    locator_el.evaluate("el => el.click()")
            except Exception:
                try:
                    locator_el.evaluate("el => el.click()")
                except Exception:
                    pass

            page.wait_for_timeout(900)

            for p_ext in list(context.pages):
                if p_ext not in paginas_seguras:
                    u_ex = desembrulhar_url(p_ext.url or "")
                    if url_e_host_valido(u_ex):
                        try:
                            p_ext.close()
                        except Exception:
                            pass
                        return u_ex
                    try:
                        p_ext.close()
                    except Exception:
                        pass

            for uc in capturadas:
                if url_e_host_valido(uc):
                    return uc
    finally:
        try:
            page.remove_listener("request", _on_req)
            page.remove_listener("response", _on_resp)
        except Exception:
            pass

    return href_direto if url_e_host_valido(href_direto) else ""


def _adicionar_url_ao_mapa(mapa_sec, chave_srv, url_capt, preservar_multiplos=False):
    if not chave_srv or not url_capt:
        return
    prev = mapa_sec.get(chave_srv)
    if prev is None:
        mapa_sec[chave_srv] = url_capt
        return

    if preservar_multiplos:
        # Mantem cada link solo sem juntar num unico campo: se repetir chave, numera chave_2, chave_3...
        if isinstance(prev, str) and prev == url_capt:
            return
        idx = 2
        while f"{chave_srv}_{idx}" in mapa_sec:
            if mapa_sec[f"{chave_srv}_{idx}"] == url_capt:
                return
            idx += 1
        mapa_sec[f"{chave_srv}_{idx}"] = url_capt
        return

    if isinstance(prev, str):
        if prev != url_capt:
            mapa_sec[chave_srv] = {"parte_1": prev, "parte_2": url_capt}
    elif isinstance(prev, dict):
        if url_capt not in prev.values():
            prev[f"parte_{len(prev) + 1}"] = url_capt


def _resolver_itens_para_mapa(itens, page, context, paginas_seguras, perfil, forcar_clique=False, preservar_multiplos=False):
    mapa_sec = {}
    for rotulo, chave_srv, href_ini, sec_idx in itens:
        url_capt = desembrulhar_url(href_ini) if url_e_host_valido(href_ini) else ""
        if not url_capt or forcar_clique:
            loc = page.locator(f"a[data-gpc-sec-idx='{sec_idx}']").first
            if loc.count() > 0:
                capt = clicar_e_capturar_url(
                    loc,
                    page,
                    context,
                    paginas_seguras,
                    perfil,
                    forcar_clique=forcar_clique,
                )
                if capt:
                    url_capt = capt

        url_capt = desembrulhar_url(url_capt)
        chave_efetiva = normalizar_chave_srv(rotulo, "", url_capt, modo_update=preservar_multiplos) or chave_srv
        if url_capt and url_e_host_valido(url_capt) and chave_efetiva:
            _adicionar_url_ao_mapa(mapa_sec, chave_efetiva, url_capt, preservar_multiplos=preservar_multiplos)
    return mapa_sec


def extrair_secoes_gamepcfull(page, context, paginas_seguras, perfil="desktop"):
    blocos = page.evaluate(
        """() => {
            const out = [];
            let currentSection = '';
            let currentVersionRaw = '';
            let pendingHostLabel = '';
            let counter = 0;

            const isNota = (txt) => /\\b(notes?|you need to install|following releases|the game is updated|how to install|requirements|admin note)\\b/i.test(txt);

            const all = Array.from(document.querySelectorAll('h1,h2,h3,h4,h5,h6,strong,b,p,div,li,a'));
            for (const el of all) {
                const tag = el.tagName.toLowerCase();
                if (tag !== 'a') {
                    const directText = (el.innerText || '').trim();
                    const firstLine = directText.split('\\n')[0].trim();

                    if (!firstLine) continue;

                    if (/^(installation guide|comments|leave a reply|related posts|minimum requirements|recommended requirements|how to install|admin note)$/i.test(firstLine)) {
                        currentSection = '';
                        pendingHostLabel = '';
                        continue;
                    }

                    if (isNota(firstLine)) {
                        continue;
                    }

                    if (/^download links?$/i.test(firstLine)) {
                        currentSection = currentSection || 'single';
                        currentVersionRaw = '';
                        pendingHostLabel = '';
                        continue;
                    }

                    const isHeadingOrBold = ['h1','h2','h3','h4','h5','h6','strong','b'].includes(tag);
                    if (
                        isHeadingOrBold &&
                        firstLine.length <= 150 &&
                        !/^link\\s+/i.test(firstLine) &&
                        !/^(filecrypt|keeplinks|singlelink|torrent):?$/i.test(firstLine) &&
                        /\\b(update|patch|hotfix|dlc|version)\\b/i.test(firstLine)
                    ) {
                        currentVersionRaw = firstLine;
                        currentSection = '';
                        pendingHostLabel = '';
                        continue;
                    }

                    const mLinkHost = firstLine.match(/^link\\s+([a-z0-9.\\-_]+):?$/i);
                    if (mLinkHost) {
                        currentSection = currentSection || 'single';
                        pendingHostLabel = mLinkHost[1].trim();
                        continue;
                    }

                    if (/^filecrypt:?$/i.test(firstLine)) {
                        currentSection = 'filecrypt';
                        pendingHostLabel = '';
                        continue;
                    }
                    if (/^keeplinks:?$/i.test(firstLine)) {
                        currentSection = 'keeplinks';
                        pendingHostLabel = '';
                        continue;
                    }
                    if (/^singlelink:?$/i.test(firstLine)) {
                        currentSection = 'single';
                        pendingHostLabel = '';
                        continue;
                    }
                    if (/^torrent:?$/i.test(firstLine)) {
                        currentSection = 'torrent';
                        pendingHostLabel = '';
                        continue;
                    }
                }

                if (tag === 'a') {
                    const rawLabel = (el.innerText || '').trim();
                    const href = (el.getAttribute('href') || '').trim();
                    const label = (/^download$/i.test(rawLabel) && pendingHostLabel) ? pendingHostLabel : rawLabel;

                    if (label && currentSection && currentSection !== 'torrent') {
                        counter += 1;
                        el.setAttribute('data-gpc-sec-idx', String(counter));
                        out.push({
                            section: currentSection,
                            versionRaw: currentVersionRaw,
                            label,
                            href,
                            secIdx: String(counter)
                        });
                        if (/^download$/i.test(rawLabel)) {
                            pendingHostLabel = '';
                        }
                    }
                }
            }
            return out;
        }"""
    ) or []

    secoes_base = {"filecrypt": [], "keeplinks": [], "single": []}
    versoes_itens = {}

    for item in blocos:
        sec = item.get("section") if item.get("section") in secoes_base else "single"
        ver_raw = (item.get("versionRaw") or "").strip()
        lbl = (item.get("label") or "").strip()
        href = desembrulhar_url(item.get("href") or "")
        sec_idx = (item.get("secIdx") or "").strip()

        parsed_ver = normalizar_versao_cabecalho(ver_raw) if ver_raw else None
        eh_update = bool(parsed_ver and re.search(r"\b(update|patch|hotfix)\b", ver_raw, flags=re.I))

        if (normalizar_chave_srv(lbl, sec, href, modo_update=eh_update) in MAPA_SERVIDORES or url_e_host_valido(href)) and sec_idx:
            chave_final = normalizar_chave_srv(lbl, sec, href, modo_update=eh_update)
            if not chave_final:
                continue
            tupla = (lbl, chave_final, href, sec_idx)

            if parsed_ver:
                rotulo_v, v_num, v_key = parsed_ver
                versoes_itens.setdefault(
                    v_key,
                    {
                        "rotulo": rotulo_v,
                        "versao": v_num,
                        "tipo": "update" if eh_update else "versao",
                        "secs": {"filecrypt": [], "keeplinks": [], "single": []},
                    },
                )["secs"][sec].append(tupla)
            else:
                secoes_base[sec].append(tupla)

    links_organizados = {}
    for sec_nome, itens in secoes_base.items():
        if itens:
            mapa = _resolver_itens_para_mapa(
                itens,
                page,
                context,
                paginas_seguras,
                perfil,
                forcar_clique=(sec_nome == "single"),
                preservar_multiplos=False,
            )
            if mapa:
                links_organizados[sec_nome] = mapa

    versoes_organizadas = {}
    for v_key, v_dados in versoes_itens.items():
        eh_tipo_update = v_dados.get("tipo") == "update"
        mapa_ver_secs = {}
        for sec_nome, itens in v_dados["secs"].items():
            if itens:
                mapa = _resolver_itens_para_mapa(
                    itens,
                    page,
                    context,
                    paginas_seguras,
                    perfil,
                    forcar_clique=False,
                    preservar_multiplos=eh_tipo_update,
                )
                if mapa:
                    mapa_ver_secs[sec_nome] = mapa
        if mapa_ver_secs:
            versoes_organizadas[v_key] = {
                "rotulo": v_dados["rotulo"],
                "versao": v_dados["versao"],
                "tipo": v_dados["tipo"],
                "links": mapa_ver_secs,
            }

    if not links_organizados and versoes_organizadas:
        ultimo_v = list(versoes_organizadas.values())[-1]
        links_organizados = {k: dict(v) for k, v in ultimo_v["links"].items()}

    return links_organizados, versoes_organizadas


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
        "versoes": {},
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
        context = criar_contexto(browser, perfil=perfil, url_ref=url_alvo)
        page = context.new_page()
        if stealth_sync:
            stealth_sync(page)

        paginas_seguras = {page}

        try:
            dbg(f"[{perfil}] Abrindo página: {url_alvo}")
            page.goto(url_alvo, wait_until="domcontentloaded", timeout=60000)
            aguardar_bloqueio_se_houver(page, context, paginas_seguras, perfil)
            fechar_abas_extras(context, paginas_seguras, perfil)

            links_org, versoes_org = extrair_secoes_gamepcfull(page, context, paginas_seguras, perfil)

            h1_txt = page.locator("h1").first.inner_text() if page.locator("h1").count() > 0 else ""
            aba_txt = page.title() or ""
            corpo = page.inner_text("body") or ""

            nome, versao, extra, tamanho = extrair_metadados(h1_txt, aba_txt, corpo, id_jogo, versoes_org)
            dados.update({
                "nome": nome,
                "versao": versao,
                "extra": extra,
                "tamanho": tamanho,
                "links": links_org,
                "versoes": versoes_org,
            })

            total_srvs = sum(len(v) for v in dados["links"].values() if isinstance(v, dict))
            dbg(
                f"[{perfil}] Seções extraídas: {list(dados['links'].keys())} | "
                f"Versões: {list(dados['versoes'].keys())} | Servidores: {total_srvs}"
            )

        except Exception as e:
            print(f"❌ [{perfil}] Erro ao extrair '{url_alvo}': {e}", flush=True)
        finally:
            browser.close()

    return dados


def extrair_dados_gamepcfull(url_alvo, headless=False, perfis=("desktop", "mobile")):
    ultimo = None
    proxies = [] if SEM_PROXY else (PROXIES_DISPONIVEIS if PROXIES_DISPONIVEIS else [None])
    if not proxies:
        for perfil in perfis:
            res = extrair_com_perfil(url_alvo, perfil=perfil, headless=headless, proxy_cfg=None)
            ultimo = res
            if res.get("links") or res.get("versoes"):
                return res
        return ultimo

    for proxy_cfg in proxies:
        for perfil in perfis:
            res = extrair_com_perfil(url_alvo, perfil=perfil, headless=headless, proxy_cfg=proxy_cfg)
            ultimo = res
            if res.get("links") or res.get("versoes"):
                return res
    return ultimo


def _sanitizar_links_organizados(links_obj, modo_update=False):
    if not isinstance(links_obj, dict):
        return {}
    resultado = {}
    for sec, mapa in links_obj.items():
        if not isinstance(mapa, dict):
            continue
        mapa_limpo = {}
        for srv, val in mapa.items():
            if isinstance(val, str):
                u_limpa = desembrulhar_url(val)
                chave_srv = normalizar_chave_srv(srv, sec, u_limpa, modo_update=modo_update)
                if not chave_srv:
                    continue
                if url_e_host_valido(u_limpa):
                    _adicionar_url_ao_mapa(mapa_limpo, chave_srv, u_limpa, preservar_multiplos=modo_update)
            elif isinstance(val, dict):
                chave_srv = normalizar_chave_srv(srv, sec, "", modo_update=modo_update)
                if not chave_srv:
                    continue
                partes_ok = {}
                idx = 1
                for _, sub_u in val.items():
                    u_s = desembrulhar_url(str(sub_u or ""))
                    if url_e_host_valido(u_s):
                        partes_ok[f"parte_{idx}"] = u_s
                        idx += 1
                if partes_ok:
                    mapa_limpo[chave_srv] = partes_ok if len(partes_ok) > 1 else partes_ok["parte_1"]
        if mapa_limpo:
            resultado[sec] = mapa_limpo
    return resultado


def _sanitizar_versoes(versoes_obj):
    if not isinstance(versoes_obj, dict):
        return {}
    limpas = {}
    for v_key, item in versoes_obj.items():
        if not isinstance(item, dict):
            continue
        rotulo_limpo = (item.get("rotulo") or "").strip()
        if e_cabecalho_nota_ou_aviso(rotulo_limpo) or e_cabecalho_nota_ou_aviso(v_key):
            continue
        tipo_v = (item.get("tipo") or "versao").strip()
        eh_upd = tipo_v == "update"
        links_v = _sanitizar_links_organizados(item.get("links") or {}, modo_update=eh_upd)
        if not links_v:
            continue
        parsed = normalizar_versao_cabecalho(rotulo_limpo or v_key or "")
        if parsed:
            rotulo_final, ver_final, k_limpa = parsed
        else:
            k_limpa = re.sub(r"[^a-z0-9]+", "_", (v_key or "").strip().lower()).strip("_")
            rotulo_final = rotulo_limpo or k_limpa
            ver_final = (item.get("versao") or "").strip()
        if not k_limpa or k_limpa.startswith("notes_"):
            continue
        limpas[k_limpa] = {
            "rotulo": rotulo_final,
            "versao": ver_final,
            "tipo": tipo_v,
            "links": links_v,
        }
    return limpas


def _contar_servidores(links_obj):
    return sum(len(v) for v in (links_obj or {}).values() if isinstance(v, dict))


def salvar_firebase(dados, modo="novo"):
    id_jogo = dados["id"]
    links_novos = _sanitizar_links_organizados(dados.get("links") or {}, modo_update=False)
    versoes_novas = _sanitizar_versoes(dados.get("versoes") or {})

    if not links_novos and not versoes_novas:
        print(f"⚠️ Nenhum link válido capturado para '{id_jogo}'. Nada gravado no Firebase.", flush=True)
        return False

    ref = obter_ref_firebase(id_jogo)
    atual = ref.get() or {}
    if not isinstance(atual, dict):
        atual = {}

    if modo == "atualizar":
        if not atual:
            print(f"⏩ '{id_jogo}' não cadastrado ainda (modo atualizar ignora novos).", flush=True)
            return True

        links_antigos = _sanitizar_links_organizados(atual.get("links") or {}, modo_update=False)
        links_finais = {k: dict(v) for k, v in links_antigos.items() if isinstance(v, dict)}
        mudou_link = False
        for sec, mapa_novo in links_novos.items():
            mapa_atual = links_finais.setdefault(sec, {})
            for srv, v_novo in mapa_novo.items():
                if v_novo and v_novo != mapa_atual.get(srv):
                    mapa_atual[srv] = v_novo
                    mudou_link = True

        versoes_antigas = _sanitizar_versoes(atual.get("versoes") or {})
        versoes_finais = dict(versoes_antigas)
        mudou_versoes = False
        for v_key, v_info in versoes_novas.items():
            if versoes_finais.get(v_key) != v_info:
                versoes_finais[v_key] = v_info
                mudou_versoes = True

        versao_nova = dados.get("versao") or atual.get("versao") or ""
        mudou_versao = bool(versao_nova and versao_nova != (atual.get("versao") or ""))

        tamanho_novo = dados.get("tamanho") or atual.get("tamanho") or ""
        mudou_tamanho = bool(tamanho_novo and tamanho_novo != (atual.get("tamanho") or ""))

        extra_novo = dados.get("extra") or atual.get("extra") or ""
        mudou_extra = bool(extra_novo and extra_novo != (atual.get("extra") or ""))

        if not mudou_link and not mudou_versoes and not mudou_versao and not mudou_tamanho and not mudou_extra and not FORCE_UPDATE:
            print(f"⏩ '{id_jogo}' sem alteração de links, versões ou peso.", flush=True)
            return True

        payload = dict(atual)
        payload.pop("foto", None)
        payload["links"] = links_finais
        if versoes_finais:
            payload["versoes"] = versoes_finais
        if versao_nova:
            payload["versao"] = versao_nova
        if tamanho_novo:
            payload["tamanho"] = tamanho_novo
        if extra_novo:
            payload["extra"] = extra_novo
        payload["url_origem"] = dados.get("url_origem") or atual.get("url_origem") or ""
        payload["fonte"] = "gamepcfull"

        ref.set(payload)
        print(
            f"♻️ '{id_jogo}' RENOVADO no Firebase | Versão: {payload.get('versao') or '-'} | "
            f"Versões: {len(versoes_finais)} | Tamanho: {payload.get('tamanho') or '-'} | "
            f"Servidores: {_contar_servidores(links_finais)}",
            flush=True,
        )
        print("🔗 Links:", json.dumps(payload["links"], indent=2, ensure_ascii=False), flush=True)
        if versoes_finais:
            print("📦 Versões:", json.dumps(versoes_finais, indent=2, ensure_ascii=False), flush=True)
        return True

    versoes_antigas = _sanitizar_versoes(atual.get("versoes") or {})
    versoes_mescladas = {**versoes_antigas, **versoes_novas}

    payload = {
        "id": id_jogo,
        "nome": dados.get("nome") or atual.get("nome") or id_jogo,
        "versao": dados.get("versao") or atual.get("versao") or "",
        "extra": dados.get("extra") or atual.get("extra") or "",
        "tamanho": dados.get("tamanho") or atual.get("tamanho") or "",
        "links": links_novos,
        "url_origem": dados["url_origem"],
        "fonte": "gamepcfull",
    }
    if versoes_mescladas:
        payload["versoes"] = versoes_mescladas

    if not FORCE_UPDATE and atual == payload:
        print(f"⏩ '{id_jogo}' já está igual no Firebase.", flush=True)
        return True

    ref.set(payload)
    print(
        f"✅ Firebase PC atualizado -> ID: {id_jogo} | Versão: {payload['versao'] or '-'} | "
        f"Versões: {len(versoes_mescladas)} | Tamanho: {payload['tamanho'] or '-'} | "
        f"Extra: {payload['extra'] or '-'} | Servidores: {_contar_servidores(payload['links'])}",
        flush=True,
    )
    print("🔗 Links:", json.dumps(payload["links"], indent=2, ensure_ascii=False), flush=True)
    if versoes_mescladas:
        print("📦 Versões:", json.dumps(versoes_mescladas, indent=2, ensure_ascii=False), flush=True)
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
                if isinstance(item, dict) and item.get("fonte") == "gamepcfull":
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
            perfis_exec = ("desktop",) if p_val == "desktop" else ("mobile",) if p_val == "mobile" else ("desktop", "mobile")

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
        res = extrair_dados_gamepcfull(u, headless=headless_exec, perfis=perfis_exec)
        if salvar_firebase(res, modo=modo_exec):
            registrar_na_lista(u)
    elif modo_exec == "atualizar":
        urls = carregar_urls_para_atualizar()
        if not urls:
            print("⚠️ Nenhuma URL encontrada para atualizar.", flush=True)
        for u in urls:
            res = extrair_dados_gamepcfull(u, headless=headless_exec, perfis=perfis_exec)
            salvar_firebase(res, modo="atualizar")
    elif os.path.exists(ARQUIVO_JOGOS):
        with open(ARQUIVO_JOGOS, "r", encoding="utf-8") as f:
            urls = [l.strip() for l in f if l.strip() and not l.strip().startswith("#")]
        if not urls:
            print(f"⚠️ Nenhum link em '{ARQUIVO_JOGOS}'.", flush=True)
        for u in urls:
            res = extrair_dados_gamepcfull(u, headless=headless_exec, perfis=perfis_exec)
            salvar_firebase(res, modo="novo")
    else:
        print(
            "Uso: python gamepcfull/extrair_gamepcfull.py <url_do_jogo> [--novo|--atualizar] [--desktop|--mobile|--ambos] [--headed] [--force]",
            flush=True,
        )
