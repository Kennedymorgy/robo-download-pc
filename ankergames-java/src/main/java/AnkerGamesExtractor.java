import com.microsoft.playwright.*;
import com.microsoft.playwright.options.Proxy;
import java.util.List;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

public class AnkerGamesExtractor {

    public static void main(String[] args) {
        String urlJogo = args.length > 0
                ? args[0]
                : "https://ankergames.net/game/red-dead-redemption-2";

        String proxyEnv = System.getenv("PROXY_SERVER");
        if (proxyEnv == null || proxyEnv.isBlank()) {
            proxyEnv = "45.38.107.97:6014:mlrahwbr:hgze4rg0ynmy";
        }

        Proxy proxyConfig = parseProxy(proxyEnv);
        boolean headless = !"false".equalsIgnoreCase(System.getenv("HEADLESS"));

        try (Playwright playwright = Playwright.create()) {
            BrowserType.LaunchOptions launchOptions = new BrowserType.LaunchOptions()
                    .setHeadless(headless)
                    .setArgs(List.of("--disable-blink-features=AutomationControlled", "--no-sandbox"));

            if (proxyConfig != null) {
                launchOptions.setProxy(proxyConfig);
                System.out.println("[JAVA][DEBUG] Proxy ativo: " + proxyConfig.server);
            }

            Browser browser = playwright.chromium().launch(launchOptions);
            Browser.NewContextOptions ctxOptions = new Browser.NewContextOptions()
                    .setViewportSize(1366, 768)
                    .setLocale("pt-PT")
                    .setTimezoneId("Africa/Maputo")
                    .setExtraHTTPHeaders(Map.of(
                            "Accept-Language", "pt-PT,pt;q=0.9,en-US;q=0.8,en;q=0.7",
                            "Referer", urlJogo
                    ));

            BrowserContext context = browser.newContext(ctxOptions);
            Page page = context.newPage();

            page.onResponse(response -> {
                String u = response.url();
                if (u.contains("ankergames.net") && (u.contains("csrf-token") || u.contains("generate-download-url"))) {
                    String body = "";
                    try {
                        body = response.text();
                    } catch (Exception ignored) {
                    }
                    System.out.println("[JAVA][DEBUG] RESP " + response.status() + " -> " + u);
                    if (body.toLowerCase().contains("just a moment")) {
                        System.out.println("[JAVA][DEBUG] Desafio Cloudflare (403 Just a moment...) em " + u);
                    }
                    Matcher m = Pattern.compile("https?://[^\"'\\s<>\\\\]+/download/[^\"'\\s<>\\\\]+|/download/[A-Za-z0-9_\\-./=]+").matcher(body);
                    while (m.find()) {
                        System.out.println("[JAVA][DEBUG] Rota /download/ encontrada: " + m.group());
                    }
                }
            });

            System.out.println("[JAVA][DEBUG] Abrindo página: " + urlJogo);
            page.navigate(urlJogo);
            page.waitForTimeout(2500);

            Locator btnDownload = page.locator("button:has-text('Download'), a:has-text('Download')").first();
            if (btnDownload.count() > 0) {
                btnDownload.click();
                page.waitForTimeout(1200);
            }

            Locator btnDirect = page.getByRole(com.microsoft.playwright.options.AriaRole.DIALOG)
                    .locator("a, button")
                    .filter(new Locator.FilterOptions().setHasText("Download"))
                    .first();
            if (btnDirect.count() > 0) {
                btnDirect.click();
                page.waitForTimeout(4000);
            }

            System.out.println("[JAVA][DEBUG] URL final: " + page.url());
            browser.close();
        }
    }

    private static Proxy parseProxy(String raw) {
        if (raw == null || raw.isBlank()) {
            return null;
        }
        String clean = raw.trim();
        if (clean.contains("://")) {
            return new Proxy(clean);
        }
        String[] parts = clean.split(":");
        if (parts.length == 4) {
            Proxy p = new Proxy("http://" + parts[0].trim() + ":" + parts[1].trim());
            p.setUsername(parts[2].trim());
            p.setPassword(parts[3].trim());
            return p;
        }
        if (parts.length == 2) {
            return new Proxy("http://" + parts[0].trim() + ":" + parts[1].trim());
        }
        return null;
    }
}
