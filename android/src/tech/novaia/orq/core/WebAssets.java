package tech.novaia.orq.core;

import java.nio.ByteBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * Which requests of the web view are answered from the APK and which go to the relay.
 *
 * The client's files travel inside the signed APK (docs/protocolo-rc.md §1, §11): the relay must not
 * be able to hand the view a page or a script. So, for the relay's origin:
 *
 * - a path that names a bundled file is answered with it, with the headers the relay would send;
 * - the paths of §11 (`/ws`, `/session`, `/f/`, `/voice`, `/key`, `/notices`, `/app/`, `/health`,
 *   `/push/`) go to the network, but never as a document: nothing the relay sends is ever shown as a
 *   page;
 * - anything else does not exist.
 */
public final class WebAssets {
    private WebAssets() {}

    /** The folder inside the APK's assets where `relay/web/` is copied. */
    public static final String ROOT = "web";

    /** The same policy the relay sends with its static client (`staticCsp` in relay/src/http.ts). */
    public static final String CSP =
        "default-src 'self'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; "
        + "connect-src 'self' wss:; worker-src 'self'; manifest-src 'self'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";

    public static final int NETWORK = 1;      // let the request go to the relay
    public static final int NOT_FOUND = 2;    // 404, answered here
    public static final int NOT_ALLOWED = 3;  // 405, answered here
    public static final int BLOCKED = 4;      // 403, answered here: the relay does not get to send a page

    public static final class Route {
        /** The bundled file to try first, relative to {@link #ROOT}; null if the path names none. */
        public final String asset;
        /** What to do when there is no such bundled file. */
        public final int otherwise;

        Route(String asset, int otherwise) {
            this.asset = asset;
            this.otherwise = otherwise;
        }
    }

    private static final String[] NETWORK_EXACT = {"/ws", "/session", "/voice", "/key", "/notices", "/health"};
    private static final String[] NETWORK_UNDER = {"/f/", "/app/", "/push/"};

    /** True for the paths that exist only in the relay (§11). `path` as it comes in the URL, undecoded. */
    public static boolean isNetworkPath(String path) {
        if (path == null) return false;
        for (String exact : NETWORK_EXACT) if (path.equals(exact)) return true;
        for (String under : NETWORK_UNDER) if (path.startsWith(under)) return true;
        return false;
    }

    /**
     * @param method   the HTTP method
     * @param path     the path of the URL as it travels (percent-encoded, without query)
     * @param document true when the answer would be shown as a page: a navigation of the main frame or
     *                 of any other frame
     */
    public static Route route(String method, String path, boolean document) {
        boolean network = isNetworkPath(path);
        if (!"GET".equals(method)) {
            return new Route(null, document ? BLOCKED : network ? NETWORK : NOT_ALLOWED);
        }
        if (network) return new Route(null, document ? BLOCKED : NETWORK);
        return new Route(resolve(path), document ? BLOCKED : NOT_FOUND);
    }

    /** Whether a request with this `Accept` header is asking for a page (how a frame navigates). */
    public static boolean acceptsDocument(String accept) {
        return accept != null && accept.toLowerCase(java.util.Locale.ROOT).contains("text/html");
    }

    /**
     * The bundled file a URL path names, relative to {@link #ROOT} and with `/` between its pieces, or
     * null if it must not be served. Like the relay's own `locate`: the path is rebuilt from its
     * checked pieces, never used as it came; nothing hidden, nothing with `..`, `\`, `:` or controls.
     */
    public static String resolve(String path) {
        if (path == null || path.isEmpty() || path.charAt(0) != '/') return null;
        String decoded = decode(path);
        if (decoded == null) return null;
        StringBuilder out = new StringBuilder();
        int start = 0;
        while (start <= decoded.length()) {
            int end = decoded.indexOf('/', start);
            if (end < 0) end = decoded.length();
            String piece = decoded.substring(start, end);
            start = end + 1;
            if (piece.isEmpty()) continue;
            if (piece.charAt(0) == '.') return null; // "..", "." and dotfiles
            for (int i = 0; i < piece.length(); i++) {
                char c = piece.charAt(i);
                if (c < 0x20 || c == 0x7f || c == '\\' || c == ':') return null;
            }
            if (out.length() > 0) out.append('/');
            out.append(piece);
        }
        return out.length() == 0 ? "index.html" : out.toString();
    }

    /** Percent-decoding as strict as `decodeURIComponent`: a bad escape or bad UTF-8 is not a path. */
    private static String decode(String path) {
        byte[] bytes = new byte[path.length()];
        int n = 0;
        for (int i = 0; i < path.length(); i++) {
            char c = path.charAt(i);
            if (c == '%') {
                if (i + 2 >= path.length()) return null;
                int high = hexDigit(path.charAt(i + 1));
                int low = hexDigit(path.charAt(i + 2));
                if (high < 0 || low < 0) return null;
                bytes[n++] = (byte) (high * 16 + low);
                i += 2;
            } else if (c < 0x80) {
                bytes[n++] = (byte) c;
            } else {
                return null; // a URL path arrives in ASCII; anything else was not encoded by a browser
            }
        }
        try {
            return StandardCharsets.UTF_8.newDecoder()
                .onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT)
                .decode(ByteBuffer.wrap(bytes, 0, n))
                .toString();
        } catch (CharacterCodingException e) {
            return null;
        }
    }

    private static int hexDigit(char c) {
        if (c >= '0' && c <= '9') return c - '0';
        if (c >= 'a' && c <= 'f') return c - 'a' + 10;
        if (c >= 'A' && c <= 'F') return c - 'A' + 10;
        return -1;
    }

    // ---- types and headers ----------------------------------------------------------------------

    private static final String[][] TYPES = {
        // extension, MIME type, charset ("" when the type has none) — the relay's STATIC_TYPES
        {"html", "text/html", "utf-8"},
        {"js", "text/javascript", "utf-8"},
        {"mjs", "text/javascript", "utf-8"},
        {"css", "text/css", "utf-8"},
        {"json", "application/json", "utf-8"},
        {"map", "application/json", "utf-8"},
        {"webmanifest", "application/manifest+json", "utf-8"},
        {"txt", "text/plain", "utf-8"},
        {"svg", "image/svg+xml", ""},
        {"png", "image/png", ""},
        {"jpg", "image/jpeg", ""},
        {"jpeg", "image/jpeg", ""},
        {"gif", "image/gif", ""},
        {"webp", "image/webp", ""},
        {"ico", "image/x-icon", ""},
        {"woff2", "font/woff2", ""},
        {"woff", "font/woff", ""},
        {"ttf", "font/ttf", ""},
        {"wasm", "application/wasm", ""},
        {"mp3", "audio/mpeg", ""},
        {"ogg", "audio/ogg", ""},
        {"wav", "audio/wav", ""},
    };

    /** `{MIME type, charset or null}` of a bundled file, by its extension. */
    public static String[] type(String asset) {
        int slash = asset.lastIndexOf('/');
        int dot = asset.lastIndexOf('.');
        if (dot > slash && dot < asset.length() - 1) {
            String extension = asset.substring(dot + 1).toLowerCase(java.util.Locale.ROOT);
            for (String[] row : TYPES) {
                if (row[0].equals(extension)) return new String[] {row[1], row[2].isEmpty() ? null : row[2]};
            }
        }
        return new String[] {"application/octet-stream", null};
    }

    /** The headers of every answer given from the APK, besides its type: the relay's, for its client. */
    public static Map<String, String> headers() {
        Map<String, String> headers = new LinkedHashMap<>();
        headers.put("Content-Security-Policy", CSP);
        headers.put("X-Content-Type-Options", "nosniff");
        headers.put("Referrer-Policy", "no-referrer");
        headers.put("Cache-Control", "no-cache");
        return Collections.unmodifiableMap(headers);
    }
}
