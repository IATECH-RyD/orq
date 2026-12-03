package tech.novaia.orq.core;

import java.net.URI;
import java.net.URISyntaxException;
import java.util.Locale;

/**
 * A link that reaches the app from outside: a pairing (docs/protocolo-rc.md §2, §11) or just "open
 * the relay here". Everything in it is untrusted: any app can send one.
 *
 * Accepted forms:
 *
 *   https://<relay>/#pair=<D>.<S>                        the QR code, as an App Link
 *   https://<relay>/  + extra `pair` = <D>.<S>           the page's «Abrir en la app» button
 *   orq://pair?relay=<https origin>&pair=<D>.<S>         for a relay whose links do not open the app
 *   https://<relay>/#ticket=<sid>/<id>  or  https://<relay>/
 *
 * `D` is 12 hexadecimals and `S` 32 bytes in base64url without padding (43 characters).
 */
public final class Link {
    /** Why a link is not accepted, in words for the person. */
    public static final class Bad extends Exception {
        private static final long serialVersionUID = 1L;

        Bad(String text) { super(text); }
    }

    /** `https://host` or `https://host:port`, host in lowercase, without a default port. */
    public final String origin;
    /** What the person is shown before trusting it: `host` or `host:port`. */
    public final String host;
    /** Null when the link does not pair. */
    public final String dev;
    public final String secret;
    /** `ticket=<sid>/<id>` when the link points at one, else null. */
    public final String fragment;

    private Link(String origin, String dev, String secret, String fragment) {
        this.origin = origin;
        this.host = origin.substring("https://".length());
        this.dev = dev;
        this.secret = secret;
        this.fragment = fragment;
    }

    public boolean pairs() {
        return dev != null;
    }

    /** What the web view loads. */
    public String url() {
        if (pairs()) return origin + "/#pair=" + dev + "." + secret;
        return fragment == null ? origin + "/" : origin + "/#" + fragment;
    }

    private static final String NOT_A_LINK = "Eso no es un enlace de emparejamiento de orq.";
    private static final String NOT_HTTPS = "El enlace tiene que empezar por https://: orq no habla con un relé sin cifrar.";
    private static final String BAD_CODE = "El código de emparejamiento del enlace no es válido. Genera otro con «orq rc pair».";

    /**
     * @param link  the text of the link
     * @param extra the `pair` extra of the intent, if it brought one (it wins over the fragment)
     */
    public static Link parse(String link, String extra) throws Bad {
        if (link == null) throw new Bad(NOT_A_LINK);
        String text = link.trim();
        if (text.isEmpty() || text.length() > 2048) throw new Bad(NOT_A_LINK);
        URI uri;
        try {
            uri = new URI(text);
        } catch (URISyntaxException e) {
            throw new Bad(NOT_A_LINK);
        }
        String scheme = uri.getScheme() == null ? "" : uri.getScheme().toLowerCase(Locale.ROOT);
        if (scheme.equals("http")) throw new Bad(NOT_HTTPS);

        if (scheme.equals("orq")) {
            if (!"pair".equals(uri.getHost())) throw new Bad(NOT_A_LINK);
            String relay = null;
            String pair = null;
            String query = uri.getRawQuery();
            if (query != null) {
                for (String part : query.split("&")) {
                    int eq = part.indexOf('=');
                    if (eq < 0) continue;
                    String name = part.substring(0, eq);
                    String value = unescape(part.substring(eq + 1));
                    if (value == null) throw new Bad(NOT_A_LINK);
                    if (name.equals("relay") && relay == null) relay = value;
                    else if (name.equals("pair") && pair == null) pair = value;
                }
            }
            if (relay == null || pair == null) throw new Bad(NOT_A_LINK);
            if (relay.toLowerCase(Locale.ROOT).startsWith("http://")) throw new Bad(NOT_HTTPS);
            String origin = originOf(relay);
            if (origin == null) throw new Bad(NOT_A_LINK);
            String[] code = code(pair);
            return new Link(origin, code[0], code[1], null);
        }

        if (!scheme.equals("https")) throw new Bad(NOT_A_LINK);
        String origin = originOf(text);
        if (origin == null) throw new Bad(NOT_A_LINK);
        String fragment = uri.getRawFragment();
        String pair = extra != null ? extra : param(fragment, "pair");
        if (pair != null) {
            String[] code = code(pair);
            return new Link(origin, code[0], code[1], null);
        }
        return new Link(origin, null, null, ticket(fragment));
    }

    private static String[] code(String pair) throws Bad {
        int dot = pair.indexOf('.');
        if (dot < 0) throw new Bad(BAD_CODE);
        String dev = pair.substring(0, dot);
        String secret = pair.substring(dot + 1);
        if (!B64.isHex(dev, 12)) throw new Bad(BAD_CODE);
        byte[] bytes = secret.length() == 43 ? B64.fromUrl(secret) : null;
        if (bytes == null || bytes.length != 32) throw new Bad(BAD_CODE);
        return new String[] {dev, secret};
    }

    /** The value of `name` in a fragment written like a query (`a=1&b=2`), or null. */
    private static String param(String fragment, String name) {
        if (fragment == null) return null;
        for (String part : fragment.split("&")) {
            if (part.startsWith(name + "=")) return part.substring(name.length() + 1);
        }
        return null;
    }

    /**
     * `ticket=<sid>/<id>` if that is exactly what the fragment says, else null. It is the only thing
     * from outside that gets to choose what the client shows; pairing asks the person first.
     */
    public static String ticket(String fragment) {
        if (fragment == null || !fragment.startsWith("ticket=") || fragment.length() > 160) return null;
        String rest = fragment.substring("ticket=".length());
        int slash = rest.indexOf('/');
        if (slash < 0) return null;
        String sid = rest.substring(0, slash);
        String id = rest.substring(slash + 1);
        if (!isSid(sid) || !isName(id)) return null;
        return fragment;
    }

    /** `[A-Za-z0-9_-]{8,64}` (§3). */
    public static boolean isSid(String sid) {
        if (sid == null || sid.length() < 8 || sid.length() > 64) return false;
        for (int i = 0; i < sid.length(); i++) {
            char c = sid.charAt(i);
            if (!(letterOrDigit(c) || c == '_' || c == '-')) return false;
        }
        return true;
    }

    /** The name of a ticket or a decision: letters, digits, `_`, `-` and `.`, not starting with `.`. */
    public static boolean isName(String id) {
        if (id == null || id.isEmpty() || id.length() > 64 || id.charAt(0) == '.') return false;
        for (int i = 0; i < id.length(); i++) {
            char c = id.charAt(i);
            if (!(letterOrDigit(c) || c == '_' || c == '-' || c == '.')) return false;
        }
        return true;
    }

    private static boolean letterOrDigit(char c) {
        return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9');
    }

    /**
     * The origin of an `https` URL that points at the root of a host, normalized; null for anything
     * else: another scheme, credentials in it, a path, a host that is not a plain DNS name.
     */
    public static String originOf(String url) {
        if (url == null) return null;
        URI uri;
        try {
            uri = new URI(url.trim());
        } catch (URISyntaxException e) {
            return null;
        }
        if (!"https".equalsIgnoreCase(uri.getScheme())) return null;
        if (uri.getRawUserInfo() != null || uri.getHost() == null) return null;
        String authority = uri.getRawAuthority();
        if (authority == null || authority.indexOf('@') >= 0) return null;
        String path = uri.getRawPath();
        if (path != null && !path.isEmpty() && !path.equals("/")) return null;
        String host = uri.getHost().toLowerCase(Locale.ROOT);
        if (!isHost(host)) return null;
        int port = uri.getPort();
        if (port == -1 || port == 443) {
            // `https://host:` has an authority that says more than the host: not a link we wrote
            if (!authority.equalsIgnoreCase(host) && !authority.equalsIgnoreCase(host + ":443")) return null;
            return "https://" + host;
        }
        if (port < 1 || port > 65535) return null;
        return "https://" + host + ":" + port;
    }

    /** The origin of any `https` URL, whatever its path: to compare where the view is. */
    public static String originOfPage(String url) {
        if (url == null) return null;
        int end = url.length();
        for (int i = 0; i < url.length(); i++) {
            char c = url.charAt(i);
            if (c == '?' || c == '#') { end = i; break; }
        }
        int scheme = url.indexOf("://");
        if (scheme < 0) return null;
        int slash = url.indexOf('/', scheme + 3);
        if (slash < 0 || slash > end) slash = end;
        return originOf(url.substring(0, slash));
    }

    public static boolean sameOrigin(String url, String origin) {
        return origin != null && origin.equals(originOfPage(url));
    }

    /** A DNS name in ASCII (an internationalized one comes in punycode), labels of letters, digits and `-`. */
    static boolean isHost(String host) {
        if (host.isEmpty() || host.length() > 253) return false;
        int label = 0;
        char previous = '.';
        for (int i = 0; i < host.length(); i++) {
            char c = host.charAt(i);
            if (c == '.') {
                if (label == 0 || previous == '-') return false;
                label = 0;
            } else if ((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-') {
                if (c == '-' && label == 0) return false;
                if (++label > 63) return false;
            } else {
                return false;
            }
            previous = c;
        }
        return label > 0 && previous != '-';
    }

    private static String unescape(String text) {
        if (text.indexOf('%') < 0) return text;
        byte[] bytes = new byte[text.length()];
        int n = 0;
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            if (c == '%') {
                if (i + 2 >= text.length()) return null;
                int high = Character.digit(text.charAt(i + 1), 16);
                int low = Character.digit(text.charAt(i + 2), 16);
                if (high < 0 || low < 0) return null;
                bytes[n++] = (byte) (high * 16 + low);
                i += 2;
            } else if (c < 0x80) {
                bytes[n++] = (byte) c;
            } else {
                return null;
            }
        }
        for (int i = 0; i < n; i++) if (bytes[i] < 0x20) return null; // ASCII only, no controls
        return new String(bytes, 0, n, java.nio.charset.StandardCharsets.US_ASCII);
    }

    // ---- what to do with a pairing link -----------------------------------------------------------

    public static final int PAIR_NEW = 0;    // no relay yet: ask, then trust it
    public static final int PAIR_AGAIN = 1;  // the same relay: ask, then pair again
    public static final int PAIR_OTHER = 2;  // another relay: refused; the person forgets the first one before

    /** A phone has one relay. Changing it is «Olvidar», never a link that arrives. */
    public static int decide(String stored, Link link) {
        if (stored == null) return PAIR_NEW;
        return stored.equals(link.origin) ? PAIR_AGAIN : PAIR_OTHER;
    }
}
